#!/bin/bash
# SPDX-License-Identifier: MIT
# Offline tests of the cctv-sd C runtime (sdimage/libs/lib/*), in WSL. No root, no camera, no
# network: programs run under qemu-arm-static, chrooted into copies of the STOCK rootfs/app/data
# images (dump/sd/*.bin), in private user/mount/net/pid namespaces (unshare -rmnpfu: the network
# namespace has only its own loopback, so nothing can reach the LAN).
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/libs/tests/run_tests.sh [--keep]
# Needs the toolchain of build_libs.sh ($LIBS_WORK, default ~/cctv-libs) to compile the test programs.
#  A  static ABI of the set: exports (superset of stock), data-object sizes, symbol versions,
#     soname/NEEDED/flags; EVERY code region (each local and global function of the unstripped
#     build, symbols/*.syms, and the code between them) identical to stock code - instructions,
#     branch targets and literals resolved - or listed in tests/code_allowlist.txt with its exact
#     bytes; unwind tables, RW segment, .rodata (tests/code_compare.py); mutants must be detected
#  B  FILE layout: the offsets the app's inlined getc() uses = the new headers' offsets
#  C  import resolution (model of uClibc's ld.so) for every stock uClibc program and the shim
#  D  runtime, stock set vs new set: libc_abi_test (incl. the differing syscall wrappers, malloc,
#     regex, cancellation, pthread_exit), libgcc_test, unwind_test (-fexceptions frames), the vendor
#     busybox, wpa_supplicant, iwconfig, fw_printenv, enable_sensor, the vendor app (LD_BIND_NOW=1,
#     LD_PRELOAD=bindlocal.so: binding of every import at run time, syscalls up to where it stops
#     without hardware, its log); coverage: every allow-listed region runs (qemu -d exec)
#  E  shim: shim_test and the vendor app with the stock libstdc++ vs the shim
#  G  the step 2 #4 proposal (runtime in the app partition): the flash-order combinations
#  H  INTEGRATION.md section 6 read as plain text: no tables/escapes; every sh block parses with the
#     image's BusyBox; the marked checks find their bad lines in samples (and nothing in clean ones)
#  F  (--images) the integrator's images built with the diffs
#  negative controls everywhere: broken variants must FAIL the same checks
set -u
HERE=/mnt/c/cctv-1/sdimage/libs
LIB=${LIBS_LIBDIR:-$HERE/lib}
SY=$HERE/symbols                  # symbol files of the build in lib/ (build_libs.sh)
ALLOW=$HERE/tests/code_allowlist.txt
W=${LIBS_WORK:-$HOME/cctv-libs}
CROSS="$W/out/host/bin/arm-buildroot-linux-uclibcgnueabihf-"
STOCK_IMG=/mnt/c/cctv-1/dump/sd
BINDLOCAL=/mnt/c/cctv-1/sdimage/onvif/build/bindlocal.so
export READELF=readelf OBJDUMP=arm-linux-gnueabihf-objdump
KEEP=0; IMAGES=()
while [ $# -gt 0 ]; do
  case $1 in
    --keep) KEEP=1; shift ;;
    --images) IMAGES=("$2" "$3" "$4"); shift 4 ;;     # rootfs.sq app.sq data.sq built with the diffs
    *) echo "usage: run_tests.sh [--keep] [--images ROOTFS.sq APP.sq DATA.sq]"; exit 2 ;;
  esac
done
[ -x "${CROSS}gcc" ] || { echo "no toolchain at ${CROSS}gcc (run build_libs.sh first)"; exit 2; }
for f in ld-uClibc-1.0.48.so libuClibc-1.0.48.so libgcc_s.so.1 libstdc++.so.6; do
  [ -f "$LIB/$f" ] || { echo "missing $LIB/$f (run build_libs.sh first)"; exit 2; }
