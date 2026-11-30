#!/bin/bash
# The rollback recipes of INTEGRATION.md section 3, each applied to a copy of the inputs and built
# with the real build.sh (WSL, no root; nothing under sdimage/ or ~/cctv-sdimage is written):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/tests/rollback/run.sh [RECIPE...]
# Scratch: $S12_SCRATCH (default ~/s12-rootfs/rollbacktest). For each recipe a shadow sdimage/
# tree is made there: copies of build.sh, overlay/ and the regdb files build.sh reads, links to the
# other input folders (busybox, logo, onvif, dropbear, and since the v0.8 integration kmod, wpa,
# libs, tools-c, enable_sensor: read only). The recipe edits the copies
# exactly as INTEGRATION.md says (the functions below ARE the recipes), then build.sh - with HERE
# pointed at the shadow tree, OUT / WORK in scratch - must build, and the image must hold what the
# recipe promises: the rolled-back paths as in sdimage/release/v0.7/rootfs.sq (the image without
# this component), the rest of this component unchanged. S97media is shared since v0.8 (kmod's
# module block, enable_sensor's sensor step): there the full rollback must give back this
# component's parts (the v0.7 header comment and module list) and keep the others' lines.
set -u
LIVE=/mnt/c/cctv-1/sdimage
V07=$LIVE/release/v0.7/rootfs.sq
DIFF=$LIVE/regdb/owned-files-applied.diff
SCR=${S12_SCRATCH:-$HOME/s12-rootfs/rollbacktest}
case "$SCR" in "$HOME"/?*) ;; *) echo "S12_SCRATCH must be below \$HOME"; exit 2 ;; esac
FAILS=0
fail() { echo "FAIL: $*"; FAILS=$((FAILS + 1)); }
pass() { echo "PASS: $*"; }
rm -rf "$SCR"; mkdir -p "$SCR"
unsquashfs -q -no-xattrs -d "$SCR/v07" "$V07" >/dev/null || { echo "cannot unpack $V07"; exit 2; }

shadow() {   # $1 = tree root; makes $1/sdimage like the live one (copies of what recipes edit)
  local S=$1/sdimage
  mkdir -p "$S/regdb"
  sed 's/\r$//' "$LIVE/build.sh" > "$S/build.sh"
  cp -r "$LIVE/overlay" "$S/overlay"
  for f in SHA256SUMS regulatory.db regulatory.db.p7s LICENSE.wireless-regdb build-info.txt RAM-TEST-PENDING; do
    [ -e "$LIVE/regdb/$f" ] && cp "$LIVE/regdb/$f" "$S/regdb/"
  done
  for d in busybox logo onvif dropbear kmod wpa libs tools-c enable_sensor; do ln -s "$LIVE/$d" "$S/$d"; done
}

# ---- the recipes (INTEGRATION.md section 3; keep both in step) ------------------------------
recipe_full() {        # everything of this component: reverse diff + the 7 new overlay files
  ( cd "$1" && patch -s -R -p1 < "$DIFF" ) || return 1
  rm -f "$1"/sdimage/overlay/etc/init.d/{S00devs,S01udev,S04gpio} "$1"/sdimage/overlay/etc/{hostname,hosts,group,mdev.conf}
}
recipe_4() {           # #4 only: keep rtl8192cufw_TMSC.bin, libgcc_s.so, libc.so.1
  sed -i -e 's#^for f in lib/firmware/rtlwifi/rtl8192cufw_TMSC.bin lib/libgcc_s.so lib/libc.so.1 \\$#for f in \\#' \
         -e '/^if \[ -d "\$R\/lib\/firmware\/rtlwifi" \]; then rmdir/d' "$1/sdimage/build.sh"
}
recipe_5files() {      # #5: keep motd, fs-version, run/.keep
  sed -i 's#^         etc/motd etc/mtab etc/fs-version run/.keep; do$#         etc/mtab; do#' "$1/sdimage/build.sh"
}
recipe_5mtab() {       # #5: keep the stock /etc/mtab file (no link)
  sed -i -e 's#^         etc/motd etc/mtab etc/fs-version run/.keep; do$#         etc/motd etc/fs-version run/.keep; do#' \
         -e '/^# BusyBox reads \/proc\/mounts itself; uClibc falls back/d' \
         -e '/^ln -s \/proc\/mounts "\$R\/etc\/mtab"$/d' -e '/^echo "   ~ \/etc\/mtab -> \/proc\/mounts"$/d' "$1/sdimage/build.sh"
}
recipe_5etc() {        # #5: stock hostname / hosts / group (mdev.conf stays: it must be empty)
  rm -f "$1"/sdimage/overlay/etc/{hostname,hosts,group}
}
recipe_7() {           # #7, S04gpio only: the stock S04gpio comes back
  rm -f "$1/sdimage/overlay/etc/init.d/S04gpio"
  sed -i 's#^for s in S00devs S01udev S04gpio; do$#for s in S00devs S01udev; do#' "$1/sdimage/build.sh"
}
recipe_8() {           # #8: no regulatory.db (and no then-empty /lib/firmware)
  sed -i -e '/^echo "== wireless regulatory database/,/^echo "   + \/lib\/firmware\//d' "$1/sdimage/build.sh"
  sed -i 's#^\(if \[ -d "\$R/lib/firmware/rtlwifi" \]; then rmdir "\$R/lib/firmware/rtlwifi"; echo "   - /lib/firmware/rtlwifi/"; fi\)$#\1\nrmdir --ignore-fail-on-non-empty "$R/lib/firmware"#' "$1/sdimage/build.sh"
  grep -q '^rmdir --ignore-fail-on-non-empty "\$R/lib/firmware"$' "$1/sdimage/build.sh"
}
recipe_none() { :; }   # no rollback: the reference for the size comparison
recipe_1() {           # #1: no regop hiding
  sed -i '/^# Hide the flash controller.s raw command interface/,/^done$/d' "$1/sdimage/overlay/etc/init.d/rcS"
}

