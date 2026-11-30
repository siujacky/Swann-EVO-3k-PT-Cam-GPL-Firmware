#!/bin/bash
# Build and run the gpio_min tests. Exits non-zero on any failure.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/gpio_min/run.sh
# 1. gpio_min.c alone must compile warning-free (-Wall -Wextra, several -O levels)
# 2. test_gpio_min.c + gpio_min.c under ASan/UBSan, built at -O0 and -O2, run against a
#    fake sysfs tree in /tmp (pread/pwrite/write wrapped for counting and fault injection)
# 3. kernfs_probe.c: the same file I/O against a real kernel sysfs attribute, in a private
#    user+net namespace (skipped where unprivileged user namespaces are unavailable)
# 4. test_gpio_min.c built for the camera's ABI (ARM, 32-bit long: onvifd's (long) times wrap
#    after 24.8 days; musl; UBSan traps) under qemu-arm-static, if zig (zig, python3 -m ziglang,
#    or from WSL the Windows python.exe -m ziglang) and qemu-arm-static are there; else SKIPPED
# onvifd_e2e.sh (separate, needs an ARM onvifd build) runs the module inside the real daemon.
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../.." && pwd)
out=$(mktemp -d /tmp/gpio_min_build.XXXXXX)
trap 'rm -rf "$out"' EXIT
fail=0
gcc --version | head -n 1

warn="-std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -Wshadow -Wstrict-prototypes -Wmissing-prototypes"
for o in -O0 -O2 -Os; do
    if gcc $warn $o -c "$src/gpio_min.c" -o "$out/gpio_min.o"; then
        echo "warning check $o: ok"
    else
        echo "warning check $o: FAIL"; fail=1
    fi
done

san="-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer -g"
wrap="-Wl,--wrap=pread,--wrap=pwrite,--wrap=write"
for o in -O0 -O2; do
    bin="$out/test_gpio_min$o"
    if ! gcc -std=c11 -D_GNU_SOURCE -U_FORTIFY_SOURCE -Wall -Wextra -Werror $o $san -I"$src" \
            -o "$bin" "$here/test_gpio_min.c" "$src/gpio_min.c" $wrap; then
        echo "test build $o: FAIL"; fail=1; continue
    fi
    echo "== test_gpio_min $o (ASan+UBSan)"
    if ASAN_OPTIONS=detect_leaks=1:abort_on_error=0:strict_string_checks=1 \
       UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1 "$bin"; then
        echo "test_gpio_min $o: PASS"
    else
        echo "test_gpio_min $o: FAIL"; fail=1
    fi
done

probe="$out/kernfs_probe"
if ! gcc -std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -O1 $san -I"$src" \
        -o "$probe" "$here/kernfs_probe.c" "$src/gpio_min.c"; then
    echo "kernfs_probe build: FAIL"; fail=1
elif ! command -v ip >/dev/null 2>&1 || ! unshare -rmn true 2>/dev/null; then
    echo "kernfs_probe: SKIPPED (needs ip and unshare -rmn)"
else
    echo "== kernfs_probe (real sysfs attribute, private user+net namespace)"
    if ASAN_OPTIONS=detect_leaks=1:abort_on_error=0 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1 \
       unshare -rmn sh -c 'ip link add gpiotest0 type dummy && mount -t sysfs none /sys &&
                           exec "$0" /sys/class/net/gpiotest0/netdev_group' "$probe"; then
        echo "kernfs_probe: PASS"
    else
        echo "kernfs_probe: FAIL"; fail=1
    fi
fi

zflags="-target arm-linux-musleabihf -mcpu=cortex_a7 -O1 -static -std=c11 -D_GNU_SOURCE -U_FORTIFY_SOURCE
        -Wall -Wextra -Werror -fsanitize=undefined -fsanitize-trap=undefined $wrap"
arm=$out/test_gpio_min_arm
cc_rc=                                                           # set once a compiler was found
if ! command -v qemu-arm-static >/dev/null 2>&1; then
    echo "camera ABI: SKIPPED (no qemu-arm-static)"
elif command -v zig >/dev/null 2>&1; then
    zig cc $zflags -I"$src" "$here/test_gpio_min.c" "$src/gpio_min.c" -o "$arm"; cc_rc=$?
elif python3 -m ziglang version >/dev/null 2>&1; then
    python3 -m ziglang cc $zflags -I"$src" "$here/test_gpio_min.c" "$src/gpio_min.c" -o "$arm"; cc_rc=$?
elif command -v python.exe >/dev/null 2>&1 && command -v wslpath >/dev/null 2>&1 &&
     python.exe -m ziglang version >/dev/null 2>&1; then          # WSL: Windows zig, Windows paths
    python.exe -m ziglang cc $zflags -I"$(wslpath -w "$src")" "$(wslpath -w "$here/test_gpio_min.c")" \
        "$(wslpath -w "$src/gpio_min.c")" -o "$(wslpath -w "$arm")"; cc_rc=$?
else
    echo "camera ABI: SKIPPED (no zig)"
fi
if [ -n "$cc_rc" ] && [ "$cc_rc" != 0 ]; then
    echo "camera ABI build: FAIL"; fail=1
elif [ -n "$cc_rc" ]; then
    chmod +x "$arm"                                              # written over 9p: no x bit
    echo "== test_gpio_min, camera ABI (arm-linux-musleabihf, 32-bit long, UBSan traps) under qemu-arm-static"
    if qemu-arm-static "$arm"; then
        echo "test_gpio_min arm: PASS"
    else
        echo "test_gpio_min arm: FAIL"; fail=1
    fi
fi

if [ "$fail" = 0 ]; then echo "run.sh: ALL PASSED"; else echo "run.sh: FAILED"; fi
exit "$fail"
