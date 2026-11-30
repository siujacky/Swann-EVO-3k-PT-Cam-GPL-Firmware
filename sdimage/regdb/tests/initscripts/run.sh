#!/bin/bash
# Sandboxed dry run of the boot scripts that touch the hardware (no root needed, nothing outside
# the namespace changes, the camera is not involved):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/tests/initscripts/run.sh [OVERLAY_DIR]
# OVERLAY_DIR defaults to /mnt/c/cctv-1/sdimage/overlay; it can also be an unpacked image
# (tests/image/run.sh passes one). Scripts get the modes build.sh gives them (755), or, from an
# image, the modes they have there.
#
#  1. stock S00devs + S01udev + S04gpio (from dump/sd/rootfs.bin) against ours, in the order rcS
#     runs them, each in a fresh fake root: the image's own BusyBox (ARM, qemu-arm-static) in a
#     private user + mount + pid namespace, with a fake /sys/class/gpio that behaves like the
#     kernel's (prelude.sh), a fake /dev (as the kernel's devtmpfs leaves it, or empty) and stubs
#     for mknod, mount, mkdir, mdev, ifconfig, sleep, devmem, insmod and fw_printenv (stub.sh).
#     Ours are started exactly as rcS starts them ("$i start"): the kernel reads their "#!" line
#     and permission bits, the fake root's /bin/sh (sh_wrapper.sh) adds the trace prelude. The
#     stock reference (its S04gpio has no "#!" line) is sourced after the prelude. Every script
#     gets a terminal as stdin (tty_run.py), like rcS's console: a command started in the
#     background gets /dev/null instead and is logged as NOTTY.
#     Six U-Boot environments (wlan_mac set / missing / empty / blank / fw_printenv failing /
#     two matching lines) x two /dev states. For every run the trace must explain the final fake
#     tree (trace.py check), the effective actions (every sysfs/proc write, mknod, mkdir, mount,
#     ifconfig, sleep, fw_printenv, mdev) of stock and ours must be identical, and the raw traces
#     may differ only by the intended removals: mknod calls on nodes that already existed
#     (EEXIST), the refused value write to input GPIO 16 (EPERM), "mkdir" -> "mkdir -p".
#  2. invariants of ours: no value is ever written to GPIO 16, devmem never runs, nothing runs in
#     the background (every command is waited for, as in stock), every script ends with status 0.
#  3. rcS, started as init starts it (exec, its own "#!" line): /dev/null is bound over each
#     /proc/flash/regop file before the first S-script runs; no regop folder = nothing happens;
#     no /dev/null = a warning, no mount; plus a demo on a real procfs file that such a bind mount
#     reads empty and swallows writes (WSL's kernel).
#  4. S97media ("$i start"): the insmod sequence is the vendor loader's (stock data.bin
#     modules/load, insert_ko + insert_audio) minus xm_pm, xm_fb and xm_otp, then gpio_driver and
#     motor; xm_osal gets the stock MMZ parameters; the sensor step (the vendor enable_sensor from
#     /mnt/app, or ours from wherever in the rootfs S97media names it) runs once, after the last
#     module; the file names no module it does not load (build_parts.sh's module check reads every
#     such word, comments included).
#     Also on S97media with sdimage/enable_sensor/integration/{B,A}-S97media.diff applied, when
#     they apply (B must pass; A - no enable_sensor - only with S12_MEDIA_NO_ENABLE_SENSOR=1).
#  5. mutation tests: broken variants of our scripts must make the checks above FAIL.
#  6. on every overlay script: the "#!" interpreter is one the image has, BusyBox "sh -n".
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
STOCK_ROOTFS=/mnt/c/cctv-1/dump/sd/rootfs.bin
STOCK_DATA=/mnt/c/cctv-1/dump/sd/data.bin
if [ -z "${S12_IN_NS:-}" ]; then
  # unpack the stock inputs first: unsquashfs cannot chown inside the user namespace
  T=$(mktemp -d "$HOME/s12-initscripts.XXXXXX")
  unsquashfs -q -no-xattrs -d "$T/stockfs" "$STOCK_ROOTFS" etc/init.d >/dev/null || { echo "cannot unpack $STOCK_ROOTFS"; rm -rf "$T"; exit 2; }
  unsquashfs -q -no-xattrs -d "$T/stockdata" "$STOCK_DATA" modules/load >/dev/null || { echo "cannot unpack $STOCK_DATA"; rm -rf "$T"; exit 2; }
  exec unshare -rmpf --mount-proc env S12_IN_NS=1 S12_T="$T" bash "$0" "$@"
