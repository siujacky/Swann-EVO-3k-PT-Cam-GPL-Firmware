#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Offline functional tests of motor.ko + gpio_driver.ko under qemu (no camera, no root), in WSL:
#     wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/kmod/tests/run_tests.sh [quick]
# Needs a finished build_kmod.sh with the same KMOD_WORK / KMOD_OUT: its kernel tree (Linux
# 5.10.130 with the camera's module ABI) boots under qemu -M virt with gpio-mockup providing
# GPIO 0..63 in place of the camera's GPIO controller. Each run boots an initramfs whose /init is
# tests/kmodtest.c with one set of modules in /m:
#   ours     out/motor.ko + out/gpio_driver.ko                 -> every CHECK must pass
#   stock    the camera's own modules (extract/data/modules)   -> every CHECK must pass, and its
#            OBS / KLOG transcript must equal ours (the differential test: the stock modules
#            load in this kernel because its module ABI is the camera's)
#   fallback builds of ours that fail inside their init, then the stock module; and the
#            S97media block (tests/s97media_modules.sh) run by the camera's BusyBox: ours,
#            fallback, kmod-stock, the crash guard (a normal boot's /proc/cmdline bind-mounted
#            over the real one), and the node modes BusyBox mdev gives
#   mutants  ours with one deliberate defect each (unless "quick") -> must be caught (a failed
#            CHECK or a transcript that differs from stock)
# qemu-system-arm comes from Ubuntu 24.04's archive (apt-get download, no root): the packages
# and their SHA-256 are pinned below. Ubuntu's -updates index keeps only the newest version of a
# package, so when apt-get cannot get a pinned version any more (or KMOD_QEMU_FROM=launchpad),
# the same files come from the Launchpad librarian, which keeps every published build; the
# SHA-256 pins are checked either way.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
KM=$(cd "$HERE/.." && pwd)
REPO=$(cd "$KM/../.." && pwd)
W=${KMOD_WORK:-$HOME/cctv-kmod}
OUT=${KMOD_OUT:-$KM/out}
for d in "$W" "$OUT"; do
  case "$d" in /?*) ;; *) echo "ERROR: KMOD_WORK and KMOD_OUT must be absolute paths (got '$d')"; exit 1 ;; esac
done
B=$W/build
T=$W/tests
STOCK=$REPO/extract/data/modules
MODE=${1:-full}
MK=(make -s -j"$(nproc)" ARCH=arm CROSS_COMPILE=arm-linux-gnueabihf- LOCALVERSION=)
QEMU_DEBS="
06184a21b9c8dc573ab6d255e9826cc4732df90e56bd65c52e92ad640af4d60a qemu-system-arm=1:8.2.2+ds-0ubuntu1.18
433212b33e26d424605c01cec1de33b63f2cc12870987b4cb7b3625baba66a19 libaio1t64=0.3.113-6build1.1
c6629b49c79343fb11ae404aeaa3156f051168da6c6d3d9d8d516acd94705061 libdaxctl1=77-2ubuntu2
8489558105ee1d1c65ae6e0f1bac0e9b15f314a68f106ee9a63c89821242bd8e libibverbs1=50.0-2ubuntu0.2
4eab53588a8fa9e3192635e118c2d91bc069cde46a4a3785c77a0bb1ae001d02 libndctl6=77-2ubuntu2
15b3f61db753dc3db6f62f4259f8b822299343e500886776486612a13a2ed247 libnl-3-200=3.7.0-0.3build1.1
c9dbd29cb7fdcf1a0587726cbc5432a7d3e81242108dfcfa2dd6716c44c74d4d libnl-route-3-200=3.7.0-0.3build1.1
f333b8edf6f0b705c19f2a67008194df66f7aab0fa2350dc98510569a033ff29 libnuma1=2.0.18-1ubuntu0.24.04.1
8f1be1cc834a98f0cf5c0950153f7f939a0c2c92095e98cd7bb40c752c545c1b libpmem1=1.13.1-1.1ubuntu2
7b7cc2fa16564bf301751b43d05d16f0846288b080d9a25a92a691d0df33fc68 librdmacm1t64=50.0-2ubuntu0.2
4efa2d1c509de4d10fe965e86a3d864bf542996caf476d9111fd882c73857164 libslirp0=4.7.0-1ubuntu3.1
c2aef62accee92a06263c3ad4ef46132c13e409b54296c44792a20491830a7b0 liburing2=2.5-1build1"

