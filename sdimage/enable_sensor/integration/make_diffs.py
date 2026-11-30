#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Part of cctv-sd (sdimage/enable_sensor). Integration helper: it never ships on the camera.
"""Write the integration diffs of sdimage/enable_sensor against the files of the tree.

usage (WSL):  python3 -I /mnt/c/cctv-1/sdimage/enable_sensor/integration/make_diffs.py [--repo DIR] [--out DIR]
              --repo defaults to /mnt/c/cctv-1, --out to this script's directory (integration/).
              Writes the *.diff files and BASES.sha256 there; the files of the tree are only read.

Every change is an anchored edit of whole lines: the anchor must occur exactly once, otherwise
nothing is written and the script names the anchor that moved. Edits of this component that are
already applied in the tree (e.g. B after integration) are reverted in memory first, so every
diff is made against the same base: the file as it is without any of them (BASES.sha256), and
the script can be re-run at any stage - after B, `patch -R` of a B diff restores that base.
When another component changes one of these files, re-running this script either gives fresh
diffs or says precisely which edit needs a look.

  B (recommended first): S97media runs cctv-sd's /usr/libexec/cctv/enable_sensor; build.sh
     installs it; the regdb and assets tests that model S97media's sensor step cope with it.
  A (experiment, instead of B): S97media runs no enable_sensor (the regdb test takes it with
     S12_MEDIA_NO_ENABLE_SENSOR=1; the B test diffs cover A too).
  C (only after B or A is flashed and proven): app.sq without the vendor binary; the assets
     test whose fixtures start from the flashed base; the assets doc's RAM-test expectations.
"""
import argparse
import difflib
import hashlib
import os
import re

S97 = "sdimage/overlay/etc/init.d/S97media"
BUILD = "sdimage/build.sh"
PARTS = "sdimage/build_parts.sh"
CHECK = "sdimage/assets/tests/check_parts.py"
ROOTFS_CHECK = "sdimage/assets/tests/test_rootfs_check.sh"
ASSETS_DOC = "sdimage/assets/INTEGRATION.md"

TOOL = "/usr/libexec/cctv/enable_sensor"


class Edit:
    """replace `old` by `new` (whole lines: a leading "\\n" and a trailing "\\n" where possible).
    pin: for an edit of another component's file that may stop being needed: the text whose
    presence means the file still needs it. Anchor gone and pin gone: skipped ("not needed")."""

    def __init__(self, old, new, pin=None):
        self.old, self.new, self.pin = old, new, pin


def apply(path, text, edits, skipped=None):
    for e in edits:
        if e.pin is not None and e.pin not in text and skipped is not None:
            skipped.append(e)            # the file no longer needs this edit
            continue
        n = text.count(e.old)
        if n != 1:
            raise SystemExit("%s: anchor found %d times (want exactly 1):\n%s" % (path, n, e.old))
        text = text.replace(e.old, e.new)
    return text


def is_applied(text, e):
    """the edit's new text occurs once and its old text is gone - or, for an insertion (old is a
    part of new), occurs only inside new. A deletion's new text is a part of its old text, so
    "new occurs" alone would also hold for a file the edit was never applied to."""
    return text.count(e.new) == 1 and text.count(e.old) == (1 if e.old in e.new else 0)


def revert(text, edits):
    """undo the edits that are applied in text"""
    for e in reversed(edits):
        if is_applied(text, e):
            text = text.replace(e.new, e.old)
    return text


def udiff(path, old, new):
    d = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                     "a/" + path, "b/" + path, n=3))
    if not d:
        raise SystemExit("%s: no change" % path)
    return d