done
T=$(mktemp -d "$HOME/libs_test.XXXXXX")    # not under /tmp: the namespaces mount over /tmp
cleanup() { [ "$KEEP" = 1 ] && { echo "(kept $T)"; return; }; chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT
NPASS=0; NFAIL=0; FAILS=()
pass() { NPASS=$((NPASS + 1)); echo "PASS: $*"; }
fail() { NFAIL=$((NFAIL + 1)); FAILS+=("$*"); echo "FAIL: $*"; }
check() { local name=$1; shift; if "$@" > "$T/check.log" 2>&1; then pass "$name"; else fail "$name"; sed 's/^/      /' "$T/check.log" | tail -n 25; fi; }
# expect_fail NAME CMD...: a negative control passes when the command FAILS
expect_fail() { local name=$1; shift; if "$@" > "$T/check.log" 2>&1; then fail "$name (the broken variant was not detected)"; sed 's/^/      /' "$T/check.log" | tail -n 10; else pass "$name"; sed 's/^/      /' "$T/check.log" | grep -m 3 -E 'FAIL|differs:|differ$|resolve|rc=' ; fi; }
# (memory-capped: a runaway test helper must not take the WSL VM down; qemu itself needs 4 GiB of
# address space and runs without the cap)
py() { ( ulimit -v 3000000; python3 -I "$HERE/tests/$@" ); }

echo "== stock images"
mkdir -p "$T/stock"
for p in rootfs app data; do
  unsquashfs -q -no-xattrs -d "$T/stock/$p" "$STOCK_IMG/$p.bin" >/dev/null || { echo "cannot unpack $p.bin"; exit 2; }
done
S=$T/stock
SL=$S/rootfs/lib
APP=$S/app/swann_2505ac

echo "== test programs (toolchain $("${CROSS}gcc" -dumpversion), test-only, not shipped)"
TB=$T/bin; mkdir -p "$TB"
# -funwind-tables like the vendor app (pr0/pr1 unwind entries): cancellation then unwinds through
# the test's own frames with libgcc_s (incl. VFP register pops), as it would through the app's
ABICC=(-O2 -funwind-tables -Wall -Wno-format-truncation -Wno-infinite-recursion)
"${CROSS}gcc" "${ABICC[@]}" -o "$TB/libc_abi_test" "$HERE/tests/libc_abi_test.c" -lm -lcrypt -lpthread -ldl -lrt 2> "$T/cc.log" \
  || { cat "$T/cc.log"; exit 2; }
"${CROSS}gcc" -O2 -Wall -o "$TB/libgcc_test" "$HERE/tests/libgcc_test.c" -ldl || exit 2
# C frames with -fexceptions: cleanups through GCC's C personality routine (LSDA) during forced unwinding
"${CROSS}gcc" -O2 -Wall -Wno-infinite-recursion -fexceptions -funwind-tables -o "$TB/unwind_test" "$HERE/tests/unwind_test.c" -lpthread || exit 2
"${CROSS}gcc" -O2 -Wall -shared -fPIC -fvisibility=hidden -o "$TB/resolve_probe.so" "$HERE/tests/resolve_probe.c" -ldl \
  || exit 2
# like the vendor app: exceptions on (its new[] overflow check calls __cxa_throw_bad_array_new_length),
# no sized deallocation (GCC 12 would import operator delete[](void*, size_t), CXXABI_1.3.9)
"${CROSS}g++" -O2 -Wall -fno-sized-deallocation -fno-rtti -o "$TB/shim_test" "$HERE/tests/shim_test.cpp" || exit 2
# negative control: libc_abi_test built against a FILE structure with one extra field in front of
# the buffer pointers (what a uClibc with a different stdio configuration would look like)
mkdir -p "$T/inc/bits"
SYSROOT=$("${CROSS}gcc" -print-sysroot)
sed 's/^\tunsigned short __modeflags;$/\tunsigned short __modeflags; int __negative_control_shift;/' \
  "$SYSROOT/usr/include/bits/uClibc_stdio.h" > "$T/inc/bits/uClibc_stdio.h"
grep -q __negative_control_shift "$T/inc/bits/uClibc_stdio.h" || { echo "cannot make the shifted FILE header"; exit 2; }
"${CROSS}gcc" "${ABICC[@]}" -I"$T/inc" -o "$TB/libc_abi_test.shifted" "$HERE/tests/libc_abi_test.c" -lm -lcrypt -lpthread -ldl 2>/dev/null || exit 2
# the C++ test must import exactly what the vendor app imports from libstdc++ (same names + versions)
imp() { readelf -W --dyn-syms "$1" | awk '$7=="UND" && $8 ~ /@(GLIBCXX|CXXABI)/ {sub(/ \(.*/, "", $8); print $8}' | sort; }
check "shim_test imports the same 6 libstdc++ symbols/versions as the vendor app" diff <(imp "$APP") <(imp "$TB/shim_test")

echo "== broken shim / libc variants (negative controls)"
V=$T/variants; mkdir -p "$V"
shimcc() { "${CROSS}gcc" -O2 -fPIC -shared -nostdlib -fno-stack-protector -fno-unwind-tables -fno-asynchronous-unwind-tables \
             -Wl,-soname,libstdc++.so.6 "$@" -lc; }
sed '/^EXPORT int __aeabi_atexit/,/^}/d' "$HERE/stdcxx-shim/stdcxx_shim.c" > "$V/noatexit.c"
sed '/^CXXABI_ARM_1.3.3 {$/,/^};$/d' "$HERE/stdcxx-shim/stdcxx_shim.map" > "$V/noatexit.map"
shimcc -Wl,--version-script="$V/noatexit.map" -o "$V/shim-noatexit.so" "$V/noatexit.c" || exit 2
# only libstdc++ defines operator new[]: without it the loader must refuse to start the program
sed '/^EXPORT void \*_Znaj(size_t size)$/,/^}$/d' "$HERE/stdcxx-shim/stdcxx_shim.c" > "$V/noznaj.c"
grep -v '^    _Znaj;$' "$HERE/stdcxx-shim/stdcxx_shim.map" > "$V/noznaj.map"
if grep -qx '    _Znaj;' "$V/noznaj.map" || grep -q '^EXPORT void \*_Znaj' "$V/noznaj.c"; then echo "cannot make the shim without _Znaj"; exit 2; fi
shimcc -Wl,--version-script="$V/noznaj.map" -o "$V/shim-noznaj.so" "$V/noznaj.c" || exit 2
sed 's/return __cxa_atexit(destructor, object, dso_handle);/return __cxa_atexit((void (*)(void *))object, (void *)destructor, dso_handle);/' \
  "$HERE/stdcxx-shim/stdcxx_shim.c" > "$V/swapped.c"
grep -q '(void (\*)(void \*))object' "$V/swapped.c" || { echo "cannot make the swapped shim"; exit 2; }
shimcc -Wl,--version-script="$HERE/stdcxx-shim/stdcxx_shim.map" -o "$V/shim-swapped.so" "$V/swapped.c" || exit 2
shimcc -o "$V/shim-noversion.so" "$HERE/stdcxx-shim/stdcxx_shim.c" || exit 2
# a libc copy whose export "__fgetc_unlocked" (used by the app's inlined getc) is renamed in .dynstr
mkdir -p "$V/badlibc"
python3 -I - "$LIB/libuClibc-1.0.48.so" "$V/badlibc/libuClibc-1.0.48.so" <<'EOF' || exit 2
import sys
d = open(sys.argv[1], "rb").read()
a, b = b"\0__fgetc_unlocked\0", b"\0__fgetc_unlockeX\0"
assert d.count(a) == 1, d.count(a)
open(sys.argv[2], "wb").write(d.replace(a, b))
EOF
cp "$LIB/ld-uClibc-1.0.48.so" "$LIB/libgcc_s.so.1" "$V/badlibc/"
# run-time negative controls, as in the review (M1b, M3): a libc whose malloc_init_state (inlined in
# __malloc_consolidate) leaves the last of the 96 bins uninitialised (the loop bound "add r2, r0,
# #812" becomes #804), and a libgcc_s whose unwind_phase2_forced returns _URC_FAILURE at once
patchw() {   # file region-start-hex region-size old-word new-word [old2 new2]: patch the first match in the region
  python3 -I - "$@" <<'EOF'
import struct, sys
f, start, size = sys.argv[1], int(sys.argv[2], 16), int(sys.argv[3])
pairs = [(int(a, 16), int(b, 16)) for a, b in zip(sys.argv[4::2], sys.argv[5::2])]
d = bytearray(open(f, "rb").read())
if pairs[0][0] == 0:                       # replace the first words of the region
    for k, (_, new) in enumerate(pairs):
        struct.pack_into("<I", d, start + 4 * k, new)
else:
    hits = [a for a in range(start, start + size, 4) if struct.unpack_from("<I", d, a)[0] == pairs[0][0]]
    assert len(hits) == 1, hits
    struct.pack_into("<I", d, hits[0], pairs[0][1])
open(f, "wb").write(d)
EOF
}
symaddr() { awk -v n="$2" '$1=="F" && $5==n {print $2, $3; exit}' "$SY/$1.syms"; }
mkdir -p "$V/m1b" "$V/m3"
cp "$LIB/ld-uClibc-1.0.48.so" "$LIB/libuClibc-1.0.48.so" "$LIB/libgcc_s.so.1" "$V/m1b/"
cp "$LIB/ld-uClibc-1.0.48.so" "$LIB/libuClibc-1.0.48.so" "$LIB/libgcc_s.so.1" "$V/m3/"
patchw "$V/m1b/libuClibc-1.0.48.so" $(symaddr libuClibc-1.0.48.so __malloc_consolidate) e2802fcb e2802fc9 || { echo "cannot make M1b"; exit 2; }
patchw "$V/m3/libgcc_s.so.1" $(symaddr libgcc_s.so.1 unwind_phase2_forced) 0 e3a00009 0 e12fff1e || { echo "cannot make M3"; exit 2; }

# ---------------------------------------------------------------------------------------------
echo; echo "== A. static ABI: stock /lib vs sdimage/libs/lib"
check "exports, object sizes, versions, soname/NEEDED/flags (libc, ld.so, libgcc_s)" py abi_compare.py sets "$SL" "$LIB"
expect_fail "negative: a libc missing one export is rejected" py abi_compare.py sets "$SL" "$V/badlibc"
# every code region (all local and global functions of the unstripped build, and code between them):
# identical to stock code (instructions; branch targets and literal-pool words resolved to the same
# places), or listed in tests/code_allowlist.txt with exactly its bytes; plus unwind tables, the RW
# segment (data, GOT, dynamic section, relocations) and .rodata
for l in ld-uClibc-1.0.48.so libuClibc-1.0.48.so libgcc_s.so.1; do
  if [ -z "${LIBS_LIBDIR:-}" ]; then
    check "symbols/$l.syms was made from lib/$l (sha256)" grep -qx "sha256 $(sha256sum < "$LIB/$l" | cut -d' ' -f1)" "$SY/$l.syms"
  fi
  py code_compare.py compare "$SL/$l" "$LIB/$l" "$SY/$l.syms" --allow "$ALLOW" --lib "$l" --quiet > "$T/code-$l.txt" 2>&1
  echo $? > "$T/code-$l.rc"
  sed 's/^/   /' "$T/code-$l.txt" | grep -v '^ *differs: .*allowed:' | head -n 16
  check "$l: every code region identical to stock or allow-listed with its exact bytes; unwind tables, RW segment, .rodata" \
    bash -c "grep -E 'FAIL|NOT IN|ALLOW-LISTED WITH' '$T/code-$l.txt'; [ \"\$(cat '$T/code-$l.rc')\" = 0 ]"
done
# negative controls: one deliberate change of each kind; the comparison must fail on every copy
for spec in libuClibc-1.0.48.so:imm,literal,branch,unwind,data,rodata,allowed libgcc_s.so.1:imm,literal,branch,unwind,rodata,allowed \
            ld-uClibc-1.0.48.so:imm,branch,data; do
  l=${spec%%:*}
  for k in $(echo "${spec#*:}" | tr , ' '); do
    if ! py mutate.py "$k" "$LIB/$l" "$SY/$l.syms" "$ALLOW" "$V/mut-$k-$l" > "$V/mut-$k-$l.txt" 2>&1; then
      fail "negative control '$k' for $l could not be made: $(tail -n 1 "$V/mut-$k-$l.txt")"
      continue
    fi
    expect_fail "negative: $l with a changed $k is detected ($(cut -c1-80 "$V/mut-$k-$l.txt" | head -n 1))" \
      py code_compare.py compare "$SL/$l" "$V/mut-$k-$l" "$SY/$l.syms" --allow "$ALLOW" --lib "$l" --quiet
  done
done
expect_fail "negative: M1b (malloc_init_state bound, inside an allow-listed region) is detected statically" \
  py code_compare.py compare "$SL/libuClibc-1.0.48.so" "$V/m1b/libuClibc-1.0.48.so" "$SY/libuClibc-1.0.48.so.syms" --allow "$ALLOW" --lib libuClibc-1.0.48.so --quiet
expect_fail "negative: M3 (unwind_phase2_forced returns at once, allow-listed region) is detected statically" \
  py code_compare.py compare "$SL/libgcc_s.so.1" "$V/m3/libgcc_s.so.1" "$SY/libgcc_s.so.1.syms" --allow "$ALLOW" --lib libgcc_s.so.1 --quiet

echo; echo "== B. FILE layout"
APP_DISASM_CACHE=$T/app.dis; export APP_DISASM_CACHE
check "the app's inlined getc() sites" py file_layout.py app-offsets "$APP"
# the layout line is compile-time output of the test program (new headers); run it once (stock set)
LAYOUT=""   # filled in D

# ---------------------------------------------------------------------------------------------
# test roots: the stock rootfs with the app partition at /mnt/app and the data partition at /mnt/data
mkroot() {   # name libset(stock|new|<dir>) stdcxx(stock|shim|<file>)
  local R=$T/roots/$1
  mkdir -p "$T/roots"
  cp -a "$S/rootfs" "$R"
  rm -f "$R"/lib/libstdc++.so*           # as build.sh: the C++ runtime lives in the app partition
  mkdir -p "$R/mnt/app/lib" "$R/mnt/data" "$R/usr/libexec" "$R/opt/test"
  cp -a "$S/app/swann_2505ac" "$S/app/enable_sensor" "$R/mnt/app/"
  cp -a "$S/data/." "$R/mnt/data/"
  case $3 in
    stock) cp -a "$S/rootfs/lib/libstdc++.so.6.0.30" "$R/mnt/app/lib/"; ln -s libstdc++.so.6.0.30 "$R/mnt/app/lib/libstdc++.so.6" ;;
    shim)  install -m 755 "$LIB/libstdc++.so.6" "$R/mnt/app/lib/libstdc++.so.6" ;;
    *)     install -m 755 "$3" "$R/mnt/app/lib/libstdc++.so.6" ;;
  esac
  local src=$LIB; [ "$2" = stock ] && src=""; [ -d "$2" ] && src=$2
  if [ -n "$src" ]; then
    for f in ld-uClibc-1.0.48.so libuClibc-1.0.48.so libgcc_s.so.1; do install -m 755 "$src/$f" "$R/lib/$f"; done
  fi
  [ -f "$BINDLOCAL" ] && install -m 755 "$BINDLOCAL" "$R/lib/bindlocal.so"
  cp /usr/bin/qemu-arm-static "$R/usr/libexec/"
  # exec() of an ARM program needs a binfmt_misc handler, which WSL does not have (registering one
  # needs root): the vendor busybox (/bin/sh and every applet link point to it) becomes a
  # "#!qemu-arm-static" script, so popen()/system() in the programs under test work as on the
  # camera. The tests start the real binary as /bin/busybox.arm.
  mv "$R/bin/busybox" "$R/bin/busybox.arm"
  printf '#!/usr/libexec/qemu-arm-static /bin/busybox.arm\n' > "$R/bin/busybox"; chmod 755 "$R/bin/busybox"
  cp "$TB"/* "$R/opt/test/"
  printf 'cctv-libs test input line 1\nline 2 with UTF-8: caf\xc3\xa9\n' > "$R/opt/test/input.txt"
  # a synthetic U-Boot environment for fw_printenv (made up here; nothing from the camera): /dev/mtd1
  # is a regular file in the test root (fw_env.config names /dev/mtd1, 64 KiB, offset 0)
  python3 -I - "$R/opt/test/env.bin" <<'EOF'
import sys, zlib
data = b"bootdelay=1\0baudrate=115200\0wlan_mac=02:00:00:00:00:01\0test_var=cctv-libs\0\0"
data = data + b"\0" * (0x10000 - 4 - len(data))
open(sys.argv[1], "wb").write(zlib.crc32(data).to_bytes(4, "little") + data)
EOF
}
cat > "$T/ns.sh" <<'EOF'
#!/bin/bash
# ns.sh ROOT OUTBASE TIMEOUT TRACE STDIN WORKDIR ENV... -- PROG ARGS...   (runs as root of a fresh
# user namespace; private mount/net/pid/IPC namespaces; the network namespace has only "lo")
# TRACE: 0, 1 (qemu -strace), or cov:RANGES (qemu -d exec -dfilter RANGES: the coverage run)
R=$1 OB=$2 TMO=$3 TR=$4 IN=$5 WD=$6; shift 6
ENVV=(); while [ "$1" != -- ]; do ENVV+=("$1"); shift; done; shift
ip link set lo up 2>/dev/null
mount -t tmpfs -o mode=1777 none "$R/tmp"
mount -t tmpfs -o mode=755 none "$R/var"; mkdir -p "$R/var/run" "$R/var/log" "$R/var/lock"
# the config partition: empty for every run (the app creates reg.dat/status.dat there)
mkdir -p "$R/mnt/config"; mount -t tmpfs -o mode=755 none "$R/mnt/config"
mount -t tmpfs -o mode=755 none "$R/dev"
for n in null zero random urandom tty; do touch "$R/dev/$n"; mount --bind "/dev/$n" "$R/dev/$n"; done
cp "$R/opt/test/env.bin" "$R/dev/mtd1"
mount -t proc proc "$R/proc"
QA=(); [ "$TR" = 1 ] && QA=(-d strace -D /tmp/qemu-strace.log)
case $TR in cov:*) QA=(-d exec -dfilter "${TR#cov:}" -D /tmp/qemu-exec.log) ;; esac
[ "$IN" = - ] && IN=/dev/null
# the guest's environment goes in through qemu's -E: the host tools in between (timeout, unshare)
# must not see it (a host LD_PRELOAD=/lib/bindlocal.so would only produce warnings)
QE=(); for e in "${ENVV[@]}"; do QE+=(-E "$e"); done
/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/timeout -s KILL "$TMO" /usr/bin/unshare --root="$R" --wd="$WD" \
  /usr/libexec/qemu-arm-static "${QE[@]}" "${QA[@]}" "$@" < "$IN" > "$OB.out" 2> "$OB.err"
echo $? > "$OB.rc"
# the trace up to shortly after the first SIGSEGV (the app then spins in its own handler)
[ "$TR" = 1 ] && awk '/--- SIGSEGV/ {n++} n < 3' "$R/tmp/qemu-strace.log" > "$OB.trace" 2>/dev/null
mkdir -p "$OB.tmp"; cp -a "$R/tmp/." "$OB.tmp/" 2>/dev/null; rm -f "$OB.tmp/qemu-strace.log"
exit 0
EOF
run() {   # root outbase timeout trace stdin workdir env... -- prog args...
  unshare -rmnpfui --mount-proc bash "$T/ns.sh" "$@"
}
BASEENV=(PATH=/bin:/sbin:/usr/bin:/usr/sbin HOME=/root LD_BIND_NOW=1)
echo; echo "== test roots"
mkroot stock stock stock          # what runs on the camera today (stock runtime, stock libstdc++)
mkroot new new stock              # Step 2 #9: the new libc/ld.so/libgcc_s
mkroot shim stock shim            # Step 2 #8: the libstdc++ shim
mkroot both new shim              # both
mkroot badlibc "$V/badlibc" stock
mkroot m1b "$V/m1b" stock
mkroot m3 "$V/m3" stock
mkroot noatexit stock "$V/shim-noatexit.so"
mkroot noznaj stock "$V/shim-noznaj.so"
mkroot swapped stock "$V/shim-swapped.so"
mkroot noversion stock "$V/shim-noversion.so"
echo "   roots: $(ls "$T/roots" | tr '\n' ' ')"
O=$T/out; mkdir -p "$O"

echo; echo "== C. import resolution (uClibc ld.so model: search order, first definition wins)"
PROGS="/mnt/app/swann_2505ac /mnt/app/enable_sensor /bin/wpa_supplicant /bin/iwconfig /bin/fw_printenv /bin/busybox.arm"
PRE=(); [ -f "$BINDLOCAL" ] && PRE=(--preload /lib/bindlocal.so)
for r in stock new shim both; do
  check "every import binds ($r)" py abi_compare.py resolve "$T/roots/$r" $PROGS --libpath /mnt/app/lib "${PRE[@]}" --providers "$O/prov-$r.txt"
done
check "every import binds to the same library as with the stock set (new)" diff -u "$O/prov-stock.txt" "$O/prov-new.txt"
# with the shim, the stock libstdc++'s own ~180 imports disappear by design, and libgcc_s's three
# weak references to libstdc++'s EH helpers stay unresolved (checked below); all others must match
EHX='libgcc_s.so.1:(__cxa_begin_cleanup|__cxa_call_unexpected|__cxa_type_match) '
nolib() { grep -v ' libstdc++.so.6:' "$1" | grep -vE " $EHX"; }
for r in shim both; do
  check "every import of the programs binds to the same library as with the stock set ($r)" \
    diff -u <(nolib "$O/prov-stock.txt") <(nolib "$O/prov-$r.txt")
  check "with the shim only libgcc_s's 3 weak EH-helper references are unbound ($r)" \
    bash -c "[ \"\$(grep -cE ' $EHX\(none\)\$' '$O/prov-$r.txt')\" = 3 ] && [ \"\$(grep -cE ' $EHX'libstdc '$O/prov-stock.txt')\" = 3 ]"
done
readelf -W --dyn-syms "$SL/libgcc_s.so.1" | awk '$7=="UND" && $8 ~ /^__cxa_(begin_cleanup|call_unexpected|type_match)$/ {print $5}' > "$T/ehbind"
check "libgcc_s's references to __cxa_begin_cleanup/__cxa_type_match/__cxa_call_unexpected are weak" \
  bash -c "[ \"\$(grep -cx WEAK '$T/ehbind')\" = 3 ]"
# libgcc's pr0/pr1 call those helpers only for EH descriptors: the app's tables must have none
check "app unwind tables: pr0/pr1 entries only, no descriptors, no other personality routine" py exidx_check.py "$APP"
expect_fail "negative: a binary with C++ landing pads (stock libstdc++, __gxx_personality_v0) is flagged" py exidx_check.py "$SL/libstdc++.so.6.0.30"
check "shim: exports exactly the app's libstdc++ imports, versions, NEEDED libc.so.0 only" \
  py abi_compare.py shim "$LIB/libstdc++.so.6" "$APP" "$SL/libstdc++.so.6.0.30"
expect_fail "negative: shim without __aeabi_atexit is rejected" py abi_compare.py shim "$V/shim-noatexit.so" "$APP" "$SL/libstdc++.so.6.0.30"
expect_fail "negative: shim without version nodes is rejected" py abi_compare.py shim "$V/shim-noversion.so" "$APP" "$SL/libstdc++.so.6.0.30"
expect_fail "negative: libc missing __fgetc_unlocked: the app does not resolve" \
  py abi_compare.py resolve "$T/roots/badlibc" /mnt/app/swann_2505ac --libpath /mnt/app/lib

# ---------------------------------------------------------------------------------------------
echo; echo "== D. runtime: stock set vs new set (qemu-arm, LD_BIND_NOW=1)"
same() {   # name fileA fileB  (copied first: they may be process substitutions)
  cat "$2" > "$T/same.a"; cat "$3" > "$T/same.b"
  if cmp -s "$T/same.a" "$T/same.b"; then pass "$1"; else fail "$1"; diff -u "$T/same.a" "$T/same.b" | head -n 30 | sed 's/^/      /'; fi
}
MAPSENV=(CCTV_MAPS=/tmp/maps.txt)          # the programs copy /proc/self/maps there (for the coverage run)
for r in stock new m1b m3; do
  run "$T/roots/$r" "$O/abi-$r" 120 0 "$T/roots/$r/opt/test/input.txt" /tmp "${BASEENV[@]}" "${MAPSENV[@]}" -- /opt/test/libc_abi_test /tmp
done
run "$T/roots/new" "$O/abi-shifted" 120 0 "$T/roots/new/opt/test/input.txt" /tmp "${BASEENV[@]}" -- /opt/test/libc_abi_test.shifted /tmp
echo "   libc_abi_test: $(wc -l < "$O/abi-stock.out") lines, rc $(cat "$O/abi-stock.rc") (stock) / $(cat "$O/abi-new.rc") (new)"
check "libc_abi_test completes with the stock set" grep -qx "main: done" "$O/abi-stock.out"
same "libc_abi_test: identical output and status, stock vs new set" "$O/abi-stock.out" "$O/abi-new.out"
same "libc_abi_test: identical stderr, stock vs new set" "$O/abi-stock.err" "$O/abi-new.err"
check "libc_abi_test: the 7 differing syscall wrappers ran single-threaded (wrap1) and with threads (wrapN)" \
  bash -c "for t in wrap1 wrapN; do for f in select pselect sendto_recvfrom lseek64 mq; do grep -q \"^\${t}_\$f: \" '$O/abi-new.out' || { echo \"no \${t}_\$f\"; exit 1; }; done; done; ! grep -q '^wrap.*errno 38' '$O/abi-new.out'"
check "libc_abi_test: malloc (fastbins consolidated, largest bin, mmap threshold, realloc, stress): all contents ok" \
  bash -c "[ \"\$(grep -c '^malloc: .* ok' '$O/abi-new.out')\" -ge 5 ] && grep -q 'bytes in fastbins [1-9][0-9]*, after freeing 200 KiB 0;' '$O/abi-new.out' && ! grep -q '^malloc: .*BAD' '$O/abi-new.out'"
check "libc_abi_test: 29 regex patterns ran (back-references included)" bash -c "[ \"\$(grep -c '^regex: ' '$O/abi-new.out')\" = 29 ]"
# run-time negative controls (the review's mutants): the outputs must differ from the stock set's
expect_fail "negative: M1b libc (last malloc bin uninitialised) is caught by libc_abi_test's malloc test" \
  bash -c "cmp -s '$O/abi-stock.out' '$O/abi-m1b.out' && cmp -s '$O/abi-stock.rc' '$O/abi-m1b.rc' || { echo \"rc=\$(cat '$O/abi-m1b.rc'), last line: \$(tail -n 1 '$O/abi-m1b.out')\"; exit 1; }"
expect_fail "negative: M3 libgcc_s (unwind_phase2_forced fails) is caught by libc_abi_test's cancellation/pthread_exit" \
  bash -c "cmp -s '$O/abi-stock.out' '$O/abi-m3.out' && cmp -s '$O/abi-stock.rc' '$O/abi-m3.rc' || { echo \"rc=\$(cat '$O/abi-m3.rc'), last line: \$(tail -n 1 '$O/abi-m3.out')\"; exit 1; }"
# libgcc_s: the division family, the fixed-point conversions and the fixed-point operations (the
# latter reach the differing local helpers __gnu_mulhelperuda, __gnu_divhelperdq, __gnu_saturate2dq/da)
readelf -W --dyn-syms "$LIB/libgcc_s.so.1" | awk '$4=="FUNC" && $7!="UND" {sub(/@.*/, "", $8); print $8}' \
  | grep -xE '__(u?div|u?mod)di3|__u?divmoddi4|__gnu_(sat)?fract[a-z0-9]+|__gnu_(ss|us)neg[a-z0-9]+|__gnu_(ss|us)?(add|sub|mul|div|udiv|ashl|ashr|lshr|neg|cmp)[a-z]+[23]' \
  | sort -u > "$T/lgnames"
