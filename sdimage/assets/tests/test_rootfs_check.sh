#!/bin/bash
# Tests of make_test_rootfs.sh: what it takes from the base and the overlay, and what it refuses.
# No root needed:   bash test_rootfs_check.sh <parts dir> <base rootfs.sq>
#   parts dir: build_parts.sh output; base: the rootfs flashed now (sdimage/release/v0.7/rootfs.sq)
#  T1 the test rootfs = the base + /usr/share/cctv-partstest + the overlay's S81mount_fs (over v0.7's)
#     + a new /etc/sd-image-version - every other entry identical (type, mode, link target, SHA-256);
#     the version line names the base's sha256 and onvifd firmware
#  T2 an overlay copy whose S98tuning creates /tmp/booted (onvif/ptz's change: it needs the new
#     onvifd) and whose S97media differs: the test rootfs keeps the base's S98tuning and S97media
#  T3 an app.sq without enable_sensor (enable_sensor diff C) + a base whose S97media runs
#     /mnt/app/enable_sensor: refused (that base would boot without the sensor)
#  T4 the same app.sq + a base whose S97media runs /usr/sbin/enable_sensor (diff B): accepted
#  T5 a base with an S81mount_fs that is neither the overlay's nor v0.7's: refused
#  T6 too few arguments: usage, exit 2 (no default base any more)
#  T7 a test rootfs as the base: refused        T8 a parts dir without manifests: refused
# Then mutants of make_test_rootfs.sh itself, each must make its test fail:
#  m1 takes S98tuning from the overlay again (the mix of versions this design prevents) -> T2
#  m2 skips the init_refs.py check -> T3          m3 accepts any S81mount_fs -> T5
set -u
PARTS=$1 BASE=$2
here=$(cd "$(dirname "$0")" && pwd)
SD=$(cd "$here/../.." && pwd)
MTR=$SD/assets/make_test_rootfs.sh
T=$(mktemp -d "$HOME/partsrootfs.XXXXXX"); trap 'chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"' EXIT
fail=0
say() { printf '%s\n' "$*"; }
ok() { say "   ok   $*"; }
bad() { say "   FAIL $*"; return 1; }
MKSQ=(-comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress)
unpack() { rm -rf "$2"; unsquashfs -q -no-xattrs -d "$2" "$1" >/dev/null; }
listing() {   # <tree>: one line per entry: path type mode link-target sha256
  ( cd "$1" && find . -mindepth 1 -printf '%P\t%y\t%m\t%l\n' | LC_ALL=C sort | while IFS=$'\t' read -r p y m l; do
      if [ "$y" = f ]; then printf '%s %s %s %s %s\n' "$p" "$y" "$m" "-" "$(sha256sum < "$p" | cut -c1-64)"
      else printf '%s %s %s %s -\n' "$p" "$y" "$m" "${l:--}"; fi
    done )
}

say "== fixtures"
unpack "$BASE" "$T/base"
# an overlay copy: S98tuning with the onvif/ptz change (or the same switch when that diff no longer applies)
mkdir -p "$T/ov2/etc"; cp -a "$SD/overlay/etc/init.d" "$T/ov2/etc/"
if [ -f "$SD/onvif/ptz/diffs/S98tuning.diff" ] && patch -s -o "$T/ov2.S98" "$T/ov2/etc/init.d/S98tuning" < "$SD/onvif/ptz/diffs/S98tuning.diff" 2>/dev/null; then
  mv "$T/ov2.S98" "$T/ov2/etc/init.d/S98tuning"; say "   overlay copy: S98tuning + onvif/ptz/diffs/S98tuning.diff"
else
  sed -i 's#^    tr=\$(conf_get tracking)$#    echo 123 > /tmp/booted\n&#' "$T/ov2/etc/init.d/S98tuning"
  say "   overlay copy: S98tuning + 'echo 123 > /tmp/booted' (the ptz diff does not apply here)"
fi
grep -q '/tmp/booted' "$T/ov2/etc/init.d/S98tuning" || { say "   FAIL fixture: no /tmp/booted in the overlay copy"; exit 2; }
printf '# local change (test)\n' >> "$T/ov2/etc/init.d/S97media"
# parts as with enable_sensor diff C: app.sq without the vendor enable_sensor
mkdir -p "$T/pc"; unpack "$PARTS/app.sq" "$T/pc_app"; rm -f "$T/pc_app/enable_sensor"
mksquashfs "$T/pc_app" "$T/pc/app.sq" "${MKSQ[@]}" >/dev/null
grep -v ' enable_sensor$' "$PARTS/MANIFEST.app" > "$T/pc/MANIFEST.app"
cp "$PARTS/data.sq" "$PARTS/MANIFEST.data" "$T/pc/"
# a base as with enable_sensor diff B (S97media runs its own enable_sensor) and one as before it
# (S97media runs /mnt/app/enable_sensor), each made from whichever of the two the base is
unpack "$BASE" "$T/bb"; unpack "$BASE" "$T/bv"
if grep -q '^    cd /mnt/app && ./enable_sensor$' "$T/bb/etc/init.d/S97media"; then
  sed -i 's#^    cd /mnt/app && ./enable_sensor$#    /usr/sbin/enable_sensor#' "$T/bb/etc/init.d/S97media"
  grep -q '^    /usr/sbin/enable_sensor$' "$T/bb/etc/init.d/S97media" || { say "   FAIL fixture: base S97media has no enable_sensor line"; exit 2; }
  printf '#!/bin/sh\nexit 0\n' > "$T/bb/usr/sbin/enable_sensor"; chmod 755 "$T/bb/usr/sbin/enable_sensor"
