#!/bin/bash
# Offline tests of the ARM wpa_supplicant that need no radio (WSL, no root, nothing outside changes):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/host_tests.sh [wpa_supplicant] [--not-shipped]
# Runs host_tests.py in a private user/mount/net/pid namespace (unshare -rmnpf): a dummy wlan0 with
# the camera's MAC layout, tmpfs on /tmp and /run, and a pid namespace so `killall wpa_supplicant`
# inside S99network only ever sees this test's processes. Every ARM program runs under
# qemu-arm-static and camera_kernel.py (seccomp: no IPv6 / timerfd / eventfd, like the camera).
# The real S99network functions run under the camera's BusyBox ash (sdimage/busybox/busybox).
# --not-shipped: skip the checks that tie the binary to sdimage/wpa/build-info.txt (mutant builds).
set -u
here=$(cd "$(dirname "$0")" && pwd)
BIN=${1:-$here/../wpa_supplicant}
BIN=$(readlink -f "$BIN")
shift || true
T=$(mktemp -d "$HOME/wpa_host_test.XXXXXX")            # not under /tmp: the namespace mounts a tmpfs there
trap 'rm -rf "$T"' EXIT
cp "$BIN" "$T/wpa_supplicant.bin" && chmod 755 "$T/wpa_supplicant.bin" || exit 2
# onvifd's control-socket client (sdimage/onvif/wpactl_min.c, unchanged), built for the camera ABI
Z=${ZIG_VENV:-$HOME/cctv-zig}
"$Z/bin/python" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -Wall -Wextra -Werror \
  -I"$here/../../onvif" -o "$T/wpactl_probe" "$here/wpactl_probe.c" "$here/../../onvif/wpactl_min.c" || exit 2
unshare -rmnpf --mount-proc bash -c '
  set -e
  T='"$T"'
  ip link set lo up
  ip link add wlan0 type dummy
  ip link set wlan0 address 94:ba:06:aa:7d:21
  mount -t sysfs none /sys
  mount -t tmpfs none /tmp
  mount -t tmpfs none /run                              # /var/run -> /run on WSL (and on the camera)
  [ -d /var/run/. ] || mount -t tmpfs none /var/run
  set +e
  python3 -I '"$here"'/host_tests.py "$T" "$T/wpa_supplicant.bin" '"$*"'
'
