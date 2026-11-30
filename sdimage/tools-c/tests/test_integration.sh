#!/bin/bash
# SPDX-License-Identifier: MIT
# Integration test of INTEGRATION.md section 1a (WSL, no root; writes only to its scratch dir):
#  1. takes the build.sh diff out of INTEGRATION.md and applies it to a copy of the current
#     sdimage/build.sh (exactly: no offset, no fuzz);
#  2. runs that copy and the unchanged one as test builds (OUT/WORK in the scratch dir, never
#     sdimage/out/), with HERE pointing at a scratch view of sdimage/ (the real directories, read
#     only; overlay and tools-c are copies) and the stock rootfs from dump/sd;
#  3. checks both images: with 1a no /bin/iwconfig, cctv-wpa, fw_printenv and LICENSES byte-
#     identical to tools-c/build/, S99network the overlay's, /etc/fw_env.config the stock one,
#     and S99network picks cctv-wpa; without 1a (the current tree) S99network picks its v0.7
#     iwconfig fallback (the image's own BusyBox ash, under qemu);
#  4. the hunk's own checks must stop the build (before the image is packed): a source edited
#     after the build, a binary or LICENSES that build-info.txt does not describe, an init script
#     that runs iwconfig, a changed /etc/fw_env.config.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/tools-c/tests/test_integration.sh
#   DIFF=<file> takes the diff from that file instead (for drafting INTEGRATION.md).
# Since the v0.8 integration sdimage/build.sh carries 1a: then step 1 checks that 1a reverse-applies
# (no fuzz; an offset is fine: other components' blocks sit above it), the "current tree" build is
# that build.sh WITHOUT 1a, and the "with 1a" build is sdimage/build.sh itself. The scratch view
# links every input directory the integrated build.sh reads (kmod, wpa, libs, enable_sensor ...).
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
sd=$(cd "$src/.." && pwd)
WANT_BUILD_SH=e888350658ae447e50d5eb2f2c5b9001ea1c9bf2c2086c541903767b26c929f2   # INTEGRATION.md's base
CONFIG_SHA=653db4f6eb19824fc06f9ae5500d1e6639fc390edb92e52e6cb9f8673859c937     # stock /etc/fw_env.config
T=$(mktemp -d "$HOME/tools-c-integ.XXXXXX")
trap 'rm -rf "$T"' EXIT
FAILS=0
ok()   { echo "   ok   $*"; }
fail() { echo "   FAIL $*"; FAILS=$((FAILS + 1)); }

echo "== 1. the diff"
if [ -n "${DIFF:-}" ]; then cp "$DIFF" "$T/1a.diff"
else awk '/^### 1a\./{f=1} f && /^```diff$/{g=1; next} g && /^```$/{exit} g' "$src/INTEGRATION.md" > "$T/1a.diff"; fi
[ -s "$T/1a.diff" ] && head -2 "$T/1a.diff" | grep -q '^+++ b/sdimage/build.sh$' || { echo "FAILED: no 1a diff found"; exit 1; }
have=$(sha256sum < "$sd/build.sh" | cut -d' ' -f1)
[ "$have" = "$WANT_BUILD_SH" ] && ok "sdimage/build.sh is the base of the diff (${have:0:16}...)" ||
  echo "   WARNING: sdimage/build.sh changed since INTEGRATION.md was written (${have:0:16}...)"
mkdir -p "$T/patch/sdimage" && cp "$sd/build.sh" "$T/patch/sdimage/build.sh"
if (cd "$T/patch" && patch -p1 -R -F0 -f -s --dry-run < "$T/1a.diff" > /dev/null 2>&1); then
  # integrated: sdimage/build.sh has 1a; the "current tree" build is it without 1a
  out=$(cd "$T/patch" && patch -p1 -R -F0 -f --no-backup-if-mismatch < "$T/1a.diff" 2>&1); rc=$?
  [ $rc = 0 ] && ! grep -qi 'fuzz' <<< "$out" && ok "1a is in sdimage/build.sh (it reverse-applies without fuzz: $(tr '\n' ' ' <<< "$out"))" ||
    fail "patch -R: rc $rc: $out"
  WITHOUT_1A=$T/patch/sdimage/build.sh WITH_1A=$sd/build.sh
