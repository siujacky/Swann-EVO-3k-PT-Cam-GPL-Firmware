#!/usr/bin/env bash
# dhcpd_min tests: warning-free build check, then the in-process unit/fuzz test and the
# Python end-to-end client (incl. UDP fuzz), both against ASan/UBSan builds, and the unit
# test once more built for armhf and run under qemu (long is 32 bits there, as on the
# camera; skipped when the cross compiler or qemu is missing). Exits non-zero on failure.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/dhcpd_min/run.sh
# env: UNIT_FUZZ (default 300000 iterations), UNIT_FUZZ_ARM (100000), FUZZ_PACKETS (25000),
#      FUZZ_SEED
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "$HERE/../.." && pwd)"
B="$(mktemp -d)"
trap 'rm -rf "$B"' EXIT

WARN=(-std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror)
SAN=(-g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all)
export ASAN_OPTIONS="detect_leaks=1:halt_on_error=1:abort_on_error=0:strict_string_checks=1"
export UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=1"
ARM=0
if command -v arm-linux-gnueabihf-gcc >/dev/null && command -v qemu-arm-static >/dev/null; then
    ARM=1
fi

echo "== warnings (gcc -O0/-O2/-Os, no sanitizers)"
for o in -O0 -O2 -Os; do
    gcc "${WARN[@]}" "$o" -c "$SRC/dhcpd_min.c" -o "$B/plain.o"
    if [ "$ARM" = 1 ]; then
        arm-linux-gnueabihf-gcc "${WARN[@]}" "$o" -c "$SRC/dhcpd_min.c" -o "$B/plain_armhf.o"
    fi
done

echo "== build (ASan + UBSan)"
gcc "${WARN[@]}" "${SAN[@]}" -I"$SRC" "$HERE/unit_dhcpd_min.c" -o "$B/unit"
gcc "${WARN[@]}" "${SAN[@]}" -I"$SRC" "$SRC/dhcpd_min.c" "$HERE/harness.c" -o "$B/harness"

echo "== unit tests (in-process, incl. fuzz)"
"$B/unit" "${UNIT_FUZZ:-300000}"

echo "== unit tests for armhf under qemu (32-bit long, ASan + UBSan)"
if [ "$ARM" = 1 ]; then
    arm-linux-gnueabihf-gcc "${WARN[@]}" "${SAN[@]}" -I"$SRC" "$HERE/unit_dhcpd_min.c" \
        -o "$B/unit_armhf"
    # LeakSanitizer cannot run under qemu-user; everything else does
    UNIT_QEMU=1 ASAN_OPTIONS="detect_leaks=0:halt_on_error=1:strict_string_checks=1" \
        qemu-arm-static -L /usr/arm-linux-gnueabihf "$B/unit_armhf" "${UNIT_FUZZ_ARM:-100000}"
else
    echo "   skipped: needs arm-linux-gnueabihf-gcc and qemu-arm-static" \
         "(apt install gcc-arm-linux-gnueabihf qemu-user-static)"
fi

echo "== end-to-end tests (Python DHCP client over UDP, incl. fuzz)"
python3 "$HERE/test_dhcpd_min.py" "$B/harness" "${FUZZ_PACKETS:-25000}"

echo "== ALL PASSED"
