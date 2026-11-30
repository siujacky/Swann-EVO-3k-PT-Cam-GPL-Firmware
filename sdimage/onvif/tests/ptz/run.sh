#!/bin/bash
# Pan/tilt end-stop calibration of the real ARM onvifd (qemu-arm-static) against a fake motor.ko:
# fake_stepper.py serves /dev/stepper0 (tilt) + /dev/stepper1 (pan) as FUSE files with the module's
# command protocol, read format, timing, one stepping thread and mechanical end stops. Runs in a
# private user/mount/net/pid namespace with its own /dev (a tmpfs holding bind mounts of the host's
# null, zero, urandom, ... and /dev/fuse); nothing outside the namespace changes.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ptz/run.sh [path/to/onvifd] [scenario ...]
# Scenarios (default: all): see ptz_test.py SCENARIOS. Needs /dev/fuse (WSL2 kernel: yes).
set -u
BIN=${1:-/mnt/c/cctv-1/sdimage/onvif/build/onvifd}
[ $# -gt 0 ] && shift
here=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "$HOME/ptz_e2e.XXXXXX")           # not under /tmp: the namespace mounts a tmpfs there
cleanup() {
  # a FUSE connection whose daemon died while one of its own files was open never ends by itself:
  # abort ours (the id the test wrote; the directory belongs to this user)
  c=$(cat "$T/fuse_conn" 2>/dev/null)
  if [ -n "$c" ] && [ -e "/sys/fs/fuse/connections/$c/abort" ]; then echo 1 > "/sys/fs/fuse/connections/$c/abort" 2>/dev/null; fi
  rm -rf "$T" 2>/dev/null
}
trap cleanup EXIT
mkdir -p "$T/bin"
cp "$BIN" "$T/onvifd" && chmod +x "$T/onvifd" || exit 2
cp "$here/ptz_test.py" "$here/fake_stepper.py" "$T/"
for c in reboot killall busybox; do
    printf '#!/bin/sh\necho "[fake] %s $*" >&2\nexit 0\n' "$c" > "$T/bin/$c"
    chmod +x "$T/bin/$c"
done
# own pid namespace too (as the other onvifd suites): onvifd may end processes by command line
timeout 1200 unshare -rmnpfu --mount-proc bash -c '
  set -e
  T='"$T"'
  ip link set lo up
  ip link add wlan0 type dummy
  ip link set wlan0 address 94:ba:06:aa:7d:21 multicast on
  ip addr add 192.168.1.50/24 dev wlan0
  ip link set wlan0 up
  mount -t sysfs none /sys
  mkdir -p $T/hostdev && mount --rbind /dev $T/hostdev
  mount -t tmpfs -o mode=755 none /dev                  # our /dev: the fake motor goes in here
  for n in null zero full random urandom tty fuse; do touch /dev/$n; mount --bind $T/hostdev/$n /dev/$n; done
  ln -s /proc/self/fd /dev/fd
  for d in /mnt /tmp /var/log /run; do mount -t tmpfs none $d; done
  mkdir -p /mnt/persist/cctv /mnt/config /var/log/main /var/log/onvifd /run/wpa_supplicant
  printf "{\"Name\":\"SWIFI SE3KPT\",\"Motion Tracking\":0,\"Highlight Detection\":1,\"Live Video Quality\":2}" > /mnt/config/swann_config.dat
  echo station > /tmp/net_mode
  echo 192.168.1.1 > /tmp/gateway
  export PATH=$T/bin:$PATH
  set +e
  python3 $T/ptz_test.py $T "$@"; rc=$?
  echo "----- onvifd log (tail)"; tail -n 30 $T/onvifd.log
  exit $rc
' bash "$@"
