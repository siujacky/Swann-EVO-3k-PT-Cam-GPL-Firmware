#!/usr/bin/env python3
"""trace.py - host-side helper of the init-script dry run (run with python3 -I). Not shipped.

  trace.py snap ROOT OUT.json            snapshot of ROOT/{sys,proc,dev} (type + content)
  trace.py check ROOT BEFORE.json LOG    replay LOG onto BEFORE: it must give exactly the current
                                         ROOT/{sys,proc,dev} (= every change was traced)
  trace.py compare STOCK_LOG OURS_LOG [--allow-stock RE ...] [--allow-ours RE ...]
                                         effects must be identical; raw lines that differ must
                                         all match an --allow pattern (the intended removals)
  trace.py effects LOG                   print the effect list
"""
import difflib
import json
import os
import re
import stat
import sys

TOPS = ("sys", "proc", "dev")


def snapshot(root):
    snap = {}
    for top in TOPS:
        base = os.path.join(root, top)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            rel = "/" + os.path.relpath(dirpath, root)
            snap[rel] = ["d"]
            for n in sorted(filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]):
                p = os.path.join(dirpath, n)
                r = rel + "/" + n
                st = os.lstat(p)
                if stat.S_ISLNK(st.st_mode):
                    snap[r] = ["l", os.readlink(p)]
                elif stat.S_ISREG(st.st_mode):
                    with open(p, "rb") as f:
                        snap[r] = ["f", f.read().decode("latin-1")]
                elif stat.S_ISCHR(st.st_mode):
                    snap[r] = ["c", "%d:%d" % (os.major(st.st_rdev), os.minor(st.st_rdev))]
                else:
                    snap[r] = ["?"]
    return snap


def in_scope(path):
    return any(path == "/" + t or path.startswith("/" + t + "/") for t in TOPS)


def replay(before, lines):
    s = {k: list(v) for k, v in before.items()}
    pending_bind = None
    for ln in lines:
        f = ln.split(" ")
        if f[0] == "W" and len(f) >= 3:
            path, res, data = f[1], f[-1], " ".join(f[2:-1])
            if path not in s or s[path][0] == "f":      # the shell's "> path" created / truncated it
                s[path] = ["f", data + "\n" if res == "ok" else ""]
        elif f[0] == "EMU":
            kind, path = f[1], f[2]
            if kind == "dir":
                s[path] = ["d"]
            elif kind == "file":
                s[path] = ["f", " ".join(f[3:]) + "\n"]
            elif kind == "rmdir":
                for k in [k for k in s if k == path or k.startswith(path + "/")]:
                    del s[k]
        elif f[0] == "MKNOD" and f[-1] == "created":
            s[f[1]] = ["f", " ".join(f[2:5]) + "\n"]
        elif f[0] == "MKDIR" and in_scope(f[1]):
            s[f[1]] = ["d"]
        elif f[0] == "MOUNT":
            argv = re.findall(r"\[([^\]]*)\]", ln)
            if "bind" in argv or "--bind" in argv:
                pending_bind = (argv[-2], argv[-1])
        elif f[0] == "MOUNT-rc" and pending_bind:
            if f[1] == "0" and in_scope(pending_bind[1]):
                s[pending_bind[1]] = list(s.get(pending_bind[0], ["?"]))
            pending_bind = None
    return s


def effects(lines):
    out = []
    for ln in lines:
        f = ln.split(" ")
        if f[0] == "W" and f[-1] == "ok":
            out.append("write %s = %s" % (f[1], " ".join(f[2:-1])))
        elif f[0] == "MKNOD" and f[-1] == "created":
            out.append("mknod " + " ".join(f[1:5]))
        elif f[0] == "MKDIR":
            out.append("mkdir " + f[1])
        elif f[0] == "MOUNT":
            out.append("mount " + " ".join(f[1:]))
        elif f[0] in ("IFCONFIG", "SLEEP", "FW_PRINTENV", "SLEEP-rc", "MOUNT-rc"):
            out.append(f[0].lower() + " " + " ".join(f[1:]))
        elif f[0] == "CMD" and f[1] != "mkdir":
            out.append("run " + " ".join(f[1:]))
        elif f[0] == "NOTTY":     # started without the console as stdin: in the background
            out.append("background " + " ".join(f[1:]))
        elif f[0] == "RUN":
            out.append(ln)
    return out


def raw(lines):
    return [ln for ln in lines if not ln.startswith("EMU ")]


def read_log(p):
    with open(p, encoding="latin-1") as f:
        return [ln.rstrip("\n") for ln in f if ln.strip()]


def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    cmd = a[0]
    if cmd == "snap":
        json.dump(snapshot(a[1]), open(a[2], "w"), indent=0, sort_keys=True)
    elif cmd == "check":
        before = json.load(open(a[2]))
        want = replay(before, read_log(a[3]))
        have = snapshot(a[1])
        bad = []
        for k in sorted(set(want) | set(have)):
            if want.get(k) != have.get(k):
                bad.append("  %s: replay %s, tree %s" % (k, want.get(k), have.get(k)))
        if bad:
            print("UNTRACED CHANGE(S) in the fake /sys /proc /dev:\n" + "\n".join(bad))
            sys.exit(1)
        print("trace complete: replaying the log gives the final tree (%d entries)" % len(have))
    elif cmd == "effects":
        print("\n".join(effects(read_log(a[1]))))
    elif cmd == "compare":
        s_log, o_log = read_log(a[1]), read_log(a[2])
        allow = {"stock": [], "ours": []}
        i = 3
        while i < len(a):
            if a[i] in ("--allow-stock", "--allow-ours"):
                allow[a[i][8:]].append(re.compile(a[i + 1]))
                i += 2
            else:
                sys.exit("unknown argument " + a[i])
        ok = True
        es, eo = effects(s_log), effects(o_log)
        if es == eo:
            print("  effects identical (%d): %s" % (len(es), ", ".join(
                sorted({e.split(" ")[0] for e in es}))))
        else:
            ok = False
            print("  EFFECTS DIFFER:")
            for ln in difflib.unified_diff(es, eo, "stock", "ours", lineterm="", n=1):
                print("    " + ln)
        rs, ro = raw(s_log), raw(o_log)
        sm = difflib.SequenceMatcher(a=rs, b=ro, autojunk=False)
        only_s, only_o = [], []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "equal":
                only_s += rs[i1:i2]
                only_o += ro[j1:j2]
        for side, lines in (("stock", only_s), ("ours", only_o)):
            for ln in lines:
                hit = any(r.search(ln) for r in allow[side])
                print("  %s only %-5s %s" % ("allowed" if hit else "UNEXPECTED", side + ":", ln))
                ok = ok and hit
        if not only_s and not only_o:
            print("  raw traces identical")
        sys.exit(0 if ok else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
