#!/bin/bash
# wpactl_min tests (Linux / WSL): build under ASan + UBSan, run the parser unit tests and
# fuzzing, then the client against a fake wpa_supplicant (fake_wpas.py). Then the same tests
# built for the camera's ABI (ARM, 32-bit long, musl; UBSan traps) under qemu-arm-static, if
# zig (zig, python3 -m ziglang, or from WSL the Windows python.exe -m ziglang) and
# qemu-arm-static are available - otherwise that stage is reported as SKIPPED.
# Exit status is non-zero on any failure.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/wpactl_min/run.sh
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../.." && pwd)
work=$(mktemp -d /tmp/wpactl_min.XXXXXX)        # sockets need a Linux file system, not /mnt/c
srv=
cleanup() {
    [ -n "$srv" ] && kill "$srv" 2>/dev/null
    wait 2>/dev/null
    rm -rf "$work"
}
trap cleanup EXIT
fail() { echo "FAILED: $*"; exit 1; }

warn="-std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror"
echo "== build"
gcc $warn -O2 -c "$src/wpactl_min.c" -o "$work/plain.o" || fail "module does not build warning-free (-O2)"
gcc $warn -Os -Wshadow -Wpointer-arith -Wcast-qual -Wstrict-prototypes -Wformat=2 \
    -c "$src/wpactl_min.c" -o "$work/strict.o" || fail "module has extra warnings"
# --wrap=clock_gettime: the live tests move the module's CLOCK_MONOTONIC across overflows
gcc $warn -g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
    -I"$src" "$here/test_wpactl.c" "$src/wpactl_min.c" -Wl,--wrap=clock_gettime \
    -o "$work/test_wpactl" || fail "test build"

export ASAN_OPTIONS=detect_leaks=1:abort_on_error=1 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1
echo "== unit + fuzz"
"$work/test_wpactl" unit || fail "unit/fuzz tests"

mkdir "$work/ctrl" "$work/local"
# live RUNNER...: the client tests against a fresh fake wpa_supplicant (it quits at T_QUIT)
live() {
    python3 "$here/fake_wpas.py" "$work/ctrl" wlan0 &
    srv=$!
    for _ in $(seq 100); do
        [ -S "$work/ctrl/wlan0" ] && break
        sleep 0.05
    done
    [ -S "$work/ctrl/wlan0" ] || fail "fake wpa_supplicant did not start"
    timeout 300 "$@" live "$work/ctrl" wlan0 "$work/local" || fail "live tests ($*)"
    wait "$srv" || fail "fake wpa_supplicant exited with an error"
    srv=
}
echo "== client vs fake wpa_supplicant"
live "$work/test_wpactl"

echo "== camera ABI: arm-linux-musleabihf (32-bit long) under qemu-arm-static"
# musl with 64-bit time_t on a 32-bit target links clock_gettime() as __clock_gettime64
zflags="-target arm-linux-musleabihf -mcpu=cortex_a7 -O1 -static -std=c11 -D_GNU_SOURCE -Wall -Wextra
        -Werror -fsanitize=undefined -fsanitize-trap=undefined -Wl,--wrap=__clock_gettime64"
arm=$work/test_arm
built=
if ! command -v qemu-arm-static >/dev/null 2>&1; then
    echo "camera ABI: SKIPPED (no qemu-arm-static)"
elif command -v zig >/dev/null 2>&1; then
    zig cc $zflags -I"$src" "$here/test_wpactl.c" "$src/wpactl_min.c" -o "$arm" || fail "arm test build"
    built=1
elif python3 -m ziglang version >/dev/null 2>&1; then
    python3 -m ziglang cc $zflags -I"$src" "$here/test_wpactl.c" "$src/wpactl_min.c" -o "$arm" ||
        fail "arm test build"
    built=1
elif command -v python.exe >/dev/null 2>&1 && command -v wslpath >/dev/null 2>&1 &&
     python.exe -m ziglang version >/dev/null 2>&1; then          # WSL: Windows zig, Windows paths
    python.exe -m ziglang cc $zflags -I"$(wslpath -w "$src")" "$(wslpath -w "$here/test_wpactl.c")" \
        "$(wslpath -w "$src/wpactl_min.c")" -o "$(wslpath -w "$arm")" || fail "arm test build"
    built=1
else
    echo "camera ABI: SKIPPED (no zig)"
fi
if [ -n "$built" ]; then
    chmod +x "$arm"                                              # written over 9p: no x bit
    qemu-arm-static "$arm" unit || fail "unit/fuzz tests (arm)"
    live qemu-arm-static "$arm"
fi
echo "ALL PASSED"
