#!/bin/bash
# SPDX-License-Identifier: MIT
# Build vf-capture for the camera (ARMv7 Cortex-A7, static musl, zig cc 0.17.1 pinned like the other
# cctv-sd builds) and, for the tests, natively. Run in WSL:
#     bash /mnt/c/cctv-1/sdimage/vf/capture/build.sh            -> out/vf-capture (+ build-info.txt)
#     bash .../build.sh mock <out>                              -> ARM test build linked with tests/mock_hw.c
#     bash .../build.sh native-mock <out>                       -> x86-64 test build (ASan/UBSan, non-PIE)
#     bash .../build.sh trace <out>                             -> x86-64 test build with tests/trace_shim.c
#                                                                  between vf-capture and the kernel model
# The generated vendor-data tables (src/vseq_gen.c, data/*.regs) come from tools/gen_vseq.py, the BE/FE base
# images (data/*.bin) from tools/gen_be_base.py; build_vf_test.sh regenerates both and refuses to build the
# rootfs if they would change.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
VF=$(cd "$HERE/.." && pwd)
OUTDIR="$HERE/out"
ZIG=$(echo "$HOME"/cctv-zig-0.17.1/lib/python3*/site-packages/ziglang/zig)
ZIG_BIN_SHA256=58959f01285c05a74276f09327b551d42ed6006bf325a78dc661a024e314987b
[ -x "$ZIG" ] && [ "$(sha256sum < "$ZIG" | cut -d' ' -f1)" = "$ZIG_BIN_SHA256" ] ||
    { echo "ERROR: pinned zig 0.17.1 not found at $ZIG (sdimage/enable_sensor/build.sh installs it)"; exit 1; }
SRC=(src/main.c src/conf.c src/sensor.c src/pqbin.c src/algo.c src/bebase.c src/isp.c src/pipeline.c src/venc.c
     src/feeder.c src/motor.c src/vseq_gen.c ../../onvif/cctv_crypto.c)
WARN=(-std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -Wshadow -Wno-unused-parameter)
ARM=(-target arm-linux-musleabihf -mcpu=cortex_a7 -marm)
NICE="nice -n 10"
cd "$HERE"
mode=${1:-release}
case "$mode" in
  release)
    mkdir -p "$OUTDIR"
    $NICE "$ZIG" cc "${ARM[@]}" "${WARN[@]}" -Os -static -s -pthread -ffunction-sections -fdata-sections \
        -Wl,--gc-sections -Wl,--build-id=none -o "$OUTDIR/vf-capture" "${SRC[@]}" src/hw_sys.c -lm
    $NICE "$ZIG" cc "${ARM[@]}" "${WARN[@]}" -Os -static -s -pthread -ffunction-sections -fdata-sections \
        -Wl,--gc-sections -Wl,--build-id=none -o "$OUTDIR/vf-capture.2" "${SRC[@]}" src/hw_sys.c -lm
    cmp -s "$OUTDIR/vf-capture" "$OUTDIR/vf-capture.2" || { echo "ERROR: build not reproducible"; exit 1; }
    rm -f "$OUTDIR/vf-capture.2"
    sha=$(sha256sum < "$OUTDIR/vf-capture" | cut -d' ' -f1)
    tsha=$(sha256sum < data/mis4001_2304x1728_20fps.regs | cut -d' ' -f1)
    {
      echo "vf-capture $(grep -o 'VFC_VERSION "[^"]*"' src/vfc.h | cut -d'"' -f2)"
      echo "binary: $(stat -c %s "$OUTDIR/vf-capture") bytes, static, stripped, sha256 $sha"
      echo "compiler: zig cc 0.17.1 (sha256 $ZIG_BIN_SHA256), ${ARM[*]} -Os"
      echo "sensor table (vendor data): data/mis4001_2304x1728_20fps.regs sha256 $tsha"
      for f in data/be_day_mis4001_2304x1728.bin data/be_night_mis4001_2304x1728.bin data/fe_mis4001.bin; do
        echo "BE/FE base image (vendor data): $f sha256 $(sha256sum < "$f" | cut -d' ' -f1)"
      done
      echo "sources:"
      for f in "${SRC[@]}" src/hw_sys.c; do echo "  $(sha256sum < "$f" | cut -d' ' -f1)  $f"; done
    } > "$OUTDIR/build-info.txt"
    qemu-arm-static "$OUTDIR/vf-capture" -V
    echo "== $OUTDIR/vf-capture: $(stat -c %s "$OUTDIR/vf-capture") bytes, sha256 $sha"
    ;;
  mock)
    out=${2:?out}
    $NICE "$ZIG" cc "${ARM[@]}" "${WARN[@]}" -O1 -g -static -pthread -DVFC_MOCK -o "$out" "${SRC[@]}" \
        tests/mock_hw.c tests/rec_run2.c -lm
    ;;
  native-mock)
    out=${2:?out}
    $NICE gcc "${WARN[@]}" -O1 -g -no-pie -fno-pie -pthread -fsanitize=address,undefined -fno-omit-frame-pointer \
        -fno-sanitize-recover=all -DVFC_MOCK -o "$out" "${SRC[@]}" tests/mock_hw.c tests/rec_run2.c -lm
    ;;
  trace)
    out=${2:?out}
    REN=()
    for f in open close ioctl ioctl_val write read mmap munmap poll usleep role strerr; do REN+=("-Dhw_$f=mk_hw_$f"); done
    $NICE gcc "${WARN[@]}" -O1 -g -no-pie -fno-pie -pthread -DVFC_MOCK "${REN[@]}" -c tests/mock_hw.c -o "$out.mock.o"
    $NICE gcc "${WARN[@]}" -O1 -g -no-pie -fno-pie -pthread -DVFC_MOCK -o "$out" "${SRC[@]}" tests/rec_run2.c \
        tests/trace_shim.c "$out.mock.o" -lm
    rm -f "$out.mock.o"
    ;;
  *) echo "usage: build.sh [release | mock <out> | native-mock <out> | trace <out>]"; exit 64 ;;
esac
