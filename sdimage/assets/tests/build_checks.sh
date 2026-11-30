#!/bin/bash
# Guards and cross-checks of build_parts.sh (no root needed; everything goes to a temporary dir):
#   bash build_checks.sh
#  W1 WORK values that resolve to $HOME itself or outside $HOME and /tmp ("..", "."): refused before
#     anything is deleted (the paths used do not exist, so even a broken guard would delete nothing)
#  O2 an overlay copy whose S97media loads xm_bogus.ko (in code): refused, MISSING names it
#  O3 build_parts.sh + enable_sensor's diff C (app.sq without the vendor enable_sensor) with the
#     overlay's S97media still running /mnt/app/enable_sensor (no diff B): refused
#  P1 an app file that differs from stock and is not in OURS_APP: refused ("differs from stock")
#  P2 the same file listed in OURS_APP: accepted, MANIFEST.app marks it "test"
# (The comment-only case - a comment naming a missing module or program must not count - is part of
# run.sh's reproducibility step: its second build uses such an overlay and must give the same bytes.)
# Patched copies of build_parts.sh stop before "== pack" (the checks run before it).
set -u
here=$(cd "$(dirname "$0")" && pwd)
SD=$(cd "$here/../.." && pwd)
BP=$SD/build_parts.sh
T=$(mktemp -d "$HOME/partsbuild.XXXXXX"); trap 'chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"' EXIT
fail=0
say() { printf '%s\n' "$*"; }
expect() {   # <label> <ok|refused> <grep pattern for the log> <command...>
  local label=$1 want=$2 pat=$3; shift 3
  "$@" > "$T/out.log" 2>&1; local rc=$?
  if { [ "$want" = ok ] && [ $rc = 0 ]; } || { [ "$want" = refused ] && [ $rc != 0 ]; }; then
    if [ -n "$pat" ] && ! grep -qE "$pat" "$T/out.log"; then
      say "   FAIL $label: exit $rc as expected, but no /$pat/ in the output:"; tail -n 15 "$T/out.log" | sed 's/^/     /'; fail=1
    else
      say "   ok   $label: exit $rc$( [ -n "$pat" ] && printf ' - %s' "$(grep -m1 -E "$pat" "$T/out.log" | sed 's/^ *//' | cut -c1-110)")"
    fi
  else
    say "   FAIL $label: exit $rc (expected $want)"; tail -n 15 "$T/out.log" | sed 's/^/     /'; fail=1
  fi
}

say "== WORK guard (W1)"
# a copy whose delete line only reports what it would delete: a broken guard cannot remove anything
sed 's/^rm -rf "\$W"; mkdir -p "\$W" "\$OUT"$/echo "WOULD DELETE $W"; exit 3/' "$BP" > "$T/bp_guard.sh"
grep -q '^echo "WOULD DELETE \$W"; exit 3$' "$T/bp_guard.sh" || { say "   FAIL fixture W1: the delete line was not found"; fail=1; }
for w in "$HOME" "$HOME/." "$HOME/" "$HOME/x/../.." "$HOME/x/../../y" "/tmp" "/tmp/../etc" "/" "$T/../../y"; do
  expect "WORK=$w" refused 'WORK must be a directory below' env OUT="$T/o" WORK="$w" bash "$T/bp_guard.sh"
done
expect "WORK=$T/a/../b (stays below \$HOME)" refused "WOULD DELETE $T/b\$" env OUT="$T/o" WORK="$T/a/../b" bash "$T/bp_guard.sh"
expect "WORK=/tmp/partscheck-x" refused 'WOULD DELETE /tmp/partscheck-x$' env OUT="$T/o" WORK=/tmp/partscheck-x bash "$T/bp_guard.sh"