for r in stock new; do
  cp "$T/lgnames" "$T/roots/$r/opt/test/lgnames"
  run "$T/roots/$r" "$O/lg-$r" 300 0 "$T/roots/$r/opt/test/lgnames" /tmp "${BASEENV[@]}" "${MAPSENV[@]}" -- /opt/test/libgcc_test
done
echo "   libgcc_test: $(tail -n 1 "$O/lg-new.out") of $(wc -l < "$T/lgnames") helper functions"
same "libgcc_s helpers (division, fixed-point conversions and operations): identical results with the stock and the new library" "$O/lg-stock.out" "$O/lg-new.out"
check "libgcc_test ran the division family and 196 fixed-point operations" \
  bash -c "[ \"\$(grep -cE '^__gnu_(ss|us)?(add|sub|mul|div|udiv|ashl|ashr|lshr|neg|cmp)[a-z]+[23] [0-9a-f]{8}\$' '$O/lg-new.out')\" = 196 ] && [ \"\$(grep -cE '^__(u?div|u?mod)di3 |^__u?divmoddi4 ' '$O/lg-new.out')\" = 6 ]"
check "cancellation through 7 VFP-saving frames ran all cleanup handlers innermost first" \
  grep -qx 'threads: cancel through 7 VFP frames canceled 1 handlers 7: 0 1 2 3 4 5 6' "$O/abi-new.out"