fi
T=$S12_T
OVL=${1:-/mnt/c/cctv-1/sdimage/overlay}
SD=/mnt/c/cctv-1/sdimage
BB=$SD/busybox/busybox
APPLETS=$SD/busybox/applets.txt
cleanup() { grep " $T" /proc/self/mounts | awk '{print $2}' | sort -r | xargs -r -n1 umount -l 2>/dev/null; rm -rf "$T"; }
trap cleanup EXIT
PY="python3 -I $HERE/trace.py"
TTY="python3 -I $HERE/tty_run.py"
FAILS=0
fail() { echo "FAIL: $*"; FAILS=$((FAILS + 1)); }
pass() { echo "PASS: $*"; }
# modes: from an unpacked image keep the image's; from the overlay give what build.sh gives
# (chmod 755 "$R"/etc/init.d/*)
if [ -e "$OVL/bin/busybox" ]; then MODES=image; else MODES=build.sh; fi
install_script() {   # $1 = source, $2 = destination, $3 = mode reference (default $1)
  sed 's/\r$//' "$1" > "$2"                                        # as build.sh copies it
  if [ $MODES = image ]; then chmod --reference="${3:-$1}" "$2"; else chmod 755 "$2"; fi
}

echo "== inputs (modes: $MODES)"
mkdir -p "$T/src/stock" "$T/src/ours"
for s in S00devs S01udev S04gpio; do
  cp "$T/stockfs/etc/init.d/$s" "$T/src/stock/$s"
  [ -f "$OVL/etc/init.d/$s" ] || { echo "missing $OVL/etc/init.d/$s"; exit 2; }
  install_script "$OVL/etc/init.d/$s" "$T/src/ours/$s"
