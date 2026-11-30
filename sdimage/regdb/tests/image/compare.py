#!/usr/bin/env python3
"""compare.py - compare two unpacked rootfs trees entry by entry (run with python3 -I). Not shipped.

  compare.py NEW_ROOT REF_ROOT

Every entry (type, mode, size, sha256 or link target) is compared. The differences this component
makes (STOCK_AUDIT.md step 1 #1-#5, #7, #8) are listed in EXPECTED; each must be present. Any other
difference on a path this component owns fails. Differences elsewhere are reported as "outside this
component" (e.g. a newer onvifd since REF was built) and do not fail.
"""
import hashlib
import os
import stat
import sys

# path -> what must have changed ("removed", "added", "changed")
EXPECTED = {
    "/lib/firmware/rtlwifi/rtl8192cufw_TMSC.bin": "removed",   # 4: firmware for a chip not fitted
    "/lib/firmware/rtlwifi": "removed",                        # 4: then-empty folder
    "/lib/libgcc_s.so": "removed",                             # 4: GNU ld script, only a linker reads it
    "/lib/libc.so.1": "removed",                               # 4: link nothing asks for
    "/etc/motd": "removed",                                    # 5: vendor banner, never shown
    "/etc/fs-version": "removed",                              # 5: vendor version tag, never read
    "/run/.keep": "removed",                                   # 5: hidden by the /run tmpfs
    "/etc/mtab": "changed",                                    # 5: stale file -> link to /proc/mounts
    "/etc/hostname": "changed",                                # 5: livingstyle -> cctv
    "/etc/hosts": "changed",                                   # 5: no ODM name
    "/lib/firmware/regulatory.db": "added",                    # 8
    "/lib/firmware/regulatory.db.p7s": "added",                # 8
    "/lib/firmware/LICENSE.wireless-regdb": "added",           # 8: ISC notice
    "/etc/init.d/rcS": "changed",                              # 1: hide /proc/flash/regop
    "/etc/init.d/S97media": "changed",                         # 2, 3: no xm_otp, xm_pm, xm_fb
    "/etc/init.d/S00devs": "changed",                          # 7
    "/etc/init.d/S01udev": "changed",                          # 7
    "/etc/init.d/S04gpio": "changed",                          # 7
    "/etc/init.d/S08mdev": "changed",                          # comment only (S01udev is ours now)
}
# owned but expected to stay byte-identical to the reference (same content as stock)
OWNED_SAME = {"/etc/group", "/etc/mdev.conf"}
# folders whose entry list changes with the above (their own metadata is not compared)
PARENTS = {"/lib/firmware", "/lib", "/etc", "/run", "/etc/init.d"}


def walk(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            rel = "/" + os.path.relpath(p, root)
            st = os.lstat(p)
            mode = stat.S_IMODE(st.st_mode)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("link", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("dir", "%o" % mode)
            elif stat.S_ISREG(st.st_mode):
                with open(p, "rb") as f:
                    h = hashlib.sha256(f.read()).hexdigest()
                out[rel] = ("file", "%o" % mode, st.st_size, h)
            else:
                out[rel] = ("other", "%o" % st.st_mode)
    return out


def fmt(e):
    if e is None:
        return "-"
    if e[0] == "file":
        return "file %s %d B sha256 %s" % (e[1], e[2], e[3][:12])
    return " ".join(str(x) for x in e)


def main():
    new, ref = walk(sys.argv[1]), walk(sys.argv[2])
    seen = set()
    failed = 0
    foreign = []
    print("  %-46s %-8s %s" % ("path", "change", "reference -> new"))
    for p in sorted(set(new) | set(ref)):
        a, b = ref.get(p), new.get(p)
        if a == b:
            continue
        kind = "added" if a is None else "removed" if b is None else "changed"
        if p in EXPECTED:
            ok = EXPECTED[p] == kind
            seen.add(p)
            print("  %-46s %-8s %s -> %s%s" % (p, kind, fmt(a), fmt(b), "" if ok else "   UNEXPECTED (want %s)" % EXPECTED[p]))
            failed += not ok
        elif p in PARENTS and a and b and a[0] == b[0] == "dir":
            continue
        elif p in OWNED_SAME:
            print("  %-46s %-8s %s -> %s   UNEXPECTED (owned, must stay)" % (p, kind, fmt(a), fmt(b)))
            failed += 1
        else:
            foreign.append("  %-46s %-8s %s -> %s" % (p, kind, fmt(a), fmt(b)))
    for p in sorted(set(EXPECTED) - seen):
        print("  %-46s MISSING expected %s" % (p, EXPECTED[p]))
        failed += 1
    if foreign:
        print("  differences outside this component (not failed; e.g. other files rebuilt since the reference):")
        print("\n".join(foreign))
    print("  entries: new %d, reference %d" % (len(new), len(ref)))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
