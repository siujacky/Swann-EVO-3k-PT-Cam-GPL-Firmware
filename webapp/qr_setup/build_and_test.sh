#!/bin/bash
# SPDX-License-Identifier: MIT
# Build and verify vf-qrsetup (native ASan/UBSan + ARMv7 static + S98qrsetup BusyBox syntax).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
RAW="$REPO/webapp/raw_isp/cam"
ONVIF="$REPO/sdimage/onvif"
OUT="$HERE/out"
Z="$HOME/cctv-zig/bin/python"
mkdir -p "$OUT"
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT

QUIRC=("$HERE/quirc/quirc.c" "$HERE/quirc/decode.c" "$HERE/quirc/identify.c" "$HERE/quirc/version_db.c")
COMMON_INC=(-I"$HERE" -I"$HERE/quirc" -I"$RAW" -I"$ONVIF")

echo "== 1. Unit tests: wifi_qr parser & PBKDF2 wpa.conf.try (ASan + UBSan)"
gcc -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra -Werror \
    "${COMMON_INC[@]}" "$HERE/test_wifi_qr.c" "$HERE/wifi_qr.c" "$ONVIF/cctv_crypto.c" \
    -o "$W/test_wifi_qr"
"$W/test_wifi_qr"

echo "== 2. Build vf-qrsetup (native ASan/UBSan offline mock + ARMv7 static production)"
mkdir -p "$W/nat" "$W/arm"
for qf in "${QUIRC[@]}"; do
    bn=$(basename "$qf" .c)
    gcc -std=gnu11 -O1 -g -w -c -I"$HERE/quirc" "$qf" -o "$W/nat/$bn.o"
    "$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -w -c -I"$HERE/quirc" "$qf" -o "$W/arm/$bn.o"
done
gcc -std=gnu11 -O1 -g -no-pie -DQRSETUP_MOCK -fsanitize=address,undefined -fno-sanitize-recover=all \
    -Wall -Wextra -Werror "${COMMON_INC[@]}" \
    "$HERE/vf_qrsetup.c" "$HERE/wifi_qr.c" "$ONVIF/cctv_crypto.c" \
    "$RAW/sensor_i2c.c" "$RAW/mock_vi.c" \
    "$W/nat/quirc.o" "$W/nat/decode.o" "$W/nat/identify.o" "$W/nat/version_db.o" -lm \
    -o "$OUT/vf-qrsetup-native"

"$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -s \
    -Wall -Wextra -Werror "${COMMON_INC[@]}" \
    "$HERE/vf_qrsetup.c" "$HERE/wifi_qr.c" "$ONVIF/cctv_crypto.c" \
    "$RAW/sensor_i2c.c" "$RAW/hw_real.c" \
    "$W/arm/quirc.o" "$W/arm/decode.o" "$W/arm/identify.o" "$W/arm/version_db.o" -lm \
    -o "$OUT/vf-qrsetup"

file "$OUT/vf-qrsetup" | grep -q "ARM.*statically linked"
if strings "$OUT/vf-qrsetup" | grep -Eq '^(eventfd2?|timerfd_create)$'; then
    echo "FAIL: eventfd/timerfd in vf-qrsetup"
    exit 1
fi
echo "   vf-qrsetup ARMv7: $(stat -c %s "$OUT/vf-qrsetup") bytes (0 warnings, 0 eventfd/timerfd)"

echo "== 3. Build & test cctv-speak voice prompt player (native ASan + ARMv7 static + QEMU)"
gcc -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wall -Wextra -Werror \
    "$HERE/cctv_speak.c" -o "$W/cctv-speak-native"
"$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -s -Wall -Wextra -Werror \
    "$HERE/cctv_speak.c" -o "$OUT/cctv-speak"
file "$OUT/cctv-speak" | grep -q "ARM.*statically linked"
if strings "$OUT/cctv-speak" | grep -Eq '^(eventfd2?|timerfd_create)$'; then
    echo "FAIL: eventfd/timerfd in cctv-speak"
    exit 1
fi
for vf in setup_mode.ulaw looking_qr.ulaw connected.ulaw ip_is.ulaw dot.ulaw d0.ulaw d1.ulaw d2.ulaw d3.ulaw d4.ulaw d5.ulaw d6.ulaw d7.ulaw d8.ulaw d9.ulaw; do
    "$W/cctv-speak-native" --dry-run "$HERE/voice/$vf" >/dev/null
    qemu-arm-static "$OUT/cctv-speak" --dry-run "$HERE/voice/$vf" >/dev/null
done
"$W/cctv-speak-native" --dry-run --voice-dir "$HERE/voice" --ip 192.0.2.42 --repeat 2 >/dev/null
qemu-arm-static "$OUT/cctv-speak" --dry-run --voice-dir "$HERE/voice" --ip 192.0.2.42 --repeat 2 >/dev/null
! "$W/cctv-speak-native" --dry-run --voice-dir "$HERE/voice" --ip 999.1.2.3 >/dev/null 2>&1 || { echo "FAIL: invalid IP accepted"; exit 1; }
echo "   cctv-speak ARMv7: $(stat -c %s "$OUT/cctv-speak") bytes (0 warnings, 0 eventfd/timerfd, 15 voice prompts + twice-spoken IPv4 OK)"

echo "== 4. Verify S98qrsetup & S99network syntax with camera's own BusyBox"
CACHE_REPO="${CACHE_REPO:-/mnt/c/cctv-1}"
BB_SQ="$REPO/sdimage/release/v0.8/rootfs.sq"
[ -f "$BB_SQ" ] || BB_SQ="$CACHE_REPO/sdimage/release/v0.8/rootfs.sq"
unsquashfs -q -no-xattrs -d "$W/bb" "$BB_SQ" bin/busybox >/dev/null
tr -d '\r' < "$HERE/S98qrsetup" > "$W/S98qrsetup"
tr -d '\r' < "$REPO/sdimage/overlay/etc/init.d/S99network" > "$W/S99network"
qemu-arm-static "$W/bb/bin/busybox" sh -n "$W/S98qrsetup"
qemu-arm-static "$W/bb/bin/busybox" sh -n "$W/S99network"
echo "   S98qrsetup & S99network: BusyBox ash syntax OK"

(cd "$OUT" && sha256sum vf-qrsetup cctv-speak > SHA256SUMS && cat SHA256SUMS)
echo "== VF-QRSETUP + CCTV-SPEAK BUILD & UNIT TESTS PASSED =="
