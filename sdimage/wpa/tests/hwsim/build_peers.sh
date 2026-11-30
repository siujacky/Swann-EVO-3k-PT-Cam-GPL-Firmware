#!/bin/bash
# Test infrastructure (never shipped): the other side of the simulated radio links.
#  - hostapd 2.12 (access points for the camera to join) and wpa_supplicant 2.12 (a phone joining the
#    camera's setup hotspot), native x86-64, with OpenSSL crypto: a 4-way handshake between them and
#    the camera's binary (hostap's internal crypto) checks our crypto against another implementation.
#  - sources: hostapd-2.12.tar.gz from w1.fi (SHA-256 pinned, Buildroot lists the same value; GPG
#    signature by the pinned w1.fi key, ../../jouni-pgp.asc), wpa_supplicant-2.12 and libnl-tiny from
#    ../../src (checked by build_wpa.sh's pins again here).
# Run:    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/tests/hwsim/build_peers.sh
# Output: $WPA_WORK/peers/{hostapd,wpa_supplicant}
set -euo pipefail
HVER=2.12
HSHA256=f43502561c28ba47ab77e18e1a973d07361c68cc8b14178e619bd5796b70eabd
WSHA256=08e23937e16d0155e55cab2b51f51fbe10d80a1aa91c4e15442645059b737ef6
NL_COMMIT=40493a655d8caa2ccf5206dde1e733abe2920432
NL_TAR_SHA256=baf2ff249c335dc168961b500981a7aa88f53d7dafe26ee50d31b143721d2af1
KEY_FPR=EC4AA0A991A5F2464582D52D2B6EF432EFC895FA
here=$(cd "$(dirname "$0")" && pwd)
C=$(cd "$here/../.." && pwd)                                  # sdimage/wpa
P=${WPA_WORK:-$HOME/cctv-wpa}/peers
stamp="$HVER $(sha256sum "$0" | cut -d' ' -f1)"
if [ -x "$P/hostapd" ] && [ -x "$P/wpa_supplicant" ] && [ "$(cat "$P/peers.version" 2>/dev/null)" = "$stamp" ]; then
  echo "== peers already built: $P"; exit 0
fi
rm -rf "$P"; mkdir -p "$P/dl" "$P/src" "$P/nl"
cd "$P/dl"
curl -fsSLO "https://w1.fi/releases/hostapd-$HVER.tar.gz"
curl -fsSLO "https://w1.fi/releases/hostapd-$HVER.tar.gz.asc"
echo "$HSHA256  hostapd-$HVER.tar.gz" | sha256sum -c -
G="$P/gnupg"; mkdir -m 700 "$G"
gpg --homedir "$G" --batch --quiet --import "$C/jouni-pgp.asc" 2>/dev/null || true
status=$(gpg --homedir "$G" --batch --status-fd 1 --verify "hostapd-$HVER.tar.gz.asc" "hostapd-$HVER.tar.gz" 2>/dev/null || true)
grep -qE "^\[GNUPG:\] VALIDSIG .* $KEY_FPR\$" <<< "$status" || { echo "ERROR: bad hostapd signature"; exit 1; }
gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null || true
echo "$WSHA256  $C/src/wpa_supplicant-$HVER.tar.gz" | sha256sum -c -
gzip -dc "$C/src/libnl-tiny-${NL_COMMIT:0:12}.tar.gz" > libnl-tiny.tar
echo "$NL_TAR_SHA256  libnl-tiny.tar" | sha256sum -c -
tar -xzf "hostapd-$HVER.tar.gz" -C "$P/src"
tar -xzf "$C/src/wpa_supplicant-$HVER.tar.gz" -C "$P/src"
tar -xf libnl-tiny.tar -C "$P/src"
NLS="$P/src/libnl-tiny-$NL_COMMIT"
for f in attr cache cache_mngt error genl genl_ctrl genl_family genl_mngt handlers msg nl object socket unl; do
  gcc -O2 -D_GNU_SOURCE -I"$NLS/include" -c "$NLS/$f.c" -o "$P/nl/$f.o"
done
ar rcs "$P/nl/libnl-tiny.a" "$P"/nl/*.o

common="CONFIG_DRIVER_NL80211=y
CONFIG_LIBNL_TINY=y
CONFIG_CTRL_IFACE=y
CONFIG_TLS=openssl
CONFIG_SAE=y
CONFIG_NO_RANDOM_POOL=y"
printf '%s\nCONFIG_IEEE80211N=y\nCONFIG_IEEE80211W=y\nCONFIG_NO_RADIUS=y\nCONFIG_NO_ACCOUNTING=y\nCONFIG_NO_VLAN=y\n' "$common" \
  > "$P/src/hostapd-$HVER/hostapd/.config"
printf '%s\nCONFIG_BACKEND=file\n' "$common" > "$P/src/wpa_supplicant-$HVER/wpa_supplicant/.config"
export CFLAGS="-MMD -O2 -Wall -I$NLS/include" LDFLAGS="-L$P/nl"
make -s -C "$P/src/hostapd-$HVER/hostapd" -j"$(nproc)" PKG_CONFIG=true hostapd > "$P/hostapd.log" 2>&1 \
  || { tail -n 30 "$P/hostapd.log"; exit 1; }
make -s -C "$P/src/wpa_supplicant-$HVER/wpa_supplicant" -j"$(nproc)" PKG_CONFIG=true wpa_supplicant > "$P/wpas.log" 2>&1 \
  || { tail -n 30 "$P/wpas.log"; exit 1; }
cp "$P/src/hostapd-$HVER/hostapd/hostapd" "$P/hostapd"
cp "$P/src/wpa_supplicant-$HVER/wpa_supplicant/wpa_supplicant" "$P/wpa_supplicant"
for b in hostapd wpa_supplicant; do
  libs=$(ldd "$P/$b")
  case "$libs" in *libcrypto*) ;; *) echo "ERROR: $b not linked with OpenSSL"; exit 1 ;; esac
done
"$P/hostapd" -v 2>&1 | head -1 || true                    # (hostapd -v exits 1)
echo "$stamp" > "$P/peers.version"
rm -rf "$P/src"
echo "== built: $P/hostapd, $P/wpa_supplicant (OpenSSL)"
