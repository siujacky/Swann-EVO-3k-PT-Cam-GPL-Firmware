#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Make and check the diffs that INTEGRATION.md section 4 gives for files this component does not
# own, in WSL:   bash /mnt/c/cctv-1/sdimage/kmod/integration/make_diffs.sh [update]
# (A pre-integration tool. On the v0.8 tree, where both diffs are applied, it stops at the S97media
# step - the two stock insmod lines are no longer in a row - and writes nothing; build.sh.diff here
# is the integrated state since 2026-11-29: INTEGRATION.md section 4.)
#   S97media.diff              overlay/etc/init.d/S97media: the two stock insmod lines become the
#                              block of tests/s97media_modules.sh (which keeps them, unchanged, as
#                              the fallback). One line of context, so that it applies with and
#                              without enable_sensor's B-S97media.diff (which replaces the next line)
#   build.sh.diff              build.sh: /lib/modules/cctv after the overlay checks, and a NOTE at
#                              the end while kmod/RAM-TEST-PENDING exists
#   STOCK_AUDIT-optional.diff  (written by hand, only checked here) the audit's 2.7 corrections
# Every diff is made against the current file, applied to a copy with patch -F0 and the result
# parsed (S97media by the camera's BusyBox ash, build.sh by bash). S97media.diff is also applied
# after enable_sensor's B, and the lines other components' tests anchor on must stay; build.sh.diff
# is also applied together with the other components' pending build.sh hunks, in both orders. The
# ```diff block after each <!-- integration/<name> --> line of INTEGRATION.md must equal the file
# ("update" rewrites those blocks). Exit status 0 only if every check holds.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
KM=$(cd "$HERE/.." && pwd)
SD=$(cd "$KM/.." && pwd)
BB="$SD/busybox/busybox"
S97="$SD/overlay/etc/init.d/S97media"
BSH="$SD/build.sh"
ESB="$SD/enable_sensor/integration/B-S97media.diff"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
fail=0

# the block, without its marker lines
sed -n '/^# --- begin S97media block$/,/^# --- end S97media block$/p' "$KM/tests/s97media_modules.sh" |
  sed '1d;$d' > "$T/block"
[ -s "$T/block" ] || { echo "ERROR: no block in tests/s97media_modules.sh"; exit 1; }

cat > "$T/modules.sh" <<'EOF'
echo "== kernel modules (byte-exact copy; built by kmod/build_kmod.sh, loaded by S97media)"
# cctv-sd's own GPL-2.0 motor.ko + gpio_driver.ko (STOCK_AUDIT.md step 2 #6, kmod/INTEGRATION.md).
# The stock ones stay in the data partition: S97media loads them when ours cannot be loaded, when
# /mnt/persist/cctv/kmod-stock exists, and for one boot after a boot with ours that ended early.
( cd "$HERE/kmod/out" && sha256sum --quiet -c SHA256SUMS ) || { echo "ERROR: kmod/out does not match kmod/out/SHA256SUMS"; exit 1; }
install -d "$R/lib/modules/cctv"
for m in motor gpio_driver; do
    install -m 644 "$HERE/kmod/out/$m.ko" "$R/lib/modules/cctv/$m.ko"
    v=$(tr '\0' '\n' < "$R/lib/modules/cctv/$m.ko" | sed -n 's/^vermagic=//p')
    [ "$v" = "5.10.130 preempt mod_unload ARMv7 thumb2 p2v8 " ] || { echo "ERROR: $m.ko vermagic '$v'"; exit 1; }
done
grep -q '/lib/modules/cctv/' "$R/etc/init.d/S97media" && grep -q 'kmod-trying' "$R/etc/init.d/S97media" ||
    { echo "ERROR: S97media does not load /lib/modules/cctv with the crash guard (kmod/INTEGRATION.md)"; exit 1; }
echo "   + /lib/modules/cctv/{motor,gpio_driver}.ko (GPL-2.0; source and build: kmod/)"

EOF
cat > "$T/note.sh" <<'EOF'
# the same while cctv-sd's own kernel modules (kmod/) have not passed their RAM test; the marker
# file goes once they have (build_kmod.sh writes it again whenever the module bytes change)
if [ -e "$HERE/kmod/RAM-TEST-PENDING" ]; then
    echo "== NOTE: this image contains cctv-sd's own motor.ko / gpio_driver.ko, NOT yet RAM-tested on the"
    echo "   camera: RAM-test it (sdimage/kmod/INTEGRATION.md section 5) before any flash. Delete"
    echo "   sdimage/kmod/RAM-TEST-PENDING once the test passed."
fi
EOF