[ -f "$B/arch/arm/boot/zImage" ] && [ -x "$B/usr/gen_init_cpio" ] || { echo "ERROR: run build_kmod.sh first"; exit 1; }
[ -f "$OUT/motor.ko" ] && [ -f "$OUT/gpio_driver.ko" ] || { echo "ERROR: no modules in $OUT"; exit 1; }
mkdir -p "$T"

echo "== qemu-system-arm (Ubuntu packages, pinned)"
Q="$W/qemu"
if [ ! -x "$Q/root/usr/bin/qemu-system-arm" ]; then
  rm -rf "$Q"; mkdir -p "$Q/deb" "$Q/root"
  if [ "${KMOD_QEMU_FROM:-apt}" = launchpad ] ||
     ! ( cd "$Q/deb" && apt-get download $(echo "$QEMU_DEBS" | awk 'NF {print $2}') >/dev/null ); then
    echo "   the pinned packages from the Launchpad librarian (KMOD_QEMU_FROM=launchpad, or apt-get failed)"
    rm -f "$Q"/deb/*
    echo "$QEMU_DEBS" | while read -r sum pkg; do
      [ -n "$sum" ] || continue
      v=${pkg#*=}; f="${pkg%%=*}_${v#*:}_amd64.deb"          # pool file name: no epoch
      curl -fsSL -o "$Q/deb/$f" "https://launchpad.net/ubuntu/+archive/primary/+files/$f" ||
        { echo "ERROR: cannot download $f"; exit 1; }
    done
  fi
  echo "$QEMU_DEBS" | while read -r sum pkg; do
    [ -n "$sum" ] || continue
    f=$(ls "$Q/deb/${pkg%%=*}_"*.deb)
    echo "$sum  $f" | sha256sum -c --quiet - || { echo "ERROR: $f"; exit 1; }
    dpkg -x "$f" "$Q/root"
  done
fi
QEMU="$Q/root/usr/bin/qemu-system-arm"
export LD_LIBRARY_PATH="$Q/root/usr/lib/x86_64-linux-gnu:$Q/root/lib/x86_64-linux-gnu"
"$QEMU" --version | sed -n 1p | sed 's/^/   /'

echo "== test program"
arm-linux-gnueabihf-gcc -static -O2 -Wall -Werror -o "$T/kmodtest" "$HERE/kmodtest.c"

# build one deliberately broken copy of our modules: mutant <name> <file> <sed expression> [-z]
# (-z: the whole file is one sed "line", for edits across lines)
mutant() {
  local d="$T/mut-$1"
  rm -rf "$d"; mkdir -p "$d"
  cp "$KM/src/motor.c" "$KM/src/gpio_driver.c" "$KM/src/Kbuild" "$d/"
  sed -i ${4:-} -e "$3" "$d/$2"
  if cmp -s "$d/$2" "$KM/src/$2"; then echo "ERROR: mutant $1 changed nothing"; exit 1; fi
  "${MK[@]}" -C "$B" M="$d" modules > "$d/build.log" 2>&1 || { cat "$d/build.log"; exit 1; }
}

# run <name> <motor.ko> <gpio_driver.ko>: boot qemu, keep the guest's output in $T/<name>.log
# (EXTRA_FILES: more "<path in guest> <file>" lines, or gen_init_cpio "dir"/"slink" lines;
#  EXTRA_ARGS: more kernel arguments)
run() {
  local name=$1 r="$T/$1.root" g f d p
  rm -rf "$r"; mkdir -p "$r"
  cat > "$r/list" <<EOF
dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
dir /proc 0755 0 0
dir /sys 0755 0 0
dir /m 0755 0 0
file /init $T/kmodtest 0755 0 0
file /m/motor.ko $2 0644 0 0
file /m/gpio_driver.ko $3 0644 0 0
EOF
  while read -r g f; do
    case "$g" in
      "") continue ;;
      dir|slink) echo "$g $f" >> "$r/list"; continue ;;
    esac
    d=$(dirname "$g"); p=""
    for c in ${d//\// }; do                 # every parent directory, outermost first
      p="$p/$c"; grep -q "^dir $p " "$r/list" || echo "dir $p 0755 0 0" >> "$r/list"
    done
    echo "file $g $f 0755 0 0" >> "$r/list"
  done <<< "${EXTRA_FILES:-}"
  "$B/usr/gen_init_cpio" "$r/list" | gzip -9 > "$r/initramfs.gz"
  timeout 900 "$QEMU" -M virt -cpu cortex-a7 -m 128 -nographic -no-reboot -monitor none -nic none \
    -kernel "$B/arch/arm/boot/zImage" -initrd "$r/initramfs.gz" \
    -append "console=ttyAMA0 loglevel=1 panic=-1 oops=panic gpio_mockup.gpio_mockup_ranges=0,64 ${EXTRA_ARGS:-}" \
    < /dev/null > "$T/$name.log" 2>&1 || true
  tr -d '\r' < "$T/$name.log" | sed -n '/^=== BEGIN/,/^=== END/p' > "$T/$name.out"
  grep -q '^=== END' "$T/$name.out" || { echo "   $name: guest did not finish (see $T/$name.log)"; tail -n 20 "$T/$name.log"; return 1; }
  sed -n 's/^=== RESULT /   '"$name"': /p' "$T/$name.out"
}

# the part of a transcript that must be identical for stock and ours
transcript() {
  { grep -E '^(OBS|KLOG|CHECK) ' "$1" || true; } | sed -E 's/^(CHECK [^ ]+ (PASS|FAIL)).*/\1/' |
    { grep -vE '^CHECK (M15\.coils_off|G9\.export_kept) ' || true; }
}

