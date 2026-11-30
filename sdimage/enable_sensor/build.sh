#!/bin/bash
# SPDX-License-Identifier: MIT
# Build cctv-sd's enable_sensor (replacement for the vendor /mnt/app/enable_sensor), in WSL:
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/enable_sensor/build.sh
# Output: sdimage/enable_sensor/{enable_sensor,build-info.txt}
#  - one static binary: musl libc start-up code only, ARMv7 (Cortex-A7) hard-float, ARM state.
#  - compiler: zig cc from the ziglang wheel on PyPI, pinned by version AND by the wheel's
#    SHA-256 (pip --require-hashes refuses any other file), installed into its own venv
#    (~/cctv-zig-<version>); the zig binary inside is checked against a pinned SHA-256 too.
#    It is the same zig release the other cctv-sd builds use (~/cctv-zig, ziglang 0.17.1).
#  - the build runs twice and both results must be byte-identical (reproducible).
# Test builds (tests/run.sh, mutants): ES_SRC=<file.c> ES_OUT=<binary> build.sh
#   (only compiles: no double build, no build-info.txt, the shipped binary is not touched).
#   Both variables are required, and ES_OUT must not be the shipped binary: the build refuses.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

ZIG_VER=0.17.1
ZIG_WHEEL=ziglang-0.17.1-py3-none-manylinux_2_12_x86_64.manylinux2010_x86_64.musllinux_1_1_x86_64.whl
ZIG_WHEEL_SHA256=ea6cc5d87b033cf0aedfbc8f9549a908cae6c50ac31f1698188fa48a74524b54  # PyPI, uploaded 2026-11-05
ZIG_BIN_SHA256=58959f01285c05a74276f09327b551d42ed6006bf325a78dc661a024e314987b    # ziglang/zig in that wheel
V="$HOME/cctv-zig-$ZIG_VER"

SRC=${ES_SRC:-$HERE/enable_sensor.c}
OUT=${ES_OUT:-$HERE/enable_sensor}
TEST_BUILD=0
if [ -n "${ES_SRC:-}${ES_OUT:-}" ]; then
  TEST_BUILD=1
  # a test build never writes the shipped binary (only a full build does, with build-info.txt)
  [ -n "${ES_SRC:-}" ] && [ -n "${ES_OUT:-}" ] \
    || { echo "ERROR: a test build needs both ES_SRC and ES_OUT (ES_OUT: a file of its own)"; exit 1; }
  if [ "$(realpath -m -- "$ES_OUT")" = "$(realpath -m -- "$HERE/enable_sensor")" ] || [ "$ES_OUT" -ef "$HERE/enable_sensor" ]; then
    echo "ERROR: ES_OUT is the shipped binary ($HERE/enable_sensor); run build.sh without ES_ variables to rebuild it"
    exit 1
  fi
fi

zig_bin() { echo "$V/lib/python3"*/site-packages/ziglang/zig; }
zig_ok() {
  local z; z=$(zig_bin)
  [ -x "$z" ] && [ "$(sha256sum < "$z" | cut -d' ' -f1)" = "$ZIG_BIN_SHA256" ]
}
if [ ! -x "$V/bin/python" ] || ! zig_ok; then
  echo "== install ziglang $ZIG_VER into $V (pinned wheel hash)"
  rm -rf "$V"
  python3 -m venv "$V"
  printf 'ziglang==%s --hash=sha256:%s\n' "$ZIG_VER" "$ZIG_WHEEL_SHA256" > "$V/requirements.txt"
  "$V/bin/pip" install -q --no-deps --only-binary=:all: --require-hashes -r "$V/requirements.txt"
  zig_ok || { echo "ERROR: $(zig_bin) does not have the pinned SHA-256 $ZIG_BIN_SHA256"; exit 1; }
fi
ZIG=$(zig_bin)

CFLAGS=(-target arm-linux-musleabihf -mcpu=cortex_a7 -marm -Os -static -s
        -fno-stack-protector -fomit-frame-pointer -fno-unwind-tables -fno-asynchronous-unwind-tables
        -ffunction-sections -fdata-sections -Wl,--gc-sections -Wl,--build-id=none
        -Wall -Wextra -Werror)