# ---- what each recipe must give -----------------------------------------------------------
same_as_v07() {   # $1 = image root, paths...: entry type + content (or link target) as in v0.7
  local N=$1 p a b; shift
  for p in "$@"; do
    if [ -L "$SCR/v07/$p" ]; then a="l $(readlink "$SCR/v07/$p")"
    elif [ -f "$SCR/v07/$p" ]; then a="f $(sha256sum < "$SCR/v07/$p" | cut -c1-64)"
    elif [ -d "$SCR/v07/$p" ]; then a=d; else a=-; fi
    if [ -L "$N/$p" ]; then b="l $(readlink "$N/$p")"
    elif [ -f "$N/$p" ]; then b="f $(sha256sum < "$N/$p" | cut -c1-64)"
    elif [ -d "$N/$p" ]; then b=d; else b=-; fi
    [ "$a" = "$b" ] || { echo "/$p: v0.7 '$a', rolled back '$b'"; return 1; }
  done
}
gone() { local N=$1 p; shift; for p in "$@"; do [ -e "$N/$p" ] || [ -L "$N/$p" ] && { echo "/$p still there"; return 1; }; done; return 0; }
ours() {   # $1 = image root, paths: byte-equal to the live overlay (this component still in place)
  local N=$1 p; shift
  for p in "$@"; do sed 's/\r$//' "$LIVE/overlay/$p" | cmp -s - "$N/$p" || { echo "/$p is not the live overlay copy"; return 1; }; done
}
OWNED_INIT="etc/init.d/rcS etc/init.d/S00devs etc/init.d/S01udev etc/init.d/S04gpio etc/init.d/S08mdev etc/init.d/S97media"
STEP1_GONE="lib/libgcc_s.so lib/libc.so.1 etc/motd etc/fs-version run/.keep lib/firmware/rtlwifi"
# S97media: this component's parts (the header comment up to MEM_START=, the module list) and the rest
s97_ours() { sed 's/\r$//' "$1" | sed -n '1,/^MEM_START=/p; /^    for m in xm_common/,/; do$/p'; }
s97_rest() { sed 's/\r$//' "$1" | sed '1,/^MEM_START=/d; /^    for m in xm_common/,/; do$/d'; }
s97_full() {   # $1 = image root: our parts as in v0.7, every other line as in the live overlay
  [ -n "$(s97_ours "$SCR/v07/etc/init.d/S97media")" ] && cmp -s <(s97_ours "$SCR/v07/etc/init.d/S97media") <(s97_ours "$1/etc/init.d/S97media") \
    || { echo "/etc/init.d/S97media: header comment / module list are not v0.7's"; return 1; }
  cmp -s <(s97_rest "$LIVE/overlay/etc/init.d/S97media") <(s97_rest "$1/etc/init.d/S97media") \
    || { echo "/etc/init.d/S97media: the other components' lines (kmod, enable_sensor) changed"; return 1; }
}
expect_full()   { same_as_v07 "$1" ${OWNED_INIT% etc/init.d/S97media} etc/hostname etc/hosts etc/group etc/mdev.conf etc/mtab $STEP1_GONE \
                    lib/firmware/rtlwifi/rtl8192cufw_TMSC.bin && s97_full "$1" && gone "$1" lib/firmware/regulatory.db; }
expect_4()      { same_as_v07 "$1" lib/libgcc_s.so lib/libc.so.1 lib/firmware/rtlwifi/rtl8192cufw_TMSC.bin \
                    && gone "$1" etc/motd run/.keep && [ -f "$1/lib/firmware/regulatory.db" ] && ours "$1" $OWNED_INIT; }
expect_5files() { same_as_v07 "$1" etc/motd etc/fs-version run/.keep && gone "$1" lib/libgcc_s.so lib/firmware/rtlwifi \
                    && [ "$(readlink "$1/etc/mtab")" = /proc/mounts ]; }
