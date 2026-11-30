#!/usr/bin/env python3
"""Compare the vendor app's bring-up in run3-lit with run1 and run2 (byte level, per thread role).

usage: python -I cmp_bringup.py [OUTDIR]
Writes
  OUTDIR/bringup_diff_raw.txt   every differing record, raw keys (pointers normalised only)
  OUTDIR/bringup_diff.txt       the same with the run1/run2 noise of BRINGUP_SPEC s.10 masked,
                                plus a word-level diff of every replaced record pair
  OUTDIR/bringup_milestones.csv milestone times in the three runs (trace s and relative to the
                                first sensor probe)
"""
import sys, os, difflib, collections, csv
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3lib as L

OUT = sys.argv[1] if len(sys.argv) > 1 else L.TRACE
RUNS = ("run1", "run2", "run3")

def window_end(d):
    fds = []
    for x in d["records"]:
        if x["type"] == "IOCTL" and (x["req"] & 0xFFFFFFFF) == 0xC1884506 and x["fd"] not in fds:
            fds.append(x["fd"])
            if len(fds) == 2:
                return x["t"] + 0.0005
    raise SystemExit("no GET_STREAM on two channels")

def seqs(d, t_end, keyf):
    roles = L.role_map(d)
    by = collections.OrderedDict()
    for x in d["records"]:
        if x["t"] > t_end:
            continue
        k = keyf(x)
        if k is None:
            continue
        by.setdefault(roles[x["tid"]], []).append((k, x))
    return by

def diff_role(a, b, la, lb, out, words=False):
    ka = [k for k, _ in a]
    kb = [k for k, _ in b]
    sm = difflib.SequenceMatcher(None, ka, kb, autojunk=False)
    ops = [o for o in sm.get_opcodes() if o[0] != "equal"]
    out.append("   %d vs %d device records, %d difference blocks, similarity %.4f" % (len(ka), len(kb), len(ops), sm.ratio()))
    for tag, i1, i2, j1, j2 in ops:
        out.append("   -- %s %s[%d:%d] / %s[%d:%d]" % (tag, la, i1, i2, lb, j1, j2))
        for _, x in a[i1:i2][:12]:
            out.append("      %s %9.4f %s" % (la, x["t"], L.short(x)[:240]))
        if i2 - i1 > 12:
            out.append("      %s ... %d more" % (la, i2 - i1 - 12))
        for _, x in b[j1:j2][:12]:
            out.append("      %s %9.4f %s" % (lb, x["t"], L.short(x)[:240]))
        if j2 - j1 > 12:
            out.append("      %s ... %d more" % (lb, j2 - j1 - 12))
        if words and tag == "replace" and i2 - i1 == j2 - j1:
            for (_, xa), (_, xb) in zip(a[i1:i2], b[j1:j2]):
                if xa["type"] != "IOCTL" or xb["type"] != "IOCTL" or xa["req"] != xb["req"]:
                    continue
                for side in ("before", "after"):
                    wd = L.word_diff(xa.get(side), xb.get(side))
                    if wd:
                        out.append("      word diff %s %s: %s" % (xa.get("name"), "in" if side == "before" else "out",
                                   ", ".join("+0x%x(+%d) 0x%x->0x%x" % (o, o, va, vb) for o, va, vb in wd)))
    return ops

