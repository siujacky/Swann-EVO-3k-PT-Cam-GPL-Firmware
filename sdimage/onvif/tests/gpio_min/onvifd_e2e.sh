#!/bin/bash
# End-to-end check of gpio_min inside the real ARM onvifd (qemu-arm-static): the reset button
# and the status lights as onvifd drives them, against a fake /sys/class/gpio (a tmpfs with
# plain files) in a private user/mount/net namespace. Nothing outside the namespace changes.
# Also the SSH turn-on confirmation by the button (POST /api/ssh enabled=1, then a short press;
# onvifd_e2e.py restarts onvifd with CCTV_SSH_CONFIRM_MS=3000 for the deadline).
# The integration test cannot cover this: its namespace has no GPIO, so onvifd disables the UI.
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/gpio_min/onvifd_e2e.sh /mnt/c/.../onvifd
set -u
BIN=${1:?usage: onvifd_e2e.sh path/to/onvifd (ARM build)}
here=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "$HOME/gpio_e2e.XXXXXX")           # not under /tmp: the namespace mounts a tmpfs there
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
cp "$BIN" "$T/onvifd" && chmod +x "$T/onvifd" || exit 2
cp "$here/onvifd_e2e.py" "$T/"
for c in reboot killall busybox; do
    printf '#!/bin/sh\necho "[fake] %s $*" >&2\nexit 0\n' "$c" > "$T/bin/$c"
    chmod +x "$T/bin/$c"
done
# own pid namespace too: onvifd stops every process with /usr/sbin/dropbear in its command line when
# SSH is turned off - it must only ever see this test's processes (not another test's dropbear)
unshare -rmnpfu --mount-proc bash -c '
  set -e
  T='"$T"'
  ip link set lo up
  ip link add wlan0 type dummy
  ip link set wlan0 address 94:ba:06:aa:7d:21 multicast on
  ip addr add 192.168.1.50/24 dev wlan0
  ip link set wlan0 up
  mount -t sysfs none /sys
  mount -t tmpfs none /sys/class/gpio            # the fake GPIO tree
  for d in /mnt /tmp /var/log /run; do mount -t tmpfs none $d; done
  mkdir -p /mnt/persist/cctv /mnt/config /var/log/main /var/log/onvifd /run/wpa_supplicant
  printf "{\"Motion Tracking\":0,\"Highlight Detection\":1,\"Live Video Quality\":2}" > /mnt/config/swann_config.dat
  echo station > /tmp/net_mode
  echo 192.168.1.1 > /tmp/gateway
  export PATH=$T/bin:$PATH
  set +e
  python3 $T/onvifd_e2e.py $T; rc=$?
  echo "----- onvifd log (tail)"; tail -n 20 $T/onvifd.log
  exit $rc
'
