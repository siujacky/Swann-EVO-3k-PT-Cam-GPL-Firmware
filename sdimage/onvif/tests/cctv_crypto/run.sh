#!/usr/bin/env bash
# Build and run the cctv_crypto tests; exits non-zero on any failure.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/cctv_crypto/run.sh [seed]
#  1. cctv_crypto.c alone compiles warning-free (-Wall -Wextra -Wshadow -Wcast-qual; -O2, -Os)
#  2. test_crypto under ASan + UBSan: known answers, properties and fuzzing; then
#     crosscheck.py compares ~14000 random inputs with Python's hashlib / hmac / base64;
#     then RFC 6070's 2^24-iteration PBKDF2 vector on a plain -O2 build (test_crypto --slow)
#  3. step 2 again on the target ABI - 32-bit ARM (32-bit long and size_t, unsigned char)
#     under qemu-arm-static - when arm-linux-gnueabihf-gcc and qemu-arm-static work, else SKIP
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
src="$(cd "$here/../.." && pwd)"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
seed="${1:-}"

warn=(-std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror)
san=(-g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all)
export ASAN_OPTIONS=detect_leaks=1:abort_on_error=0:detect_stack_use_after_return=1:strict_string_checks=1
export UBSAN_OPTIONS=print_stacktrace=1

echo "== cctv_crypto.c alone (-O2, -Os)"
for o in -O2 -Os; do
    gcc "${warn[@]}" -Wshadow -Wcast-qual "$o" -c -o "$out/cctv_crypto.o" "$src/cctv_crypto.c"
done

echo "== x86-64, ASan + UBSan"
gcc "${warn[@]}" "${san[@]}" -O1 -I"$src" -o "$out/test_crypto" "$here/test_crypto.c" \
    "$src/cctv_crypto.c"
"$out/test_crypto" ${seed:+"$seed"}
python3 "$here/crosscheck.py" "$out/test_crypto" ${seed:+"$seed"}

echo "== x86-64 -O2, no sanitizers: RFC 6070 #4 (2^24 PBKDF2 iterations, ~15 s)"
gcc "${warn[@]}" -O2 -I"$src" -o "$out/test_crypto_O2" "$here/test_crypto.c" "$src/cctv_crypto.c"
"$out/test_crypto_O2" --slow

arm=arm-linux-gnueabihf-gcc
qemu=(qemu-arm-static -L /usr/arm-linux-gnueabihf)
if command -v "$arm" >/dev/null && command -v qemu-arm-static >/dev/null &&
   echo 'int main(void) { return 0; }' |
       "$arm" -x c -fsanitize=address,undefined -o "$out/probe" - 2>/dev/null &&
   ASAN_OPTIONS=detect_leaks=0 "${qemu[@]}" "$out/probe" 2>/dev/null; then
    echo "== 32-bit ARM (cortex-a7) under qemu-arm-static, ASan + UBSan"
    "$arm" "${warn[@]}" "${san[@]}" -O2 -mcpu=cortex-a7 -I"$src" -o "$out/test_crypto_arm" \
        "$here/test_crypto.c" "$src/cctv_crypto.c"
    printf '#!/bin/sh\nexec %s "%s" "$@"\n' "${qemu[*]}" "$out/test_crypto_arm" > "$out/arm.sh"
    chmod +x "$out/arm.sh"
    export ASAN_OPTIONS=detect_leaks=0              # LeakSanitizer does not run under qemu
    "$out/arm.sh" ${seed:+"$seed"}
    python3 "$here/crosscheck.py" "$out/arm.sh" ${seed:+"$seed"}
else
    echo "SKIP 32-bit ARM: needs arm-linux-gnueabihf-gcc with libasan, and qemu-arm-static"
fi
echo "cctv_crypto: ALL TESTS PASSED"
