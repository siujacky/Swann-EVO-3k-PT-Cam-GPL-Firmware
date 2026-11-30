#!/bin/bash
# mdns_min tests. Exits non-zero on any failure.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/mdns_min/run.sh
#  1. mdns_min.c compiles warning-free (-Wall -Wextra -Wpedantic -Wshadow, -O2 and -Os)
#  2. fuzz_core (ASan/UBSan): unit checks of the parser + 400000 in-process fuzz datagrams
#  3. test_mdns.py with the ASan/UBSan harness in test mode: end-to-end tests over UDP
#     and 24000 fuzz datagrams, each compared with a model of the module
#  4. normal mode (multicast, interface binding) on dummy interfaces, also with
#     IP_MULTICAST_IF / SO_BINDTODEVICE made to fail (the harness wraps setsockopt)
#  5. the harness built for armhf under qemu-arm-static, where IP_MULTICAST_IF really
#     fails as in tests/integration (skipped without arm-linux-gnueabihf-gcc + qemu)
# 3-5 run in private network namespaces (unshare -rn): nothing reaches the real
# network, and loopback is plain - under WSL "mirrored" networking 127.0.0.1 UDP is
# routed through the Windows host, asynchronously and out of order.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
warn="-std=c11 -D_GNU_SOURCE -Wall -Wextra -Wpedantic -Wshadow -Werror"
san="-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer -g -O1"
export ASAN_OPTIONS=detect_leaks=1:detect_stack_use_after_return=1:strict_string_checks=1
export UBSAN_OPTIONS=print_stacktrace=1

echo "== compile mdns_min.c (-O2, -Os)"
gcc $warn -O2 -c "$src/mdns_min.c" -o "$work/o2.o"
gcc $warn -Os -c "$src/mdns_min.c" -o "$work/os.o"
echo "== build tests with ASan/UBSan"
gcc $warn $san -I"$src" "$here/harness.c" "$src/mdns_min.c" -Wl,--wrap=setsockopt -o "$work/harness"
gcc $warn $san "$here/fuzz_core.c" -o "$work/fuzz_core"
echo "== core: unit checks + in-process fuzz"
"$work/fuzz_core" 400000
if unshare -rn true 2>/dev/null; then
    echo "== test mode: end-to-end tests + UDP fuzz (private network namespace)"
    unshare -rn sh -c 'ip link set lo up && exec python3 "$0" "$1" 24000' "$here/test_mdns.py" "$work/harness"
    echo "== normal mode: dummy interfaces (private network namespace)"
    unshare -rn python3 "$here/test_mdns.py" --netns "$work/harness"
    if command -v arm-linux-gnueabihf-gcc >/dev/null && command -v qemu-arm-static >/dev/null; then
        echo "== normal mode under qemu-arm: armhf harness, no IP_MULTICAST_IF (private network namespace)"
        arm-linux-gnueabihf-gcc $warn $san -I"$src" "$here/harness.c" "$src/mdns_min.c" \
            -Wl,--wrap=setsockopt -o "$work/harness_armhf"
        unshare -rn python3 "$here/test_mdns.py" --netns-qemu "$work/harness_armhf"
    else
        echo "SKIP qemu-arm: needs arm-linux-gnueabihf-gcc and qemu-arm-static"
    fi
else
    echo "== test mode: end-to-end tests + UDP fuzz (no unshare: current namespace)"
    python3 "$here/test_mdns.py" "$work/harness" 24000
    echo "SKIP normal mode: no unprivileged user/network namespaces here"
fi
echo "== mdns_min: all tests passed"
