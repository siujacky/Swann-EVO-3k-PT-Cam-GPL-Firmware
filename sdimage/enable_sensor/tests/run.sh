#!/bin/bash
# SPDX-License-Identifier: MIT
# Offline test of sdimage/enable_sensor: no camera, no root, no network.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/enable_sensor/tests/run.sh [OURS_BINARY]
#   ... run.sh --record     re-record tests/expected/stock.*.trace from the vendor binary
#
# The vendor tool (dynamic uClibc, run with the stock rootfs's libraries) and ours (static
# musl) both run UNMODIFIED under qemu-arm-static, with the same fake /dev/sys and
# /dev/i2c-0 (tests/gdbsys.py + tests/fakedev.py: system calls are caught on qemu's gdb
# stub). For every device model (all calls succeed; each single call failing; nodes
# missing; ...) two records must be byte-identical between the two programs:
#   1. gdbsys.py's trace: every access to a fake device with its data (ioctl structures in
#      and out, I2C writes and reads), the sleeps (system call, clock, duration), stdout,
#      stderr and the exit status;
#   2. qemu's own -strace log, reduced to the calls on the fake devices (strace_norm.py).
# The vendor traces must also equal the committed reference (tests/expected/), so a
# changed harness or a different vendor binary is noticed. Then mutants of our source
# (wrong clock, wrong reset pulse, wrong polarity, missing close, wrong error code, ...)
# are built and must all be caught (their traces differ), which shows the comparison has
# teeth. Also checked: the system calls our binary makes at all (a short allow list), every
# file either program opens (qemu's full -strace log, start-up included), that an open of a
# real host device is refused before it runs, and that a test build of build.sh can never
# overwrite the shipped binary.
set -uo pipefail
T=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
C=$(dirname "$T")
RECORD=0
[ "${1:-}" = "--record" ] && { RECORD=1; shift; }
OURS=${1:-$C/enable_sensor}
STOCK=/mnt/c/cctv-1/extract/app/enable_sensor
STOCK_SHA256=d3b66328b7712e777561d6e79a49ed56d3a4bbefd4c1a9133ab82e62c487131e
ROOTFS=/mnt/c/cctv-1/dump/sd/rootfs.bin      # stock rootfs: the vendor tool's uClibc
STOCK_MAIN=0x10d58                           # main() of that exact binary
STOCK_GOT_IOCTL=0x71014                      # its GOT slot for ioctl (finds libc's base)
W=${ES_TEST_DIR:-$HOME/cctv-es-test}

fail=0
bad() { echo "FAIL: $*"; fail=1; }

for t in qemu-arm-static python3 unsquashfs arm-linux-gnueabihf-objdump arm-linux-gnueabihf-readelf; do
  command -v "$t" >/dev/null || { echo "missing tool: $t"; exit 2; }
done
[ "$(sha256sum < "$STOCK" | cut -d' ' -f1)" = "$STOCK_SHA256" ] || { echo "vendor binary $STOCK: wrong sha256"; exit 2; }
[ -f "$OURS" ] || { echo "no binary $OURS (run build.sh)"; exit 2; }
if [ "$OURS" = "$C/enable_sensor" ] && [ -f "$C/build-info.txt" ]; then
  want=$(sed -n 's/^sha256: //p' "$C/build-info.txt")
  [ "$(sha256sum < "$OURS" | cut -d' ' -f1)" = "$want" ] || bad "$OURS is not the binary build-info.txt describes"
fi

rm -rf "$W"; mkdir -p "$W"/{stock,ours,mut,pfx-stock/dev,pfx-ours/dev}
unsquashfs -q -no-xattrs -d "$W/rootfs" "$ROOTFS" lib >/dev/null
mv "$W/rootfs/lib" "$W/pfx-stock/lib"; rm -rf "$W/rootfs"
cp "$STOCK" "$W/enable_sensor.stock"; cp "$OURS" "$W/enable_sensor.ours"
chmod 755 "$W/enable_sensor.stock" "$W/enable_sensor.ours"
MODELS=$(cd "$T" && python3 -I -B -c 'import sys; sys.path.insert(0, "."); import fakedev; print(" ".join(fakedev.MODELS))')

