#!/bin/bash
# SPDX-License-Identifier: MIT
# cctv-wpa client tests (WSL, no root, nothing outside changes): tests/test_cctv_wpa.py against
# tests/fake_wpas.py at the camera's real paths (/var/run/wpa_supplicant/wlan0, client socket
# /var/run/cctv-wpa-<pid>), in a private user + mount namespace whose /run (= /var/run) is a new
# tmpfs. First the shipped ARM binary under qemu-arm-static, then a native build of the same
# source under ASan + UBSan.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/tools-c/tests/test_cctv_wpa.sh [ARM-binary] [-k TESTS]
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
ARM=$src/build/cctv-wpa
case "${1:-}" in -k|"") ;; *) ARM=$1; shift ;; esac
T=$(mktemp -d "$HOME/tools-c-wpa.XXXXXX")
trap 'rm -rf "$T"' EXIT
install -m 755 "$ARM" "$T/cctv-wpa.arm" || exit 2
gcc -std=c11 -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
    -fno-omit-frame-pointer -o "$T/cctv-wpa.asan" "$src/cctv-wpa.c" || { echo "FAILED: native build"; exit 1; }
export ASAN_OPTIONS=detect_leaks=1:abort_on_error=1 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1
unshare -rm bash -c '
  here=$1 T=$2; shift 2
  run=$(readlink -f /var/run)
  mount -t tmpfs -o mode=755 none "$run" || exit 2
  rc=0
  echo "=== ARM binary under qemu-arm-static ($(sha256sum "$T/cctv-wpa.arm" | cut -c1-16)...)"
  python3 -I "$here/test_cctv_wpa.py" "$@" -- qemu-arm-static "$T/cctv-wpa.arm" || rc=1
  echo "=== native build, ASan + UBSan"
  python3 -I "$here/test_cctv_wpa.py" "$@" -- "$T/cctv-wpa.asan" || rc=1
  exit $rc
' _ "$here" "$T" "$@"
rc=$?
[ $rc = 0 ] && echo "cctv-wpa: ALL PASSED" || echo "cctv-wpa: FAILED"
exit $rc
