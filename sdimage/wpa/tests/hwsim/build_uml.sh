#!/bin/bash
# Test infrastructure (never shipped): a User-Mode Linux kernel with simulated Wi-Fi radios
# (mac80211_hwsim), so the real wpa_supplicant binary can associate, run the setup hotspot and scan
# without radio hardware and without root.
#  - Linux 5.10.274 (the camera runs the vendor's 5.10.130): SHA-256 pinned (kernel.org's
#    sha256sums.asc lists the same value) and the detached signature (.tar.sign, over the
#    uncompressed tar) must be a good signature by Greg Kroah-Hartman's stable-release key, pinned
#    by fingerprint and kept next to this script (gregkh-kernel-key.asc, from kernel.org's pgpkeys
#    repository; keyserver.ubuntu.com has the same fingerprint).
#  - Like the camera kernel: no timerfd, no eventfd (both ENOSYS), no IPv6. cfg80211 with wext
#    compatibility (for -D wext and iwconfig), mac80211, mac80211_hwsim, AF_PACKET, binfmt_misc
#    (ARM binaries run through qemu-arm-static inside), hostfs (the WSL file system as root).
# Run:    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/hwsim/build_uml.sh
# Output: $WPA_WORK/uml/linux (default ~/cctv-wpa/uml/linux)
set -euo pipefail
KVER=5.10.274
KSHA256=9f87a8b523560ca7740ea4a149c6dc0dab7814c2a41bccdb739b291a7e120b8c
KEY_FPR=647F28654894E3BD457199BE38DBBDC86092693E   # Greg Kroah-Hartman (Linux kernel stable release signing key)
here=$(cd "$(dirname "$0")" && pwd)
U=${WPA_WORK:-$HOME/cctv-wpa}/uml
mkdir -p "$U"
if [ -x "$U/linux" ] && [ "$(cat "$U/linux.version" 2>/dev/null)" = "$KVER $(sha256sum "$0" | cut -d' ' -f1)" ]; then
  echo "== UML kernel $KVER already built: $U/linux"; exit 0
fi
rm -rf "$U/dl" "$U/src" "$U/gnupg"; mkdir -p "$U/dl" "$U/src"
cd "$U/dl"
curl -fsSLO "https://cdn.kernel.org/pub/linux/kernel/v5.x/linux-$KVER.tar.xz"
curl -fsSLO "https://cdn.kernel.org/pub/linux/kernel/v5.x/linux-$KVER.tar.sign"
echo "$KSHA256  linux-$KVER.tar.xz" | sha256sum -c -
G="$U/gnupg"; mkdir -m 700 "$G"
gpg --homedir "$G" --batch --quiet --import "$here/gregkh-kernel-key.asc" 2>/dev/null || true
status=$(xz -cd "linux-$KVER.tar.xz" | gpg --homedir "$G" --batch --status-fd 1 --verify "linux-$KVER.tar.sign" - 2>/dev/null || true)
grep -qE "^\[GNUPG:\] VALIDSIG .* $KEY_FPR\$" <<< "$status" || { echo "ERROR: bad kernel signature"; echo "$status"; exit 1; }
echo "   good signature by $KEY_FPR"
gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null || true
tar -xJf "linux-$KVER.tar.xz" -C "$U/src"
K="$U/src/linux-$KVER"
cd "$K"
make -s ARCH=um SUBARCH=x86_64 defconfig
c=scripts/config
$c --enable EXPERT --disable MODULES --disable TIMERFD --disable EVENTFD --disable IPV6 \
   --enable NET --enable UNIX --enable INET --enable PACKET --enable BINFMT_MISC --enable HOSTFS \
   --enable TMPFS --enable PROC_FS --enable SYSFS --enable DEVTMPFS --enable DEVTMPFS_MOUNT \
   --enable WIRELESS --enable CFG80211 --enable CFG80211_WEXT --enable NL80211_TESTMODE \
   --disable CFG80211_REQUIRE_SIGNED_REGDB --disable CFG80211_USE_KERNEL_REGDB_KEYS \
   --enable MAC80211 --enable NETDEVICES --enable WLAN --enable MAC80211_HWSIM \
   --enable HW_RANDOM --enable UML_RANDOM --disable SOUND --disable UML_SOUND
make -s ARCH=um SUBARCH=x86_64 olddefconfig
for o in CONFIG_MAC80211_HWSIM=y CONFIG_CFG80211_WEXT=y CONFIG_PACKET=y CONFIG_BINFMT_MISC=y CONFIG_HOSTFS=y; do
  grep -qx "$o" .config || { echo "ERROR: $o not set"; exit 1; }
done
for o in TIMERFD EVENTFD IPV6; do
  grep -qx "# CONFIG_$o is not set" .config || { echo "ERROR: CONFIG_$o still on"; exit 1; }
done
echo "== build UML $KVER (hwsim, no timerfd / eventfd / IPv6)"
make ARCH=um SUBARCH=x86_64 -j"$(nproc)" linux > "$U/build.log" 2>&1 || { tail -n 40 "$U/build.log"; exit 1; }
cp linux "$U/linux"
echo "$KVER $(sha256sum "$0" | cut -d' ' -f1)" > "$U/linux.version"
rm -rf "$U/src"                                  # 1 GB of objects; the kernel binary is all we need
echo "== built: $U/linux"