run_stock() {   # run_stock MODEL OUTBASE
  python3 -I -B "$T/gdbsys.py" --prefix "$W/pfx-stock" --model "$1" --trace "$2.trace" \
    --strace "$2.strace" --verbose-log "$2.verbose" --start-at "$STOCK_MAIN" \
    --lib "$W/pfx-stock/lib/libc.so.0" --anchor "ioctl@$STOCK_GOT_IOCTL" --env LD_BIND_NOW=1 \
    -- "$W/enable_sensor.stock" > "$2.log" 2>&1 &&
  python3 -I -B "$T/strace_norm.py" "$2.strace" > "$2.snorm"
}
run_ours() {    # run_ours MODEL OUTBASE BINARY
  python3 -I -B "$T/gdbsys.py" --prefix "$W/pfx-ours" --model "$1" --trace "$2.trace" \
    --strace "$2.strace" --verbose-log "$2.verbose" -- "$3" > "$2.log" 2>&1 &&
  python3 -I -B "$T/strace_norm.py" "$2.strace" > "$2.snorm"
}

echo "== vendor tool vs ours, same fake devices ($(echo $MODELS | wc -w) models)"
for m in $MODELS; do
  run_stock "$m" "$W/stock/$m" || { bad "harness on the vendor tool, model $m"; cat "$W/stock/$m.log"; continue; }
  run_ours "$m" "$W/ours/$m" "$W/enable_sensor.ours" || { bad "harness on ours, model $m"; cat "$W/ours/$m.log"; continue; }
  if [ "$RECORD" = 1 ]; then
    mkdir -p "$T/expected"; cp "$W/stock/$m.trace" "$T/expected/stock.$m.trace"
  elif ! cmp -s "$T/expected/stock.$m.trace" "$W/stock/$m.trace"; then
    bad "vendor trace for $m differs from tests/expected/stock.$m.trace"
    diff -u "$T/expected/stock.$m.trace" "$W/stock/$m.trace" | head -20
  fi
  if cmp -s "$W/stock/$m.trace" "$W/ours/$m.trace" && cmp -s "$W/stock/$m.snorm" "$W/ours/$m.snorm"; then
    n=$(grep -cvE '^(node|stdout|stderr|exit) ' "$W/ours/$m.trace")
    printf '   %-13s identical (%2d device calls, %d qemu-strace lines; last line: %s)\n' "$m" "$n" \
      "$(wc -l < "$W/ours/$m.snorm")" "$(sed -n 's/^stdout //p' "$W/ours/$m.trace" | tail -n 1)"
  else
    bad "model $m: ours differs from the vendor tool"
    diff -u "$W/stock/$m.trace" "$W/ours/$m.trace" | head -30
    diff -u "$W/stock/$m.snorm" "$W/ours/$m.snorm" | head -30
  fi
done
# the "ok" record must hold the expected sequence (guards against an empty or truncated run)
grep -q "ioctl /dev/sys#1 cmd=0xc00c5915(RW,'Y',0x15,12) in=09000000.3d000000.00366e01 = 0" "$W/stock/ok.trace" &&
grep -q "^sleep clock_nanosleep(clock=0,flags=0,rem=NULL) 0.000200000 s = 0$" "$W/stock/ok.trace" &&
grep -q "^ioctl /dev/i2c-0#1 cmd=0x00000706(-,'\\\\x07',0x6,0) arg=0x30 = 0$" "$W/stock/ok.trace" &&
grep -q "^stdout enable_sensor: 0x0\\\\n$" "$W/stock/ok.trace" || bad "the vendor ok trace lacks the expected calls"
[ "$RECORD" = 1 ] && { echo "== recorded tests/expected/stock.*.trace"; exit $fail; }

