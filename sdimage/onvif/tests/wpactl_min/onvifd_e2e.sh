#!/bin/bash
# End-to-end check of wpactl_min inside the real ARM onvifd (qemu-arm-static): the Wi-Fi scan
# of /api/wifi/scan (SCAN, then SCAN_RESULTS 4 s later, each over its own wpactl handle with a
# 1500 ms timeout) against fake_wpas.py at /var/run/wpa_supplicant/wlan0 - hostile SSIDs, a
# silent wpa_supplicant, none at all - in a private user/mount/net namespace.
# The integration test cannot cover this: it runs no wpa_supplicant.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/wpactl_min/onvifd_e2e.sh /mnt/c/.../onvifd
set -u
BIN=${1:?usage: onvifd_e2e.sh path/to/onvifd (ARM build)}
here=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "$HOME/wpactl_e2e.XXXXXX")         # not under /tmp: the namespace mounts a tmpfs there
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
cp "$BIN" "$T/onvifd" && chmod +x "$T/onvifd" || exit 2
cp "$here/onvifd_e2e.py" "$here/fake_wpas.py" "$T/"
for c in reboot killall busybox; do
    printf '#!/bin/sh\necho "[fake] %s $*" >&2\nexit 0\n' "$c" > "$T/bin/$c"
    chmod +x "$T/bin/$c"
done
unshare -rmnu bash -c '
  set -e
  T='"$T"'
  ip link set lo up
  ip link add wlan0 type dummy
  ip link set wlan0 address 94:ba:06:aa:7d:21 multicast on
  ip addr add 192.168.1.50/24 dev wlan0
  ip link set wlan0 up
  mount -t sysfs none /sys
  for d in /mnt /tmp /var/log /run; do mount -t tmpfs none $d; done
  mkdir -p /mnt/persist/cctv /mnt/config /var/log/main /var/log/onvifd /run/wpa_supplicant
  printf "{\"Motion Tracking\":0,\"Highlight Detection\":1,\"Live Video Quality\":2}" > /mnt/config/swann_config.dat
  echo station > /tmp/net_mode
  echo 192.168.1.1 > /tmp/gateway
  export PATH=$T/bin:$PATH
  set +e
  python3 $T/onvifd_e2e.py $T; rc=$?
  echo "----- onvifd log (tail)"; tail -n 12 $T/onvifd.log
  exit $rc
'