fail=0
echo "== ours"
run ours "$OUT/motor.ko" "$OUT/gpio_driver.ko" || fail=1
grep -q '^=== RESULT PASS' "$T/ours.out" || { grep '^CHECK [^ ]* FAIL' "$T/ours.out" | sed 's/^/   /'; fail=1; }

echo "== stock (the camera's modules in the same kernel)"
run stock "$STOCK/motor.ko" "$STOCK/gpio_driver.ko" || fail=1
grep -q '^=== RESULT PASS' "$T/stock.out" || { grep '^CHECK [^ ]* FAIL' "$T/stock.out" | sed 's/^/   /'; fail=1; }

echo "== differential: stock vs ours (OBS, KLOG and the verdict of every CHECK)"
transcript "$T/stock.out" > "$T/stock.tr"
transcript "$T/ours.out" > "$T/ours.tr"
if diff -u "$T/stock.tr" "$T/ours.tr" > "$T/diff.txt"; then
  echo "   identical: $(wc -l < "$T/ours.tr") lines ($(grep -c '^KLOG' "$T/ours.tr") kernel log lines)"
else
  echo "   DIFFERENT:"; sed 's/^/   /' "$T/diff.txt" | head -n 60; fail=1
fi
echo "   allowed differences (documented in INTEGRATION.md):"
paste -d'|' <(grep '^DIFF-ALLOWED' "$T/stock.out") <(grep '^DIFF-ALLOWED' "$T/ours.out") |
  sed 's/^DIFF-ALLOWED \([^ ]*\) \(.*\)|DIFF-ALLOWED [^ ]* \(.*\)$/     \1: stock "\2", ours "\3"/'

echo "== fallback: our motor.ko failing at load (3 places in its init), then the stock one;"
echo "   S97media's new lines (tests/s97media_modules.sh) run by the camera's BusyBox"
mutant fault1 motor.c 's/^\tstepper_class = class_create(THIS_MODULE, "stepper");$/\tstepper_class = ERR_PTR(-ENOMEM);/'
mutant fault2 motor.c 's/^\t\tm->dev = device_create(stepper_class, NULL, devno, NULL, "stepper%d", i);$/\t\tm->dev = i ? ERR_PTR(-ENOMEM) : device_create(stepper_class, NULL, devno, NULL, "stepper%d", i);/'
mutant fault3 motor.c 's/^\tworker = kthread_run(worker_fn, NULL, "unified_stepper_ir_thread");$/\tworker = ERR_PTR(-ENOMEM); (void)worker_fn;/'
BB="$KM/../busybox/busybox"
: > "$T/empty"
# the guest's files for the S97media tests; @S97@ is the block under test
FB_FILES="/f1/motor.ko $T/mut-fault1/motor.ko
/f2/motor.ko $T/mut-fault2/motor.ko
/f3/motor.ko $T/mut-fault3/motor.ko
/s/motor.ko $STOCK/motor.ko
/bin/busybox $BB
slink /bin/sh busybox 0777 0 0
slink /bin/insmod busybox 0777 0 0
slink /bin/cat busybox 0777 0 0
slink /bin/rm busybox 0777 0 0
slink /bin/sync busybox 0777 0 0
slink /bin/sleep busybox 0777 0 0
slink /bin/mdev busybox 0777 0 0
/etc/mdev.conf $T/empty
/s97.sh @S97@
/lib/modules/cctv/motor.ko $OUT/motor.ko
/lib/modules/cctv/gpio_driver.ko $OUT/gpio_driver.ko
/mnt/data/modules/motor.ko $STOCK/motor.ko
/mnt/data/modules/gpio_driver.ko $STOCK/gpio_driver.ko
dir /mnt/persist 0755 0 0
dir /mnt/persist/cctv 0755 0 0"
EXTRA_FILES="${FB_FILES//@S97@/$HERE/s97media_modules.sh}" EXTRA_ARGS="kmodtest=fallback" \
  run fallback "$OUT/motor.ko" "$OUT/gpio_driver.ko" || fail=1
