#!/bin/bash
# SPDX-License-Identifier: MIT
# Builds and verifies the on-camera web stack. Runs in WSL (Ubuntu-24.04); sdimage/ is only read, the camera and the
# network are not used (everything that listens runs in private namespaces).
#     bash webapp/on_camera/build_and_test.sh              everything, about 20 minutes
#     QUICK=1 bash webapp/on_camera/build_and_test.sh      without the existing onvifd suites (5 minutes less)
# Needs: gcc, zig in ~/cctv-zig (as the sdimage builds), qemu-user-static, squashfs-tools, python3, node (or Windows' node.exe).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CACHE_REPO="${CACHE_REPO:-/mnt/c/cctv-1}"
SD="$REPO/sdimage"
REL08="$SD/release/v0.8"
[ -f "$REL08/rootfs.sq" ] || REL08="$CACHE_REPO/sdimage/release/v0.8"
OUT="$HERE/out"
Z="$HOME/cctv-zig/bin/python"
mkdir -p "$OUT" "$HOME/.cache"
W=$(mktemp -d "$HOME/.cache/cctv-oncam.XXXXXX")
trap 'rm -rf "$W"' EXIT
NOTES=()
note() { echo "   NOTE: $1"; NOTES+=("$1"); }
arm() { "$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -Wall -Wextra -Werror "$@"; }

echo "== 1. cctv-mediad: native (ASan/UBSan) and ARMv7 static, no warnings"
SRC=("$HERE/cctv_mediad.c" "$SD/onvif/cctv_crypto.c")
gcc -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra -Werror -I"$SD/onvif" "${SRC[@]}" -lm -o "$W/cctv-mediad-native"
arm -s -I"$SD/onvif" "${SRC[@]}" -lm -o "$OUT/cctv-mediad"
file "$OUT/cctv-mediad" | grep -q "ARM.*statically linked"
! strings "$OUT/cctv-mediad" | grep -Eq '^(eventfd2?|timerfd_create)$' || { echo "FAIL: eventfd/timerfd in cctv-mediad"; exit 1; }
echo "   cctv-mediad: $(stat -c %s "$OUT/cctv-mediad") bytes"

echo "== 2. vf settings: generated from sdimage/vf/include/vf_ctl.h"
bash "$HERE/gen_vf_rules.sh" h > "$W/vf_rules.h"
bash "$HERE/gen_vf_rules.sh" json > "$W/vf_schema.json"
cmp -s "$W/vf_schema.json" "$REPO/webapp/vf_schema.json" || note "vf_ctl.h has moved on: regenerate webapp/vf_schema.json (gen_vf_rules.sh json)"

echo "== 3. onvifd-nonvendor-api.diff: 0 fuzz, 0 offset, alone and with onvifd-vf-health.diff in both orders"
cp_onvif() { mkdir -p "$1/sdimage"; cp -r "$SD/onvif" "$1/sdimage/onvif"; rm -rf "$1/sdimage/onvif/build"; }
apply() { (cd "$1" && patch -p1 --fuzz=0 --dry-run < "$2" > "$W/p.log" 2>&1 && patch -p1 --fuzz=0 < "$2" > "$W/p.log" 2>&1) || { cat "$W/p.log"; echo "FAIL: $(basename "$2")"; exit 1; }; }
cp_onvif "$W/a"
apply "$W/a" "$HERE/onvifd-nonvendor-api.diff"
! grep -Eiq 'fuzz|offset' "$W/p.log" || { cat "$W/p.log"; echo "FAIL: fuzz or offset"; exit 1; }
cmp -s "$W/vf_rules.h" "$W/a/sdimage/onvif/vf_rules.h" || note "vf_ctl.h has moved on: vf_rules.h in onvifd-nonvendor-api.diff is older (gen_vf_rules.sh h)"
VFD="$SD/vf/onvifd/onvifd-vf-health.diff"
if [ -f "$VFD" ]; then
  cp_onvif "$W/b"; apply "$W/b" "$VFD"; apply "$W/b" "$HERE/onvifd-nonvendor-api.diff"
  cp_onvif "$W/c"; apply "$W/c" "$HERE/onvifd-nonvendor-api.diff"; apply "$W/c" "$VFD"
  cmp "$W/b/sdimage/onvif/onvifd.c" "$W/c/sdimage/onvif/onvifd.c" || { echo "FAIL: the order of the two diffs matters"; exit 1; }
  echo "   with $(basename "$VFD"): no conflict, both orders give the same file"
else
  note "no $VFD: the combination was not tested"
fi

echo "== 4. onvifd-v09: index_v09.html + setup_v09.html embedded, ARMv7 static, no warnings"
SRCS="onvifd.c cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c"
for d in a b; do
  [ -d "$W/$d" ] || continue
  cp "$HERE/index_v09.html" "$W/$d/sdimage/onvif/web/index.html"
  cp "$HERE/setup_v09.html" "$W/$d/sdimage/onvif/web/setup.html"
  (cd "$W/$d/sdimage/onvif" && python3 -I web/embed.py > /dev/null && arm -o "$W/onvifd-$d" $SRCS)
done
cp "$W/onvifd-a" "$OUT/onvifd-v09"
echo "   onvifd-v09: $(stat -c %s "$OUT/onvifd-v09") bytes; together with the vf diff: $( [ -f "$W/onvifd-b" ] && stat -c '%s bytes' "$W/onvifd-b" || echo not built)"

echo "== 5. Pages: the page's own tests, and the v0.8 page suites on index_v09.html"
NODE=$(command -v node || ls "/mnt/c/Program Files/nodejs/node.exe" 2> /dev/null || true)
if [ -n "$NODE" ]; then
  p() { case "$NODE" in *.exe) wslpath -m "$1" ;; *) echo "$1" ;; esac; }
  js() { echo "   $(basename "$1")"; "$NODE" "$(p "$1")" "${@:2}" > "$W/js.log" || { grep -v '^PASS' "$W/js.log"; echo "FAIL: $1"; exit 1; }; tail -n 1 "$W/js.log" | sed 's/^/      /'; grep -c '^PASS' "$W/js.log" | sed 's/^/      checks: /'; }
  js "$HERE/test_ui_v09.js" "$(p "$HERE/index_v09.html")" "$(p "$SD/onvif/web/index.html")"
  js "$REPO/webapp/tests/test_ui_gateway.js" "$(p "$REPO/webapp/static/app.js")" "$(p "$REPO/webapp/static/index.html")"
  js "$SD/onvif/tests/ptz/web_check.js" "$(p "$HERE/index_v09.html")"
  js "$SD/onvif/tests/integration/web_signal_check.js" "$(p "$HERE/index_v09.html")" "$(p "$HERE/setup_v09.html")"
  js "$HERE/test_setup_qr.js" "$(p "$HERE/setup_v09.html")" "$(p "$HERE/index_v09.html")"
