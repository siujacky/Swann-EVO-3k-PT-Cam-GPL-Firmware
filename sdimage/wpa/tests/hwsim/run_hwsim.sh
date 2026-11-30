#!/bin/bash
# Radio tests of the real ARM wpa_supplicant without radio hardware and without root (WSL):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/hwsim/run_hwsim.sh [wpa_supplicant [SECTIONS]]
# SECTIONS: comma list of home,routers,connect,rekey,scan,wext,setup (default: all)
# A User-Mode Linux 5.10 kernel (build_uml.sh: mac80211_hwsim radios; no timerfd / eventfd / IPv6,
# like the camera kernel) boots with the WSL file system as its root and runs uml_init.py, which
# starts hwsim_tests.py. ARM programs (wpa_supplicant, the camera's BusyBox, onvifd, the wpactl
# probe) run through binfmt_misc with a qemu-arm that passes generic netlink through
# (build_qemu.sh), so the shipped binary itself drives nl80211. The other ends of the links are
# OpenSSL-based hostapd / wpa_supplicant 2.12 (build_peers.sh). Everything stays inside the UML
# kernel; on the host only the work directory below $HOME changes.
set -u
here=$(cd "$(dirname "$0")" && pwd)
C=$(cd "$here/../.." && pwd)                      # sdimage/wpa
SD=$(cd "$C/.." && pwd)                           # sdimage
WROOT=${WPA_WORK:-$HOME/cctv-wpa}
BIN=$(readlink -f "${1:-$C/wpa_supplicant}")
SECT=${2:-all}
case "$SECT" in *[!a-z,]*) echo "SECTIONS: comma list of home,routers,connect,rekey,scan,wext,setup"; exit 2 ;; esac
NATIVE=$WROOT/native-2.12/out/wpa_supplicant
bash "$here/build_uml.sh" && bash "$here/build_qemu.sh" && bash "$here/build_peers.sh" || exit 2
[ -x "$NATIVE" ] || bash "$C/build_wpa.sh" native || exit 2
T=$(mktemp -d "$HOME/wpa_hwsim.XXXXXX")
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/bb" "$T/log"
# the camera's programs (ARM), each under its camera name (binfmt_misc gives the process that name)
install -m 755 "$BIN" "$T/bin/wpa_supplicant"
install -m 755 "$SD/busybox/busybox" "$T/bb/busybox"
for a in $(sed 's#.*/##' "$SD/busybox/applets.txt"); do ln -s busybox "$T/bb/$a"; done
install -m 755 "$SD/onvif/build/onvifd" "$T/bin/onvifd"
# S99network reads STATUS with cctv-wpa (sdimage/tools-c, another component; used read-only)
[ -f "$SD/tools-c/build/cctv-wpa" ] && install -m 755 "$SD/tools-c/build/cctv-wpa" "$T/bin/cctv-wpa"
install -m 755 "$NATIVE" "$T/wpa_supplicant.native"
Z=${ZIG_VENV:-$HOME/cctv-zig}
"$Z/bin/python" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -Wall -Wextra -Werror \
  -I"$SD/onvif" -o "$T/bin/wpactl_probe" "$C/tests/wpactl_probe.c" "$SD/onvif/wpactl_min.c" || exit 2
chmod 755 "$T/bin/wpactl_probe"
sed 's/\r$//' "$SD/overlay/etc/init.d/S99network" > "$T/S99network"
echo "== UML $(cat "$WROOT/uml/linux.version" | cut -d' ' -f1), qemu-arm $(cat "$WROOT/qemu/qemu-arm.version" | cut -d' ' -f1), binary $(sha256sum "$BIN" | cut -c1-16)"
# 10 simulated radios. regtest=5: hwsim's custom world domain (2.4 GHz channels 1-11 and 14 plus a few
# 5 GHz ones; no 6 GHz / sub-1 GHz), closer to the 2.4 GHz-only RTL8188FU than hwsim's default bands.
# UML's console goes to console.log; run_hwsim.sh shows its HWSIM: lines.
cd "$T"
timeout 1500 "$WROOT/uml/linux" mem=1024M rootfstype=hostfs rootflags=/ rw mac80211_hwsim.radios=10 \
  mac80211_hwsim.regtest=5 uml_dir="$T/" \
  con=null con0=null,fd:1 ssl=null init="$here/uml_init.py" \
  WPAT="$T" WPAQEMU="$WROOT/qemu/qemu-arm" WPAPEERS="$WROOT/peers" WPAHERE="$here" WPASECT="$SECT" \
  > "$T/console.log" 2>&1
urc=$?
rm -rf "$WROOT/hwsim-last"; mkdir -p "$WROOT/hwsim-last"           # kept for reference
cp -r "$T/log" "$T/console.log" "$WROOT/hwsim-last/" 2>/dev/null
sed -n 's/^HWSIM: //p' "$T/console.log"
rc=$(cat "$T/rc" 2>/dev/null || echo missing)
if [ "$rc" != 0 ]; then
  echo "----- UML exit $urc, test rc $rc; last console lines:"; grep -v '^HWSIM: ' "$T/console.log" | tail -n 25
  for f in "$T"/log/*; do [ -s "$f" ] && { echo "----- $(basename "$f") (tail)"; tail -n 12 "$f"; }; done
  exit 1
fi
exit 0
