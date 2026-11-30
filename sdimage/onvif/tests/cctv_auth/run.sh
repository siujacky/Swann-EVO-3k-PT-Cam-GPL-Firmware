#!/usr/bin/env bash
# Build and run the cctv_auth tests; exits non-zero on any failure.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/cctv_auth/run.sh [seed]
#  1. cctv_auth.c alone compiles warning-free (-Wall -Wextra -Wshadow -Wcast-qual; -O2, -Os)
#  2. test_auth under ASan + UBSan: fixed cases, 64 KiB worst-case inputs, 65000 fuzz inputs;
#     then test_auth.py checks ~12000 credentials built independently with hashlib / base64
#  3. step 2 again on the target ABI - 32-bit ARM (32-bit long: now_epoch past 2038) under
#     qemu-arm-static - when arm-linux-gnueabihf-gcc and qemu-arm-static work, else SKIP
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

echo "== cctv_auth.c alone (-O2, -Os)"
for o in -O2 -Os; do
    gcc "${warn[@]}" -Wshadow -Wcast-qual "$o" -c -o "$out/cctv_auth.o" "$src/cctv_auth.c"
done

echo "== x86-64, ASan + UBSan"
gcc "${warn[@]}" "${san[@]}" -O1 -I"$src" -o "$out/test_auth" "$here/test_auth.c" \
    "$src/cctv_auth.c" "$src/cctv_crypto.c"
"$out/test_auth" ${seed:+"$seed"}
python3 "$here/test_auth.py" "$out/test_auth" ${seed:+"$seed"}

arm=arm-linux-gnueabihf-gcc
qemu=(qemu-arm-static -L /usr/arm-linux-gnueabihf)
if command -v "$arm" >/dev/null && command -v qemu-arm-static >/dev/null &&
   echo 'int main(void) { return 0; }' |
       "$arm" -x c -fsanitize=address,undefined -o "$out/probe" - 2>/dev/null &&
   ASAN_OPTIONS=detect_leaks=0 "${qemu[@]}" "$out/probe" 2>/dev/null; then
    echo "== 32-bit ARM (cortex-a7) under qemu-arm-static, ASan + UBSan"
    "$arm" "${warn[@]}" "${san[@]}" -O2 -mcpu=cortex-a7 -I"$src" -o "$out/test_auth_arm" \
        "$here/test_auth.c" "$src/cctv_auth.c" "$src/cctv_crypto.c"
    printf '#!/bin/sh\nexec %s "%s" "$@"\n' "${qemu[*]}" "$out/test_auth_arm" > "$out/arm.sh"
    chmod +x "$out/arm.sh"
    export ASAN_OPTIONS=detect_leaks=0              # LeakSanitizer does not run under qemu
    "$out/arm.sh" ${seed:+"$seed"}
    python3 "$here/test_auth.py" "$out/arm.sh" ${seed:+"$seed"}
else
    echo "SKIP 32-bit ARM: needs arm-linux-gnueabihf-gcc with libasan, and qemu-arm-static"
fi
echo "cctv_auth: ALL TESTS PASSED"