done
( cd "$T/src" && for f in stock/* ours/*; do echo "   $(sha256sum "$f" | cut -c1-64)  $(stat -c %a "$f")  $f"; done )
echo "   busybox: $(sha256sum "$BB" | cut -c1-16)... ($(qemu-arm-static "$BB" 2>&1 | sed -n 1p | cut -c1-40))"

mkroot() {   # $1 = root, $2 = devtmpfs | empty
  local R=$1 p c
  mkdir -p "$R"/{bin,sbin,usr/bin,usr/sbin,usr/libexec,etc/init.d,trace,tmp,var,run,mnt/config,.proc}
  cp "$BB" "$R/bin/busybox.arm"
  printf '#!/usr/libexec/qemu-arm-static /bin/busybox.arm\n' > "$R/bin/busybox"
  chmod 755 "$R/bin/busybox"
  cp /usr/bin/qemu-arm-static "$R/usr/libexec/"
  while read -r p; do
    p=${p#/}; [ -n "$p" ] || continue
    mkdir -p "$R/$(dirname "$p")"; ln -sfn /bin/busybox "$R/$p"
  done < "$APPLETS"
  [ -L "$R/bin/ash" ] || { echo "no /bin/ash applet"; exit 2; }
  rm -f "$R/bin/sh"; install -m 755 "$HERE/sh_wrapper.sh" "$R/bin/sh"   # adds the prelude (see there)
  install -m 755 "$HERE/stub.sh" "$R/trace/stub.sh"
  for c in mknod mount mkdir mdev ifconfig sleep devmem insmod rmmod; do
    p=$(grep -E "(^|/)$c\$" "$APPLETS" | head -n 1); p=${p#/}
    [ -n "$p" ] || { echo "no applet $c"; exit 2; }
    ln -sfn /trace/stub.sh "$R/$p"
  done
  ln -sfn /trace/stub.sh "$R/bin/fw_printenv"
  cp "$HERE/prelude.sh" "$R/trace/prelude.sh"
  mkdir -p "$R/sys/class/gpio" "$R/proc/sys/kernel" "$R/dev"
  : > "$R/sys/class/gpio/export"; : > "$R/sys/class/gpio/unexport"
  : > "$R/proc/sys/kernel/hotplug"
  if [ "$2" = devtmpfs ]; then     # what the kernel's devtmpfs holds before init (boot log: mknod
    printf 'c 5 1\n'    > "$R/dev/console"    # "File exists" for these four, not for ttyS000)
    printf 'c 204 64\n' > "$R/dev/ttyAMA0"
    printf 'c 204 65\n' > "$R/dev/ttyAMA1"
    printf 'c 1 3\n'    > "$R/dev/null"
  fi
  : > "$R/trace/log"
  mount --rbind /proc "$R/.proc"
}

runscripts() {   # $1 = root, $2 = exec | source, then script paths inside it (argument "start")
  local R=$1 how=$2 s; shift 2
  for s in "$@"; do
    if [ "$how" = exec ]; then   # as rcS starts them: "$i start" (the kernel reads the "#!" line)
      $TTY env -i PATH=/bin:/sbin:/usr/bin:/usr/sbin chroot "$R" /bin/ash -c 'i=$0; $i start' "$s"
    else                         # the stock reference: sourced after the prelude
      $TTY env -i PATH=/bin:/sbin:/usr/bin:/usr/sbin chroot "$R" /bin/ash -c ". /trace/prelude.sh; set -- start; . $s"
    fi >> "$R/trace/console" 2>&1
    echo "rc=$? $s" >> "$R/trace/rcs"
  done
}

setenv() {   # $1 = root, $2 = scenario
  local R=$1
  case "$2" in
    mac)      printf 'baudrate=115200\nbootdelay=1\nwlan_mac=02:11:22:33:44:55\nstdin=serial\n' > "$R/trace/fw_env" ;;
    nomac)    printf 'baudrate=115200\nbootdelay=1\nstdin=serial\n' > "$R/trace/fw_env" ;;
    emptymac) printf 'baudrate=115200\nwlan_mac=\n' > "$R/trace/fw_env" ;;
    blankmac) printf 'baudrate=115200\nwlan_mac= \n' > "$R/trace/fw_env" ;;
    fwfail)   : > "$R/trace/fw_env"; echo 1 > "$R/trace/fw_rc" ;;
    twomac)   printf 'wlan_mac=02:11:22:33:44:55\nwlan_mac_bak=02:66:77:88:99:aa\n' > "$R/trace/fw_env" ;;
  esac
}

ALLOW=(--allow-stock '^MKNOD /dev/(console|ttyAMA0|ttyAMA1|null) [a-z] [0-9]+ [0-9]+ EEXIST$'
       --allow-stock '^W /sys/class/gpio/gpio16/value 0 EPERM$'
       --allow-stock '^CMD mkdir /dev/pts rc=0$' --allow-ours '^CMD mkdir -p /dev/pts rc=0$')

trio() {   # $1 = root, $2 = folder with S00devs S01udev S04gpio, $3 = env, $4 = dev, $5 = exec | source
  local R=$1                                 # (env mac + devtmpfs: real sleeps, to check them too)
  mkroot "$R" "$4"
  cp --preserve=mode "$2/S00devs" "$2/S01udev" "$2/S04gpio" "$R/etc/init.d/"
  setenv "$R" "$3"
  [ "$3-$4" = mac-devtmpfs ] && touch "$R/trace/real_sleep"
  $PY snap "$R" "$R/trace/before.json"
  runscripts "$R" "$5" /etc/init.d/S00devs /etc/init.d/S01udev /etc/init.d/S04gpio
  $PY check "$R" "$R/trace/before.json" "$R/trace/log" > "$R/trace/check.txt" 2>&1
}

invariants() {   # $1 = log of ours
  if grep -q '^W /sys/class/gpio/gpio16/value ' "$1"; then echo "a value was written to GPIO 16"; return 1; fi
  if grep -q '^CMD devmem' "$1"; then echo "devmem ran"; return 1; fi
  if grep -q '^NOTTY ' "$1"; then
    echo "started in the background, not waited for: $(grep '^NOTTY ' "$1" | cut -d' ' -f2- | tr '\n' ';')"; return 1
  fi
  return 0
}

echo
echo "== 1+2. S00devs, S01udev, S04gpio: stock (sourced) vs ours (started as rcS starts them)"
ENVS="mac nomac emptymac blankmac fwfail twomac"
for env in $ENVS; do
  for dev in devtmpfs empty; do
    trio "$T/run-$env-$dev-stock" "$T/src/stock" "$env" "$dev" source &
    trio "$T/run-$env-$dev-ours" "$T/src/ours" "$env" "$dev" exec &
    wait
  done
done
for env in $ENVS; do
  for dev in devtmpfs empty; do
    echo "-- fw_printenv: $env, /dev: $dev"
    for side in stock ours; do
      R=$T/run-$env-$dev-$side
      if grep -q '^trace complete' "$R/trace/check.txt"; then :; else fail "$env/$dev/$side: $(cat "$R/trace/check.txt")"; fi
    done
    # (stock S00devs ends with the status of its last mknod: 1 when /dev/null exists; rcS ignores it)
    bad=$(grep -v '^rc=0 ' "$T/run-$env-$dev-ours/trace/rcs")
    [ -z "$bad" ] || fail "$env/$dev/ours: a script ended with an error: $bad"
    ! grep -q '^NOTTY ' "$T/run-$env-$dev-stock/trace/log" || fail "$env/$dev/stock: background commands in the reference run"
    if $PY compare "$T/run-$env-$dev-stock/trace/log" "$T/run-$env-$dev-ours/trace/log" "${ALLOW[@]}"; then
      pass "$env/$dev: same effective actions as stock (traces complete)"
    else
      fail "$env/$dev: differs from stock"
    fi
    why=$(invariants "$T/run-$env-$dev-ours/trace/log") || fail "$env/$dev: $why"
  done
done
R=$T/run-mac-devtmpfs-ours
echo "-- effective actions of ours (wlan_mac set, devtmpfs; real sleeps):"
$PY effects "$R/trace/log" | sed 's/^/   /'
echo "-- console of ours (same run):"
sed 's/^/   /' "$R/trace/console"
echo "-- console of stock (same run):"
sed 's/^/   /' "$T/run-mac-devtmpfs-stock/trace/console"
echo "-- GPIO order (export writes), stock vs ours:"
for side in stock ours; do
  echo "   $side: $(sed -n 's#^W /sys/class/gpio/export \([0-9]*\) ok$#\1#p' "$T/run-mac-devtmpfs-$side/trace/log" | tr '\n' ' ')"
done

echo
echo "== 3. rcS (started as init starts it): raw flash interface (/proc/flash/regop)"
rcs_root() {   # $1 = root, $2 = rcS file, $3 = regop yes|no, $4 = devnull yes|no
  local R=$1
  mkroot "$R" devtmpfs
  rm -f "$R/dev/null"
  if [ "$4" = yes ]; then : > "$R/dev/null"; mount --bind /dev/null "$R/dev/null"; fi
  if [ "$3" = yes ]; then
    mkdir -p "$R/proc/flash/regop"
    printf 'regop status\n' > "$R/proc/flash/regop/spinor"
    printf 'regop data\n' > "$R/proc/flash/regop/spinor.data"
  fi
  : > "$R/proc/sys/kernel/panic"; : > "$R/proc/sys/kernel/panic_on_oops"
  printf 'test image\n' > "$R/etc/sd-image-version"
  install_script "$2" "$R/etc/init.d/rcS" "$OVL/etc/init.d/rcS"
  for s in S00first S50second; do
    printf '#!/bin/sh\necho "RUN %s $1" >> /trace/log\n' "$s" > "$R/etc/init.d/$s"; chmod 755 "$R/etc/init.d/$s"
  done
  $PY snap "$R" "$R/trace/before.json"
  # BusyBox init: "::sysinit:/etc/init.d/rcS" has no shell characters, so init execs the file
  $TTY env -i PATH=/bin:/sbin:/usr/bin:/usr/sbin chroot "$R" /etc/init.d/rcS > "$R/trace/console" 2>&1
  echo "rc=$?" > "$R/trace/rcs"
  $PY check "$R" "$R/trace/before.json" "$R/trace/log" > "$R/trace/check.txt" 2>&1
}
rcs_verdict() {   # $1 = root, $2 = case -> 0 if the case's expectations hold
  local R=$1 L=$1/trace/log
  grep -qx 'rc=0' "$R/trace/rcs" || { echo "rcS ended with $(cat "$R/trace/rcs")"; return 1; }
  grep -q '^trace complete' "$R/trace/check.txt" || { echo "trace: $(cat "$R/trace/check.txt")"; return 1; }
  first_run=$(grep -n '^RUN S00first start$' "$L" | cut -d: -f1)
  [ -n "$first_run" ] && grep -q '^RUN S50second start$' "$L" || { echo "the S-scripts did not run in order"; return 1; }
  case "$2" in
    hide)
      for f in spinor spinor.data; do
        m=$(grep -n -x -F "MOUNT [-o][bind][/dev/null][/proc/flash/regop/$f]" "$L" | cut -d: -f1)
        [ -n "$m" ] && [ "$m" -lt "$first_run" ] || { echo "no bind mount over $f before the first S-script"; return 1; }
        grep -q "raw flash interface hidden: /proc/flash/regop/$f\$" "$R/trace/console" || { echo "no 'hidden' line for $f"; return 1; }
        n=$(chroot "$R" /bin/busybox cat "/proc/flash/regop/$f" | wc -c)
        [ "$n" = 0 ] || { echo "$f still reads $n bytes"; return 1; }
        chroot "$R" /bin/ash -c "echo cmd=0x9f,read > /proc/flash/regop/$f" || { echo "write to hidden $f failed"; return 1; }
        umount "$R/proc/flash/regop/$f" || { echo "cannot unmount $f"; return 1; }
      done
      # below the bind mounts the regop files are untouched: the writes went to /dev/null
      [ "$(cat "$R/proc/flash/regop/spinor")" = "regop status" ] && [ "$(cat "$R/proc/flash/regop/spinor.data")" = "regop data" ] \
        || { echo "a write reached a regop file"; return 1; } ;;
    noregop)
      ! grep -q '^MOUNT' "$L" || { echo "mounted something without a regop folder"; return 1; }
      ! grep -q 'WARNING' "$R/trace/console" || { echo "warned without a regop folder"; return 1; } ;;
    nonull)
      ! grep -q '^MOUNT' "$L" || { echo "mounted without a /dev/null"; return 1; }
      [ "$(grep -c 'WARNING: raw flash interface NOT hidden' "$R/trace/console")" = 2 ] || { echo "no warnings"; return 1; } ;;
  esac
  grep -q '^W /proc/sys/kernel/panic 10 ok$' "$L" && grep -q '^W /proc/sys/kernel/panic_on_oops 1 ok$' "$L" \
    || { echo "panic settings missing"; return 1; }
  ! grep -q '^NOTTY ' "$L" || { echo "rcS started a command in the background"; return 1; }
  return 0
}
for c in hide:yes:yes noregop:no:yes nonull:yes:no; do
  IFS=: read -r name regop devnull <<< "$c"
  rcs_root "$T/rcs-$name" "$OVL/etc/init.d/rcS" "$regop" "$devnull"
  if why=$(rcs_verdict "$T/rcs-$name" "$name"); then pass "rcS $name"; else fail "rcS $name: $why"; sed 's/^/   /' "$T/rcs-$name/trace/console"; fi
done
echo "-- rcS console (hide case):"; sed 's/^/   /' "$T/rcs-hide/trace/console"
echo "-- a bind mount of /dev/null over a real procfs file (WSL kernel $(uname -r); the camera's 5.10: RAM test)"
mkdir -p "$T/procdemo"; mount -t proc proc "$T/procdemo"
before=$(wc -c < "$T/procdemo/version")
if mount --bind /dev/null "$T/procdemo/version" && [ -c "$T/procdemo/version" ] \
   && [ "$(wc -c < "$T/procdemo/version")" = 0 ] && echo probe > "$T/procdemo/version"; then
  pass "procfs file ($before bytes) reads 0 bytes and accepts writes after the bind; umount undoes it"
else
  fail "bind mount over a procfs file"
fi
umount "$T/procdemo/version" 2>/dev/null; umount "$T/procdemo" 2>/dev/null

echo
echo "== 4. S97media: module list, sensor step, module names"
vendor=$(awk '/^insert_audio\(\)/{f="a"} /^insert_ko\(\)/{f="k"} /^}/{f=""}
              f && /insmod [a-z0-9_]+\.ko/ {for(i=1;i<=NF;i++) if($i ~ /\.ko$/){sub(/\.ko$/,"",$i); L[f]=L[f]" "$i}}
              f=="k" && /^[ \t]*insert_audio[ \t]*$/ {L[f]=L[f]" @audio"}
              END{s=L["k"]; sub(/@audio/, L["a"], s); print s}' "$T/stockdata/modules/load" | tr -s ' ' | sed 's/^ //')
echo "   vendor loader: $vendor"
want=$(for m in $vendor; do case $m in xm_pm|xm_fb|xm_otp) ;; *) printf '%s ' "$m" ;; esac; done; printf 'gpio_driver motor')
# module words as build_parts.sh's module check read them (its 19:05 version: every such word of
# S97media, comments included; it now strips comments: assets/init_refs.py). S97media naming only
# the modules it loads keeps any such check valid when a .ko file leaves the data partition.
MOD_RE='\b(xm_[a-z0-9_]+|gpio_driver|motor)\b'
media_run() {   # $1 = root, $2 = S97media
  local R=$1
  mkroot "$R" devtmpfs
  mkdir -p "$R/mnt/data/modules" "$R/mnt/app"
  printf 'mem=67M console=ttyAMA0,115200 root=/dev/ram0 rootfstype=squashfs\n' > "$R/proc/cmdline"
  install_script "$2" "$R/etc/init.d/S97media" "$OVL/etc/init.d/S97media"
  ln -sfn /trace/stub.sh "$R/mnt/app/enable_sensor"          # the vendor tool (app partition)
  ln -sfn /trace/stub.sh "$R/usr/sbin/enable_sensor"         # on the PATH
  # ours (sdimage/enable_sensor, its INTEGRATION.md diff B): wherever this S97media starts it from
  for p in $(grep -oE '(/[A-Za-z0-9._-]+)+/enable_sensor\b' "$R/etc/init.d/S97media" | sort -u); do
    case "$p" in /mnt/*|/etc/*|/trace/*|/proc/*|/sys/*|/dev/*) continue ;; esac
    mkdir -p "$R$(dirname "$p")"; ln -sfn /trace/stub.sh "$R$p"
  done
  runscripts "$R" exec /etc/init.d/S97media
}
media_verdict() {   # $1 = root
  local L=$1/trace/log have osal n es last_insmod es_at extra
  grep -qx 'rc=0 /etc/init.d/S97media' "$1/trace/rcs" || { echo "S97media ended with $(cat "$1/trace/rcs")"; return 1; }
  have=$(sed -n 's#^CMD insmod \[\(/mnt/data/modules/\)\{0,1\}\([a-z0-9_]*\)\.ko\].*#\2#p' "$L" | tr '\n' ' ' | sed 's/ $//')
  [ "$have" = "$want" ] || { echo "insmod order '$have', want '$want'"; return 1; }
  osal=$(grep '^CMD insmod \[xm_osal\.ko\]' "$L")
  [ "$osal" = "CMD insmod [xm_osal.ko][mmz_allocator=xmedia][mmz=anonymous,0,0x3c300000,61M]" ] || { echo "xm_osal: $osal"; return 1; }
  # the sensor clock/reset step: once, after the last module; the vendor tool from /mnt/app (as the
  # stock S97mpp_drivers runs it) or ours from the rootfs (enable_sensor/INTEGRATION.md diff B; its
  # path is that component's choice, so any rootfs path is accepted)
  n=$(grep -c '^CMD enable_sensor ' "$L")
  if [ "${S12_MEDIA_NO_ENABLE_SENSOR:-0}" = 1 ]; then
    [ "$n" = 0 ] || { echo "enable_sensor ran, but S12_MEDIA_NO_ENABLE_SENSOR=1 says it must not"; return 1; }
  else
    [ "$n" = 1 ] || { echo "enable_sensor ran $n times, want 1 (if enable_sensor/INTEGRATION.md diff A, without enable_sensor, was applied on purpose: run with S12_MEDIA_NO_ENABLE_SENSOR=1)"; return 1; }
    es=$(grep '^CMD enable_sensor ' "$L")
    case "$es" in
      "CMD enable_sensor  path=/mnt/app/enable_sensor cwd=/mnt/app") ;;
      "CMD enable_sensor  path=/mnt/"*) echo "sensor step '$es': the vendor tool runs from /mnt/app (cd /mnt/app && ./enable_sensor)"; return 1 ;;
      "CMD enable_sensor  path=/"*) ;;
      *) echo "sensor step '$es': want the vendor tool from /mnt/app or ours from the rootfs, without arguments"; return 1 ;;
    esac
    last_insmod=$(grep -n '^CMD insmod ' "$L" | tail -n 1 | cut -d: -f1)
    es_at=$(grep -n '^CMD enable_sensor ' "$L" | cut -d: -f1)
    [ "$es_at" -gt "$last_insmod" ] || { echo "enable_sensor ran before the last module was loaded"; return 1; }
  fi
  ! grep -q '^NOTTY ' "$L" || { echo "started in the background: $(grep '^NOTTY ' "$L" | cut -d' ' -f2- | tr '\n' ';')"; return 1; }
  # only the modules it loads may be named (MOD_RE above)
  extra=$(grep -oE "$MOD_RE" "$1/etc/init.d/S97media" | sort -u \
          | grep -vxF -f <(printf '%s\n' $have) | tr '\n' ' ')
  [ -z "$extra" ] || { echo "names modules it does not load: $extra(a module check that reads every name would require their .ko files)"; return 1; }
  return 0
}
media_run "$T/media" "$OVL/etc/init.d/S97media"
if why=$(media_verdict "$T/media"); then
  pass "S97media: vendor order minus xm_pm xm_fb xm_otp, stock MMZ parameters, sensor step last, names only loaded modules"
else fail "S97media: $why"; fi
echo "   ours: $(sed -n 's#^CMD insmod \[\(/mnt/data/modules/\)\{0,1\}\([a-z0-9_]*\)\.ko\].*#\2#p' "$T/media/trace/log" | tr '\n' ' ')"
grep -E '^CMD (insmod \[xm_osal|enable_sensor)' "$T/media/trace/log" | sed 's/^/   /'
# the enable_sensor component's S97media diffs (sdimage/enable_sensor/integration/), if they apply
for d in B A; do
  df=$SD/enable_sensor/integration/$d-S97media.diff
  [ -f "$df" ] || { echo "   (enable_sensor diff $d not found: skipped)"; continue; }
  sed 's/\r$//' "$OVL/etc/init.d/S97media" > "$T/S97media-es$d.orig"
  if ! patch -s -o "$T/S97media-es$d" "$T/S97media-es$d.orig" "$df" > "$T/es$d.patch.log" 2>&1; then
    echo "   (enable_sensor diff $d does not apply to this S97media - already merged? skipped)"; continue
  fi
  media_run "$T/media-es$d" "$T/S97media-es$d"
  if [ $d = B ]; then
    if why=$(S12_MEDIA_NO_ENABLE_SENSOR=0 media_verdict "$T/media-es$d"); then
      pass "S97media + enable_sensor diff B ($(grep '^CMD enable_sensor ' "$T/media-es$d/trace/log" | sed 's/.* path=\([^ ]*\).*/\1/')) passes"
    else fail "S97media + enable_sensor diff B: $why"; fi
  else
    if S12_MEDIA_NO_ENABLE_SENSOR=0 media_verdict "$T/media-es$d" >/dev/null; then
      fail "S97media + enable_sensor diff A passes without S12_MEDIA_NO_ENABLE_SENSOR=1"
    elif why=$(S12_MEDIA_NO_ENABLE_SENSOR=1 media_verdict "$T/media-es$d"); then
      pass "S97media + enable_sensor diff A (no enable_sensor): flagged by default, passes with S12_MEDIA_NO_ENABLE_SENSOR=1"
    else fail "S97media + enable_sensor diff A with S12_MEDIA_NO_ENABLE_SENSOR=1: $why"; fi
  fi
done

echo
echo "== 5. mutation tests (each broken variant must be caught)"
mutate() {   # $1 = name, $2 = script, $3 = sed expression or "chmod:MODE" -> 0 if the harness catches it
  local name=$1 s=$2 expr=$3 M=$T/mut-$1 caught=0 env dev R
  mkdir -p "$M"; cp --preserve=mode "$T/src/ours/"* "$M/"
  case "$expr" in
    chmod:*) chmod "${expr#chmod:}" "$M/$s"
             [ "$(stat -c %a "$M/$s")" != "$(stat -c %a "$T/src/ours/$s")" ] || { echo "   (mutation $name changed nothing)"; return 1; } ;;
    *) sed -i "$expr" "$M/$s"
       cmp -s "$M/$s" "$T/src/ours/$s" && { echo "   (mutation $name changed nothing)"; return 1; } ;;
  esac
  for c in mac:devtmpfs mac:empty blankmac:devtmpfs; do
    env=${c%%:*}; dev=${c##*:}; R=$M/run-$env-$dev
    trio "$R" "$M" "$env" "$dev" exec
    if ! $PY compare "$T/run-$env-$dev-stock/trace/log" "$R/trace/log" "${ALLOW[@]}" > "$R/trace/cmp.txt" 2>&1 \
       || ! invariants "$R/trace/log" >/dev/null || grep -qv '^rc=0 ' "$R/trace/rcs"; then
      caught=1; break
    fi
  done
  [ $caught = 1 ]
}
MUTS=(
  "wifi-power-high|S04gpio|s/set_gpio 4 out 0/set_gpio 4 out 1/"
  "led-order|S04gpio|/set_gpio 19 out 0/{h;d};/set_gpio 21 out 0/G"
  "no-mac-step|S04gpio|/ifconfig wlan0 \$wifi8188/d"
  "mac-quoted|S04gpio|s/ifconfig wlan0 \$wifi8188/ifconfig wlan0 \"\$wifi8188\"/"
  "check-quoted|S04gpio|s/check_wlan_mac \$mac/check_wlan_mac \"\$mac\"/"
  "no-power-wait|S04gpio|0,/^  sleep 1\$/{/^  sleep 1\$/d}"
  "irc-wait|S04gpio|s/sleep 0.5/sleep 0.2/"
  "button-value-write|S04gpio|s/  \[ \"\$2\" = in \] || echo/  echo/"
  "button-output|S04gpio|s/set_gpio 16 in/set_gpio 16 out 0/"
  "speaker-dropped|S04gpio|/set_gpio 17 out 0/d"
  "pin-mux-devmem|S04gpio|s/^  sleep 2\$/  sleep 2; devmem 0x20000904 32 0x400B02/"
  "ttyAMA1-minor|S00devs|s/mk ttyAMA1 204 65/mk ttyAMA1 204 66/"
  "null-dropped|S00devs|/mk null/d"
  "no-hotplug|S01udev|/kernel\/hotplug/d"
  "no-devpts|S01udev|/mount -t devpts/d"
  "no-var-run|S01udev|/mkdir -p \/var\/run/d"
  # the way rcS starts them: the "#!" line and the permission bits
  'bash-shebang|S04gpio|1s@^#!/bin/sh$@#!/bin/bash@'
  'udev-bash-shebang|S01udev|1s@^#!/bin/sh$@#!/bin/bash@'
  'not-executable|S04gpio|chmod:644'
  # commands started in the background (rcS would go on before they are done)
  'mdev-background|S01udev|s#^      mdev -s$#      mdev -s \&#'
  'mac-set-background|S04gpio|s#^  ifconfig wlan0 $wifi8188$#  ifconfig wlan0 $wifi8188 \&#'
  'power-wait-background|S04gpio|0,/^  sleep 1$/s##  sleep 1 \&#'
)
for m in "${MUTS[@]}"; do
  IFS='|' read -r name script expr <<< "$m"
  if mutate "$name" "$script" "$expr"; then pass "mutation $name ($script) is caught"; else fail "mutation $name ($script) NOT caught"; fi