# new S97media: the two stock insmod lines (exactly once, in a row) become the block, which ends
# with the same two lines, each preceded by its kmod_ours line
s97_new() {   # <in> <out>
  python3 -I - "$1" "$2" "$T/block" <<'PY'
import sys
src, dst, blk = sys.argv[1:4]
s = open(src).read()
old = "    insmod /mnt/data/modules/gpio_driver.ko\n    insmod /mnt/data/modules/motor.ko\n"
if s.count(old) != 1:
    sys.exit(f"ERROR: {src}: the two stock insmod lines occur {s.count(old)} times")
open(dst, "w").write(s.replace(old, open(blk).read()))
PY
}
build_new() {   # <in> <out>
  python3 -I - "$1" "$2" "$T/modules.sh" "$T/note.sh" <<'PY'
import sys
src, dst, mod, note = sys.argv[1:5]
s = open(src).read()
anchor = 'echo "== wireless regulatory database (byte-exact copy; fetched and verified by regdb/build_regdb.sh)"\n'
if s.count(anchor) != 1:
    sys.exit(f"ERROR: {src}: the anchor line occurs {s.count(anchor)} times")
if not s.endswith("\nfi\n"):
    sys.exit(f"ERROR: {src} does not end with the regdb NOTE block")
open(dst, "w").write(s.replace(anchor, open(mod).read() + anchor) + open(note).read())
PY
}
mkdiff() {   # <old> <new> <label> <out> <header> [lines of context]
  { echo "# $5"; diff -U "${6:-3}" --label "a/sdimage/$3" --label "b/sdimage/$3" "$1" "$2" || true; } > "$4"
}
applies() {   # <base> <diff> <out>: patch -F0 onto a copy
  cp "$1" "$3" && patch -s -F0 --no-backup-if-mismatch "$3" < "$2" > "$T/patch.log" 2>&1
}
ok()  { echo "   ok   $*"; }
bad() { echo "   FAIL $*"; fail=1; }

s97_check() {   # <patched S97media> <what>: parses, the block once, the anchor lines once each
  qemu-arm-static "$BB" sh -n "$1" && ok "$2: parses (BusyBox ash)" || bad "$2: does not parse"
  python3 -I - "$1" "$T/block" <<'PY' && ok "$2: the block once; each stock insmod line once (other tests anchor on them)" || bad "$2: block / anchor lines"
import sys
s, b = open(sys.argv[1]).read(), open(sys.argv[2]).read()
lines = s.split("\n")
sys.exit(not (s.count(b) == 1 and lines.count("    insmod /mnt/data/modules/gpio_driver.ko") == 1
              and lines.count("    insmod /mnt/data/modules/motor.ko") == 1))
PY
  # the assets tests' fixtures (assets/tests/build_checks.sh O2, check_parts.py) add a line after
  # the stock motor line: that edit must still apply and parse
  sed 's#^    insmod /mnt/data/modules/motor.ko$#&\n    insmod xm_bogus.ko || echo "[sd] media: xm_bogus FAILED"#' "$1" > "$T/fixture"
  grep -q '^    insmod xm_bogus.ko' "$T/fixture" && qemu-arm-static "$BB" sh -n "$T/fixture" &&
    ok "$2: the assets tests' fixture edit applies and parses" || bad "$2: the assets tests' fixture edit"
}

echo "== S97media.diff (against S97media sha256 $(sha256sum < "$S97" | cut -c1-16)...)"
s97_new "$S97" "$T/S97media.new"
mkdiff "$S97" "$T/S97media.new" overlay/etc/init.d/S97media "$T/S97media.diff" \
  "sdimage/overlay/etc/init.d/S97media: against the file with sha256 $(sha256sum < "$S97" | cut -d' ' -f1)" 1
applies "$S97" "$T/S97media.diff" "$T/S97media.p" && cmp -s "$T/S97media.p" "$T/S97media.new" &&
  ok "applies with -F0" || bad "does not apply with -F0: $(cat "$T/patch.log")"
s97_check "$T/S97media.p" "patched"
if [ -f "$ESB" ] && applies "$S97" "$ESB" "$T/S97media.B"; then
  s97_new "$T/S97media.B" "$T/S97media.B.new"
  applies "$T/S97media.B" "$T/S97media.diff" "$T/S97media.Bp" && cmp -s "$T/S97media.Bp" "$T/S97media.B.new" &&
    ok "applies with -F0 after enable_sensor's B too" || bad "does not apply after enable_sensor's B: $(cat "$T/patch.log")"
  s97_check "$T/S97media.Bp" "B + ours"
  if applies "$T/S97media.p" "$ESB" "$T/x"; then ok "B applies after ours with -F0"
  elif cp "$T/S97media.p" "$T/x" && patch -s -F2 --no-backup-if-mismatch "$T/x" < "$ESB" > /dev/null 2>&1 &&
       cmp -s "$T/x" "$T/S97media.Bp"; then
    ok "B after ours: only with fuzz 2 (its context has both stock lines in a row), result = B + ours"
  else bad "B after ours: does not apply even with fuzz 2"; fi
else
  echo "   (enable_sensor's B-S97media.diff missing or not applicable to the current S97media: not checked)"