else
  out=$(cd "$T/patch" && patch -p1 -F0 --no-backup-if-mismatch < "$T/1a.diff" 2>&1); rc=$?
  [ $rc = 0 ] && ! grep -qiE 'offset|fuzz' <<< "$out" && ok "applies exactly: $out" || fail "patch: rc $rc: $out"
  WITHOUT_1A=$sd/build.sh WITH_1A=$T/patch/sdimage/build.sh
fi
grep -q '^echo "== tools (byte-exact copy' "$WITH_1A" && ! grep -q '^echo "== tools (byte-exact copy' "$WITHOUT_1A" ||
  fail "the builds with and without 1a are not told apart"

# a scratch view of sdimage/: the real input directories (all of them: the integrated build.sh also
# reads kmod/, wpa/, libs/, enable_sensor/), overlay and tools-c as copies
view() {            # view DIR: build.sh (patched or not) with HERE=DIR
  local d=$1 x
  mkdir -p "$d"
  for x in "$sd"/*/; do
    x=$(basename "$x")
    case $x in overlay|tools-c|out|release) ;; *) ln -s "$sd/$x" "$d/$x" ;; esac
  done
  cp -r "$sd/overlay" "$d/overlay"
  mkdir -p "$d/tools-c" && cp -r "$src/build" "$src/cctv-wpa.c" "$src/fw_printenv.c" "$d/tools-c/"
}
run_build() {       # run_build NAME BUILD.SH: OUT=$T/NAME/out WORK=$T/NAME/work; log in $T/NAME/log
  local n=$1 b=$2 c
  c=$(grep -c '^HERE=/mnt/c/cctv-1/sdimage$' "$b")
  [ "$c" = 1 ] || { echo "FAILED: $b has $c HERE= lines"; exit 1; }
  sed "s#^HERE=/mnt/c/cctv-1/sdimage\$#HERE=$T/$n/sd#" "$b" > "$T/$n/build.sh"
  OUT=$T/$n/out WORK=$T/$n/work bash "$T/$n/build.sh" > "$T/$n/log" 2>&1
}
image_has() {       # image_has NAME: unpack $T/NAME/out/rootfs.sq to $T/NAME/x
  rm -rf "$T/$1/x"; unsquashfs -q -no-xattrs -d "$T/$1/x" "$T/$1/out/rootfs.sq" > /dev/null 2>&1
}
wifi_check() {      # wifi_check ROOT: WIFI_CHECK of the image's S99network, in its own BusyBox ash
  sed 's/\r$//' "$1/etc/init.d/S99network" | sed '/^case "\$1" in$/,$d' > "$T/funcs.sh"
  PATH="$1/usr/sbin:$1/usr/bin:$1/sbin:$1/bin" "$QEMU" "$1/bin/busybox" sh -c '. "$1"; echo "$WIFI_CHECK"' _ "$T/funcs.sh"
}
QEMU=$(command -v qemu-arm-static) || { echo "FAILED: no qemu-arm-static"; exit 2; }

echo "== 2./3. test builds: the current tree, and with 1a"
for n in current with1a; do mkdir -p "$T/$n"; view "$T/$n/sd"; done
run_build current "$WITHOUT_1A" && image_has current && ok "current tree: builds" || { fail "current tree: build failed"; tail -5 "$T/current/log"; }
run_build with1a "$WITH_1A" && image_has with1a && ok "with 1a: builds" || { fail "with 1a: build failed"; tail -5 "$T/with1a/log"; }
X=$T/with1a/x C=$T/current/x
if [ -d "$X" ] && [ -d "$C" ]; then
  [ ! -e "$X/bin/iwconfig" ] && [ -e "$C/bin/iwconfig" ] && ok "with 1a: no /bin/iwconfig (the current tree still has it)" || fail "/bin/iwconfig"
  for f in usr/sbin/cctv-wpa:cctv-wpa:755 bin/fw_printenv:fw_printenv:755 usr/share/licenses/cctv-tools/LICENSES:LICENSES:644; do
    p=${f%%:*} b=${f#*:}; b=${b%%:*} m=${f##*:}
    cmp -s "$X/$p" "$src/build/$b" && [ "$(stat -c %a "$X/$p")" = "$m" ] && ok "with 1a: /$p = build/$b, mode $m" || fail "with 1a: /$p"
  done
  [ ! -e "$C/usr/sbin/cctv-wpa" ] && ok "current tree: no cctv-wpa" || fail "current tree has cctv-wpa"
  for i in with1a current; do
    cmp -s "$T/$i/x/etc/init.d/S99network" <(sed 's/\r$//' "$sd/overlay/etc/init.d/S99network") &&
      [ "$(sha256sum < "$T/$i/x/etc/fw_env.config" | cut -d' ' -f1)" = "$CONFIG_SHA" ] &&
      ok "$i: S99network is the overlay's, /etc/fw_env.config the stock one" || fail "$i: S99network / fw_env.config"
  done
  w=$(wifi_check "$X"); [ "$w" = cctv-wpa ] && ok "with 1a: S99network uses cctv-wpa" || fail "with 1a: WIFI_CHECK='$w'"
  w=$(wifi_check "$C"); [ "$w" = iwconfig ] && ok "current tree: S99network falls back to iwconfig (v0.7 checks)" || fail "current tree: WIFI_CHECK='$w'"
  extra=$(diff <(cd "$C" && find . | sort) <(cd "$X" && find . | sort) | grep '^[<>]' | tr '\n' ' ')
  # (/usr/share/licenses itself is new only where no other component puts a licence there: in the
  # integrated tree the wpa component's /usr/share/licenses/wpa_supplicant is in both images)
  want="< ./bin/iwconfig > ./usr/sbin/cctv-wpa "
  [ -d "$C/usr/share/licenses" ] || want="$want> ./usr/share/licenses "
  want="$want> ./usr/share/licenses/cctv-tools > ./usr/share/licenses/cctv-tools/LICENSES "
  [ "$extra" = "$want" ] && ok "the only differences in the file list: $extra" || fail "file list differences: $extra (want: $want)"
  a=$(stat -c %s "$T/current/out/rootfs.sq") b=$(stat -c %s "$T/with1a/out/rootfs.sq")
  echo "   rootfs.sq: current tree $a bytes, with 1a $b bytes ($((b - a))), limit 2097152"
  [ "$b" -le 2097152 ] || fail "rootfs.sq over the limit"
  grep -A3 '^== tools' "$T/with1a/log" | sed 's/^/      /'
fi

echo "== 4. the hunk's checks stop a wrong build"
neg() {             # neg NAME MESSAGE COMMAND...: change the view with COMMAND, the build must stop
  local n=neg-$1 msg=$2; shift 2
  mkdir -p "$T/$n"; view "$T/$n/sd"
  ( cd "$T/$n/sd" && "$@" ) || { fail "$n: setup"; return; }
  if run_build "$n" "$WITH_1A"; then fail "$n: the build did not stop"
  elif grep -qF "$msg" "$T/$n/log" && [ ! -e "$T/$n/out/rootfs.sq" ]; then ok "$n: stopped: $(grep -F "$msg" "$T/$n/log" | head -1)"
  else fail "$n: $(tail -2 "$T/$n/log" | tr '\n' '|')"; fi
  rm -rf "$T/$n"
}
neg source-edited "ERROR: tools-c/build/cctv-wpa is not the build of tools-c/cctv-wpa.c" sh -c 'echo "/* edited */" >> tools-c/cctv-wpa.c'
neg binary-replaced "ERROR: tools-c/build/fw_printenv is not the build of tools-c/fw_printenv.c" \
  sh -c 'printf x | dd of=tools-c/build/fw_printenv bs=1 seek=100 conv=notrunc status=none'
neg licenses-edited "ERROR: tools-c/build/LICENSES is not the one" sh -c 'echo extra >> tools-c/build/LICENSES'
neg iwconfig-in-a-script "ERROR: an init script above runs iwconfig" sh -c 'echo "iwconfig wlan0 >/dev/null 2>&1" >> overlay/etc/init.d/S95ssh'
neg fallback-mark-misused "ERROR: an init script above runs iwconfig" sh -c 'echo "iwconfig wlan0   # v0.7 fallback (moved)" >> overlay/etc/init.d/S99onvif'
neg fw_env-config-changed "ERROR: /etc/fw_env.config must say /dev/mtd1 0x0 0x10000" \
  sh -c 'mkdir -p overlay/etc && printf "/dev/mtd2 0x0 0x10000 0x10000\n" > overlay/etc/fw_env.config'
echo "== $FAILS failure(s)"
[ $FAILS = 0 ] && echo "integration: ALL PASSED" || echo "integration: FAILED"
[ $FAILS = 0 ]