build() {   # build <src> <out>
  "$ZIG" cc "${CFLAGS[@]}" -o "$2" "$1"
}

if [ "$TEST_BUILD" = 1 ]; then
  build "$SRC" "$OUT"
  exit 0
fi

W="$HOME/cctv-es-build"                 # like the other cctv-sd builds: a work dir in $HOME
rm -rf "$W"; mkdir -p "$W"
trap 'rm -rf "$W"' EXIT
echo "== build (zig $("$ZIG" version), twice)"
build "$SRC" "$W/a"
build "$SRC" "$W/b"
cmp -s "$W/a" "$W/b" || { echo "ERROR: two builds differ (not reproducible)"; exit 1; }

echo "== checks"
f=$(file -b "$W/a")
case "$f" in
  "ELF 32-bit LSB executable, ARM, EABI5 version 1 (SYSV), statically linked, stripped") ;;
  *) echo "ERROR: unexpected file type: $f"; exit 1 ;;
esac
readelf -h "$W/a" | grep -q "hard-float ABI" || { echo "ERROR: not hard-float"; exit 1; }
if readelf -lW "$W/a" | grep -q INTERP; then echo "ERROR: has a program interpreter"; exit 1; fi
# every system call instruction is the ARM-state "svc #0" (r7 = number)
svc=$(arm-linux-gnueabihf-objdump -d "$W/a" | grep -cE $'\tsvc\t' || true)
bad=$(arm-linux-gnueabihf-objdump -d "$W/a" | grep -E $'\tsvc\t' | grep -vc "ef000000" || true)
[ "$svc" -gt 0 ] && [ "$bad" = 0 ] || { echo "ERROR: svc sites: $svc, not ARM svc #0: $bad"; exit 1; }
size=$(stat -c %s "$W/a")
[ "$size" -le 16384 ] || { echo "ERROR: $size bytes (limit 16384)"; exit 1; }
echo "   static ARM EABI5 hard-float, no interpreter, $svc ARM svc sites, $size bytes"
# smoke test on the build host: it has no /dev/sys, so the tool must stop at once with the
# vendor's open error (never run it where a /dev/sys exists; qemu would refuse its ioctls anyway)
if [ ! -e /dev/sys ] && [ ! -e /dev/i2c-0 ]; then
  out=$(qemu-arm-static "$W/a" 2>&1 || true)
  [ "$out" = "enable_sensor: 0x80010008" ] || { echo "ERROR: unexpected output without devices: $out"; exit 1; }
  echo "   without devices (qemu): $out"
fi

install -m 755 "$W/a" "$OUT"
sha=$(sha256sum < "$OUT" | cut -d' ' -f1)
# the binary contains musl's start-up code and zig's compiler_rt memcpy/memset/strlen (both MIT):
# keep their notices next to it, taken from the pinned wheel
ZL=$(dirname "$ZIG")
mkdir -p "$HERE/LICENSES"
install -m 644 "$ZL/lib/libc/musl/COPYRIGHT" "$HERE/LICENSES/musl-COPYRIGHT.txt"
install -m 644 "$ZL/LICENSE" "$HERE/LICENSES/zig-LICENSE.txt"
musl=$(ls "$(dirname "$ZIG")/lib/libc/musl" >/dev/null 2>&1 && \
       sed -n 's/^#define VERSION "\(.*\)"/\1/p' "$(dirname "$ZIG")"/lib/libc/musl/src/internal/version.h 2>/dev/null || true)
{
  echo "enable_sensor (cctv-sd) built from enable_sensor.c sha256 $(sha256sum < "$SRC" | cut -d' ' -f1)"
  echo "compiler: zig $("$ZIG" version) (ziglang $ZIG_VER wheel sha256 $ZIG_WHEEL_SHA256)"
  echo "libc: musl${musl:+ $musl} as bundled with zig (start-up code only), static"
  echo "flags: ${CFLAGS[*]}"
  echo "size: $size bytes"
  echo "sha256: $sha"
} > "$HERE/build-info.txt"
echo "== done: $OUT ($size bytes, sha256 $sha)"