fi

echo "== build.sh.diff (against build.sh sha256 $(sha256sum < "$BSH" | cut -c1-16)...)"
build_new "$BSH" "$T/build.sh.new"
mkdiff "$BSH" "$T/build.sh.new" build.sh "$T/build.sh.diff" \
  "sdimage/build.sh: against the file with sha256 $(sha256sum < "$BSH" | cut -d' ' -f1)"
applies "$BSH" "$T/build.sh.diff" "$T/build.sh.p" && cmp -s "$T/build.sh.p" "$T/build.sh.new" &&
  ok "applies with -F0" || bad "does not apply with -F0: $(cat "$T/patch.log")"
bash -n "$T/build.sh.p" && ok "parses (bash)" || bad "does not parse"
# the other components' pending build.sh hunks (as their documents give them at this moment)
others=()
for f in "$SD/enable_sensor/integration/B-build.sh.diff" "$SD/libs/integration/step2-8-9.diff"; do
  [ -f "$f" ] || continue
  awk '/^--- a\/sdimage\//{p = ($2 == "a/sdimage/build.sh")} p' "$f" > "$T/o${#others[@]}.diff"
  [ -s "$T/o${#others[@]}.diff" ] && others+=("$f")
done
for d in wpa tools-c; do
  [ -f "$SD/$d/INTEGRATION.md" ] || continue
  awk '/^--- a\/sdimage\//{ if (p) exit; p = ($2 == "a/sdimage/build.sh") } p && /^(```|````)/{exit} p' \
    "$SD/$d/INTEGRATION.md" > "$T/o${#others[@]}.diff"
  [ -s "$T/o${#others[@]}.diff" ] && others+=("$d/INTEGRATION.md")
done
for i in "${!others[@]}"; do
  n="${others[$i]#$SD/}"
  if applies "$BSH" "$T/o$i.diff" "$T/b$i"; then
    applies "$T/b$i" "$T/build.sh.diff" "$T/b$i.ours" && ok "ours after $n (-F0)" || bad "ours after $n: $(cat "$T/patch.log")"
    applies "$T/build.sh.p" "$T/o$i.diff" "$T/b$i.theirs" && ok "$n after ours (-F0)" || bad "$n after ours: $(cat "$T/patch.log")"
  else
    echo "   --   $n does not apply to the current build.sh with -F0 (not ours to fix; skipped)"
  fi
done
if [ "${#others[@]}" -gt 1 ]; then          # all of theirs, then ours
  cp "$BSH" "$T/all"; n=0
  for i in "${!others[@]}"; do applies "$T/all" "$T/o$i.diff" "$T/all.n" && mv "$T/all.n" "$T/all" && n=$((n + 1)); done
  applies "$T/all" "$T/build.sh.diff" "$T/all.ours" && ok "ours after $n other hunks together (-F0)" || bad "ours after all others"
fi

echo "== STOCK_AUDIT-optional.diff (written by hand)"
cp "$SD/../STOCK_AUDIT.md" "$T/audit"
applies "$T/audit" "$HERE/STOCK_AUDIT-optional.diff" "$T/audit.p" && ok "applies with -F0" ||
  bad "does not apply with -F0 to the current STOCK_AUDIT.md: $(cat "$T/patch.log")"

if [ "$fail" = 0 ]; then
  for f in S97media.diff build.sh.diff; do
    cp "$T/$f" "$HERE/$f"
  done
fi

echo "== INTEGRATION.md blocks"
python3 -I - "$KM/INTEGRATION.md" "$HERE" "${1:-check}" <<'PY' || fail=1
import os, re, sys
md, d, mode = sys.argv[1:4]
s = open(md).read()
bad = 0
seen = set()
def repl(m):
    global bad
    name = m.group(1)
    seen.add(name)
    p = os.path.join(d, name)
    want = open(p).read() if os.path.exists(p) else None
    if want is None:
        print(f"   FAIL {name}: no such file"); bad = 1; return m.group(0)
    if m.group(3) == want:
        print(f"   ok   {name}"); return m.group(0)
    if mode == "update":
        print(f"   upd  {name}"); return m.group(0)[:m.start(3) - m.start(0)] + want + m.group(4)
    print(f"   FAIL {name} differs from INTEGRATION.md (run with: update)"); bad = 1; return m.group(0)
s2 = re.sub(r"<!-- integration/(\S+) -->\n(````?diff\n)(.*?)(````?\n)", repl, s, flags=re.S)
for f in sorted(os.listdir(d)):
    if f.endswith(".diff") and f not in seen:
        print(f"   FAIL {f}: no <!-- integration/{f} --> block in INTEGRATION.md"); bad = 1
if mode == "update" and s2 != s:
    open(md, "w").write(s2)
sys.exit(bad)
PY
[ "$fail" = 0 ] && echo "== all diffs made and checked" || { echo "== FAILED"; exit 1; }