echo "== system calls our binary makes at all (allow list)"
allow='^(ARM_set_tls|set_tid_address|open|ioctl|clock_nanosleep|write|close|exit_group)$'
calls=$(cat "$W"/ours/*.verbose | grep -v '^lib ' | sed 's/(.*//' | sort -u | tr '\n' ' ')
extra=$(cat "$W"/ours/*.verbose | grep -v '^lib ' | sed 's/(.*//' | sort -u | grep -vE "$allow" || true)
if [ -n "$extra" ]; then bad "unexpected system calls: $extra"; else echo "   $calls"; fi

echo "== every file either program opens (qemu's own -strace log, start-up included)"
# the vendor tool's uClibc start-up (before main(), where the harness sets no breakpoint yet)
# reads its C library and /dev/urandom; after that both open the two fake nodes only
for side in stock ours; do
  case $side in
    stock) want="/dev/i2c-0 /dev/sys /dev/urandom /lib/libc.so.0 " ;;
    ours)  want="/dev/i2c-0 /dev/sys " ;;
  esac
  got=$(cat "$W/$side"/*.strace | sed -n 's/^[0-9]* open\(at\)\{0,1\}(\(AT_FDCWD,\)\{0,1\}"\([^"]*\)".*/\3/p' | LC_ALL=C sort -u | tr '\n' ' ')
  if [ "$got" = "$want" ]; then echo "   $side: $got"; else bad "$side opens: '$got', expected '$want'"; fi
done

echo "== no real device: an open that would reach a host device node is refused before it runs"
hostdev=""
for d in /dev/ptmx /dev/tty /dev/kmsg /dev/console; do [ -c "$d" ] && { hostdev=$d; break; }; done
if [ -z "$hostdev" ]; then
  echo "   (skipped: no character device to try on this host)"
else
  real=$(realpath "$hostdev")
  for how in absolute relative; do
    p=$hostdev; [ $how = relative ] && p=../../../../../../../../../../../../../../..$hostdev
    src="$W/mut/hostdev-$how.c"; bin="$W/mut/hostdev-$how"
    sed "s|^#define I2C_DEV            \"/dev/i2c-0\"\$|#define I2C_DEV            \"$p\"|" "$C/enable_sensor.c" > "$src"
    cmp -s "$C/enable_sensor.c" "$src" && { bad "host-device probe: the sed did not change the source"; continue; }
    ES_SRC="$src" ES_OUT="$bin" bash "$C/build.sh" > "$W/mut/hostdev-$how.build" 2>&1 || { bad "host-device probe does not build"; continue; }
    python3 -I -B "$T/gdbsys.py" --prefix "$W/pfx-ours" --model ok --trace "$W/mut/hostdev-$how.trace" \
      --strace "$W/mut/hostdev-$how.strace" -- "$bin" > "$W/mut/hostdev-$how.log" 2>&1
    rc=$?
    if [ $rc = 3 ] && grep -qF "refusing: the program opens '$p', which is the host device $real (the call" "$W/mut/hostdev-$how.log" \
       && grep -q '^[0-9]* open("/dev/sys",O_RDWR) = ' "$W/mut/hostdev-$how.strace" \
       && ! grep -qF "$p\"" "$W/mut/hostdev-$how.strace"; then
      echo "   $how path to $real: refused at the svc, never executed (not in qemu's strace), exit 3"
    else
      bad "the open of host device $real ($how path) was not refused (exit $rc)"; cat "$W/mut/hostdev-$how.log"
    fi
  done
fi

echo "== build.sh: a test build never writes the shipped binary (run on a copy)"
E=$W/buildcopy; mkdir -p "$E"; cp "$C/build.sh" "$C/enable_sensor.c" "$C/enable_sensor" "$E/"
before=$(sha256sum < "$E/enable_sensor")
ES_SRC="$E/enable_sensor.c" bash "$E/build.sh" > "$E/src-only.log" 2>&1; rc1=$?
ES_SRC="$E/enable_sensor.c" ES_OUT="$E/enable_sensor" bash "$E/build.sh" > "$E/out-shipped.log" 2>&1; rc2=$?
ES_SRC="$E/enable_sensor.c" ES_OUT="$E/./x/../enable_sensor" bash "$E/build.sh" > "$E/out-shipped2.log" 2>&1; rc3=$?
if [ $rc1 != 0 ] && [ $rc2 != 0 ] && [ $rc3 != 0 ] && [ "$(sha256sum < "$E/enable_sensor")" = "$before" ] \
   && grep -q "needs both ES_SRC and ES_OUT" "$E/src-only.log" && grep -q "ES_OUT is the shipped binary" "$E/out-shipped.log" \
   && grep -q "ES_OUT is the shipped binary" "$E/out-shipped2.log"; then
  echo "   ES_SRC alone: refused; ES_OUT = the shipped binary (two spellings): refused; the binary is unchanged"
else
  bad "build.sh test mode: exit $rc1/$rc2/$rc3, shipped binary $( [ "$(sha256sum < "$E/enable_sensor")" = "$before" ] && echo unchanged || echo OVERWRITTEN)"
fi

echo "== diff B's S97media lines, run by the image's BusyBox ash: ours once; missing: a warning only"
BB=$(dirname "$C")/busybox/busybox
S=$W/s97b; mkdir -p "$S"
if [ ! -f "$BB" ] || [ ! -f "$C/integration/B-S97media.diff" ]; then
  bad "no $BB or integration/B-S97media.diff"
else
  # the + lines of the hunk (the new sensor step), with the tool's path moved into the work dir
  sed -n 's/^+\([^+].*\|\)$/\1/p' "$C/integration/B-S97media.diff" \
    | sed "s#/usr/libexec/cctv/enable_sensor#$S/libexec/enable_sensor#g" > "$S/step.sh"
  grep -q "^    if \[ -x $S/libexec/enable_sensor \]; then\$" "$S/step.sh" || bad "B-S97media.diff: no sensor step found"
  mkdir -p "$S/libexec"
  printf '#!/bin/sh\necho "ran $0 [$*]" >> %s/ran.log\n' "$S" > "$S/fake"; chmod 755 "$S/fake"
  for c in present missing; do
    rm -f "$S/ran.log" "$S/libexec/enable_sensor"; : > "$S/ran.log"
    [ $c = present ] && cp "$S/fake" "$S/libexec/enable_sensor"
    out=$(qemu-arm-static "$BB" sh "$S/step.sh" 2>&1); rc=$?
    ran=$(cat "$S/ran.log")
    case $c in
      present) [ $rc = 0 ] && [ "$out" = "[sd] media: sensor clock + reset (cctv-sd enable_sensor)" ] \
                 && [ "$ran" = "ran $S/libexec/enable_sensor []" ] && ok=1 || ok=0 ;;
      missing) [ $rc = 0 ] && [ "$out" = "[sd] media: WARNING $S/libexec/enable_sensor missing - the sensor is not powered before the app starts" ] \
                 && [ -z "$ran" ] && ok=1 || ok=0 ;;
    esac
    if [ $ok = 1 ]; then echo "   tool $c: $out${ran:+ / $ran}"; else bad "B sensor step, tool $c: rc=$rc out='$out' ran='$ran'"; fi
  done
  # both S97media variants parse with the image's ash (applied to a copy of the current file)
  for d in B A; do
    sed 's/\r$//' "$(dirname "$C")/overlay/etc/init.d/S97media" > "$S/S97media.orig"
    if patch -s -o "$S/S97media.$d" "$S/S97media.orig" "$C/integration/$d-S97media.diff" > "$S/patch.$d.log" 2>&1; then
      if qemu-arm-static "$BB" sh -n "$S/S97media.$d"; then echo "   S97media + $d-S97media.diff: busybox sh -n ok"; else bad "S97media + $d-S97media.diff does not parse"; fi
    else
      echo "   (S97media + $d-S97media.diff: does not apply to the current S97media - already merged? $(head -c 120 "$S/patch.$d.log"))"
    fi
  done
