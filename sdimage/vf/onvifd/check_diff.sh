#!/bin/bash
# SPDX-License-Identifier: MIT
# check_diff.sh [workdir] [capture.json] - onvifd-vf-health.diff against the CURRENT sdimage/onvif,
# which is only read (everything happens in a copy under workdir, default ~/vf-onvifd-check):
#   1 the diff applies (patch --dry-run, then for real, to the copy)
#   2 the patched onvifd builds for the camera with the copy's ptz/build_onvifd.sh: pinned zig
#     0.17.1, -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -Wall -Wextra, no warnings
#   3 test_vf_health.c (the patched onvifd.c included whole) passes, natively with ASan/UBSan, in
#     a user + mount + net namespace (tmpfs /run and /tmp, its own loopback for :554)
# capture.json: optionally a status file vf-capture wrote (tests/e2e_rtsp.sh leaves one).
#     wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/vf/onvifd/check_diff.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SD=$(cd "$HERE/../.." && pwd)
W=${1:-$HOME/vf-onvifd-check}
CJ=${2:-}
rm -rf "$W"
mkdir -p "$W/sdimage"
cp -r "$SD/onvif" "$W/sdimage/onvif"
rm -rf "$W/sdimage/onvif/build"
echo "== 1 apply (sdimage/onvif/onvifd.c md5 $(md5sum < "$SD/onvif/onvifd.c" | cut -c1-32))"
(cd "$W" && patch -p1 --dry-run -s < "$HERE/onvifd-vf-health.diff" > "$W/patch.log" 2>&1 &&
            patch -p1 -s < "$HERE/onvifd-vf-health.diff" >> "$W/patch.log" 2>&1) ||
  { cat "$W/patch.log"; echo "FAIL: the diff does not apply"; exit 1; }
[ ! -s "$W/patch.log" ] || { cat "$W/patch.log"; echo "FAIL: patch was not clean (fuzz/offset)"; exit 1; }
echo "   ok"
echo "== 2 ARM build of the patched onvifd (build_onvifd.sh: pinned zig, -Wall -Wextra, warnings refused)"
nice -n 10 bash "$W/sdimage/onvif/ptz/build_onvifd.sh" "$W/out" | sed 's/^/   /'
echo "== 3 unit test"
SRCS="cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c"
O=$W/sdimage/onvif
(cd "$O" && nice -n 10 gcc -std=gnu11 -D_GNU_SOURCE -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all \
   -I"$O" -o "$W/test_vf_health" "$HERE/test_vf_health.c" $SRCS -lm) 2> "$W/gcc.log" ||
  { cat "$W/gcc.log"; echo "FAIL: native build of the test"; exit 1; }
cjarg=
if [ -n "$CJ" ] && [ -f "$CJ" ]; then cp "$CJ" "$W/capture.json"; cjarg=$W/capture.json; fi
unshare -r -m -n bash -c 'ip link set lo up && mount -t tmpfs tmpfs /run && mount -t tmpfs tmpfs /tmp && exec "$@"' \
  _ "$W/test_vf_health" $cjarg