expect_5mtab()  { same_as_v07 "$1" etc/mtab && gone "$1" etc/motd etc/fs-version run/.keep lib/libgcc_s.so; }
expect_5etc()   { same_as_v07 "$1" etc/hostname etc/hosts etc/group etc/mdev.conf && ours "$1" $OWNED_INIT; }
expect_7()      { same_as_v07 "$1" etc/init.d/S04gpio && ours "$1" etc/init.d/rcS etc/init.d/S00devs etc/init.d/S01udev etc/init.d/S97media; }
expect_8()      { gone "$1" lib/firmware && ours "$1" $OWNED_INIT && gone "$1" lib/libgcc_s.so; }
expect_1()      { ! grep -q regop "$1/etc/init.d/rcS" && ours "$1" etc/init.d/S00devs etc/init.d/S01udev etc/init.d/S04gpio etc/init.d/S97media; }
expect_none()   { ours "$1" $OWNED_INIT etc/hostname etc/hosts etc/group etc/mdev.conf && [ -f "$1/lib/firmware/regulatory.db" ]; }
used() { unsquashfs -s "$1" 2>/dev/null | sed -n 's/^Filesystem size \([0-9]*\) bytes.*/\1/p'; }

RECIPES=${*:-none full 4 5files 5mtab 5etc 7 8 1 helper}
for r in $RECIPES; do
  W=$SCR/$r
  if [ "$r" = helper ]; then   # regdb/build_without_step1.sh = the full rollback, done for you
    mkdir -p "$W"
    if bash "$LIVE/regdb/build_without_step1.sh" "$W/out" > "$W/build.log" 2>&1; then
      unsquashfs -q -no-xattrs -d "$W/img" "$W/out/rootfs.sq" >/dev/null
      if why=$(expect_full "$W/img"); then pass "build_without_step1.sh: builds ($(stat -c %s "$W/out/rootfs.sq") B), owned paths as in v0.7"
      else fail "build_without_step1.sh: $why"; fi
    else tail -n 5 "$W/build.log" | sed 's/^/   /'; fail "build_without_step1.sh fails"; fi
    continue
  fi
  shadow "$W/tree"
  if ! "recipe_$r" "$W/tree" > "$W/recipe.log" 2>&1; then cat "$W/recipe.log"; fail "recipe $r does not apply"; continue; fi
  diff -u <(sed 's/\r$//' "$LIVE/build.sh") "$W/tree/sdimage/build.sh" > "$W/build.sh.diff"
  # the shadow build.sh reads the shadow tree (the only edit that is not part of the recipe). HOME
  # points into scratch too: a rolled-back build.sh has no OUT / WORK overrides, and its default
  # WORK ($HOME/cctv-sdimage, which it deletes) must never be the real one
  sed -i 's#^HERE=/mnt/c/cctv-1/sdimage$#HERE='"$W/tree/sdimage"'#' "$W/tree/sdimage/build.sh"
  grep -q "^HERE=$W/tree/sdimage\$" "$W/tree/sdimage/build.sh" || { fail "recipe $r: cannot point build.sh at the shadow tree"; continue; }
  mkdir -p "$W/home"
  start=$(date +%s)
  if HOME="$W/home" OUT="$W/out" WORK="$W/work" bash "$W/tree/sdimage/build.sh" > "$W/build.log" 2>&1; then
    img=$W/out/rootfs.sq; [ -f "$img" ] || img=$W/tree/sdimage/out/rootfs.sq   # (no OUT override)
    unsquashfs -q -no-xattrs -d "$W/img" "$img" >/dev/null
    if why=$("expect_$r" "$W/img"); then
      pass "rollback $r: builds ($(stat -c %s "$img") B, $(( $(date +%s) - start )) s) and gives what section 3 promises"
    else fail "rollback $r: $why"; fi
  else
    tail -n 5 "$W/build.log" | sed 's/^/   /'; fail "rollback $r: build.sh fails"
  fi
  rm -rf "$W/work" "$W/home"
done
if [ -f "$SCR/none/out/rootfs.sq" ] && [ -f "$SCR/full/tree/sdimage/out/rootfs.sq" ]; then
  a=$(used "$SCR/full/tree/sdimage/out/rootfs.sq"); b=$(used "$SCR/none/out/rootfs.sq")
  echo "-- size of this component with today's other inputs (squashfs bytes used, unpadded):"
  echo "   without it (full rollback) $a, with it $b: $((b - a)) bytes;" \
       "padded $(stat -c %s "$SCR/full/tree/sdimage/out/rootfs.sq") -> $(stat -c %s "$SCR/none/out/rootfs.sq")"
fi
echo
if [ "$FAILS" = 0 ]; then echo "ALL PASSED"; exit 0; fi
echo "$FAILS FAILURE(S)"; exit 1