# ---- S97media ---------------------------------------------------------------------------------
VENDOR_CALL = "\n    cd /mnt/app && ./enable_sensor\n"
B_S97 = """
    # sensor master clock (24 MHz) on + a 200 us reset pulse, before the vendor app probes the
    # sensor over I2C. cctv-sd's own tool (sdimage/enable_sensor) makes the same system calls as
    # the vendor's /mnt/app/enable_sensor and prints the same lines. It is kept off the PATH: run
    # by hand while the app streams, it would stop the sensor clock under the live ISP.
    if [ -x @TOOL@ ]; then
        echo "[sd] media: sensor clock + reset (cctv-sd enable_sensor)"
        @TOOL@
    else
        echo "[sd] media: WARNING @TOOL@ missing - the sensor is not powered before the app starts"
    fi
""".replace("@TOOL@", TOOL)
A_S97 = """
    # experiment A, no enable_sensor: the vendor app switches the sensor clock and reset on
    # itself (sample_comm_isp_task), but only after its I2C sensor probe
    # (sdimage/enable_sensor/INTEGRATION.md)
    echo "[sd] media: no enable_sensor (the vendor app powers the sensor)"
"""
S97_B = [Edit(VENDOR_CALL, B_S97)]
S97_A = [Edit(VENDOR_CALL, A_S97)]

# ---- build.sh ---------------------------------------------------------------------------------
# right after the bindlocal.so install (the binaries section). tools-c's pending hunk (its
# INTEGRATION.md of 21:50) inserts after the SSH server block; that block lies between the two
BUILD_ANCHOR = '\ninstall -m 755 "$HERE/onvif/build/bindlocal.so" "$R/lib/bindlocal.so" && echo "   + /lib/bindlocal.so"\n'
B_BUILD = """
echo "== sensor clock/reset helper (byte-exact copy; built by enable_sensor/build.sh, run by S97media)"
# replaces the vendor's /mnt/app/enable_sensor (STOCK_AUDIT.md step 2 #7). Off the PATH on purpose:
# run by hand while the vendor app streams, it would stop the sensor clock under the live ISP.
ES_DIR="$HERE/enable_sensor"
es_sha=$(sed -n 's/^sha256: //p' "$ES_DIR/build-info.txt")
[ -n "$es_sha" ] && [ "$(sha256sum < "$ES_DIR/enable_sensor" | cut -d' ' -f1)" = "$es_sha" ] \\
    || { echo "ERROR: enable_sensor/enable_sensor is not the binary enable_sensor/build-info.txt describes"; exit 1; }
install -D -m 755 "$ES_DIR/enable_sensor" "$R@TOOL@"
echo "   + @TOOL@ ($(stat -c %s "$R@TOOL@") bytes, static, sha256 ${es_sha:0:16}...)"
""".replace("@TOOL@", TOOL)
BUILD_B = [Edit(BUILD_ANCHOR, BUILD_ANCHOR + B_BUILD)]

# ---- regdb init-script test ------------------------------------------------------------------------
# Its owner's version (sdimage/regdb/tests/initscripts/run.sh, 20:58) applies
# integration/{B,A}-S97media.diff itself, puts a stand-in at every .../enable_sensor path the
# S97media names, accepts ours from any rootfs path (once, after the last module) and takes A with
# S12_MEDIA_NO_ENABLE_SENSOR=1. One thing is left: a mutation that changes nothing is a FAIL, and
# its sensor mutations are written for the vendor line. "sensor-wrong-cwd" rewrites that line,
# which B (and A) remove; "sensor-dropped" / "sensor-background" need a line ending in
# enable_sensor, which A does not have. So the test fails on the overlay once B (or A) is in. The
# edit skips such a mutation only when the S97media under test has nothing it could change, and
# says so; every other "changed nothing" stays a FAIL. (B's "binary missing" branch: tests/run.sh.)
RUN = "sdimage/regdb/tests/initscripts/run.sh"
RUN_B = [Edit(
    '\n  cmp -s "$T/S97media-$name" "$OVL/etc/init.d/S97media" && { fail "mutation S97media-$name changed nothing"; continue; }\n',
    '\n  if cmp -s "$T/S97media-$name" "$OVL/etc/init.d/S97media"; then\n'
    '    # sensor mutations of the vendor line: nothing to change once S97media runs ours (enable_sensor\n'
    '    # diff B) or no sensor step at all (diff A)\n'
    '    na=""\n'
    '    case $name in\n'
    '      sensor-wrong-cwd) grep -q \'^ *cd /mnt/app && ./enable_sensor$\' "$OVL/etc/init.d/S97media" || na="it does not run the vendor tool" ;;\n'
    '      sensor-*) grep -q \'enable_sensor$\' "$OVL/etc/init.d/S97media" || na="it has no sensor step" ;;\n'
    '    esac\n'
    '    [ -n "$na" ] && { echo "   (mutation S97media-$name: not applicable, $na)"; continue; }\n'
    '    fail "mutation S97media-$name changed nothing"; continue\n'
    '  fi\n',
    pin='"sensor-wrong-cwd|')]