check "pthread_exit through 6 VFP-saving frames ran all cleanup handlers innermost first and returned the value" \
  grep -qx 'threads: pthread_exit through 6 VFP frames value 77 handlers 6: 0 1 2 3 4 5' "$O/abi-new.out"
# the unwinder through -fexceptions frames (GCC's C personality routine and the LSDA)
for r in stock new m3; do
  run "$T/roots/$r" "$O/unw-$r" 60 0 - /tmp "${BASEENV[@]}" "${MAPSENV[@]}" -- /opt/test/unwind_test
done
same "unwind_test (-fexceptions frames): identical output and status, stock vs new set" \
  <(cat "$O/unw-stock.out" "$O/unw-stock.rc") <(cat "$O/unw-new.out" "$O/unw-new.rc")
check "unwind_test: pthread_exit and pthread_cancel ran the 12 cleanups innermost first" \
  bash -c "grep -qx 'unw: pthread_exit value 42 cleanups 12: 0 100 1 101 2 102 3 103 4 104 5 105' '$O/unw-new.out' && grep -qx 'unw: pthread_cancel value PTHREAD_CANCELED cleanups 12: 0 100 1 101 2 102 3 103 4 104 5 105' '$O/unw-new.out'"
expect_fail "negative: M3 libgcc_s is caught by unwind_test" \
  bash -c "cmp -s <(cat '$O/unw-stock.out' '$O/unw-stock.rc') <(cat '$O/unw-m3.out' '$O/unw-m3.rc') || { echo \"rc=\$(cat '$O/unw-m3.rc'), \$(head -n 1 '$O/unw-m3.out')\"; exit 1; }"
