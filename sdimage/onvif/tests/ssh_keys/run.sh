#!/usr/bin/env bash
# onvifd's SSH public-key rules (ssh_key_parse / ssh_keys_list, the code behind POST /api/ssh add_key,
# the listing and the backup restore), checked natively under ASan + UBSan against OpenSSH:
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ssh_keys/run.sh [seed] [rounds]
# harness.c compiles the real onvifd.c (main renamed); fuzz_sshkeys.py feeds it valid keys of every
# type plus a few thousand mutations and compares every accepted line with ssh-keygen -lf.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
src="$(cd "$here/../.." && pwd)"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
export ASAN_OPTIONS=detect_leaks=0:abort_on_error=0:strict_string_checks=1
export UBSAN_OPTIONS=print_stacktrace=1
gcc -std=gnu11 -D_GNU_SOURCE -Wall -Wextra -Wno-unused-function -Wno-unused-parameter -Wno-format-truncation \
    -Wno-stringop-truncation -g -O1 \
    -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=all -I"$src" \
    -o "$out/harness" "$here/harness.c" "$src/cctv_crypto.c" "$src/cctv_auth.c" "$src/dhcpd_min.c" \
    "$src/dnscap_min.c" "$src/mdns_min.c" "$src/wpactl_min.c" "$src/gpio_min.c" -lm
python3 -I "$here/fuzz_sshkeys.py" "$out/harness" "$out/work" "${1:-}" "${2:-40}"
echo "ssh_keys: ALL TESTS PASSED"