# ---- README -------------------------------------------------------------------------------------
# No diff: the README's partition table (rows 15/16) is also edited by assets/diffs/README.md.diff,
# whose own test wants it to apply in either order with every other README diff. Neighbouring rows
# cannot do that, so INTEGRATION.md gives the README change as text for the main session.

# ---- C: build_parts.sh -------------------------------------------------------------------------
# The first edit is the one exception to "whole lines": the libs component (its
# integration/step2-8-9.after-enable_sensor-C.build_parts.diff, v0.8 integration) rewrites the rest of
# that header line ("... C++ runtime: the 6-symbol libstdc++.so.6 ..."), so the edit names only the
# words it changes; they occur once in the file either way (checked by apply()/is_applied()).
PARTS_C = [
    Edit("# app.sq  : only the video app (swann_2505ac), enable_sensor + its C++ runtime",
         "# app.sq  : only the video app (swann_2505ac) + its C++ runtime"),
    Edit("\n#           removed main_app_monitor.sh).\n",
         "\n#           removed main_app_monitor.sh), enable_sensor (the rootfs has its own: sdimage/enable_sensor).\n"),
    Edit('\nfor f in swann_2505ac enable_sensor; do cp -a "$W/app_stock/$f" "$W/app/"; done\n',
         '\nfor f in swann_2505ac; do cp -a "$W/app_stock/$f" "$W/app/"; done\n')]

# ---- the assets component's tests ------------------------------------------------------------------
# Its owner's versions (check_parts.py 20:48, test_rootfs_check.sh 20:52) simulate diffs B and C
# themselves, starting from the vendor line "cd /mnt/app && ./enable_sensor" in S97media and from a
# base rootfs that runs it. Once B is in the overlay, check_parts.py fails (an assertion on that
# line; a "C without B" defect that then is no defect); at C time, when the flashed base is a B
# rootfs, test_rootfs_check.sh's fixtures fail. The edits make both fixtures reach the same states
# from any tree state. Each is pinned on the line it replaces: changed by the owner = skipped.
CHECK_PIN = 's97(d["initd"], "cd /mnt/app && ./enable_sensor", "/usr/sbin/enable_sensor")'
CHECK_B = [
    Edit('\n            os.symlink("libstdc++.so.6.0.29", os.path.join(d, "lib", "libstdc++.so.6"))\n',
         '\n            os.symlink("libstdc++.so.6.0.29", os.path.join(d, "lib", "libstdc++.so.6"))\n'
         '\n'
         '        # enable_sensor (its INTEGRATION.md diffs B and C): reach the same states from any tree state\n'
         '        def vendor_gone(d):                           # the app image as with diff C\n'
         '            p = os.path.join(d, "enable_sensor")\n'
         '            if os.path.lexists(p):\n'
         '                os.remove(p)\n'
         '\n'
         '        def vendor_call(d):                           # S97media runs the vendor tool (before diff B)\n'
         '            if "cd /mnt/app && ./enable_sensor" not in open(os.path.join(d, "S97media")).read():\n'
         '                s97(d, "insmod /mnt/data/modules/motor.ko", "insmod /mnt/data/modules/motor.ko" + NL\n'
         '                    + "    cd /mnt/app && ./enable_sensor")\n'
         '\n'
         '        def own_call(d):                              # S97media runs the rootfs\'s own (diff B)\n'
         '            if "cd /mnt/app && ./enable_sensor" in open(os.path.join(d, "S97media")).read():\n'
         '                s97(d, "cd /mnt/app && ./enable_sensor", "' + TOOL + '")\n',
         pin=CHECK_PIN),
    Edit('\n            ("enable_sensor gone while S97media runs /mnt/app/enable_sensor (diff C without B)", "app",\n'
         '             lambda d: os.remove(os.path.join(d, "enable_sensor"))),\n',
         '\n            ("enable_sensor gone while S97media runs /mnt/app/enable_sensor (diff C without B)", "app+initd",\n'
         '             lambda d: (vendor_gone(d["app"]), vendor_call(d["initd"]))),\n',
         pin=CHECK_PIN),
    Edit('\n            ("app without enable_sensor + S97media running /usr/sbin/enable_sensor (diffs B and C)", "app+initd",\n'
         '             lambda d: (os.remove(os.path.join(d["app"], "enable_sensor")),\n'
         '                        s97(d["initd"], "cd /mnt/app && ./enable_sensor", "/usr/sbin/enable_sensor"))),\n',
         '\n            ("app without enable_sensor + S97media running the rootfs\'s own (diffs B and C)", "app+initd",\n'
         '             lambda d: (vendor_gone(d["app"]), own_call(d["initd"]))),\n',
         pin=CHECK_PIN)]
