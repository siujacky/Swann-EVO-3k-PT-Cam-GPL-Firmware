#!/bin/bash
# SPDX-License-Identifier: MIT
# The ARM onvifd and the ARM cctv-mediad together, under qemu-arm-static, in private user, mount, network and process
# namespaces (a dummy wlan0; nothing leaves them). See test_together.py.
#     bash webapp/on_camera/test_together.sh [onvifd [cctv-mediad]]        (default: out/onvifd-v09 out/cctv-mediad)
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
W=$(mktemp -d "$HOME/.cache/cctv-together.XXXXXX")
trap 'rm -rf "$W"' EXIT
cp "${1:-$HERE/out/onvifd-v09}" "$W/onvifd"
cp "${2:-$HERE/out/cctv-mediad}" "$W/cctv-mediad"
cp "$HERE/test_together.py" "$HERE/test_cctv_mediad.py" "$W/"
mkdir "$W/bin"
for c in reboot killall busybox; do printf '#!/bin/sh\necho "[fake] %s $*" >&2\nexit 0\n' "$c" > "$W/bin/$c"; chmod +x "$W/bin/$c"; done
REC="$HERE/../../sdimage/tests"
[ -d "$REC" ] || REC="${CACHE_REPO:-/mnt/c/cctv-1}/sdimage/tests"
sed -i "s#^RECORDINGS = .*#RECORDINGS = Path('$( [ -d "$REC" ] && (cd "$REC" && pwd) || echo /run/recordings )')#" "$W/test_cctv_mediad.py"
unshare -rmnpfu --kill-child --mount-proc bash -c '
  T=$1
  ip link set lo up
  ip link add wlan0 type dummy
  ip link set wlan0 address 94:ba:06:aa:7d:21 multicast on
  ip addr add 192.168.4.1/24 dev wlan0
  ip link set wlan0 up
  mount -t sysfs none /sys
  for d in /tmp /var/log /run; do mount -t tmpfs none $d; done
  mkdir /run/mnt && mount -t tmpfs none /run/mnt
  mkdir -p /run/mnt/persist/cctv /run/mnt/config /var/log/main /var/log/onvifd /run/wpa_supplicant
  printf "{\"Name\":\"SWIFI SE3KPT\",\"Motion Tracking\":0,\"Highlight Detection\":1,\"Live Video Quality\":2}" > /run/mnt/config/swann_config.dat
  printf "name=cctv-test\n" > /run/mnt/persist/cctv/camera.conf
  if [ -d "$2" ]; then cp -r "$(readlink -f "$2")" /run/recordings; else mkdir -p /run/recordings; fi
  sed -i "s#^RECORDINGS = .*#RECORDINGS = Path(\"/run/recordings\")#" "$T/test_cctv_mediad.py"
  mount --bind /run/mnt /mnt
  echo station > /tmp/net_mode
  echo 192.168.4.254 > /tmp/gateway
  export PATH=$T/bin:$PATH
  timeout 180 python3 -B "$T/test_together.py" "$T" "$T/onvifd" "$T/cctv-mediad"
' _ "$W" "$REC"