def milestones(d):
    R = d["records"]
    def first(pred):
        for x in R:
            if pred(x):
                return x["t"]
        return None
    req = lambda x, r: x["type"] == "IOCTL" and (x["req"] & 0xFFFFFFFF) == r
    m = collections.OrderedDict()
    m["app start (HDR)"] = 0.0
    m["first GPIO set-up"] = first(lambda x: x.get("path") == "/dev/gpio")
    m["open /dev/stepper0"] = first(lambda x: x["type"] == "OPEN" and x.get("path") == "/dev/stepper0")
    m["first stepper write (PT calibration)"] = first(lambda x: x["type"] == "RW" and "stepper" in (x.get("path") or "") and x["op"] == "write")
    m["sensor probe 0x3f (first I2C)"] = first(lambda x: x["type"] == "I2C")
    m["sensor ID read OK (0x3000)"] = first(lambda x: x["type"] == "I2C" and x["ret"] == 2)
    m["SYS_INIT"] = first(lambda x: req(x, 0xC0685900))
    m["sensor reset released {0x3f,0x79,0}"] = first(lambda x: req(x, 0xC00C5915) and x.get("before") == "3f0000007900000000000000")
    m["ISP_OPEN_PIPE"] = first(lambda x: req(x, 0x40B44D01))
    m["first PUT_ALG_BUFF"] = first(lambda x: req(x, 0x40204D06))
    m["VI_ENABLE_CHN"] = first(lambda x: req(x, 0x00004929))
    m["first sensor write 0x300a"] = first(lambda x: x["type"] == "RW" and x.get("data") == "300a01")
    m["stream on 0x3006=0x00"] = first(lambda x: x["type"] == "RW" and x.get("data") == "300600")
    m["SYS_BIND VPSS->VENC"] = first(lambda x: req(x, 0x40185905))
    m["first VPSS(1,1) acquire"] = first(lambda x: req(x, 0xC0085015))
    m["first VENC_GET_STREAM"] = first(lambda x: req(x, 0xC1884506))
    m["first NPU_INFERENCE"] = first(lambda x: req(x, 0x40046E1E))
    m["first IR motor write (6 0)"] = first(lambda x: x["type"] == "RW" and "stepper" in (x.get("path") or "") and x["op"] == "write" and bytes.fromhex(x["data"]).startswith(b"6 "))
    m["first PQBin fopen"] = first(lambda x: x["type"] == "OPEN" and "PQBin" in (x.get("path") or ""))
    m["speaker amp GPIO17 := 1 (prompt)"] = first(lambda x: req(x, 6) and (x.get("before") or "").startswith("0000000011000000010000"))
    return m

def main():
    runs = {r: L.load(r) for r in RUNS}
    ends = {r: window_end(d) for r, d in runs.items()}
    for name, keyf, words in (("bringup_diff_raw.txt", L.rec_key, False), ("bringup_diff.txt", L.hw_key, True)):
        S = {r: seqs(d, ends[r], keyf) for r, d in runs.items()}
        out = ["bring-up window = app start .. first VENC_GET_STREAM of the 2nd channel (+0.5 ms); key = %s" % keyf.__name__]
        for r in runs:
            out.append("  %s: end %.4f s, records per role %s" % (r, ends[r], {k: len(v) for k, v in S[r].items()}))
        for (ra, rb) in (("run1", "run2"), ("run1", "run3"), ("run2", "run3")):
            out.append("")
            out.append("=" * 100)
            out.append("%s vs %s" % (ra, rb))
            roles = list(S[ra].keys()) + [k for k in S[rb] if k not in S[ra]]
            for role in roles:
                out.append(" [%s]" % role)
                diff_role(S[ra].get(role, []), S[rb].get(role, []), ra, rb, out, words)
        with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
    ms = {r: milestones(d) for r, d in runs.items()}
    with open(os.path.join(OUT, "bringup_milestones.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["milestone", "run1_s", "run2_s", "run3_s", "run1_rel_probe_s", "run3_rel_probe_s", "run3_minus_run1_rel_ms"])
        p = {r: ms[r]["sensor probe 0x3f (first I2C)"] for r in RUNS}
        for k in ms["run1"]:
            v = [ms[r][k] for r in RUNS]
            rel1 = None if v[0] is None else v[0] - p["run1"]
            rel3 = None if v[2] is None else v[2] - p["run3"]
            dd = None if rel1 is None or rel3 is None else (rel3 - rel1) * 1000
            fmt = lambda z, n=4: "" if z is None else ("%.*f" % (n, z))
            w.writerow([k, fmt(v[0]), fmt(v[1]), fmt(v[2]), fmt(rel1), fmt(rel3), fmt(dd, 1)])
    print(open(os.path.join(OUT, "bringup_milestones.csv")).read())

if __name__ == "__main__":
    main()