ROOTFS_PIN = 'sed -i \'s#^    cd /mnt/app && ./enable_sensor$#    /usr/sbin/enable_sensor#\' "$T/bb/etc/init.d/S97media"'
ROOTFS_C = [
    Edit('\n# a base as with enable_sensor diff B: S97media runs /usr/sbin/enable_sensor\n'
         'unpack "$BASE" "$T/bb"\n'
         'sed -i \'s#^    cd /mnt/app && ./enable_sensor$#    /usr/sbin/enable_sensor#\' "$T/bb/etc/init.d/S97media"\n'
         'grep -q \'^    /usr/sbin/enable_sensor$\' "$T/bb/etc/init.d/S97media" || { say "   FAIL fixture: base S97media has no enable_sensor line"; exit 2; }\n'
         'printf \'#!/bin/sh\\nexit 0\\n\' > "$T/bb/usr/sbin/enable_sensor"; chmod 755 "$T/bb/usr/sbin/enable_sensor"\n'
         'mksquashfs "$T/bb" "$T/base_b.sq" "${MKSQ[@]}" >/dev/null\n',
         '\n# a base as with enable_sensor diff B (S97media runs its own enable_sensor) and one as before it\n'
         '# (S97media runs /mnt/app/enable_sensor), each made from whichever of the two the base is\n'
         'unpack "$BASE" "$T/bb"; unpack "$BASE" "$T/bv"\n'
         'if grep -q \'^    cd /mnt/app && ./enable_sensor$\' "$T/bb/etc/init.d/S97media"; then\n'
         '  sed -i \'s#^    cd /mnt/app && ./enable_sensor$#    /usr/sbin/enable_sensor#\' "$T/bb/etc/init.d/S97media"\n'
         '  grep -q \'^    /usr/sbin/enable_sensor$\' "$T/bb/etc/init.d/S97media" || { say "   FAIL fixture: base S97media has no enable_sensor line"; exit 2; }\n'
         '  printf \'#!/bin/sh\\nexit 0\\n\' > "$T/bb/usr/sbin/enable_sensor"; chmod 755 "$T/bb/usr/sbin/enable_sensor"\n'
         'else\n'
         '  grep -qE \'^ +(/[A-Za-z0-9._-]+)+/enable_sensor$\' "$T/bb/etc/init.d/S97media" || { say "   FAIL fixture: base S97media runs no enable_sensor"; exit 2; }\n'
         '  sed -i \'s#^    insmod /mnt/data/modules/motor.ko$#&\\n    cd /mnt/app \\&\\& ./enable_sensor#\' "$T/bv/etc/init.d/S97media"\n'
         '  grep -q \'^    cd /mnt/app && ./enable_sensor$\' "$T/bv/etc/init.d/S97media" || { say "   FAIL fixture: vendor line not added"; exit 2; }\n'
         '  say "   the base runs its own enable_sensor (diff B): T3 uses a copy that also runs the vendor tool"\n'
         'fi\n'
         'mksquashfs "$T/bb" "$T/base_b.sq" "${MKSQ[@]}" >/dev/null\n'
         'mksquashfs "$T/bv" "$T/base_v.sq" "${MKSQ[@]}" >/dev/null\n',
         pin=ROOTFS_PIN),
    Edit('\nrm -rf "$T/bb" "$T/bu" "$T/pc_app"\n', '\nrm -rf "$T/bb" "$T/bv" "$T/bu" "$T/pc_app"\n', pin=ROOTFS_PIN),
    Edit('\n  if bash "$s" "$BASE" "$T/pc" "$T/t3.sq" > "$log" 2>&1; then bad "T3 app.sq without enable_sensor accepted under a base that runs /mnt/app/enable_sensor"; return 1; fi\n',
         '\n  if bash "$s" "$T/base_v.sq" "$T/pc" "$T/t3.sq" > "$log" 2>&1; then bad "T3 app.sq without enable_sensor accepted under a base that runs /mnt/app/enable_sensor"; return 1; fi\n',
         pin=ROOTFS_PIN)]