# coverage: each program again in the new root under "qemu -d exec", the log limited (-dfilter) to the
# allow-listed regions at the load addresses its first run saw: every differing region must run
CLIBS=(--lib "libuClibc-1.0.48.so:$LIB/libuClibc-1.0.48.so:$SY/libuClibc-1.0.48.so.syms" --lib "libgcc_s.so.1:$LIB/libgcc_s.so.1:$SY/libgcc_s.so.1.syms")
COVRUNS=()
for p in abi lg unw; do
  case $p in
    abi) prog=(/opt/test/libc_abi_test /tmp); in=$T/roots/new/opt/test/input.txt ;;
    lg)  prog=(/opt/test/libgcc_test); in=$T/roots/new/opt/test/lgnames ;;
    unw) prog=(/opt/test/unwind_test); in=- ;;
  esac
  ranges=$(py code_compare.py ranges "$ALLOW" "${CLIBS[@]}" "$O/$p-new.tmp/maps.txt") || { fail "coverage ranges ($p)"; continue; }
  run "$T/roots/new" "$O/cov-$p" 300 "cov:$ranges" "$in" /tmp "${BASEENV[@]}" "${MAPSENV[@]}" -- "${prog[@]}"
  check "coverage run of $p: same output and the same load addresses as the first run" \
    bash -c "cmp '$O/$p-new.out' '$O/cov-$p.out' && diff <(grep -E 'libuClibc|libgcc_s' '$O/$p-new.tmp/maps.txt') <(grep -E 'libuClibc|libgcc_s' '$O/cov-$p.tmp/maps.txt')"
  COVRUNS+=(--run "$O/cov-$p.tmp/maps.txt:$O/cov-$p.tmp/qemu-exec.log")
done
py code_compare.py covered "$ALLOW" --static banner "${CLIBS[@]}" "${COVRUNS[@]}" > "$T/coverage.txt" 2>&1; echo $? > "$T/coverage.rc"
sed 's/^/   /' "$T/coverage.txt"
check "every allow-listed (differing) region ran under the differential tests (except the banner)" test "$(cat "$T/coverage.rc")" = 0
rm -f "$O"/cov-*.tmp/qemu-exec.log
# wide-character tables (generated from the build host's Unicode data, see INTEGRATION.md)
for r in stock new; do
  run "$T/roots/$r" "$O/wct-$r" 300 0 - /tmp "${BASEENV[@]}" -- /opt/test/libc_abi_test /tmp wctables
done
same "wide-character tables of the C locale identical (U+0000..U+2FFFF)" <(grep '^wct: C ' "$O/wct-stock.out") <(grep '^wct: C ' "$O/wct-new.out")
same "8-bit ctype tables of en_US (ISO-8859-1) identical" <(grep '^wct: en_US (' "$O/wct-stock.out") <(grep '^wct: en_US (' "$O/wct-new.out")
WCT_DIFF=$(diff <(grep '^wct: en_US.UTF-8 ' "$O/wct-stock.out") <(grep '^wct: en_US.UTF-8 ' "$O/wct-new.out") | sed -n 's/^> wct: en_US.UTF-8 \(U+[0-9A-F]*\) .*/\1/p' | tr '\n' ' ')
echo "   en_US.UTF-8 wide-character tables: $(echo $WCT_DIFF | wc -w) of $(grep -c '^wct: en_US.UTF-8 ' "$O/wct-new.out") blocks of 4096 code points differ from stock${WCT_DIFF:+: $WCT_DIFF}"
check "wide-character tables of en_US.UTF-8 identical (classes, case maps, widths, U+0000..U+2FFFF)" \
  test "$(grep -c '^wct: en_US.UTF-8 U+' "$O/wct-new.out")" = 48 -a -z "$WCT_DIFF"
LAYOUT=$(grep -m1 '^layout: FILE' "$O/abi-new.out")
check "FILE offsets used by the app's inlined getc = new headers" py file_layout.py check "$APP" "$LAYOUT"
expect_fail "negative: a FILE layout shifted by one field is detected (offset check)" \
  py file_layout.py check "$APP" "$(grep -m1 '^layout: FILE' "$O/abi-shifted.out")"
expect_fail "negative: a FILE layout shifted by one field is detected (run time)" cmp "$O/abi-new.out" "$O/abi-shifted.out"

# the vendor's own dynamic BusyBox 1.27.2 (stock rootfs; not in cctv-sd, but a big uClibc user)
# (applets of the vendor's BusyBox 1.27.2 only; nested commands exec through the qemu wrapper)
cat > "$T/bb.txt" <<'EOF'
echo hello
sh -c 'x=$((6*7)); echo "$x $((0x1f)) ${#PATH}"; set -- a b c; echo $#'
awk 'BEGIN { s = "cctv-libs"; printf "%s %d %s %.4f %e %x\n", toupper(s), length(s), substr(s, 6), 3.14159 * 2, 12345.678, 255 }'
awk -F: '{ n += NF } END { print NR, n }' /etc/services
sed -e 's/l\(ib\)/L\1/g' /opt/test/input.txt
sort -r /etc/protocols
sort -t' ' -k2 -n /etc/services
md5sum /etc/services /etc/protocols
date -u -d @1700000000 '+%Y-%m-%d %H:%M:%S %a %j %s'
date -u -d '2024-02-29 12:34:56' +%s
printf '%x %o %5.2f %s %e\n' 255 8 2.345 str 1e-3
expr 7 \* 6 + 1
expr length cctv-libs
tr a-z A-Z < /opt/test/input.txt
cut -d: -f1 /etc/group
ls -ln /etc/init.d
find /etc -name 'S*' -type f
find /etc -type f | sort | xargs md5sum
grep -c tcp /etc/protocols
grep -E '^(ssh|http|rtsp)[[:space:]]' /etc/services
id -u
hexdump -C /opt/test/input.txt
tail -n 3 /etc/services
du -s /etc
basename /a/b/c.txt .txt
dirname /a/b/c.txt
test 3 -gt 2 && echo test-ok
EOF
n=0
mapfile -t BBCMDS < "$T/bb.txt"
for cmd in "${BBCMDS[@]}"; do
  n=$((n + 1))
  for r in stock new; do
    run "$T/roots/$r" "$O/bb$n-$r" 60 0 - / "${BASEENV[@]}" -- /bin/busybox.arm sh -c "$cmd"
  done
  if cmp -s "$O/bb$n-stock.out" "$O/bb$n-new.out" && cmp -s "$O/bb$n-stock.rc" "$O/bb$n-new.rc" \
     && cmp -s "$O/bb$n-stock.err" "$O/bb$n-new.err" && [ -s "$O/bb$n-stock.out" ]; then :; else
    echo "      busybox '$cmd': differs or empty"; diff "$O/bb$n-stock.out" "$O/bb$n-new.out" | head -n 6; echo x >> "$O/bb.fail"
  fi
done
check "vendor busybox: $n applet runs identical (output, stderr, status), stock vs new set" test ! -e "$O/bb.fail"

# the three stock rootfs tools
TOOLS=("wpa_supplicant -v" "wpa_supplicant -h" "iwconfig --version" "iwconfig" "iwconfig lo" "fw_printenv"
       "fw_printenv wlan_mac" "fw_printenv -n test_var" "fw_printenv nosuchvar")
k=0
for c in "${TOOLS[@]}"; do
  k=$((k + 1))
  for r in stock new; do run "$T/roots/$r" "$O/tool$k-$r" 60 0 - / "${BASEENV[@]}" -- /bin/$c; done
  for x in out err rc; do cmp -s "$O/tool$k-stock.$x" "$O/tool$k-new.$x" || { echo "      '$c' ($x) differs:"; diff "$O/tool$k-stock.$x" "$O/tool$k-new.$x" | head -n 6; echo x >> "$O/tool.fail"; }; done
  echo "      '$c': rc $(cat "$O/tool$k-new.rc"), $(wc -l < "$O/tool$k-new.out") lines out, $(wc -l < "$O/tool$k-new.err") lines err"
