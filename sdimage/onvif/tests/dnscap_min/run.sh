#!/bin/bash
# dnscap_min tests. From Windows:
#     wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/dnscap_min/run.sh
#  1. dnscap_min.c compiled alone, gcc -Wall -Wextra -Werror at -O0 / -O2 / -Os
#  2. C self-test (ASan + UBSan): golden replies, 1M-input differential fuzz of the
#     parser on exact-size buffers, socket API (drain, per-call cap, 20000-datagram fuzz)
#  3. Python wire tests against the ASan build: named cases + 30000-datagram fuzz
#  4. glibc stub resolver (getent / getaddrinfo) in a private user + net namespace
# Exits non-zero on any failure. DNSCAP_SEED=<n> repeats a run's random inputs.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$(cd "$HERE/../.." && pwd)
BUILD=$(mktemp -d /tmp/dnscap_min.XXXXXX)
trap 'rm -rf "$BUILD"' EXIT
SEED=${DNSCAP_SEED:-$(od -An -N4 -tu4 /dev/urandom | tr -d ' ')}
export ASAN_OPTIONS=detect_leaks=1:halt_on_error=1
export UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1
status=0
step() { echo; echo "== $*"; }

step "compile dnscap_min.c alone (gcc -std=c11 -Wall -Wextra -Werror)"
for opt in -O0 -O2 -Os; do
    gcc -std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror $opt -c "$SRC/dnscap_min.c" \
        -o "$BUILD/dnscap_min.o" || { echo "  FAIL  compile $opt"; exit 1; }
    echo "  ok    $opt"
done

step "build test_dnscap (-fsanitize=address,undefined)"
gcc -std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -g -O1 -fsanitize=address,undefined \
    -fno-omit-frame-pointer -fno-sanitize-recover=all "$HERE/test_dnscap.c" \
    -o "$BUILD/test_dnscap" || { echo "  FAIL  build"; exit 1; }
echo "  ok"

step "C self-test (seed $SEED)"
"$BUILD/test_dnscap" selftest "$SEED" || status=1

step "Python wire tests (seed $SEED)"
python3 "$HERE/test_dnscap.py" "$BUILD/test_dnscap" "$SEED" || status=1

step "glibc resolver interop (unshare -rnm: own loopback, port 53)"
if command -v unshare >/dev/null && command -v ip >/dev/null && unshare -rnm true 2>/dev/null; then
    unshare -rnm bash "$HERE/glibc_ns.sh" "$BUILD/test_dnscap" "$BUILD" || status=1
else
    echo "  skip  unprivileged user namespaces not available"
fi

echo
if [ $status -eq 0 ]; then echo "dnscap_min: ALL TESTS PASSED"; else echo "dnscap_min: TESTS FAILED"; fi
exit $status