else
  note "no node: the page tests were NOT run"
fi

echo "== 6. onvifd patch: unit tests (ASan/UBSan, private namespace), alone and together with the vf diff"
unit() {   # <tree> <test.c>: compiles the tree's onvifd.c into the test
  (cd "$1/sdimage/onvif" && gcc -std=gnu11 -D_GNU_SOURCE= -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra -Wno-unused-function \
     -Wno-unused-parameter -Wno-format-truncation -I. -o "$W/unit" "$2" ${SRCS#onvifd.c } -lm)
  unshare -r -m -n bash -c 'ip link set lo up && mount -t tmpfs tmpfs /run && mount -t tmpfs tmpfs /tmp && mount -t tmpfs tmpfs /mnt && exec "$@"' \
    _ "$W/unit" > "$W/t.log" 2>&1 || { cat "$W/t.log"; echo "FAIL: $2"; exit 1; }
  echo "   $(basename "$2"): $(tail -n 1 "$W/t.log")"
}
unit "$W/a" "$HERE/test_onvifd_patch.c"
if [ -d "$W/b" ]; then
  unit "$W/b" "$HERE/test_onvifd_patch.c"
  if [ -f "$SD/vf/onvifd/test_vf_health.c" ]; then cp "$SD/vf/onvifd/test_vf_health.c" "$W/"; unit "$W/b" "$W/test_vf_health.c"; fi
fi
bash "$W/a/sdimage/onvif/tests/ssh_keys/run.sh" > "$W/t.log" 2>&1 || { tail -n 20 "$W/t.log"; echo "FAIL: ssh_keys"; exit 1; }
echo "   ssh_keys on the patched source: $(tail -n 1 "$W/t.log")"

echo "== 7. S99mediad with the camera's own BusyBox"
bash "$HERE/test_s99mediad.sh" "$HERE/S99mediad" "$REL08/rootfs.sq" "$W/s99" > "$W/t.log" 2>&1 || { cat "$W/t.log"; exit 1; }
echo "   $(grep -c '^PASS' "$W/t.log") checks passed"

echo "== 8. cctv-mediad end to end: native (ASan/UBSan) and ARM (qemu)"
unshare -r -n -u bash -c 'ip link set lo up && exec python3 -B "$@"' _ "$HERE/test_cctv_mediad.py" "$W/cctv-mediad-native" "$OUT/cctv-mediad" > "$W/t.log" 2>&1 ||
  { grep -v '^  PASS' "$W/t.log"; exit 1; }
echo "   $(grep -c '^  PASS' "$W/t.log") checks passed, $(grep -c '^  FAIL' "$W/t.log" || true) failed"

echo "== 9. onvifd-v09 and cctv-mediad together (both ARM)"
bash "$HERE/test_together.sh" "$OUT/onvifd-v09" "$OUT/cctv-mediad" > "$W/t.log" 2>&1 || { grep -v '^  PASS' "$W/t.log"; exit 1; }
tail -n 1 "$W/t.log" | sed 's/^/   /'

if [ "${QUICK:-0}" = 1 ]; then
  note "QUICK=1: the existing onvifd suites were NOT run (run_onvifd_suites.sh; required before a RAM test)"
else
  echo "== 10. The existing onvifd suites (integration, http_stall, ptz, gpio_min, wpactl_min) on onvifd-v09"
  bash "$HERE/run_onvifd_suites.sh" "$OUT/onvifd-v09" | sed 's/^/   /'
fi

echo "== 11. Sizes and checksums (build_ramtest_rootfs.sh adds the image)"
mkdir -p "$W/sq" "$W/sq0"
cp "$OUT/cctv-mediad" "$OUT/onvifd-v09" "$HERE/S99mediad" "$W/sq/"
cp "$REL08/onvifd" "$W/sq0/"
mksquashfs "$W/sq" "$W/delta.sq" -comp xz -b 64K -noappend -quiet -no-progress > /dev/null
mksquashfs "$W/sq0" "$W/base.sq" -comp xz -b 64K -noappend -quiet -no-progress > /dev/null
echo "   compressed: +$(($(stat -c %s "$W/delta.sq") - $(stat -c %s "$W/base.sq"))) bytes over v0.8's onvifd"
(cd "$OUT" && rm -f rootfs-webtest.sq && md5sum cctv-mediad onvifd-v09 | tee MD5SUMS && sha256sum cctv-mediad onvifd-v09 | tee SHA256SUMS)
echo "   not run here (needs root): wsl -d Ubuntu-24.04 -u root -e bash $HERE/test_drop_root.sh $OUT/cctv-mediad"
for n in "${NOTES[@]:+${NOTES[@]}}"; do echo "   NOTE: $n"; done
echo "== ALL ON-CAMERA BUILDS AND TESTS PASSED =="
