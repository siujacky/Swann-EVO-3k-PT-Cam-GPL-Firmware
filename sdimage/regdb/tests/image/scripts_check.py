#!/usr/bin/env python3
"""scripts_check.py - check how the camera will start the scripts of an unpacked image (run with
python3 -I). Not shipped.

  scripts_check.py ROOT          every regular file in ROOT that starts with "#!"
  scripts_check.py --self-test   deliberately broken files must all be flagged, a good one not

The camera's init execs /etc/init.d/rcS and rcS runs "$i start" for every /etc/init.d/S??*: the
kernel then reads the "#!" line and the permission bits. A wrong interpreter (e.g. #!/bin/bash in
an image that has only BusyBox ash) or a missing x bit means the script never runs - for S04gpio
that is no Wi-Fi power and no MAC. For each script that is run as a program (it is executable,
or it is in an init or program folder, or it is one of RUN_ELSEWHERE):
  - the "#!" line names an absolute interpreter that exists in ROOT (symlinks followed inside
    ROOT) as a regular, executable file;
  - the script itself is executable;
  - no CR in the "#!" line (the kernel would look for "/bin/sh\\r");
and for every script: no CR at all in a shell script; every /etc/init.d/S??* and rcS has a "#!"
line (without one it only runs through the shell's ENOEXEC fallback, as the stock S04gpio did).
A non-executable file outside those folders is read, not run (e.g. the stock /root/.profile,
which login shells source): its "#!" line is only a comment, so it is listed as "sourced".
"""
import os
import stat
import sys
import tempfile

SHELLS = ("sh", "ash")
PROGRAM_DIRS = ("/etc/init.d/", "/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/", "/usr/libexec/")
RUN_ELSEWHERE = {"/etc/udhcpc-lan.script"}     # run by udhcpc -s (S99network)


def resolve(root, path, hops=0):
    """Resolve absolute PATH inside ROOT like the kernel would after chroot(ROOT); None if missing."""
    if hops > 40:
        return None
    cur = "/"
    parts = [p for p in path.split("/") if p]
    for i, part in enumerate(parts):
        if part == ".":
            continue
        if part == "..":
            cur = os.path.dirname(cur.rstrip("/")) or "/"
            continue
        cand = os.path.join(cur, part)
        host = root + cand
        try:
            st = os.lstat(host)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(st.st_mode):
            target = os.readlink(host)
            if not target.startswith("/"):
                target = os.path.join(cur, target)
            rest = "/".join(parts[i + 1:])
            return resolve(root, os.path.normpath(target) + ("/" + rest if rest else ""), hops + 1)
        cur = cand
    return cur


def is_program(root, rel):
    """True if REL is run as a program (so its "#!" line and x bit matter)."""
    return (rel.startswith(PROGRAM_DIRS) or rel in RUN_ELSEWHERE
            or bool(os.stat(root + rel).st_mode & 0o111))


def check_file(root, rel):
    """Problems of one file (REL is "/etc/init.d/rcS" style); [] if fine or not a script."""
    host = root + rel
    with open(host, "rb") as f:
        data = f.read()
    initd = rel.startswith("/etc/init.d/") and (os.path.basename(rel).startswith("S") or rel.endswith("/rcS"))
    if not data.startswith(b"#!"):
        return ["%s: no \"#!\" line, but rcS / init exec it" % rel] if initd else []
    probs = []
    first = data.split(b"\n", 1)[0]
    if not is_program(root, rel):      # sourced, not run: only the CR rule applies
        words = first[2:].replace(b"\r", b"").split()
        if words and os.path.basename(words[0].decode("latin-1")) in SHELLS and b"\r" in data:
            probs.append("%s: shell script with CR line ends" % rel)
        return probs
    if b"\r" in first:
        probs.append("%s: CR in the \"#!\" line" % rel)
    words = first[2:].replace(b"\r", b"").split()
    if not words:
        return probs + ["%s: empty \"#!\" line" % rel]
    interp = words[0].decode("latin-1")
    if not interp.startswith("/"):
        return probs + ["%s: interpreter %r is not an absolute path" % (rel, interp)]
    real = resolve(root, interp)
    if real is None:
        probs.append("%s: interpreter %s does not exist in the image" % (rel, interp))
    else:
        st = os.stat(root + real)
        if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o111:
            probs.append("%s: interpreter %s (-> %s) is not an executable file" % (rel, interp, real))
    if not os.stat(host).st_mode & 0o111:
        probs.append("%s: not executable (mode %o)" % (rel, stat.S_IMODE(os.stat(host).st_mode)))
    if os.path.basename(interp) in SHELLS and b"\r" in data:
        probs.append("%s: shell script with CR line ends" % rel)
    return probs