say "== overlay cross-checks (O2, O3)"
mkdir -p "$T/ov2/etc"; cp -a "$SD/overlay/etc/init.d" "$T/ov2/etc/"
sed -i 's#^    insmod /mnt/data/modules/motor.ko$#&\n    insmod xm_bogus.ko || echo "[sd] media: xm_bogus FAILED"#' "$T/ov2/etc/init.d/S97media"
grep -q '^    insmod xm_bogus.ko' "$T/ov2/etc/init.d/S97media" || { say "   FAIL fixture O2"; fail=1; }
sed '/^echo "== pack"/,$d' "$BP" > "$T/bp_nopack.sh"
expect "O2 S97media loads xm_bogus.ko" refused 'MISSING S97media: /mnt/data/modules/xm_bogus.ko' \
       env OUT="$T/o2" WORK="$T/w" OVERLAY="$T/ov2" bash "$T/bp_nopack.sh"
C=$SD/enable_sensor/integration/C-build_parts.sh.diff
if [ -f "$C" ] && patch -s -o "$T/bp_c.sh" "$BP" < "$C" 2>/dev/null; then
  say "   build_parts.sh + enable_sensor/integration/C-build_parts.sh.diff"
else
  sed 's/^for f in swann_2505ac enable_sensor; do/for f in swann_2505ac; do/' "$BP" > "$T/bp_c.sh"
  say "   build_parts.sh without enable_sensor in app.sq (the enable_sensor diff C does not apply here)"
fi
grep -q '^for f in swann_2505ac; do' "$T/bp_c.sh" || { say "   FAIL fixture O3"; fail=1; }
sed -i '/^echo "== pack"/,$d' "$T/bp_c.sh"
if grep -q '^    cd /mnt/app && ./enable_sensor$' "$SD/overlay/etc/init.d/S97media"; then
  expect "O3 diff C, S97media runs /mnt/app/enable_sensor" refused 'MISSING S97media: /mnt/app/enable_sensor' \
         env OUT="$T/o3" WORK="$T/w" bash "$T/bp_c.sh"
else
  say "   (O3 skipped: the overlay's S97media no longer runs /mnt/app/enable_sensor)"
  expect "O3 diff C with the overlay's S97media" ok 'all present in the new images' env OUT="$T/o3" WORK="$T/w" bash "$T/bp_c.sh"
fi

say "== files of ours in app.sq (P1, P2)"
# OURS_APP may list files of ours already (since v0.8: the libs shim), and app.sq may have no
# enable_sensor (enable_sensor diff C): then the fixture's enable_sensor is a new file - not stock either
sed '/^OURS_APP=(/a printf x >> "$W/app/enable_sensor"' "$T/bp_nopack.sh" > "$T/bp_p1.sh"
sed 's/^OURS_APP=(/OURS_APP=(enable_sensor /; /^OURS_APP=(enable_sensor /a printf x >> "$W/app/enable_sensor"' "$T/bp_nopack.sh" > "$T/bp_p2.sh"
cmp -s "$T/bp_p1.sh" "$T/bp_nopack.sh" && { say "   FAIL fixture P1"; fail=1; }
cmp -s "$T/bp_p2.sh" "$T/bp_nopack.sh" && { say "   FAIL fixture P2"; fail=1; }
expect "P1 changed app file, not declared" refused 'enable_sensor differs from stock' env OUT="$T/p1" WORK="$T/w" bash "$T/bp_p1.sh"
expect "P2 changed app file in OURS_APP" ok 'MANIFEST.app: [0-9]+ files \([1-9][0-9]* ours\)' env OUT="$T/p2" WORK="$T/w" bash "$T/bp_p2.sh"
if [ -f "$T/p2/MANIFEST.app" ] && awk '$1 == "f" && $5 == "test" && $6 == "enable_sensor"' "$T/p2/MANIFEST.app" | grep -q .; then
  say "   ok   P2 MANIFEST.app: $(grep ' enable_sensor$' "$T/p2/MANIFEST.app" | cut -c1-24)... test enable_sensor"
else
  say "   FAIL P2 MANIFEST.app does not mark enable_sensor as test"; fail=1
fi

if [ $fail = 0 ]; then say "== build_checks: ALL PASSED"; else say "== build_checks: FAILED"; fi
exit $fail