fi

echo "== mutants of enable_sensor.c (each must be caught)"
mutant() {   # mutant NAME "MODELS" SED-EXPRESSION...
  local name=$1 models=$2; shift 2
  local src="$W/mut/$name.c" bin="$W/mut/$name" caught=""
  sed "$@" "$C/enable_sensor.c" > "$src"
  cmp -s "$C/enable_sensor.c" "$src" && { bad "mutant $name: the sed did not change the source"; return; }
  ES_SRC="$src" ES_OUT="$bin" bash "$C/build.sh" > "$W/mut/$name.build" 2>&1 || {
    bad "mutant $name does not build"; tail -5 "$W/mut/$name.build"; return; }
  for m in $models; do
    run_ours "$m" "$W/mut/$name.$m" "$bin" || { caught="$caught $m(harness)"; continue; }
    if ! cmp -s "$W/stock/$m.trace" "$W/mut/$name.$m.trace" || ! cmp -s "$W/stock/$m.snorm" "$W/mut/$name.$m.snorm"; then
      caught="$caught $m"
    fi
  done
  if [ -n "$caught" ]; then printf '   %-22s caught by:%s\n' "$name" "$caught"; else bad "mutant $name NOT caught ($models)"; fi
}
mutant clock-27MHz          ok -e 's/^#define SENSOR_MCLK_HZ     24000000u$/#define SENSOR_MCLK_HZ     27000000u/'
mutant clock-id-8           ok -e 's/^#define SENSOR_CLK_ID      9$/#define SENSOR_CLK_ID      8/'
mutant reset-id-0x3e        ok -e 's/^#define SENSOR_RST_ID      0x3f$/#define SENSOR_RST_ID      0x3e/'
mutant reset-pulse-100us    ok -e 's/^#define RESET_PULSE_NS     200000 /#define RESET_PULSE_NS     100000 /'
mutant reset-polarity       ok -e 's/OP_SENSOR_RST_EN, 1)/OP_SENSOR_RST_EN, 2)/' \
                               -e 's/OP_SENSOR_RST_EN, 0)/OP_SENSOR_RST_EN, 1)/' -e 's/OP_SENSOR_RST_EN, 2)/OP_SENSOR_RST_EN, 0)/'