done
# rcS and S97media mutations
sed '/mount -o bind \/dev\/null/s/mount -o bind/true/' "$OVL/etc/init.d/rcS" > "$T/rcS-nobind"
rcs_root "$T/rcs-mut" "$T/rcS-nobind" yes yes
if rcs_verdict "$T/rcs-mut" hide >/dev/null; then fail "mutation rcS-no-bind NOT caught"; else pass "mutation rcS-no-bind is caught"; fi
python3 -I - "$OVL/etc/init.d/rcS" "$T/rcS-late" <<'PY'
import sys, re
src = open(sys.argv[1]).read().replace('\r', '')
# move the regop block behind the S-script loop: the hiding then comes too late
m = re.search(r'\nfor f in /proc/flash/regop/\*; do\n.*?\ndone\n', src, re.S)
blk = m.group(0); src = src.replace(blk, '\n')
src = src.replace('\necho "[sd] init done"', blk + 'echo "[sd] init done"')
open(sys.argv[2], 'w').write(src)
PY
rcs_root "$T/rcs-mut2" "$T/rcS-late" yes yes
if rcs_verdict "$T/rcs-mut2" hide >/dev/null; then fail "mutation rcS-hides-too-late NOT caught"; else pass "mutation rcS-hides-too-late is caught"; fi
sed '1s@^#!/bin/sh$@#!/bin/bash@' "$OVL/etc/init.d/rcS" > "$T/rcS-bash"
rcs_root "$T/rcs-mut3" "$T/rcS-bash" yes yes
if rcs_verdict "$T/rcs-mut3" hide >/dev/null; then fail "mutation rcS-bash-shebang NOT caught"; else pass "mutation rcS-bash-shebang is caught"; fi
for mm in "drop-xm_vo|s/ xm_vo / /" "drop-xm_h264e|s/ xm_h264e / /" "keep-xm_otp|s/xm_cipher_drv /xm_cipher_drv xm_otp /" \
          "mmz-size|s/OS_MEM=67/OS_MEM=64/" "comment-names-xm_otp|s/^#  - otp: /#  - xm_otp: /" \
          "sensor-before-motor|/insmod \/mnt\/data\/modules\/motor.ko/{h;d};/enable_sensor\$/G" \
          "sensor-dropped|/enable_sensor\$/d" "sensor-background|s/enable_sensor\$/enable_sensor \&/" \
          "sensor-wrong-cwd|s#cd /mnt/app && ./enable_sensor\$#/mnt/app/enable_sensor#" \
          "bash-shebang|1s@^#!/bin/sh\$@#!/bin/bash@"; do
  IFS='|' read -r name expr <<< "$mm"
  sed "$expr" "$OVL/etc/init.d/S97media" > "$T/S97media-$name"
  if cmp -s "$T/S97media-$name" "$OVL/etc/init.d/S97media"; then
    # sensor mutations of the vendor line: nothing to change once S97media runs ours (enable_sensor
    # diff B) or no sensor step at all (diff A)
    na=""
    case $name in
      sensor-wrong-cwd) grep -q '^ *cd /mnt/app && ./enable_sensor$' "$OVL/etc/init.d/S97media" || na="it does not run the vendor tool" ;;
      sensor-*) grep -q 'enable_sensor$' "$OVL/etc/init.d/S97media" || na="it has no sensor step" ;;
    esac
    [ -n "$na" ] && { echo "   (mutation S97media-$name: not applicable, $na)"; continue; }
    fail "mutation S97media-$name changed nothing"; continue
  fi
  media_run "$T/media-$name" "$T/S97media-$name"
  if S12_MEDIA_NO_ENABLE_SENSOR=0 media_verdict "$T/media-$name" >/dev/null; then fail "mutation S97media-$name NOT caught"
  else pass "mutation S97media-$name is caught"; fi