ASSETS_DOC_C = [
    Edit("\n[sd] app: RAM-TEST view of the new image mounted (3 files: 0 from the test rootfs, 3 from flash, all SHA-256 OK)\n",
         "\n[sd] app: RAM-TEST view of the new image mounted (2 files: 0 from the test rootfs, 2 from flash, all SHA-256 OK)\n",
         pin="(3 files: 0 from the test rootfs, 3 from flash"),
    Edit("\nls /mnt/app /mnt/app/lib                    -> enable_sensor  lib  swann_2505ac / ",
         "\nls /mnt/app /mnt/app/lib                    -> lib  swann_2505ac / ", pin="-> enable_sensor  lib  swann_2505ac"),
    Edit("  grep -c ' /mnt/app' /proc/mounts -> 4\n", "  grep -c ' /mnt/app' /proc/mounts -> 3\n",
         pin="grep -c ' /mnt/app' /proc/mounts -> 4")]

# every edit any diff makes, per file (to find the base without them)
ALL = {S97: S97_B + S97_A, BUILD: BUILD_B, RUN: RUN_B, PARTS: PARTS_C, CHECK: CHECK_B,
       ROOTFS_CHECK: ROOTFS_C, ASSETS_DOC: ASSETS_DOC_C}


# INTEGRATION.md shows each diff after a marker line, in a 4-backtick fence (a diff can carry the
# 3-backtick fences of the Markdown file it changes); the block is rewritten from the diff file
FENCE = "````"
DOC_BLOCK = re.compile(r"<!-- integration/([A-Za-z0-9_.-]+\.diff) -->\n" + FENCE + r"diff\n.*?\n" + FENCE + r"\n", re.S)