else
  grep -qE '^ +(/[A-Za-z0-9._-]+)+/enable_sensor$' "$T/bb/etc/init.d/S97media" || { say "   FAIL fixture: base S97media runs no enable_sensor"; exit 2; }
  sed -i 's#^    insmod /mnt/data/modules/motor.ko$#&\n    cd /mnt/app \&\& ./enable_sensor#' "$T/bv/etc/init.d/S97media"
  grep -q '^    cd /mnt/app && ./enable_sensor$' "$T/bv/etc/init.d/S97media" || { say "   FAIL fixture: vendor line not added"; exit 2; }
  say "   the base runs its own enable_sensor (diff B): T3 uses a copy that also runs the vendor tool"
fi
mksquashfs "$T/bb" "$T/base_b.sq" "${MKSQ[@]}" >/dev/null
mksquashfs "$T/bv" "$T/base_v.sq" "${MKSQ[@]}" >/dev/null
# a base with an S81mount_fs of unknown origin
unpack "$BASE" "$T/bu"; printf '# a local change\n' >> "$T/bu/etc/init.d/S81mount_fs"
mksquashfs "$T/bu" "$T/base_u.sq" "${MKSQ[@]}" >/dev/null
mkdir -p "$T/pn"; cp "$PARTS/app.sq" "$PARTS/data.sq" "$T/pn/"
rm -rf "$T/bb" "$T/bv" "$T/bu" "$T/pc_app"
say "   ready"

