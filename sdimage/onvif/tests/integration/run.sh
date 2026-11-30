#!/bin/bash
# Integration test of the ARM onvifd binary in a private namespace (no root needed):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/integration/run.sh [path/to/onvifd]
set -u
BIN=${1:-/mnt/c/cctv-1/sdimage/onvif/build/onvifd}
T=$HOME/cctv-ittest
rm -rf "$T"; mkdir -p "$T/bin"
cp "$BIN" "$T/onvifd"
cp /mnt/c/cctv-1/sdimage/onvif/tests/integration/itest.py "$T/"
for c in reboot killall busybox; do
  printf '#!/bin/sh\necho "[fake] %s $*" >&2\nexit 0\n' "$c" > "$T/bin/$c"; chmod +x "$T/bin/$c"
done
# own pid namespace too: onvifd stops every process with /usr/sbin/dropbear in its command line when
# SSH is turned off - it must only ever see this test's processes (not another test's dropbear)
exec unshare -rmnpfu --mount-proc bash -c '
  T='"$T"'
  ip link set lo up
  ip link add wlan0 type dummy
  ip link set wlan0 address 94:ba:06:aa:7d:21 multicast on
  ip addr add 192.168.4.1/24 dev wlan0
  ip link set wlan0 up
  mount -t sysfs none /sys                  # this namespace'\''s interfaces (dummy wlan0 + its MAC)
  for d in /mnt /tmp /var/log /run; do mount -t tmpfs none $d; done
  mkdir -p /mnt/persist/cctv /mnt/config /var/log/main /var/log/onvifd /run/wpa_supplicant
  printf "{\"Name\":\"SWIFI SE3KPT\",\"Motion Tracking\":0,\"Highlight Detection\":1,\"Live Video Quality\":2}" > /mnt/config/swann_config.dat
  echo station > /tmp/net_mode
  echo 192.168.4.254 > /tmp/gateway
  export PATH=$T/bin:$PATH
  ONVIF_IFACE=wlan0 qemu-arm-static $T/onvifd 8080 2> $T/onvifd.log &
  export ONVIFD_PID=$!                      # itest.py restarts onvifd with a short SSH turn-on window at the end
  sleep 3
  python3 $T/itest.py; rc=$?
  kill %1 2>/dev/null
  echo "----- onvifd log (tail)"; tail -n 25 $T/onvifd.log
  exit $rc
'