def refresh_doc(doc, texts):
    def sub(m):
        name = m.group(1)
        t = texts.get(name)
        if not t:
            raise SystemExit("INTEGRATION.md shows integration/%s, which is not made any more: edit the doc" % name)
        body = "".join(ln for ln in t[0].splitlines(True) if not ln.startswith("# "))
        if "\n" + FENCE in "\n" + body:
            raise SystemExit("integration/%s contains a %s line: the doc's fence would end early" % (name, FENCE))
        return "<!-- integration/%s -->\n%sdiff\n%s%s\n" % (name, FENCE, body, FENCE)
    n = len(re.findall(r"<!-- integration/[A-Za-z0-9_.-]+\.diff -->\n", doc))
    new, k = DOC_BLOCK.subn(sub, doc)
    if k != n:
        raise SystemExit("INTEGRATION.md: %d diff markers, but %d of them are followed by a %sdiff block" % (n, k, FENCE))
    return new


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default="/mnt/c/cctv-1")
    ap.add_argument("--out", default=here, help="where the diffs go (default: integration/)")
    ap.add_argument("--doc", default=os.path.join(os.path.dirname(here), "INTEGRATION.md"),
                    help="the doc whose inline diff blocks are refreshed: in place, or into --out "
                         "when --out is not the default")
    a = ap.parse_args()
    cur, base = {}, {}
    for p, edits in ALL.items():
        with open(os.path.join(a.repo, p), newline="") as f:
            cur[p] = f.read()
        if "\r" in cur[p]:
            raise SystemExit("%s has CR line ends: not handled" % p)
        base[p] = revert(cur[p], edits)
    diffs = {
        "B-S97media.diff": [(S97, base[S97], S97_B)],
        "B-build.sh.diff": [(BUILD, base[BUILD], BUILD_B)],
        "B-regdb-initscripts.diff": [(RUN, base[RUN], RUN_B)],
        "B-assets-tests.diff": [(CHECK, base[CHECK], CHECK_B)],
        "A-S97media.diff": [(S97, base[S97], S97_A)],
        "C-build_parts.sh.diff": [(PARTS, base[PARTS], PARTS_C)],
        "C-assets-tests.diff": [(ROOTFS_CHECK, base[ROOTFS_CHECK], ROOTFS_C)],
        "C-docs.diff": [(ASSETS_DOC, base[ASSETS_DOC], ASSETS_DOC_C)],
    }
    sha = lambda t: hashlib.sha256(t.encode()).hexdigest()
    # compute every diff first: an anchor that moved stops the script before anything is written
    texts, notes = {}, []
    for name, parts in diffs.items():
        made = []
        for p, old, edits in parts:
            skipped = []
            new = apply(p, old, edits, skipped)
            for e in skipped:
                notes.append("   %s: %s no longer needs: %s" % (name, p, e.old.strip().splitlines()[0][:70]))
            if new != old:
                made.append((p, old, new))
        if not made:
            texts[name] = None
            continue
        t = ""
        for p, old, new in made:
            t += "# %s: against the file with sha256 %s\n" % (p, sha(old))
        texts[name] = (t + "".join(udiff(p, old, new) for p, old, new in made), [p for p, _, _ in made])
    doc_new = None
    if os.path.exists(a.doc):
        with open(a.doc, encoding="utf-8", newline="") as f:
            doc_new = refresh_doc(f.read(), texts)
    os.makedirs(a.out, exist_ok=True)
    if doc_new is not None:
        target = a.doc if os.path.abspath(a.out) == here else os.path.join(a.out, "INTEGRATION.md")
        with open(target, "w", encoding="utf-8", newline="\n") as f:
            f.write(doc_new)
        print("refreshed the diff blocks of %s" % target)
    for name, t in texts.items():
        target = os.path.join(a.out, name)
        if t is None:
            if os.path.exists(target):
                os.unlink(target)
            print("not needed: %s (none of its files needs the change any more)" % name)
            continue
        with open(target, "w", newline="\n") as f:
            f.write(t[0])
        print("wrote %s (%s)" % (name, ", ".join(t[1])))
    for n in notes:
        print(n)
    with open(os.path.join(a.out, "BASES.sha256"), "w", newline="\n") as f:
        for p in sorted(base):
            f.write("%s  %s\n" % (sha(base[p]), p))
    print("wrote BASES.sha256: the base of every diff (each file without this component's edits)")
    for p in sorted(cur):
        if cur[p] == base[p]:
            state = "base (no edit of this component applied)"
        else:
            applied = [n for n, parts in diffs.items() for q, old, edits in parts
                       if q == p and all(is_applied(cur[p], e) for e in edits)]
            state = "applied: " + (", ".join(applied) or "PARTLY - check by hand")
        print("   %-42s %s" % (p, state))


if __name__ == "__main__":
    main()
