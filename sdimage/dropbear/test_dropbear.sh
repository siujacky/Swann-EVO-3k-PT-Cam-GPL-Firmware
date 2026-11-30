#!/bin/bash
# Runtime test of the camera's SSH server, no root needed and nothing outside changes:
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/dropbear/test_dropbear.sh [rootfs.sq]
# The real image (default out/rootfs.sq: ARM dropbear + S95ssh + BusyBox + passwd/shadow +
# directory modes) is unpacked and chrooted in a private user/mount/net/pid/uts namespace
# (unshare -rmnpfu). Its init script S95ssh supervises dropbear exactly as on the camera, with a
# tmpfs as the config partition (/mnt/persist). Everything runs under qemu-arm-static and
# tests/camera_kernel.py (seccomp: no IPv6 sockets, no timerfd / eventfd, like the camera's
# kernel). WSL's OpenSSH client then checks key login, PTY, refused passwords / forwarding /
# unknown keys, scp in and out, revocation, restart, stop and factory reset (tests/test_dropbear.py).
# Test-only differences from the camera:
#  - WSL has no binfmt_misc handler for ARM (registering one needs root): /bin/busybox and
#    /usr/sbin/dropbear become "#!qemu-arm-static" scripts, so applets and the dropbearkey / scp
#    names still run them; a login shell therefore loses its "-sh" argv[0]
#  - dropbear's per-connection re-exec cannot exec an ARM binary here and falls back to fork()
#  - setgroups() is a no-op (an unprivileged user namespace forbids it)
# The re-exec path (what the camera runs for every connection) is covered by a second run with a
# native x86-64 build of the same source + localoptions.h in place of the ARM dropbear:
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/dropbear/build_dropbear.sh native
#   wsl.exe -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/dropbear/test_dropbear.sh native [rootfs.sq]
# (the binary: $DROPBEAR_NATIVE, default ~/cctv-dropbear-native/dropbear)
set -u
NATIVE=
if [ "${1:-}" = native ]; then NATIVE=${DROPBEAR_NATIVE:-$HOME/cctv-dropbear-native/dropbear}; shift; fi
[ -z "$NATIVE" ] && NATIVE=${DROPBEAR_NATIVE:-}
SQ=${1:-/mnt/c/cctv-1/sdimage/out/rootfs.sq}
here=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "$HOME/ssh_test.XXXXXX")          # not under /tmp: the namespace mounts over paths
trap 'chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"' EXIT
R=$T/root
unsquashfs -q -no-xattrs -d "$R" "$SQ" >/dev/null || exit 2
mkdir -p "$R/usr/libexec" && cp /usr/bin/qemu-arm-static "$R/usr/libexec/" || exit 2
wrap="bin/busybox usr/sbin/dropbear"
if [ -n "$NATIVE" ]; then
  file "$NATIVE" | grep -q "x86-64.*statically linked" || { echo "DROPBEAR_NATIVE: not a static x86-64 binary"; exit 2; }
  install -m 755 "$NATIVE" "$R/usr/sbin/dropbear" || exit 2
  wrap="bin/busybox"
  echo "== native x86-64 dropbear in place of the ARM one (re-exec path): $NATIVE"
fi
for f in $wrap; do
  mv "$R/$f" "$R/$f.arm"
  printf '#!/usr/libexec/qemu-arm-static /%s.arm\n' "$f" > "$R/$f"
  chmod 755 "$R/$f"
done
# A plain sync() here would flush every filesystem of the WSL VM (incl. C:\ over 9p) and can
# block for minutes; on the camera only the config partition is writable. So /bin/sync (used by
# cctv-factory-reset) flushes just the test's config partition (S95ssh itself uses sync -f).
rm -f "$R/bin/sync" && printf '#!/bin/sh\nexec /bin/busybox sync -f /mnt/persist\n' > "$R/bin/sync" && chmod 755 "$R/bin/sync"
cp "$here/tests/camera_kernel.py" "$here/tests/test_dropbear.py" "$T/"
unshare -rmnpfu --mount-proc bash -c '
  set -e
  T='"$T"'; R=$T/root
  ip link set lo up
  ip link add wlan0 type dummy                          # for the end-to-end part with onvifd
  ip link set wlan0 address 94:ba:06:aa:7d:21
  ip addr add 192.168.77.1/24 dev wlan0
  ip link set wlan0 up
  mount -t sysfs none $R/sys
  hostname cctv-test
  mount -t tmpfs -o mode=755 none $R/dev
  for n in null zero random urandom tty; do touch $R/dev/$n; mount --bind /dev/$n $R/dev/$n; done
  mkdir $R/dev/pts
  mount -t devpts -o newinstance,ptmxmode=0666,mode=0620 devpts $R/dev/pts
  ln -s pts/ptmx $R/dev/ptmx
  mount --rbind /proc $R/proc
  for d in tmp var run; do mount -t tmpfs none $R/$d; done
  mount -t tmpfs -o mode=1777 none $R/mnt/persist      # a fresh partition, deliberately world-writable
  mkdir -p $R/var/run $R/var/log
  chroot $R /etc/init.d/S03accounts start               # /etc/passwd -> /tmp/passwd, as at boot
  set +e
  python3 -I $T/test_dropbear.py $T '"${NATIVE:+native}"'; rc=$?
  echo "----- /var/log/ssh/current (tail)"; tail -n 25 $R/var/log/ssh/current 2>/dev/null
  exit $rc
'