grep -q '^=== RESULT PASS' "$T/fallback.out" || { grep '^CHECK [^ ]* FAIL' "$T/fallback.out" | sed 's/^/   /'; fail=1; }

if [ "$MODE" != quick ]; then
  echo "== mutants (each must be caught)"
  mutant halfstep motor.c 's/{ 1, 1, 0, 0 }, { 0, 1, 0, 0 }/{ 0, 1, 0, 0 }, { 1, 1, 0, 0 }/'
  mutant busy0 motor.c "s/^\tcase '0':\$/\tcase '0':\n\t\tif (READ_ONCE(m->remaining)) return -EBUSY;\n\t\tfallthrough;/"
  mutant busy1 motor.c '/^\t\tif (m->remaining) {$/,/^\t\t}$/d'
  mutant irpulse motor.c '/gpiod_set_value_cansleep(ircut_b, 1);/{n;s/msleep(100);/msleep(10);/}'
  mutant irled motor.c 's/^#define GPIO_IR_LED\t20/#define GPIO_IR_LED\t19/'
  mutant limits_order motor.c 's/m->remaining ? "moving" : "idle", m->min, m->max/m->remaining ? "moving" : "idle", m->max, m->min/'
  mutant min_period motor.c 's/^#define MIN_US\t\t500/#define MIN_US\t\t100/'
  mutant coils_on motor.c 's/^\t\t\tcoils_off(&steppers\[i\]);$/\t\t\t;/'
  mutant sigvalue gpio_driver.c 's/((u32)s->group << 16) | (u32)s->pin/((u32)s->pin << 16) | (u32)s->group/'
  mutant falling gpio_driver.c 's/c->rising == 1 ? IRQF_TRIGGER_RISING : IRQF_TRIGGER_FALLING/IRQF_TRIGGER_RISING/'
  mutant noshared gpio_driver.c 's/^\tflags |= IRQF_SHARED;$/\t;/'
  mutant limit20 gpio_driver.c 's/^#define MAX_PINS\t20/#define MAX_PINS\t21/'
  # the reviewer's mutants (the first seven passed the tests before M2.default_period*, M4.*_sleep,
  # M6.min/resolution, M7.stop_nostep, M11.wake_order and the two-sided IR bounds existed)
  mutant default_2500 motor.c 's/^#define DEFAULT_US\t1200$/#define DEFAULT_US\t2500/'
  mutant min_400 motor.c 's/^#define MIN_US\t\t500$/#define MIN_US\t\t400/'
  mutant ir_on_300ms motor.c '/gpiod_set_value_cansleep(ircut_b, 1);/{n;s/^\tmsleep(100);$/\tmsleep(100);\n\tmsleep(100);/}'
  mutant ir_after_motors motor.c 's/\t\tir = atomic_xchg(&ir_request, IR_NONE);\n\t\tif (ir == IR_ON)\n\t\t\tir_switch_on();\n\t\telse if (ir != IR_NONE)\n\t\t\tir_switch_off();\n//;s/\t\t\tcoils_off(&steppers\[i\]);\n\t\t}\n\t}\nout:/\t\t\tcoils_off(\&steppers[i]);\n\t\t}\n\t\tir = atomic_xchg(\&ir_request, IR_NONE);\n\t\tif (ir == IR_ON)\n\t\t\tir_switch_on();\n\t\telse if (ir != IR_NONE)\n\t\t\tir_switch_off();\n\t}\nout:/' -z
  mutant pan_first motor.c 's/^\t\tfor (i = 0; i < NMOTORS; i++) {$/\t\tfor (i = NMOTORS - 1; i >= 0; i--) {/'
  mutant no_rw_sleep motor.c 's/^\tmsleep(10);$/\t;/'
  mutant stop_one_more motor.c "/^\tcase '3':/,/return count;/s/^\t\tm->remaining = 0;\$/\t\tm->remaining = m->remaining > 0 ? 1 : m->remaining < 0 ? -1 : 0;/"
  mutant ir_off_no50 motor.c '/gpiod_set_value_cansleep(ir_led, 0);/{n;s/^\tmsleep(50);$/\t;/}'
  mutant both_motors_at_once motor.c 's/\t\t\t\tgoto out;\n\t\t\tcoils_off(&steppers\[i\]);\n/\t\t\t\tgoto out;\n\t\t\tif (i == NMOTORS - 1) {\n\t\t\t\tcoils_off(\&steppers[0]);\n\t\t\t\tcoils_off(\&steppers[1]);\n\t\t\t}\n/' -z
  mutant gpio_out_high gpio_driver.c 's/c->val ? gpiod_direction_output(desc, 0)/c->val ? gpiod_direction_output(desc, 1)/'
  for m in halfstep busy0 busy1 irpulse irled limits_order min_period coils_on sigvalue falling noshared limit20 \
           default_2500 min_400 ir_on_300ms ir_after_motors pan_first no_rw_sleep stop_one_more ir_off_no50 \
           both_motors_at_once gpio_out_high; do
    run "mut-$m" "$T/mut-$m/motor.ko" "$T/mut-$m/gpio_driver.ko" > /dev/null || true
    transcript "$T/mut-$m.out" > "$T/mut-$m.tr"
    failed=$({ grep '^CHECK [^ ]* FAIL' "$T/mut-$m.out" || true; } | awk '{print $2}' | sort -u | tr '\n' ' ')
    differs=$(diff "$T/stock.tr" "$T/mut-$m.tr" | grep -c '^[<>]' || true)
    if [ -n "$failed" ] || [ "$differs" != 0 ]; then
      echo "   $m: caught (failed checks: ${failed:-none}; $differs transcript lines differ from stock)"
    else
      echo "   $m: NOT caught"; fail=1
    fi
  done

  echo "== S97media block mutants (each must fail a check of the block's tests; kmodtest=s97)"
  bmut() {   # <name> <sed expression>: tests/s97media_modules.sh with one defect
    sed -e "$2" "$HERE/s97media_modules.sh" > "$T/s97-$1.sh"
    if cmp -s "$T/s97-$1.sh" "$HERE/s97media_modules.sh"; then echo "ERROR: block mutant $1 changed nothing"; exit 1; fi
    EXTRA_FILES="${FB_FILES//@S97@/$T/s97-$1.sh}" EXTRA_ARGS="kmodtest=s97" \
      run "s97-$1" "$OUT/motor.ko" "$OUT/gpio_driver.ko" > /dev/null || true
    failed=$({ grep '^CHECK [^ ]* FAIL' "$T/s97-$1.out" || true; } | awk '{print $2}' | sort -u | tr '\n' ' ')
    if [ -n "$failed" ]; then echo "   $1: caught (failed checks: $failed)"; else echo "   $1: NOT caught"; fail=1; fi
  }
  bmut no_timer 's|sleep 600; rm -f $kmod_try; sync -f /mnt/persist )|sleep 600 )|'
  bmut sticky 's|^ *rm -f $kmod_try; sync -f /mnt/persist$|             :|'
  bmut no_fallback 's|^ *kmod_why="crash guard: the last boot with ours ended within 10 minutes"$|             :|'
  bmut guard_in_ram_test 's|\*" console=ttyAMA0"\*) ;;|*" console=none"*) ;;|'
fi

[ "$fail" = 0 ] && echo "== ALL TESTS PASSED (logs: $T)" || { echo "== TESTS FAILED (logs: $T)"; exit 1; }
