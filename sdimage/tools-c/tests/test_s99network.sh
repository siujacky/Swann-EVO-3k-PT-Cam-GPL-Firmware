#!/bin/bash
# SPDX-License-Identifier: MIT
# Tests of S99network's Wi-Fi checks without iwconfig (WSL, no root, nothing outside changes):
# the function definitions of the real S99network run in the image's own BusyBox ash (ARM, under
# qemu-arm-static) with the image's BusyBox applets and the ARM cctv-wpa in PATH, against
# tests/fake_wpas.py as wpa_supplicant at /var/run/wpa_supplicant/wlan0. Inside a private user +
# mount + network + PID namespace: /run (= /var/run) and /tmp are new tmpfs mounts, /dev/console
# is a scratch file, wlan0 is a dummy interface with a test MAC (ap_ssid reads
# /sys/class/net/wlan0/address), and every process still running at the end dies with the
# namespace. PATH holds only the image's applets, cctv-wpa (or not: the tests of an image built
# without it), python3 and qemu-arm-static. Radio and DHCP commands are stubbed in
# tests/s99network_harness.sh. Takes about 6-7 minutes.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/tools-c/tests/test_s99network.sh [TEST...]
#   TESTS: associated rekey miss ap_up ap_start wait_link station try main no_tools start (default: all)
#   S99NETWORK=<file> CCTV_WPA=<ARM binary> BUSYBOX=<ARM binary> override the inputs.
set -u
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/.." && pwd)
sd=$(cd "$src/.." && pwd)
NET=${S99NETWORK:-$sd/overlay/etc/init.d/S99network}
WPA=${CCTV_WPA:-$src/build/cctv-wpa}
BB=${BUSYBOX:-$sd/busybox/busybox}
QEMU=$(command -v qemu-arm-static) || { echo "FAILED: no qemu-arm-static"; exit 2; }
T=$(mktemp -d "$HOME/tools-c-net.XXXXXX")
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/bin-notools" "$T/bin-none" "$T/hostbin" "$T/startbin" "$T/hidden" "$T/scratch"
install -m 755 "$BB" "$T/busybox" && install -m 755 "$WPA" "$T/cctv-wpa.arm" || exit 2
# bin: the image's applets + cctv-wpa; bin-notools: the applets + iwconfig (an image built without
# tools-c; iwconfig emulated from STATUS, asking hidden/cctv-wpa); bin-none: the applets only
for a in $(sed 's#.*/##' "$sd/busybox/applets.txt"); do
  case $a in "["|"[[") continue ;; esac                  # ash builtins
  for d in bin bin-notools bin-none; do
    printf '#!/bin/sh\nexec %s %s/busybox %s "$@"\n' "$QEMU" "$T" "$a" > "$T/$d/$a"
    chmod 755 "$T/$d/$a"
  done
done
printf '#!/bin/sh\nexec %s %s/cctv-wpa.arm "$@"\n' "$QEMU" "$T" > "$T/bin/cctv-wpa"
cp "$T/bin/cctv-wpa" "$T/hidden/cctv-wpa"
chmod 755 "$T/bin/cctv-wpa" "$T/hidden/cctv-wpa"
install -m 755 "$here/iwconfig_emu.sh" "$T/bin-notools/iwconfig"
ln -s "$(command -v python3)" "$T/hostbin/python3"
ln -s "$QEMU" "$T/hostbin/qemu-arm-static"
# startbin (the start-up test): hostname does nothing, sleep parks the manager loop
printf '#!/bin/sh\nexec %s %s/busybox sleep 100000\n' "$QEMU" "$T" > "$T/startbin/sleep"
printf '#!/bin/sh\nexit 0\n' > "$T/startbin/hostname"
chmod 755 "$T/startbin/sleep" "$T/startbin/hostname"
# S99network's definitions: everything before its final  case "$1" in ... esac; exit 0
sed 's/\r$//' "$NET" > "$T/S99network"
sed '/^case "\$1" in$/,$d' "$T/S99network" > "$T/funcs.sh"
need="associated ap_start wait_link try_network station_mode main"
[ "${ALLOW_IWCONFIG:-}" = 1 ] || need="$need ap_up ap_state"       # new in this version
for f in $need; do
  grep -q "^$f() *{" "$T/funcs.sh" || { echo "FAILED: $f() not found in $NET"; exit 1; }
done
if [ "${ALLOW_IWCONFIG:-}" = 1 ]; then      # mutants.py: the v0.7 script, iwconfig emulated
  install -m 755 "$here/iwconfig_emu.sh" "$T/bin/iwconfig"
  echo "== iwconfig emulated from wpa_supplicant's STATUS (tests/iwconfig_emu.sh)"
elif grep -n '^[^#]*\biwconfig\b' "$T/funcs.sh" | grep -v '# v0.7 fallback$'; then
  echo "FAILED: S99network runs iwconfig outside its fallback for an image without cctv-wpa"; exit 1
fi
echo "== $NET ($(sha256sum < "$NET" | cut -c1-16)...), cctv-wpa $(sha256sum < "$WPA" | cut -c1-16)..., busybox $(sha256sum < "$BB" | cut -c1-16)..."
unshare -rmnpf --mount-proc bash -c '
  here=$1 T=$2 QEMU=$3; shift 3
  ip link set lo up && ip link add wlan0 type dummy && ip link set wlan0 address 02:00:5e:00:12:34 &&
    ip link set wlan0 up || exit 2
  mount -t sysfs none /sys && mount -t tmpfs -o mode=755 none "$(readlink -f /var/run)" &&
    mount -t tmpfs -o mode=1777 none /tmp || exit 2
  touch "$T/console" && mount --bind "$T/console" /dev/console || exit 2
  cd /
  PATH=$T/bin:$T/hostbin HARNESS_DIR=$here HARNESS_BINS=$T NET_SCRIPT=$T/S99network \
    "$QEMU" "$T/busybox" sh "$here/s99network_harness.sh" "$T/funcs.sh" "$T/scratch" "$@"
' _ "$here" "$T" "$QEMU" "$@"
rc=$?
[ $rc = 0 ] && echo "S99network: ALL PASSED" || echo "S99network: FAILED"
exit $rc