t1() {   # <script>
  local s=$1 log=$T/t1.log
  bash "$s" "$BASE" "$PARTS" "$T/t1.sq" > "$log" 2>&1 || { sed 's/^/     /' "$log"; bad "T1 make_test_rootfs.sh failed"; return 1; }
  unpack "$T/t1.sq" "$T/t1"
  listing "$T/base" > "$T/l.base"; listing "$T/t1" > "$T/l.t1"
  local extra
  extra=$(diff "$T/l.base" "$T/l.t1" | grep '^[<>]' | grep -vE '^[<>] (etc/init\.d/S81mount_fs|etc/sd-image-version) ' \
          | grep -vE '^> usr/share/cctv-partstest( |/)' || true)
  [ -z "$extra" ] || { say "$extra" | head -n 8 | sed 's/^/     /'; bad "T1 the test rootfs differs from the base beyond S81mount_fs, sd-image-version and the payload"; return 1; }
  sed 's/\r$//' "$SD/overlay/etc/init.d/S81mount_fs" | cmp -s - "$T/t1/etc/init.d/S81mount_fs" \
    || { bad "T1 S81mount_fs is not the overlay's"; return 1; }
  local bsha v; bsha=$(sha256sum < "$BASE" | cut -c1-12); v=$(head -n1 "$T/t1/etc/sd-image-version")
  case "$v" in "PARTS RAM-TEST (RAM only, never flash this rootfs; base $bsha cctv-sd v"*) ;;
    *) bad "T1 version line does not name the base ($bsha) and its onvifd firmware: ${v:0:100}"; return 1 ;; esac
  ok "T1 test rootfs = base + payload + S81mount_fs + version line ($(grep -c '^> usr/share/cctv-partstest' <(diff "$T/l.base" "$T/l.t1")) payload entries); version: ${v:0:96}..."
}
t2() {
  local s=$1 log=$T/t2.log
  OVERLAY=$T/ov2 bash "$s" "$BASE" "$PARTS" "$T/t2.sq" > "$log" 2>&1 || { sed 's/^/     /' "$log"; bad "T2 make_test_rootfs.sh failed"; return 1; }
  unpack "$T/t2.sq" "$T/t2"
  cmp -s "$T/base/etc/init.d/S98tuning" "$T/t2/etc/init.d/S98tuning" || { bad "T2 S98tuning is not the base's (taken from the overlay)"; return 1; }
  # a base whose own S98tuning creates /tmp/booted (onvif/ptz's change, v0.8) has the onvifd that
  # calibrates too: only a base without it must not get it
  if ! grep -q '/tmp/booted' "$T/base/etc/init.d/S98tuning"; then
    ! grep -q '/tmp/booted' "$T/t2/etc/init.d/S98tuning" || { bad "T2 the test rootfs creates /tmp/booted (needs the new onvifd)"; return 1; }
  fi
  cmp -s "$T/base/etc/init.d/S97media" "$T/t2/etc/init.d/S97media" || { bad "T2 S97media is not the base's"; return 1; }
  grep -q 'NOTE: the base.s init scripts differ from .* S97media S98tuning' "$log" || { bad "T2 no NOTE naming S97media S98tuning"; return 1; }
  ok "T2 overlay S98tuning with /tmp/booted + changed S97media: the test rootfs keeps the base's; $(grep -m1 NOTE "$log" | sed 's/^ *//' | cut -c1-90)..."
}
t3() {
  local s=$1 log=$T/t3.log
  if bash "$s" "$T/base_v.sq" "$T/pc" "$T/t3.sq" > "$log" 2>&1; then bad "T3 app.sq without enable_sensor accepted under a base that runs /mnt/app/enable_sensor"; return 1; fi
  grep -q 'MISSING S97media: /mnt/app/enable_sensor' "$log" || { sed 's/^/     /' "$log"; bad "T3 refused, but not for /mnt/app/enable_sensor"; return 1; }
  ok "T3 refused: $(grep -m1 MISSING "$log" | sed 's/^ *//')"
}
t4() {
  local s=$1 log=$T/t4.log
  bash "$s" "$T/base_b.sq" "$T/pc" "$T/t4.sq" > "$log" 2>&1 || { sed 's/^/     /' "$log"; bad "T4 refused although the base runs /usr/sbin/enable_sensor"; return 1; }
  ok "T4 accepted: base with /usr/sbin/enable_sensor + app.sq without the vendor's ($(grep -m1 'base init scripts' "$log" | sed 's/^ *//'))"
}
t5() {
  local s=$1 log=$T/t5.log
  if bash "$s" "$T/base_u.sq" "$PARTS" "$T/t5.sq" > "$log" 2>&1; then bad "T5 an unknown S81mount_fs was replaced"; return 1; fi
  grep -q "neither the overlay's nor v0.7's" "$log" || { sed 's/^/     /' "$log"; bad "T5 refused for another reason"; return 1; }
  ok "T5 refused: unknown S81mount_fs in the base"
}
t6() {
  local s=$1 rc
  bash "$s" > "$T/t6.log" 2>&1; rc=$?
  [ $rc = 2 ] && grep -q usage "$T/t6.log" || { bad "T6 no arguments: exit $rc"; return 1; }
  bash "$s" "$BASE" > "$T/t6.log" 2>&1; rc=$?
  [ $rc = 2 ] || { bad "T6 one argument: exit $rc"; return 1; }
  ok "T6 no base / no parts dir: usage, exit 2"
}
t7() {
  if bash "$1" "$T/t1.sq" "$PARTS" "$T/t7.sq" > "$T/t7.log" 2>&1 || ! grep -q 'already' "$T/t7.log"; then bad "T7 a test rootfs accepted as base"; return 1; fi
  ok "T7 refused: the base is a test rootfs already"
}
t8() {
  if bash "$1" "$BASE" "$T/pn" "$T/t8.sq" > "$T/t8.log" 2>&1 || ! grep -q 'MANIFEST' "$T/t8.log"; then bad "T8 parts without manifests accepted"; return 1; fi
  ok "T8 refused: parts dir without MANIFEST.*"
}

say "== make_test_rootfs.sh"
for t in t1 t2 t3 t4 t5 t6 t7 t8; do $t "$MTR" || fail=1; done

say "== mutants of make_test_rootfs.sh (each must fail its test)"
mutant() {   # <label> <test> <sed expression>
  local m=$T/mutant.sh
  sed "$3" "$MTR" > "$m"
  if cmp -s "$m" "$MTR"; then say "   FAIL mutation '$1' did not change the script"; fail=1; return; fi
  if $2 "$m" > "$T/mutant.out" 2>&1; then say "   FAIL '$1' was not detected by $2"; sed 's/^/     /' "$T/mutant.out"; fail=1
  else say "   ok   '$1' detected by $2: $(grep -m1 'FAIL' "$T/mutant.out" | sed 's/^ *FAIL //' | cut -c1-110)"; fi
}
mutant "S98tuning taken from the overlay again" t2 \
  '/^# every other file stays the base/i sed "s/\\r$//" "$OVERLAY/etc/init.d/S98tuning" > "$R/etc/init.d/S98tuning"'
mutant "no init_refs.py check" t3 's/^if ! python3 -I "\$A\/init_refs.py"/if false \&\& ! python3 -I "$A\/init_refs.py"/'
mutant "any S81mount_fs replaced" t5 's/^elif \[ "\$s81" = "\$S81_V07" \]; then$/elif true; then/'

if [ $fail = 0 ]; then say "== test_rootfs_check: ALL PASSED"; else say "== test_rootfs_check: FAILED"; fi
exit $fail