done
# wpa_supplicant with a configuration on a dummy interface (it parses the file, then fails on the
# missing nl80211/wext driver) - same messages and status with both sets
printf 'ctrl_interface=/var/run/wpa_supplicant\nnetwork={\n ssid="cctv-test"\n psk=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n}\n' > "$T/roots/stock/opt/test/wpa.conf"
cp "$T/roots/stock/opt/test/wpa.conf" "$T/roots/new/opt/test/wpa.conf"
for r in stock new; do run "$T/roots/$r" "$O/wpa-$r" 60 0 - / "${BASEENV[@]}" -- /bin/wpa_supplicant -i wlan9 -c /opt/test/wpa.conf -D nl80211,wext; done
for x in out err rc; do cmp -s "$O/wpa-stock.$x" "$O/wpa-new.$x" || { echo "      wpa_supplicant -c ($x) differs"; diff "$O/wpa-stock.$x" "$O/wpa-new.$x" | head; echo x >> "$O/tool.fail"; }; done
echo "      'wpa_supplicant -i wlan9 -c ...': rc $(cat "$O/wpa-new.rc"), $(cat "$O/wpa-new.out" "$O/wpa-new.err" | wc -l) lines"
check "wpa_supplicant, iwconfig, fw_printenv: identical output, stderr and status, stock vs new set" test ! -e "$O/tool.fail"

# enable_sensor (it stops at open(/dev/sys)) and the vendor app (it stops after open(/dev/stepper0)
# fails: a NULL pointer access its own SIGSEGV handler keeps returning to)
SYMS_APP=$T/app.syms
readelf -W --dyn-syms "$APP" | awk '$7=="UND" && $8!="" {sub(/@.*/, "", $8); print $8}' | sort -u > "$SYMS_APP"
for r in stock new shim both; do cp "$SYMS_APP" "$T/roots/$r/opt/test/app.syms"; done
APPENV=("${BASEENV[@]}" LD_LIBRARY_PATH=/mnt/app/lib TZ=UTC0)
PL=/opt/test/resolve_probe.so; [ -f "$BINDLOCAL" ] && PL="/lib/bindlocal.so /opt/test/resolve_probe.so"
for r in stock new shim both; do
  run "$T/roots/$r" "$O/es-$r" 60 1 - /mnt/app "${BASEENV[@]}" -- ./enable_sensor
  run "$T/roots/$r" "$O/app-$r" 12 1 - /mnt/app "${APPENV[@]}" "LD_PRELOAD=$PL" PROBE_SYMS=/opt/test/app.syms PROBE_OUT=/tmp/probe.out -- ./swann_2505ac
  py trace_norm.py "$O/es-$r.trace" > "$O/es-$r.norm"
  py trace_norm.py "$O/app-$r.trace" > "$O/app-$r.norm"
  py trace_norm.py "$O/app-$r.trace" --no-mm > "$O/app-$r.nomm"
  cat "$O/app-$r.out" "$O/app-$r.err" | sed -E 's/\[[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8}\]/[TS]/' > "$O/app-$r.log"
done
echo "   enable_sensor: rc $(cat "$O/es-stock.rc"), '$(tr '\n' ' ' < "$O/es-stock.out" | head -c 120)', ends: $(tail -n 1 "$O/es-stock.norm")"
same "enable_sensor: identical output and status, stock vs new set" <(cat "$O/es-stock.out" "$O/es-stock.err" "$O/es-stock.rc") <(cat "$O/es-new.out" "$O/es-new.err" "$O/es-new.rc")
check "enable_sensor: identical system calls after start-up, stock vs new set" py trace_norm.py compare "$O/es-stock.trace" "$O/es-new.trace"
echo "   app: stops with '$(tail -n 1 "$O/app-stock.norm")' after $(wc -l < "$O/app-stock.norm") main-thread system calls; log:"
sed 's/^/      /' "$O/app-stock.log" | head -n 12
check "app log (stock set) has the app's own start-up lines (so the log comparisons below are not empty)"   bash -c "grep -q 'has not been created, creating' '$O/app-stock.log' && grep -q 'Failed to open vertical motor device' '$O/app-stock.log'"
check "app: the run reached the stepper-motor open (main init passed)" grep -q 'open("/dev/stepper0"' "$O/app-stock.norm"
# (the probe runs in the app's own process and only there: it removes its variables, so the app's
# popen()ed shell does not overwrite the result)
check "app: the probe ran in the vendor app's process (stock set)" grep -qx 'program ./swann_2505ac' "$O/app-stock.tmp/probe.out"
check "app: at least 300 of its imports are found at run time (stock set)" \
  test "$(sed 1d "$O/app-stock.tmp/probe.out" | grep -vc ' (not found)$')" -ge 300
sed -E 's#^(\S+) .*/#\1 #' "$O/app-stock.tmp/probe.out" > "$O/probe-stock.txt"
for r in new shim both; do
  sed -E 's#^(\S+) .*/#\1 #' "$O/app-$r.tmp/probe.out" > "$O/probe-$r.txt" 2>/dev/null
  same "app ($r): every import bound to the same library at run time" "$O/probe-stock.txt" "$O/probe-$r.txt"
  same "app ($r): same log" "$O/app-stock.log" "$O/app-$r.log"
done
check "app (new set): identical main-thread system calls up to the stop" py trace_norm.py compare "$O/app-stock.trace" "$O/app-new.trace"
echo "   probe: $(($(wc -l < "$O/probe-stock.txt") - 1)) imports of the app, bound at run time to: $(sed 1d "$O/probe-stock.txt" | awk '{print $2}' | sort | uniq -c | awk '{printf "%s %s, ", $1, $2}')"
echo "   (not found: $(grep ' (not found)$' "$O/probe-stock.txt" | cut -d' ' -f1 | tr '\n' ' '))"

# ---------------------------------------------------------------------------------------------
echo; echo "== E. libstdc++ shim at run time"
for r in stock shim both noatexit noznaj swapped noversion; do
  for m in normal overflow negative oom; do
    run "$T/roots/$r" "$O/cxx-$m-$r" 60 0 - /tmp "${BASEENV[@]}" LD_LIBRARY_PATH=/mnt/app/lib -- /opt/test/shim_test $m
  done
done
for r in shim both; do
  same "shim_test normal ($r): identical output and status to the stock libstdc++" \
    <(cat "$O/cxx-normal-stock.out" "$O/cxx-normal-stock.rc") <(cat "$O/cxx-normal-$r.out" "$O/cxx-normal-$r.rc")
  for m in overflow negative oom; do
    check "shim_test $m ($r): ends with SIGABRT like the stock libstdc++ (rc $(cat "$O/cxx-$m-stock.rc"))" \
      bash -c "[ \"\$(cat '$O/cxx-$m-stock.rc')\" = 134 ] && cmp -s '$O/cxx-$m-stock.rc' '$O/cxx-$m-$r.rc' && cmp -s '$O/cxx-$m-stock.out' '$O/cxx-$m-$r.out'"
  done
done
echo "   stock libstdc++ stderr (overflow): $(tr '\n' ' ' < "$O/cxx-overflow-stock.err" | head -c 160)"
echo "   shim stderr (overflow):            $(tr '\n' ' ' < "$O/cxx-overflow-shim.err" | head -c 160)"
# with the shim, the stock libstdc++'s start-up work disappears: memory mappings, and the futex
# wakes of the real std::ios_base::Init (it sets up its locale under pthread_once)
check "app (shim): identical main-thread system calls up to the stop (memory mappings and futex calls excluded)" \
  py trace_norm.py compare "$O/app-stock.trace" "$O/app-shim.trace" --no-mm --ignore '^futex\('
check "app (new set + shim): identical main-thread system calls up to the stop (memory mappings and futex calls excluded)" \
  py trace_norm.py compare "$O/app-stock.trace" "$O/app-both.trace" --no-mm --ignore '^futex\('
diff "$O/app-stock.norm" "$O/app-shim.norm" > "$O/app-shim.mmdiff"
echo "   app with the shim: $(grep -c '^[<>] \(mmap2\|munmap\|mprotect\|madvise\|brk\)' "$O/app-shim.mmdiff") differing memory-mapping lines;" \
     "futex calls: $(grep -c '^futex(' "$O/app-stock.nomm") with the stock libstdc++, $(grep -c '^futex(' "$O/app-shim.nomm") with the shim"
expect_fail "negative: shim without _Znaj: shim_test does not start" grep -qx "main done" "$O/cxx-normal-noznaj.out"
check "negative: shim without _Znaj: the loader names the symbol" grep -q "symbol '_Znaj': can't resolve symbol" "$O/cxx-normal-noznaj.err"
run "$T/roots/noznaj" "$O/app-noznaj" 12 0 - /mnt/app "${APPENV[@]}" -- ./swann_2505ac
check "negative: shim without _Znaj: the vendor app stops at load time (LD_BIND_NOW)" \
  bash -c "grep -q \"symbol '_Znaj': can't resolve symbol\" '$O/app-noznaj.err' && ! grep -q 'motor' '$O/app-noznaj.out' '$O/app-noznaj.err'"
