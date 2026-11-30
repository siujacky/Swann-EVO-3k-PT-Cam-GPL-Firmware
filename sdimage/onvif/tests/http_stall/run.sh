#!/bin/bash
# onvifd's HTTP server is single-threaded and the same loop feeds the 60 s hardware watchdog.
# Checks that a client which stops reading, a byte-at-a-time request and a half-sent POST body
# cannot hold it or get acted on. Camera-like 16 KiB TCP buffers (set inside the namespace only).
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/http_stall/run.sh [path/to/onvifd]
set -u
BIN=${1:-/mnt/c/cctv-1/sdimage/onvif/build/onvifd}
T=$HOME/cctv-stalltest
rm -rf "$T"; mkdir -p "$T/bin"
cp "$BIN" "$T/onvifd"; cp "$(dirname "$(readlink -f "$0")")/stall.py" "$T/"
for c in reboot killall busybox; do printf '#!/bin/sh\nexit 0\n' > "$T/bin/$c"; chmod +x "$T/bin/$c"; done
exec unshare -rmnu bash -c '
  T='"$T"'
  ip link set lo up
  ip link add wlan0 type dummy; ip link set wlan0 address 94:ba:06:aa:7d:21 multicast on
  ip addr add 192.168.4.1/24 dev wlan0; ip link set wlan0 up
  mount -t sysfs none /sys
  for d in /mnt /tmp /var/log /run; do mount -t tmpfs none $d; done
  mkdir -p /mnt/persist/cctv /mnt/config /var/log/main /var/log/onvifd /run/wpa_supplicant
  printf "{\"Name\":\"SWIFI SE3KPT\"}" > /mnt/config/swann_config.dat
  echo station > /tmp/net_mode; echo 192.168.4.254 > /tmp/gateway
  sysctl -q -w net.ipv4.tcp_wmem="4096 16384 16384" net.ipv4.tcp_rmem="4096 16384 16384" || exit 2
  export PATH=$T/bin:$PATH
  ONVIF_IFACE=wlan0 qemu-arm-static $T/onvifd 8080 2> $T/onvifd.log &
  sleep 3
  timeout 150 python3 $T/stall.py; rc=$?
  kill %1 2>/dev/null
  exit $rc
'
