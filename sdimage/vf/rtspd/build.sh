#!/bin/bash
# SPDX-License-Identifier: MIT
# Build vf-rtspd (and the vf-ringcat helper) for the camera: ARMv7 Cortex-A7, static musl, the pinned
# zig cc 0.17.1. Run in WSL:   bash /mnt/c/cctv-1/sdimage/vf/rtspd/build.sh [native <outdir>]
# Output: out/vf-rtspd, out/vf-ringcat, out/build-info.txt
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ZIG=$(echo "$HOME"/cctv-zig-0.17.1/lib/python3*/site-packages/ziglang/zig)
ZIG_BIN_SHA256=58959f01285c05a74276f09327b551d42ed6006bf325a78dc661a024e314987b
[ -x "$ZIG" ] && [ "$(sha256sum < "$ZIG" | cut -d' ' -f1)" = "$ZIG_BIN_SHA256" ] ||
    { echo "ERROR: pinned zig 0.17.1 not found at $ZIG"; exit 1; }
cd "$HERE"
SRC=(src/vf_rtspd.c src/rtp_h264.c ../../onvif/cctv_auth.c ../../onvif/cctv_crypto.c)
WARN=(-std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -Wshadow -Wno-unused-parameter)
NICE="nice -n 10"
if [ "${1:-}" = native ]; then
    o=${2:?outdir}; mkdir -p "$o"
    $NICE gcc "${WARN[@]}" -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all \
        -o "$o/vf-rtspd-x86" "${SRC[@]}"
    $NICE gcc "${WARN[@]}" -O1 -g -fsanitize=address,undefined -o "$o/vf-ringcat-x86" ../tools/vf-ringcat.c
    exit 0
fi
mkdir -p out
F=(-target arm-linux-musleabihf -mcpu=cortex_a7 -marm -Os -static -s -ffunction-sections -fdata-sections
   -Wl,--gc-sections -Wl,--build-id=none)
for pass in 1 2; do
    $NICE "$ZIG" cc "${F[@]}" "${WARN[@]}" -o out/vf-rtspd.$pass "${SRC[@]}"
    $NICE "$ZIG" cc "${F[@]}" "${WARN[@]}" -o out/vf-ringcat.$pass ../tools/vf-ringcat.c
done
cmp -s out/vf-rtspd.1 out/vf-rtspd.2 && cmp -s out/vf-ringcat.1 out/vf-ringcat.2 || { echo "ERROR: not reproducible"; exit 1; }
mv out/vf-rtspd.1 out/vf-rtspd; mv out/vf-ringcat.1 out/vf-ringcat; rm -f out/*.2
{
  echo "vf-rtspd $(grep -o 'define VERSION *"[^"]*"' src/vf_rtspd.c | cut -d'"' -f2)"
  for b in vf-rtspd vf-ringcat; do echo "$b: $(stat -c %s out/$b) bytes, static, stripped, sha256 $(sha256sum < out/$b | cut -d' ' -f1)"; done
  echo "compiler: zig cc 0.17.1 (sha256 $ZIG_BIN_SHA256) ${F[*]:0:4}"
  echo "sources:"; for f in "${SRC[@]}" ../tools/vf-ringcat.c; do echo "  $(sha256sum < "$f" | cut -d' ' -f1)  $f"; done
} > out/build-info.txt
qemu-arm-static out/vf-rtspd -V
cat out/build-info.txt