done

echo
echo "== 6. every overlay script: its \"#!\" interpreter is in the image, BusyBox sh -n (the image's ash)"
R=$T/lint; mkroot "$R" empty
for f in "$OVL"/etc/init.d/* "$OVL"/etc/udhcpc-lan.script "$OVL"/sbin/maint-shell "$OVL"/usr/sbin/* "$OVL"/bin/fw_setenv; do
  [ -f "$f" ] && [ ! -L "$f" ] || continue
  head -c 2 "$f" | grep -q '#!' || { case "$f" in */etc/init.d/*) fail "${f#$OVL/}: no \"#!\" line (rcS execs it)" ;; esac; continue; }
  interp=$(sed -n '1s/^#! *\([^ ]*\).*/\1/p' "$f" | tr -d '\r')
  grep -qxF "${interp#/}" "$APPLETS" || { fail "${f#$OVL/}: \"#!$interp\": not a BusyBox applet of the image (no such interpreter there)"; continue; }
  case "${interp##*/}" in sh|ash) ;; *) echo "   --  ${f#$OVL/} (#!$interp, not a shell: no sh -n)"; continue ;; esac
  sed 's/\r$//' "$f" > "$R/tmp/lint"
  if out=$(chroot "$R" /bin/ash -n /tmp/lint 2>&1); then echo "   ok  ${f#$OVL/} (#!$interp)"; else fail "sh -n ${f#$OVL/}: $out"; fi
done

echo
if [ "$FAILS" = 0 ]; then echo "ALL PASSED"; exit 0; fi
echo "$FAILS FAILURE(S)"; exit 1
