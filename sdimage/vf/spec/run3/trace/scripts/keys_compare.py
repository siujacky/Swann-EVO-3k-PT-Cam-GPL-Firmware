#!/usr/bin/env python3
"""Distinct device+request keys of run1, run2, run3 (whole recordings): which kinds of calls are new
or missing in run3, with first time, count, thread role.  Also files opened (non-device paths).

usage: python -I keys_compare.py [OUTDIR]  ->  OUTDIR/keys_compare.txt
"""
import sys, os, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3lib as L

OUT = sys.argv[1] if len(sys.argv) > 1 else L.TRACE

def keyset(d):
    roles = L.role_map(d)
    media_t0 = min(x["t"] for x in d["records"] if x.get("path") == "/dev/i2c-0")
    ks = collections.OrderedDict()
    files = collections.OrderedDict()
    for x in d["records"]:
        t = x["type"]
        p = x.get("path") or ""
        if t == "IOCTL":
            k = ("IOCTL", p, "0x%08x" % (x["req"] & 0xFFFFFFFF), x.get("name", ""))
        elif t in ("RW", "I2C"):
            k = (t, p, x.get("op", ""), "")
        elif t == "OPEN":
            if p.startswith("/dev/"):
                k = ("OPEN", p, "", "")
            else:
                e = files.setdefault(p, {"n": 0, "t": x["t"], "roles": set(), "err": set()})
                e["n"] += 1
                e["roles"].add(roles[x["tid"]])
                e["err"].add(x.get("err"))
                continue
        elif t in ("MMAP", "MUNMAP", "CLOSE"):
            k = (t, p, "", "")
        else:
            continue
        e = ks.setdefault(k, {"n": 0, "t": x["t"], "rel": x["t"] - media_t0, "roles": set(), "ret": set()})
        e["n"] += 1          # recorded records only (rate-limited keys are sampled)
        e["roles"].add(roles[x["tid"]])
        e["ret"].add(x.get("ret") if x.get("ret", 0) >= 0 else "%s/%s" % (x.get("ret"), x.get("err")))
    return ks, files, media_t0

def main():
    R = {r: keyset(L.load(r)) for r in ("run1", "run2", "run3")}
    out = []
    k1, f1, m1 = R["run1"]
    k2, f2, m2 = R["run2"]
    k3, f3, m3 = R["run3"]
    out.append("distinct device keys: run1 %d, run2 %d, run3 %d (media start %.3f / %.3f / %.3f s)" % (len(k1), len(k2), len(k3), m1, m2, m3))
    out.append("")
    out.append("== keys in run3 that are in neither run1 nor run2")
    for k, e in k3.items():
        if k not in k1 and k not in k2:
            out.append("  %-60s first %8.3f s (media+%.3f) recorded %4d  roles %s ret %s" % (" ".join(k), e["t"], e["rel"], e["n"], sorted(e["roles"]), sorted(map(str, e["ret"]))))
    out.append("")
    out.append("== keys in run1 or run2 that are missing in run3")
    for k in list(k1) + [k for k in k2 if k not in k1]:
        if k not in k3:
            e = k1.get(k) or k2.get(k)
            out.append("  %-60s first %8.3f s (media%+.3f) recorded %4d  roles %s" % (" ".join(k), e["t"], e["rel"], e["n"], sorted(e["roles"])))
    out.append("")
    out.append("== keys whose thread roles differ (run1 vs run3)")
    for k, e in k3.items():
        if k in k1 and k1[k]["roles"] != e["roles"]:
            out.append("  %-60s run1 %s  run3 %s" % (" ".join(k), sorted(k1[k]["roles"]), sorted(e["roles"])))
    out.append("")
    out.append("== regular files opened (path: run1 / run2 / run3 count, errors)")
    allf = list(f1) + [p for p in f2 if p not in f1] + [p for p in f3 if p not in f1 and p not in f2]
    for p in allf:
        c = []
        for f in (f1, f2, f3):
            e = f.get(p)
            c.append("-" if e is None else "%d%s" % (e["n"], "" if e["err"] == {0} else " err%s" % sorted(e["err"])))
        mark = "" if (p in f1) == (p in f3) and (f1.get(p) or {}).get("n") == (f3.get(p) or {}).get("n") else "   <-- differs"
        out.append("  %-58s %s%s" % (p, " / ".join(c), mark))
    with open(os.path.join(OUT, "keys_compare.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print("\n".join(out))

if __name__ == "__main__":
    main()