mutant no-clock-off-first   ok -e 's/if ((err = sys_ctrl(fd, SENSOR_CLK_ID, OP_SENSOR_CLK_EN, 0)) != 0 ||/if (/'
mutant no-reset-sleep       ok -e 's/sc4(NR_clock_nanosleep, CLOCK_REALTIME_, 0, (long)&hold, 0);/(void)hold;/'
mutant nanosleep-syscall    ok -e 's/sc4(NR_clock_nanosleep, CLOCK_REALTIME_, 0, (long)&hold, 0);/sc4(162, (long)\&hold, 0, 0, 0);/'
mutant o-largefile          ok -e 's/^#define O_RDWR_            02$/#define O_RDWR_            0400002/'
mutant i2c-addr-unshifted   ok -e 's/SENSOR_ADDR_8BIT >> 1/SENSOR_ADDR_8BIT/'
mutant i2c-slave-not-force  ok -e 's/^#define I2C_SLAVE_FORCE    0x0706$/#define I2C_SLAVE_FORCE    0x0703/'
mutant i2c-bus-1            ok -e 's|^#define I2C_DEV            "/dev/i2c-0"$|#define I2C_DEV            "/dev/i2c-1"|'
mutant extra-close-sys      ok -e 's/^    return finish(0);$/    sc4(NR_close, fd, 0, 0, 0);\n    return finish(0);/'
mutant exit-status-1        ok -e 's|^    return 0;                            /\* the vendor tool always exits 0 \*/$|    return 1;|'
mutant log-text             ok -e 's/set slave addr 0x60 success/set slave addr 0x30 success/'
SYSRET='return r >= LIBC_ERRNO_MIN ? ERR_IOCTL : (uint32_t)r;'
mutant ignore-ioctl-errors  "sysfail@1 sysfail@4 sysfail@5" -e "s/$SYSRET/(void)r; return 0;/"
# the SDK semantics of a SYS result (stock 0x368E4 + uClibc's ioctl): any non-zero value stops,
# -4095..-1 is printed as 0xffffffff, every other value as it is
mutant sys-errno-only       "sysret@1=0x80010001 sysret@1=0x00000001 sysret@5=0x80010001" \
                               -e "s/$SYSRET/return r >= LIBC_ERRNO_MIN ? ERR_IOCTL : 0;/"
mutant sys-all-ffffffff     "sysret@1=0x80010001 sysret@2=0x80010001" -e "s/$SYSRET/return r ? ERR_IOCTL : 0;/"
mutant sys-raw-errno        "sysfail@1 sysfail@5" -e "s/$SYSRET/return (uint32_t)r;/"
mutant sys-errno-range-4096 "sysret@1=0xfffff000" \
                               -e 's/^#define LIBC_ERRNO_MIN     0xfffff001ul /#define LIBC_ERRNO_MIN     0xfffff000ul /'
mutant i2c-nonzero-fails    "i2cret=0x00000001" \
                               -e 's/I2C_SLAVE_FORCE, SENSOR_ADDR_8BIT >> 1, 0) < 0) {/I2C_SLAVE_FORCE, SENSOR_ADDR_8BIT >> 1, 0) != 0) {/'
mutant no-close-after-slave-fail i2cslavefail -e 's/^        sc4(NR_close, i2c, 0, 0, 0);$//'
mutant open-error-code      "nosys noi2c" -e 's/return finish(ERR_OPEN);/return finish(0x80010004u);/'

if [ "$fail" = 0 ]; then echo "== PASS"; else echo "== FAILED"; fi
exit $fail