# uClibc-ng's ARM libc.so.0 exports its own __aeabi_atexit, so a shim without it still runs; the
# static check (section C) rejects it, because the app's import would bind to another library
same "note: shim without __aeabi_atexit still runs (libc.so.0 exports __aeabi_atexit too)" \
  <(cat "$O/cxx-normal-stock.out" "$O/cxx-normal-stock.rc") <(cat "$O/cxx-normal-noatexit.out" "$O/cxx-normal-noatexit.rc")
expect_fail "negative: shim with swapped __aeabi_atexit arguments changes shim_test" \
  cmp -s <(cat "$O/cxx-normal-stock.out" "$O/cxx-normal-stock.rc") <(cat "$O/cxx-normal-swapped.out" "$O/cxx-normal-swapped.rc")
same "note: shim without version nodes still binds at run time (uClibc's ld.so ignores versions)" \
  <(cat "$O/cxx-normal-stock.out" "$O/cxx-normal-stock.rc") <(cat "$O/cxx-normal-noversion.out" "$O/cxx-normal-noversion.rc")
run "$T/roots/badlibc" "$O/app-badlibc" 12 0 - /mnt/app "${APPENV[@]}" -- ./swann_2505ac
check "negative: libc missing __fgetc_unlocked: the app stops at load time (LD_BIND_NOW)" \
  grep -q "symbol '__fgetc_unlocked': can't resolve symbol" "$O/app-badlibc.err"

# ---------------------------------------------------------------------------------------------
echo; echo "== G. step 2 #4 proposal: the runtime in the app partition (INTEGRATION.md section 8)"
# "new rootfs": /lib holds only links into /mnt/app/lib/uclibc; "new app": app partition with
# lib/uclibc/ (the same three files + links) and the shim; "old" = today's layout
p4app() {   # root: give it the new app partition layout
  local U=$1/mnt/app/lib/uclibc; mkdir -p "$U"
  for f in ld-uClibc-1.0.48.so libuClibc-1.0.48.so libgcc_s.so.1; do install -m 755 "$LIB/$f" "$U/$f"; done
  ln -s ld-uClibc-1.0.48.so "$U/ld-uClibc.so.1"; ln -s ld-uClibc.so.1 "$U/ld-uClibc.so.0"; ln -s libuClibc-1.0.48.so "$U/libc.so.0"
}
p4root() {  # root: give it the new rootfs layout (links only)
  for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1 ld-uClibc.so.0 ld-uClibc.so.1 libc.so.0; do rm -f "$1/lib/$f"; done
  for l in ld-uClibc.so.0 ld-uClibc.so.1 libc.so.0 libgcc_s.so.1; do ln -s "/mnt/app/lib/uclibc/$l" "$1/lib/$l"; done
}
cp -a "$T/roots/both" "$T/roots/p4-new";        p4app "$T/roots/p4-new"; p4root "$T/roots/p4-new"
cp -a "$T/roots/both" "$T/roots/p4-oldroot";    p4app "$T/roots/p4-oldroot"
cp -a "$T/roots/both" "$T/roots/p4-oldapp";     p4root "$T/roots/p4-oldapp"
for x in p4-new p4-oldroot p4-oldapp; do
  run "$T/roots/$x" "$O/app-$x" 12 1 - /mnt/app "${APPENV[@]}" "LD_PRELOAD=$PL" PROBE_SYMS=/opt/test/app.syms PROBE_OUT=/tmp/probe.out -- ./swann_2505ac
  cat "$O/app-$x.out" "$O/app-$x.err" > "$O/app-$x.log"
  run "$T/roots/$x" "$O/es-$x" 60 0 - /mnt/app "${BASEENV[@]}" -- ./enable_sensor
done
check "new rootfs + new app: the app runs to the stepper-motor open; its libc and ld.so come from /mnt/app/lib/uclibc" \
  bash -c "grep -q 'Failed to open vertical motor device' '$O/app-p4-new.log' && grep -q 'open(\"/lib/libc.so.0\",O_RDONLY) = [0-9]' '$O/app-p4-new.trace' && [ \"\$(readlink '$T/roots/p4-new/lib/libc.so.0')\" = /mnt/app/lib/uclibc/libc.so.0 ] && [ -f '$T/roots/p4-new/mnt/app/lib/uclibc/libuClibc-1.0.48.so' ]"
check "new rootfs + new app: enable_sensor runs as before" grep -q '^enable_sensor: 0x80010008' "$O/es-p4-new.out"
check "new rootfs + new app: identical main-thread system calls to the new set in /lib (memory mappings excluded)" \
  py trace_norm.py compare "$O/app-both.trace" "$O/app-p4-new.trace" --no-mm --ignore '^futex\('
check "old rootfs + new app: the app runs, with the rootfs's own /lib runtime (lib/uclibc is never opened)" \
  bash -c "grep -q 'Failed to open vertical motor device' '$O/app-p4-oldroot.log' && ! grep -q 'uclibc' '$O/app-p4-oldroot.trace'"
check "new rootfs + OLD app: the vendor programs cannot start (missing interpreter): flash app.sq first" \
  bash -c "! grep -q 'motor' '$O/app-p4-oldapp.log' && grep -qi 'ld-uClibc.so.0' '$O/app-p4-oldapp.err' && ! grep -q '^enable_sensor' '$O/es-p4-oldapp.out'"
echo "   new rootfs + old app: '$(head -n 1 "$O/app-p4-oldapp.err")'"

# ---------------------------------------------------------------------------------------------
echo; echo "== H. INTEGRATION.md section 6: the checklist commands as written, run by the image's BusyBox"
CK=$T/checklist; mkdir -p "$CK"
check "section 6 has no tables and no backslash-escaped pipes; its sh blocks extracted" \
  py checklist.py extract "$HERE/INTEGRATION.md" "$CK/blocks"
sed 's/^## 6\. .*/&\n| step | command |/' "$HERE/INTEGRATION.md" > "$CK/table.md"
expect_fail "negative: a table in section 6 is rejected" py checklist.py extract "$CK/table.md" "$CK/blocks-neg"
BBX=/mnt/c/cctv-1/sdimage/busybox/busybox       # the image's static BusyBox: /bin/sh on the camera
if [ ! -f "$BBX" ]; then
  fail "no $BBX (the image's BusyBox) for section H"
