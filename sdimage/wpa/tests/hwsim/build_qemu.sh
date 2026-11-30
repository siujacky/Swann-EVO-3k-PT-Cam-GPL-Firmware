#!/bin/bash
# Test infrastructure (never shipped): a qemu-arm user-mode emulator that lets ARM programs open
# generic-netlink sockets. Stock qemu-user refuses every netlink protocol except route, uevent and
# audit (EPROTONOSUPPORT), so an ARM wpa_supplicant can never reach nl80211 under it. ARM (32-bit,
# little-endian) on x86-64 has the same byte order, and generic netlink / nl80211 messages are
# fixed-width fields with no pointers or longs, so they are passed through unchanged (the patch below:
# allow NETLINK_GENERIC, register no translator for it).
#  - QEMU 10.2.4 (2026-06-27): SHA-256 pinned; the detached signature must be a good signature by
#    Michael Roth's QEMU release key, pinned by fingerprint and kept next to this script
#    (qemu-signing-key.asc, from keyserver.ubuntu.com; Debian's qemu packaging,
#    debian/upstream/signing-key.asc, has the same fingerprint).
#  - glib headers: the Ubuntu libglib2.0-dev package of exactly the installed glib runtime, fetched
#    with `apt-get download` (apt checks it against the signed archive index) and unpacked into the
#    work directory (no root, nothing installed).
# Wireless-extension ioctls (-D wext) are still not translated by qemu: wext runs natively in the
# tests (the same source + config built for x86-64 by build_wpa.sh native).
# Run:    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/hwsim/build_qemu.sh
# Output: $WPA_WORK/qemu/qemu-arm (default ~/cctv-wpa/qemu/qemu-arm)
set -euo pipefail
QVER=10.2.4
QSHA256=821b545b92f165e57dddccac5077d76d4d436a226595b8813ad59306bbfd0746
KEY_FPR=CEACC9E15534EBABB82D3FA03353C9CEF108B584   # Michael Roth (QEMU release signing)
here=$(cd "$(dirname "$0")" && pwd)
Q=${WPA_WORK:-$HOME/cctv-wpa}/qemu
stamp="$QVER $(sha256sum "$0" | cut -d' ' -f1)"
if [ -x "$Q/qemu-arm" ] && [ "$(cat "$Q/qemu-arm.version" 2>/dev/null)" = "$stamp" ]; then
  echo "== qemu-arm $QVER (generic netlink) already built: $Q/qemu-arm"; exit 0
fi
rm -rf "$Q"; mkdir -p "$Q/dl" "$Q/deb" "$Q/sysroot" "$Q/src" "$Q/pc"
cd "$Q/dl"
curl -fsSLO "https://download.qemu.org/qemu-$QVER.tar.xz"
curl -fsSLO "https://download.qemu.org/qemu-$QVER.tar.xz.sig"
echo "$QSHA256  qemu-$QVER.tar.xz" | sha256sum -c -
G="$Q/gnupg"; mkdir -m 700 "$G"
gpg --homedir "$G" --batch --quiet --import "$here/qemu-signing-key.asc" 2>/dev/null || true
status=$(gpg --homedir "$G" --batch --status-fd 1 --verify "qemu-$QVER.tar.xz.sig" "qemu-$QVER.tar.xz" 2>/dev/null || true)
grep -qE "^\[GNUPG:\] VALIDSIG .* $KEY_FPR\$" <<< "$status" || { echo "ERROR: bad qemu signature"; echo "$status"; exit 1; }
echo "   good signature by $KEY_FPR"
gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null || true

echo "== glib headers (libglib2.0-dev of the installed runtime)"
v=$(dpkg-query -W -f='${Version}' libglib2.0-0t64)
( cd "$Q/deb" && apt-get download -q "libglib2.0-dev=$v" > /dev/null )
dpkg-deb -x "$Q"/deb/libglib2.0-dev_*.deb "$Q/sysroot"
L=/usr/lib/x86_64-linux-gnu
sed -e "s#^prefix=/usr\$#prefix=$Q/sysroot/usr#" -e '/^Requires.private:/d' \
  "$Q/sysroot$L/pkgconfig/glib-2.0.pc" > "$Q/pc/glib-2.0.pc"
ln -sf "$L/libglib-2.0.so.0" "$Q/sysroot$L/libglib-2.0.so"     # the runtime of the same version
echo "   libglib2.0-dev $v"

tar -xJf "$Q/dl/qemu-$QVER.tar.xz" -C "$Q/src"
S="$Q/src/qemu-$QVER"
f="$S/linux-user/syscall.c"
python3 -I - "$f" <<'EOF'
import sys
p = sys.argv[1]
s = open(p).read()
a = "         protocol == NETLINK_KOBJECT_UEVENT ||\n         protocol == NETLINK_AUDIT)) {"
b = "         protocol == NETLINK_KOBJECT_UEVENT ||\n         protocol == NETLINK_GENERIC ||\n         protocol == NETLINK_AUDIT)) {"
c = "            case NETLINK_KOBJECT_UEVENT:\n                /* nothing to do: messages are strings */\n                break;\n"
d = c + "            case NETLINK_GENERIC:\n                /* cctv-sd test build: same byte order, passed through */\n                break;\n"
assert s.count(a) == 1 and s.count(c) == 1, "qemu source changed: patch does not apply"
open(p, "w").write(s.replace(a, b).replace(c, d))
EOF
[ "$(grep -c "NETLINK_GENERIC" "$f")" = 2 ] || { echo "ERROR: patch not applied"; exit 1; }
echo "== build qemu-arm $QVER (linux-user only, generic netlink allowed)"
mkdir "$S/build"; cd "$S/build"
PKG_CONFIG_PATH="$Q/pc" ../configure --target-list=arm-linux-user --disable-system --disable-tools \
  --disable-docs --disable-werror --disable-plugins --disable-download --disable-capstone \
  --disable-linux-io-uring --disable-tcg-interpreter > "$Q/configure.log" 2>&1 || { tail -n 30 "$Q/configure.log"; exit 1; }
ninja qemu-arm > "$Q/build.log" 2>&1 || { tail -n 30 "$Q/build.log"; exit 1; }
cp qemu-arm "$Q/qemu-arm"
"$Q/qemu-arm" --version | head -1
echo "$stamp" > "$Q/qemu-arm.version"
rm -rf "$Q/src"
echo "== built: $Q/qemu-arm"