def scan(root):
    """-> (problems, scripts run as programs that passed, sourced scripts that passed)"""
    root = os.path.abspath(root)
    probs, ok, sourced = [], [], []
    for dirpath, dirnames, filenames in os.walk(root):
        for n in sorted(filenames):
            host = os.path.join(dirpath, n)
            if os.path.islink(host) or not os.path.isfile(host):
                continue
            rel = "/" + os.path.relpath(host, root)
            p = check_file(root, rel)
            probs += p
            if not p:
                with open(host, "rb") as f:
                    head = f.read(2)
                if head == b"#!":
                    (ok if is_program(root, rel) else sourced).append(rel)
    return probs, ok, sourced


def self_test():
    good = {"/etc/init.d/S10good": (b"#!/bin/sh\necho ok\n", 0o755),
            "/root/.profile": (b"#!/bin/sh\n\ncd ~\n", 0o644)}       # sourced, not run: fine
    broken = {
        "bash interpreter": {"/etc/init.d/S04gpio": (b"#!/bin/bash\necho x\n", 0o755)},
        "not executable": {"/etc/init.d/S04gpio": (b"#!/bin/sh\necho x\n", 0o644)},
        "CR in the #! line": {"/etc/init.d/S04gpio": (b"#!/bin/sh\r\necho x\r\n", 0o755)},
        "CR in the body": {"/etc/init.d/S04gpio": (b"#!/bin/sh\necho x\r\n", 0o755)},
        "dangling interpreter link": {"/etc/init.d/S04gpio": (b"#!/bin/dash\necho x\n", 0o755)},
        "interpreter not executable": {"/etc/init.d/S04gpio": (b"#!/bin/tool\necho x\n", 0o755)},
        "relative interpreter": {"/etc/init.d/S04gpio": (b"#!sh\necho x\n", 0o755)},
        "init script without #!": {"/etc/init.d/S04gpio": (b"echo x\n", 0o755)},
        "rcS without #!": {"/etc/init.d/rcS": (b"echo x\n", 0o755)},
        "udhcpc script not executable": {"/etc/udhcpc-lan.script": (b"#!/bin/sh\necho x\n", 0o644)},
        "executable, bad interpreter": {"/etc/tool.sh": (b"#!/bin/bash\necho x\n", 0o755)},
        "sourced file with CR": {"/root/.profile": (b"#!/bin/sh\r\ncd ~\r\n", 0o644)},
    }
    failed = 0
    for name, files in [("good", good)] + sorted(broken.items()):
        with tempfile.TemporaryDirectory() as root:
            for d in ("bin", "etc/init.d", "usr/bin", "root"):
                os.makedirs(os.path.join(root, d))
            with open(os.path.join(root, "bin/busybox"), "wb") as f:
                f.write(b"\x7fELF")
            os.chmod(os.path.join(root, "bin/busybox"), 0o755)
            os.symlink("busybox", os.path.join(root, "bin/sh"))            # relative, as build.sh
            os.symlink("/bin/busybox", os.path.join(root, "bin/ash"))      # absolute
            os.symlink("/bin/nonexistent", os.path.join(root, "bin/dash"))
            with open(os.path.join(root, "bin/tool"), "wb") as f:
                f.write(b"data")
            os.chmod(os.path.join(root, "bin/tool"), 0o644)
            with open(os.path.join(root, "usr/bin/env.sh"), "wb") as f:   # no "#!", not in init.d
                f.write(b"FOO=1\n")
            for rel, (content, mode) in (files if name == "good" else {**good, **files}).items():
                with open(root + rel, "wb") as f:
                    f.write(content)
                os.chmod(root + rel, mode)
            probs, _, _ = scan(root)
            want_clean = name == "good"
            verdict = (not probs) if want_clean else bool(probs)
            failed += not verdict
            print("  %-4s %-28s %s" % ("ok" if verdict else "BAD", name,
                                       "; ".join(probs) if probs else "no problem found"))
    return failed


def main():
    a = sys.argv[1:]
    if a == ["--self-test"]:
        sys.exit(1 if self_test() else 0)
    if len(a) != 1:
        sys.exit(__doc__)
    probs, ok, sourced = scan(a[0])
    for rel in ok:
        print("  ok  " + rel)
    for rel in sourced:
        print("  ok  %s (not executable, outside the program folders: sourced, not run)" % rel)
    for p in probs:
        print("  PROBLEM: " + p)
    print("  %d scripts run as programs + %d sourced checked, %d problem(s)" % (len(ok), len(sourced), len(probs)))
    sys.exit(1 if probs else 0)


if __name__ == "__main__":
    main()