else
  # a root with that BusyBox; each applet name runs it through qemu (WSL has no binfmt for ARM)
  CR=$T/roots/checklist
  mkdir -p "$CR/bin" "$CR/usr/libexec" "$CR/tmp" "$CR/var" "$CR/dev" "$CR/proc" "$CR/mnt/config" "$CR/opt/test" "$CR/ck"
  cp /usr/bin/qemu-arm-static "$CR/usr/libexec/"
  install -m 755 "$BBX" "$CR/bin/busybox.arm"
  printf '#!/usr/libexec/qemu-arm-static /bin/busybox.arm\n' > "$CR/bin/busybox"; chmod 755 "$CR/bin/busybox"
  for a in $(qemu-arm-static "$BBX" --list); do [ -e "$CR/bin/$a" ] || ln -s busybox "$CR/bin/$a"; done
  : > "$CR/opt/test/env.bin"
  cp "$CK"/blocks/*.sh "$CR/ck/"
  for f in "$CK"/blocks/*.sh; do
    n=$(basename "$f" .sh)
    run "$CR" "$O/ck-syn-$n" 30 0 - / PATH=/bin -- /bin/busybox.arm sh -n "/ck/$n.sh"
  done
  check "every console block of section 6 passes 'sh -n' of the image's BusyBox ($(ls "$CK"/blocks/*.sh | wc -l) blocks)" \
    bash -c "for f in '$O'/ck-syn-*.rc; do [ \"\$(cat \"\$f\")\" = 0 ] || { echo \"\$f: \$(cat \"\${f%.rc}.err\")\"; exit 1; }; done"
  # sample files: first line clean, then the lines a check has to report
  printf '%s\n' "[2026-11-28 10:00:00] [INFO] open vertical motor device" "./swann_2505ac: symbol 'foo': can't resolve symbol" \
    "terminate called after throwing an instance of 'std::bad_alloc'" "libstdc++ shim: operator new[] failed, aborting" \
    "Segmentation fault" "Aborted" > "$CR/ck/applog.bad"
  printf '%s\n' "[    12.300000] usb 1-1: new high-speed USB device number 2" \
    "[    20.100000] swann_2505ac[123]: unhandled page fault (11) at 0x0000000c, code 0x017" \
    "[    20.200000] Alignment trap: swann_2505ac (123) PC=0x00012340 Instr=0xe5900000" \
    "[    20.300000] swann_2505ac[123]: segfault at 0000000c" "[    20.400000] Undefined instruction: pc=00012340" > "$CR/ck/dmesg.bad"
  printf '%s\n' '2026-11-28 10:00:00 joined "home" - saved' "2026-11-28 10:10:00 not associated - restarting Wi-Fi" \
    "2026-11-28 10:20:00 Router stopped answering for 3 minutes while Wi-Fi looked connected - reconnecting (1)" \
    "2026-11-28 10:30:00 no reply from wpa_supplicant (cctv-wpa exit 4) - still counted as joined" \
    "2026-11-28 10:40:00 associated but no address - restarting the IP setup" > "$CR/ck/netlog.bad"
  for s in applog dmesg netlog; do head -n 1 "$CR/ck/$s.bad" > "$CR/ck/$s.clean"; done
  printf '%s\n' "00010000-00400000 r-xp 00000000 1f:04 12 /mnt/app/swann_2505ac" \
    "40000000-40007000 r-xp 00000000 1f:02 100 /lib/ld-uClibc-1.0.48.so" "40010000-40011000 r-xp 00000000 1f:02 101 /lib/bindlocal.so" \
    "40020000-40030000 r-xp 00000000 1f:04 13 /mnt/app/lib/libstdc++.so.6.0.30" "40040000-40060000 r-xp 00000000 1f:02 102 /lib/libgcc_s.so.1" \
    "40070000-40100000 r-xp 00000000 1f:02 103 /lib/libuClibc-1.0.48.so" "40100000-40101000 rw-p 00090000 1f:02 103 /lib/libuClibc-1.0.48.so" \
    "bea00000-bea21000 rw-p 00000000 00:00 0 [stack]" > "$CR/ck/maps.bad"
  printf '%s\n' /lib/bindlocal.so /lib/ld-uClibc-1.0.48.so /lib/libgcc_s.so.1 /lib/libuClibc-1.0.48.so /mnt/app/lib/libstdc++.so.6.0.30 > "$CK/maps.want"
  subst() {   # block sample out: the block with its log source replaced by the sample file
    python3 -I - "$@" <<'EOF'
import sys
src, sample, out = sys.argv[1:]
s = open(src).read()
for old in ("/var/log/main/current", "/tmp/net.log", "/proc/$P/maps"):
    s = s.replace(old, sample)
s = s.replace("dmesg | grep", f"cat {sample} | grep")
open(out, "w").write(s)
EOF
  }
  ntag=0
  for f in "$CK"/blocks/*.tag; do
    [ -e "$f" ] || continue
    n=$(basename "$f" .tag); tag=$(cat "$f"); ntag=$((ntag + 1))
    for kind in bad clean; do
      [ "$tag" = maps ] && [ "$kind" = clean ] && continue
      subst "$CK/blocks/$n.sh" "/ck/$tag.$kind" "$CR/ck/$n-$kind.sh"
      run "$CR" "$O/ck-$n-$kind" 30 0 - / PATH=/bin -- /bin/busybox.arm sh "/ck/$n-$kind.sh"
    done
    if [ "$tag" = maps ]; then
      same "checklist '$tag' (block $n): prints exactly the five libraries from a sample maps file" "$O/ck-$n-bad.out" "$CK/maps.want"
    else
      same "checklist '$tag' (block $n): reports every bad line of a sample, then rc=0" "$O/ck-$n-bad.out" <(tail -n +2 "$CR/ck/$tag.bad"; echo "rc=0")
      same "checklist '$tag' (block $n): prints only rc=1 for a clean sample" "$O/ck-$n-clean.out" <(echo "rc=1")
    fi
  done
  check "section 6 has the four marked checks (applog, dmesg, maps, netlog)" test "$ntag" = 4
  # the app-log check in its former form (a table cell: alternatives as escaped pipes)
  cat > "$CR/ck/old-applog.sh" <<'EOF'
grep -E "can't resolve\|terminate called\|libstdc\+\+ shim\|Segmentation\|Aborted" /ck/applog.bad; echo "rc=$?"
EOF
  run "$CR" "$O/ck-old" 30 0 - / PATH=/bin -- /bin/busybox.arm sh /ck/old-applog.sh
  expect_fail "negative: the former table form of the app-log check finds the bad lines" \
    bash -c "grep -q \"can't resolve\" '$O/ck-old.out' || { echo \"it printed: \$(tr '\n' ' ' < '$O/ck-old.out')\"; exit 1; }"
fi

# ---------------------------------------------------------------------------------------------
if [ ${#IMAGES[@]} = 3 ]; then
  echo; echo "== F. the images built with INTEGRATION.md's diffs: ${IMAGES[*]}"
  R=$T/roots/images
  unsquashfs -q -no-xattrs -d "$R" "${IMAGES[0]}" >/dev/null && rm -rf "$R/mnt/app" "$R/mnt/data" \
    && unsquashfs -q -no-xattrs -d "$R/mnt/app" "${IMAGES[1]}" >/dev/null && unsquashfs -q -no-xattrs -d "$R/mnt/data" "${IMAGES[2]}" >/dev/null \
    || { fail "cannot unpack the images"; R=; }
  if [ -n "$R" ]; then
    check "rootfs /lib holds the built runtime" bash -c "cd '$R/lib' && sha256sum libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1 | diff - <(cd '$LIB' && sha256sum libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1)"
    check "rootfs /lib links as in stock" bash -c "[ \"\$(readlink '$R/lib/ld-uClibc.so.0')\" = ld-uClibc.so.1 ] && [ \"\$(readlink '$R/lib/ld-uClibc.so.1')\" = ld-uClibc-1.0.48.so ] && [ \"\$(readlink '$R/lib/libc.so.0')\" = libuClibc-1.0.48.so ]"
    check "app partition: lib/ holds only the shim" bash -c "[ \"\$(ls '$R/mnt/app/lib')\" = libstdc++.so.6 ] && cmp -s '$R/mnt/app/lib/libstdc++.so.6' '$LIB/libstdc++.so.6'"
    mkdir -p "$R/usr/libexec" "$R/opt/test" "$R/mnt/config"
    cp /usr/bin/qemu-arm-static "$R/usr/libexec/"; cp "$TB"/* "$R/opt/test/"; cp "$T/roots/stock/opt/test/env.bin" "$R/opt/test/"
    mv "$R/bin/busybox" "$R/bin/busybox.arm"
    printf '#!/usr/libexec/qemu-arm-static /bin/busybox.arm\n' > "$R/bin/busybox"; chmod 755 "$R/bin/busybox"
    # the same images with the stock runtime and libstdc++ put back (= today's camera) for an A/B run
    RS=$T/roots/images-stock; cp -a "$R" "$RS"
    for f in libuClibc-1.0.48.so ld-uClibc-1.0.48.so libgcc_s.so.1; do install -m 755 "$SL/$f" "$RS/lib/$f"; done
    rm -f "$RS/mnt/app/lib/libstdc++.so.6"; cp -a "$SL/libstdc++.so.6.0.30" "$RS/mnt/app/lib/"; ln -s libstdc++.so.6.0.30 "$RS/mnt/app/lib/libstdc++.so.6"
    # the vendor app as S99camera starts it (TZ from camera.conf: empty here; bindlocal.so) + LD_BIND_NOW
    for x in images images-stock; do
      run "$T/roots/$x" "$O/app-$x" 12 1 - /mnt/app "${BASEENV[@]}" LD_LIBRARY_PATH=/mnt/app/lib LD_PRELOAD=/lib/bindlocal.so TZ= -- ./swann_2505ac
      cat "$O/app-$x.out" "$O/app-$x.err" | sed -E 's/\[[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]{8}\]/[TS]/' > "$O/app-$x.log"
    done
    check "images: the app starts (no unresolved symbol) and runs to the stepper-motor open" \
      bash -c "! grep -q \"can't resolve symbol\" '$O/app-images.err' && grep -q 'Failed to open vertical motor device' '$O/app-images.log'"
    same "images: same app log as with the stock runtime + libstdc++ in the same images" "$O/app-images-stock.log" "$O/app-images.log"
    check "images: identical main-thread system calls up to the stop (memory mappings and futex calls excluded)" \
      py trace_norm.py compare "$O/app-images-stock.trace" "$O/app-images.trace" --no-mm --ignore '^futex\('
  fi
fi

echo
echo "== $NPASS passed, $NFAIL failed"
for f in "${FAILS[@]}"; do echo "   FAILED: $f"; done
[ "$NFAIL" = 0 ]
