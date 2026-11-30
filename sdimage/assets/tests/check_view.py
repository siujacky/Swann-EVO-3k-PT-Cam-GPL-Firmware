#!/usr/bin/env python3
"""Check what the camera's processes would see under /mnt/app and /mnt/data after S81mount_fs and
S98tuning ran in the test chroot (called by test_mount.sh inside the test's mount namespace).

usage: check_view.py <root> <log> [--app <tree>] [--data <tree>] [--override <path>=<file>]...
                     [--logo-mounts <n>] [--mounts <path>=<n>]... [--readonly] [--no-leftover]
                     [--log <regex>]... [--not-log <regex>]...
  --app/--data     the tree /mnt/app / /mnt/data must equal (entries, types, file contents, link targets)
  --override       expected content of one /mnt/... path instead of the tree's (e.g. a bind-mounted logo)
  --logo-mounts    number of mounts whose mount point is /mnt/data/logo_3k.argb
  --mounts         number of mounts at or below <path> (what `grep -c ' <path>' /proc/mounts` counts
                   on the camera)
  --readonly       creating or appending to anything under /mnt/app and /mnt/data must fail with EROFS
  --no-leftover    no mount below /run/partstest/view.* remains
  --log/--not-log  regex that must / must not occur in the scripts' output
Prints one line per check; exit 1 if any failed."""
import errno
import hashlib
import os
import re
import sys

fails = 0


def check(ok, what):
    global fails
    print(f"   {'ok  ' if ok else 'FAIL'} {what}")
    if not ok:
        fails += 1


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def entries(top):
    out = {}
    for d, dirs, files in os.walk(top):
        for n in dirs + files:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, top)
            if os.path.islink(p):
                out[rel] = ("l", os.readlink(p))
            elif os.path.isdir(p):
                out[rel] = ("d", None)
            else:
                out[rel] = ("f", p)
    return out


def compare(view, tree, overrides, label):
    want, got = entries(tree), entries(view)
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    check(not missing and not extra, f"{label}: same entries as the image ({len(want)})"
          + (f" - missing {missing[:5]}" if missing else "") + (f" - extra {extra[:5]}" if extra else ""))
    bad = []
    for rel, (t, v) in sorted(want.items()):
        if rel not in got:
            continue
        gt, gv = got[rel]
        if gt != t:
            bad.append(f"{rel}: type {gt} != {t}")
        elif t == "l" and gv != v:
            bad.append(f"{rel}: link -> {gv} != {v}")
        elif t == "f":
            exp = overrides.get(os.path.join(label, rel))
            if sha(gv) != sha(exp if exp else v):
                bad.append(f"{rel}: content")
    check(not bad, f"{label}: every file has the expected content and type" + (f" - {bad[:5]}" if bad else ""))


def mountpoints(root):
    pts = []
    with open("/proc/self/mountinfo") as f:
        for ln in f:
            mp = ln.split()[4].replace("\\040", " ")
            pts.append(mp)
    return pts


def main(argv):
    root, log = argv[0], open(argv[1], errors="replace").read()
    it = iter(argv[2:])
    opts = {"override": {}, "log": [], "not-log": [], "mounts": []}
    for a in it:
        k = a[2:]
        if k in ("readonly", "no-leftover"):
            opts[k] = True
        elif k == "override":
            p, f = next(it).split("=", 1)
            opts["override"][p.lstrip("/")] = f
        elif k == "mounts":
            p, n = next(it).split("=", 1)
            opts["mounts"].append((p, int(n)))
        elif k in ("log", "not-log"):
            opts[k].append(next(it))
        else:
            opts[k] = next(it)
    ov = {}
    for p, f in opts["override"].items():          # "mnt/data/logo_3k.argb" -> "data/logo_3k.argb"
        ov[p.replace("mnt/", "", 1)] = f
    if "app" in opts:
        compare(os.path.join(root, "mnt/app"), opts["app"], ov, "app")
    if "data" in opts:
        compare(os.path.join(root, "mnt/data"), opts["data"], ov, "data")
    if "logo-mounts" in opts:
        target = os.path.join(root, "mnt/data/logo_3k.argb")
        n = sum(1 for m in mountpoints(root) if m == target)
        check(n == int(opts["logo-mounts"]), f"mounts on /mnt/data/logo_3k.argb: {n} (expected {opts['logo-mounts']})")
    for p, want in opts["mounts"]:
        target = os.path.join(root, p.lstrip("/"))
        n = sum(1 for m in mountpoints(root) if m == target or m.startswith(target + "/"))
        check(n == want, f"mounts at or below {p}: {n} (expected {want})")
    if opts.get("readonly"):
        for top in ("mnt/app", "mnt/data"):
            d = os.path.join(root, top)
            try:
                open(os.path.join(d, ".write-test"), "w").close()
                os.unlink(os.path.join(d, ".write-test"))
                check(False, f"/{top}: creating a file is refused")
            except OSError as e:
                check(e.errno == errno.EROFS, f"/{top}: creating a file is refused ({errno.errorcode.get(e.errno)})")
            files = [p for t, p in entries(d).values() if t == "f"]
            writable = []
            for f in files:
                try:
                    with open(f, "ab"):
                        pass
                    writable.append(os.path.relpath(f, root))
                except OSError as e:
                    if e.errno != errno.EROFS:
                        writable.append(f"{os.path.relpath(f, root)} ({errno.errorcode.get(e.errno)})")
            check(not writable, f"/{top}: opening any of its {len(files)} files for writing is refused (EROFS)"
                  + (f" - not refused: {writable[:4]}" if writable else ""))
    if opts.get("no-leftover"):
        left = [m for m in mountpoints(root) if "/run/partstest/view." in m]
        check(not left, "no mount left below /run/partstest/view.*" + (f": {left[:3]}" if left else ""))
    for rx in opts["log"]:
        check(re.search(rx, log, re.M) is not None, f"log has /{rx}/")
    for rx in opts["not-log"]:
        check(re.search(rx, log, re.M) is None, f"log has no /{rx}/")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
