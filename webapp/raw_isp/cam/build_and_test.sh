#!/bin/bash
# Build & test cam_rawcap (real static ARMv7 binary + native ASan/UBSan & ARMv7 QEMU mock tests).
# 100% offline — never touches sdimage/ or 192.168.1.114.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$HERE/out"
mkdir -p "$OUT"
Z="$HOME/cctv-zig/bin/python"
W="$HOME/.cache/cctv-rawisp-build"
rm -rf "$W" && mkdir -p "$W"
trap 'rm -rf "$W"' EXIT

echo "== 1. Build & test bayer_pack (native ASan/UBSan + ARMv7 NEON qemu-arm-static)"
gcc -O2 -g -fsanitize=address,undefined -Wall -Wextra -Werror \
    "$HERE/bayer_pack.c" "$HERE/test_bayer_pack.c" -lm -o "$W/test_bayer_pack_native"
"$W/test_bayer_pack_native"

"$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -O2 -static -Wall -Wextra -Werror \
    "$HERE/bayer_pack.c" "$HERE/test_bayer_pack.c" -lm -o "$W/test_bayer_pack_arm"
qemu-arm-static "$W/test_bayer_pack_arm"

echo "== 2. Build production static ARMv7 cam-rawcap (hw_real.c, 0 warnings, 0 eventfd/timerfd)"
"$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -s -static -Wall -Wextra -Werror \
    "$HERE/cam_rawcap.c" "$HERE/sensor_i2c.c" "$HERE/bayer_pack.c" "$HERE/hw_real.c" \
    -lm -o "$OUT/cam-rawcap"
file "$OUT/cam-rawcap"
! strings "$OUT/cam-rawcap" | grep -qE '^(eventfd|timerfd_create)$' \
    || { echo "ERROR: cam-rawcap references eventfd/timerfd!"; exit 1; }
echo "   cam-rawcap ARMv7: $(stat -c %s "$OUT/cam-rawcap") bytes (0 warnings, 0 eventfd/timerfd)"

echo "== 3. Build offline mock binaries (native ASan/UBSan + ARMv7 static for QEMU)"
gcc -O2 -g -no-pie -fsanitize=address,undefined -Wall -Wextra -Werror \
    "$HERE/cam_rawcap.c" "$HERE/sensor_i2c.c" "$HERE/bayer_pack.c" "$HERE/mock_vi.c" \
    -lm -o "$OUT/cam-rawcap-mock-native"
"$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -O2 -static -Wall -Wextra -Werror \
    "$HERE/cam_rawcap.c" "$HERE/sensor_i2c.c" "$HERE/bayer_pack.c" "$HERE/mock_vi.c" \
    -lm -o "$OUT/cam-rawcap-mock-arm"

echo "== 4. Run mock probe & Mode B JPEG probe (native ASan/UBSan + ARMv7 QEMU)"
"$OUT/cam-rawcap-mock-native" --width 640 --height 480 --mode raw10 --probe "$W/p_raw10.raw"
"$OUT/cam-rawcap-mock-native" --width 640 --height 480 --crop 64,48,320,240 --mode raw10 --probe "$W/p_crop.raw"
"$OUT/cam-rawcap-mock-native" --width 640 --height 480 --mode 4plane_mjpeg --probe "$W/p_mjpeg.raw"
qemu-arm-static "$OUT/cam-rawcap-mock-arm" --width 640 --height 480 --mode raw10 --probe "$W/p_arm_raw10.raw"
qemu-arm-static "$OUT/cam-rawcap-mock-arm" --width 640 --height 480 --mode 4plane_mjpeg --probe "$W/p_arm_mjpeg.raw"

( cd "$OUT" && sha256sum cam-rawcap > SHA256SUMS )
cat "$OUT/SHA256SUMS"
echo "== ALL CAM_RAWCAP BUILDS & PROBES PASSED =="
