#!/bin/bash
# Build wpa_supplicant (hostap) for the cctv-sd image, in WSL: one static binary (musl, ARMv7
# Cortex-A7 hard-float, -Os, zig cc), replacing the stock /bin/wpa_supplicant (2.11, vendor build
# with GPL-3.0 wolfSSL inside).
#  - hostap 2.12 (default) from w1.fi, checked twice before it is unpacked:
#      1. SHA-256 must equal the value pinned below (Buildroot's package hash file lists the same
#         value for 2.12), and
#      2. the detached signature must be a good signature by Jouni Malinen's release key, pinned by
#         fingerprint and kept next to this script (jouni-pgp.asc, from https://w1.fi/jouni-pgp.asc;
#         the same fingerprint is on keyserver.ubuntu.com and in Debian's wpa packaging,
#         debian/upstream/signing-key.asc). NOTE: that key is DSA-1024 and signs with SHA-1, which is
#         weak by today's standards; the pinned SHA-256 is the primary check.
#    WPA_VER=2.11 builds the pinned 2.11 release instead (fallback only; output then goes to the
#    work directory unless WPA_OUT is set).
#  - libnl-tiny (OpenWrt, LGPL-2.1, linked statically): commit pinned below (the commit OpenWrt's
#    package/libs/libnl-tiny pins), as a `git archive` tar whose SHA-256 is pinned. The exact
#    source is kept in src/ next to this script (see LICENSES); without it the commit is fetched
#    from git.openwrt.org.
#  - build options: wpa_supplicant.config (nl80211 + wext, unix control socket, AP mode, internal
#    crypto, no EAP / WPS / P2P / SAE ...)
#  - one source change (2.12): the default of drop_unicast_ip_in_l2_multicast goes back to 2.11's
#    (off); see "one source change" below and build-info.txt
# Run:      wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/wpa/build_wpa.sh
# Output:   sdimage/wpa/{wpa_supplicant,build-info.txt}; sources in sdimage/wpa/src/
# Test-only: "build_wpa.sh native" builds the same source + config for x86_64-linux-musl into the
# work directory (tests/hwsim runs it where qemu-user cannot run the ARM binary).
# Environment: WPA_VER (2.12), WPA_WORK (work root, default ~/cctv-wpa), WPA_OUT (output dir),
#              ZIG_VENV (default ~/cctv-zig; created with the pinned ziglang wheel if missing).
set -euo pipefail

DEFAULT_VER=2.12
VER=${WPA_VER:-$DEFAULT_VER}
case "$VER" in
  2.12) SHA256=08e23937e16d0155e55cab2b51f51fbe10d80a1aa91c4e15442645059b737ef6 ;;   # 2026-08-07
  2.11) SHA256=912ea06f74e30a8e36fbb68064d6cdff218d8d591db0fc5d75dee6c81ac7fc0a ;;   # 2024-07-20
  *)    echo "WPA_VER must be 2.12 or 2.11"; exit 2 ;;
esac
KEY_FPR=EC4AA0A991A5F2464582D52D2B6EF432EFC895FA      # Jouni Malinen <j@w1.fi> (w1.fi releases)
URL=https://w1.fi/releases
NL_COMMIT=40493a655d8caa2ccf5206dde1e733abe2920432      # libnl-tiny master 2025-11-26 (= OpenWrt's pin)
NL_TAR_SHA256=baf2ff249c335dc168961b500981a7aa88f53d7dafe26ee50d31b143721d2af1   # git archive --format=tar --prefix=libnl-tiny-<commit>/
NL_GIT=https://git.openwrt.org/project/libnl-tiny.git
NL_TB=libnl-tiny-${NL_COMMIT:0:12}.tar.gz             # the copy kept in src/ (gzip -n of that tar)
ZIG_VER=0.17.1
ZIG_WHEEL=ziglang-0.17.1-py3-none-manylinux_2_12_x86_64.manylinux2010_x86_64.musllinux_1_1_x86_64.whl
ZIG_WHEEL_SHA256=ea6cc5d87b033cf0aedfbc8f9549a908cae6c50ac31f1698188fa48a74524b54

HERE=$(cd "$(dirname "$0")" && pwd)
MODE=${1:-arm}
case "$MODE" in
  arm)    TGT="arm-linux-musleabihf -mcpu=cortex_a7"; RUN=qemu-arm-static ;;
  native) TGT=x86_64-linux-musl; RUN= ;;
  *)      echo "usage: build_wpa.sh [native]"; exit 2 ;;
esac
W=${WPA_WORK:-$HOME/cctv-wpa}/$MODE-$VER
SHIP=                                                  # the shipped artifact: arm + default version
[ "$MODE" = arm ] && [ "$VER" = "$DEFAULT_VER" ] && SHIP=1
OUT=${WPA_OUT:-}
[ -n "$OUT" ] || { if [ -n "$SHIP" ]; then OUT=$HERE; else OUT=$W/out; fi; }
Z=${ZIG_VENV:-$HOME/cctv-zig}

echo "== wpa_supplicant $VER ($MODE) -> $OUT"
# ---------------------------------------------------------------- toolchain (zig cc, pinned)
if [ ! -x "$Z/bin/python" ]; then
  python3 -m venv "$Z"
  printf 'ziglang==%s --hash=sha256:%s\n' "$ZIG_VER" "$ZIG_WHEEL_SHA256" > "$Z/requirements.txt"
  "$Z/bin/pip" install -q --require-hashes --only-binary=:all: -r "$Z/requirements.txt"
fi
have=$("$Z/bin/python" -m ziglang version)
[ "$have" = "$ZIG_VER" ] || { echo "ERROR: $Z has zig $have, want $ZIG_VER (set ZIG_VENV to a fresh path)"; exit 1; }
rm -rf "$W"; mkdir -p "$W/dl" "$W/tools" "$W/src-hostap" "$W/src-nl" "$W/nl" "$OUT"
# own wrappers (build_busybox.sh rewrites the ones in $Z)
for t in cc:"cc -target $TGT" ar:ar ranlib:ranlib; do
  printf '#!/bin/sh\nexec "%s/bin/python" -m ziglang %s "$@"\n' "$Z" "${t#*:}" > "$W/tools/z${t%%:*}"
  chmod +x "$W/tools/z${t%%:*}"
done

# ---------------------------------------------------------------- hostap source (pinned, signed)
TB=wpa_supplicant-$VER.tar.gz
if [ -f "$HERE/src/$TB" ] && [ -f "$HERE/src/$TB.asc" ]; then
  cp "$HERE/src/$TB" "$HERE/src/$TB.asc" "$W/dl/"; from="sdimage/wpa/src"
else
  ( cd "$W/dl" && curl -fsSLO "$URL/$TB" && curl -fsSLO "$URL/$TB.asc" ); from=$URL
fi
echo "== $TB (from $from): SHA-256 (pinned)"
( cd "$W/dl" && echo "$SHA256  $TB" | sha256sum -c - )
echo "== GPG signature (pinned key $KEY_FPR)"
G="$W/gnupg"; mkdir -m 700 "$G"
gpg --homedir "$G" --batch --quiet --import "$HERE/jouni-pgp.asc" 2>/dev/null || true
keys=$(gpg --homedir "$G" --batch --with-colons --list-keys)
grep -q "^fpr:::::::::$KEY_FPR:" <<< "$keys" || { echo "ERROR: jouni-pgp.asc does not hold key $KEY_FPR"; exit 1; }
status=$(gpg --homedir "$G" --batch --status-fd 1 --verify "$W/dl/$TB.asc" "$W/dl/$TB" 2>/dev/null || true)
grep -q "^\[GNUPG:\] GOODSIG " <<< "$status" || { echo "ERROR: bad or missing signature"; echo "$status"; exit 1; }
grep -qE "^\[GNUPG:\] VALIDSIG .* $KEY_FPR\$" <<< "$status" || { echo "ERROR: not signed by $KEY_FPR"; echo "$status"; exit 1; }
echo "   good signature by $KEY_FPR ($(echo "$status" | sed -n 's/^\[GNUPG:\] GOODSIG [0-9A-F]* //p'))"
gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null || true

# ---------------------------------------------------------------- libnl-tiny source (pinned commit)
if [ -f "$HERE/src/$NL_TB" ]; then
  gzip -dc "$HERE/src/$NL_TB" > "$W/dl/libnl-tiny.tar"; from="sdimage/wpa/src/$NL_TB"
else
  git clone -q --bare "$NL_GIT" "$W/dl/libnl-tiny.git"
  git -C "$W/dl/libnl-tiny.git" cat-file -e "$NL_COMMIT^{commit}"
  git -C "$W/dl/libnl-tiny.git" archive --format=tar --prefix="libnl-tiny-$NL_COMMIT/" "$NL_COMMIT" > "$W/dl/libnl-tiny.tar"
  from="$NL_GIT @ $NL_COMMIT"
fi
echo "== libnl-tiny (from $from): SHA-256 of the source tar (pinned)"
( cd "$W/dl" && echo "$NL_TAR_SHA256  libnl-tiny.tar" | sha256sum -c - )

# sources of the shipped binary stay next to it (LGPL-2.1 for libnl-tiny; see LICENSES)
if [ -n "$SHIP" ]; then
  mkdir -p "$HERE/src"
  [ -f "$HERE/src/$TB" ] || cp "$W/dl/$TB" "$W/dl/$TB.asc" "$HERE/src/"
  [ -f "$HERE/src/$NL_TB" ] || gzip -n -9 < "$W/dl/libnl-tiny.tar" > "$HERE/src/$NL_TB"
fi

tar -xzf "$W/dl/$TB" -C "$W/src-hostap"
tar -xf "$W/dl/libnl-tiny.tar" -C "$W/src-nl"
S="$W/src-hostap/wpa_supplicant-$VER"
NLS="$W/src-nl/libnl-tiny-$NL_COMMIT"
[ -d "$S/wpa_supplicant" ] && [ -f "$NLS/genl.c" ] || { echo "ERROR: unexpected source layout"; exit 1; }

# ---------------------------------------------------------------- one source change (2.12 only)
# 2.12 turned the "hole 196" filter on for every network by default (after association it writes 1
# to /proc/sys/net/ipv4/conf/wlan0/drop_unicast_in_l2_multicast: the kernel then drops IP-unicast
# packets that arrive in Wi-Fi broadcast/multicast frames). 2.11 - the stock binary this camera has
# always run - set it only for Passpoint networks, i.e. never here. This always-on camera keeps
# 2.11's behaviour: the default becomes false again (a network block can still ask for the filter
# with drop_unicast_ip_in_l2_multicast=1). Why: INTEGRATION.md, "Why 2.12". Exactly one line
# changes; it is checked here and recorded in build-info.txt.
SRC_CHANGE="none"
if [ "$VER" = 2.12 ]; then
  f="$S/wpa_supplicant/config.c"
  old=$'\tssid->drop_unicast_ip_in_l2_multicast = true;'
  new=$'\tssid->drop_unicast_ip_in_l2_multicast = false;'
  [ "$(grep -cxF -- "$old" "$f")" = 1 ] && [ "$(grep -c "drop_unicast_ip_in_l2_multicast = " "$f")" = 1 ] \
    || { echo "ERROR: config.c: the drop_unicast_ip_in_l2_multicast default is not the expected single line"; exit 1; }
  sed -i 's/^\tssid->drop_unicast_ip_in_l2_multicast = true;$/\tssid->drop_unicast_ip_in_l2_multicast = false;/' "$f"
  [ "$(grep -cxF -- "$new" "$f")" = 1 ] && ! grep -qF -- "$old" "$f" \
    || { echo "ERROR: config.c: the drop_unicast_ip_in_l2_multicast change did not apply"; exit 1; }
  SRC_CHANGE="wpa_supplicant/config.c wpa_config_set_network_defaults(): drop_unicast_ip_in_l2_multicast = true -> false (2.11 behaviour)"
  echo "== source change: $SRC_CHANGE"
fi

# -Os + section GC for size; stack protector (musl sets the canary from AT_RANDOM); build paths
# mapped away so the binary does not depend on where it was built
OPT="-Os -ffunction-sections -fdata-sections -fstack-protector-strong -ffile-prefix-map=$W=/build"

echo "== libnl-tiny: static library"
srcs=$(sed -n '/^SET(SOURCES/,/^)/p' "$NLS/CMakeLists.txt" | sed -n 's/^[[:space:]]*\([a-z_]*\.c\)$/\1/p')
[ "$(echo "$srcs" | wc -l)" -ge 10 ] || { echo "ERROR: libnl-tiny source list: $srcs"; exit 1; }
for f in $srcs; do
  "$W/tools/zcc" $OPT -Wall -Wextra -Wno-unused-parameter -D_GNU_SOURCE -I"$NLS/include" \
    -c "$NLS/$f" -o "$W/nl/${f%.c}.o" 2>> "$W/nl/build.log" || { cat "$W/nl/build.log"; exit 1; }
done
"$W/tools/zar" rcs "$W/nl/libnl-tiny.a" "$W"/nl/*.o
echo "   $(echo $srcs | wc -w) files -> libnl-tiny.a ($(stat -c %s "$W/nl/libnl-tiny.a") bytes)"

echo "== wpa_supplicant: build"
cp "$HERE/wpa_supplicant.config" "$S/wpa_supplicant/.config"
# CFLAGS / LDFLAGS through the environment: the Makefile appends the -DCONFIG_* switches with
# "CFLAGS +=", which a command-line CFLAGS would silently override
export CFLAGS="-MMD -Wall $OPT"
export LDFLAGS="-static -Wl,--gc-sections -L$W/nl"
# (2.11's drivers.mak, unlike 2.12's, does not add -D_GNU_SOURCE for libnl-tiny: musl then hides
#  struct ucred from libnl-tiny's headers)
XCF="-I$NLS/include"
[ "$VER" = 2.11 ] && XCF="$XCF -D_GNU_SOURCE"
mk() {
  make -C "$S/wpa_supplicant" V=1 CC="$W/tools/zcc" LDO="$W/tools/zcc" RANLIB="$W/tools/zranlib" \
       PKG_CONFIG=true EXTRA_CFLAGS="$XCF" "$@"
}
mk -j"$(nproc)" wpa_supplicant > "$W/make.log" 2>&1 || { tail -n 40 "$W/make.log"; exit 1; }
nwarn=$(grep -c "warning:" "$W/make.log" || true)
echo "   compiler warnings: $nwarn (full log: $W/make.log)"
grep "warning:" "$W/make.log" | grep -v "ziglang/lib/libc" | sed 's/^/   /' | head -n 15 || true
cp "$S/wpa_supplicant/wpa_supplicant" "$W/wpa_supplicant.unstripped"
rm -f "$S/wpa_supplicant/wpa_supplicant"
LDFLAGS="$LDFLAGS -s" mk wpa_supplicant >> "$W/make.log" 2>&1     # relink only, stripped
cp "$S/wpa_supplicant/wpa_supplicant" "$W/wpa_supplicant"
B="$W/wpa_supplicant"

echo "== checks"
# the effective compile-time configuration, from the real compile command of wpa_supplicant.c
cmd=$(grep -E "zcc -c -o .*/wpa_supplicant/wpa_supplicant\.o " "$W/make.log" | tail -n 1)
[ -n "$cmd" ] || { echo "ERROR: compile command of wpa_supplicant.c not found in make.log"; exit 1; }
defs=$(echo "$cmd" | tr ' ' '\n' | sed -n 's/^-D//p' | sort -u)
for d in CONFIG_DRIVER_NL80211 CONFIG_DRIVER_WEXT CONFIG_CTRL_IFACE CONFIG_CTRL_IFACE_UNIX CONFIG_AP \
         CONFIG_SME CONFIG_NO_RANDOM_POOL CONFIG_NO_CONFIG_WRITE CONFIG_NO_CONFIG_BLOBS CONFIG_DEBUG_FILE \
         CONFIG_BACKEND_FILE CONFIG_CRYPTO_INTERNAL _GNU_SOURCE; do
  grep -qx "$d" <<< "$defs" || { echo "ERROR: -D$d missing from the build"; exit 1; }
done
# (checks read from here-strings, never from a pipe: with pipefail, `cmd | grep -q` can fail - or,
#  worse, a `... | grep -q X && error` can stay silent - when grep exits early and cmd gets SIGPIPE)
# (EAP_SERVER + EAP_SERVER_IDENTITY come with CONFIG_AP; hostap's AP code only starts that EAP
#  server for WPS or IEEE 802.1X, neither of which is compiled in)
bad=$(echo "$defs" | grep -vxE 'EAP_SERVER|EAP_SERVER_IDENTITY' | grep -xE 'IEEE8021X_EAPOL|EAP_[A-Z0-9_]+|CONFIG_WPS|CONFIG_P2P|CONFIG_SAE|CONFIG_OWE|CONFIG_DPP[0-9]*|CONFIG_MESH|CONFIG_HS20|CONFIG_INTERWORKING|CONFIG_FILS|CONFIG_IEEE80211R|CONFIG_TDLS|CONFIG_WNM|CONFIG_MBO|CONFIG_PASN|CONFIG_WEP|CONFIG_NO_STDOUT_DEBUG|CONFIG_ELOOP_EPOLL|CONFIG_ELOOP_POLL|CONFIG_CTRL_IFACE_DBUS[A-Z_]*|CONFIG_DRIVER_WIRED|CONFIG_DRIVER_NONE|CONFIG_PRIVSEP|CONFIG_DEBUG_SYSLOG|CONFIG_TESTING_OPTIONS|CONFIG_IPV6|CONFIG_WIFI_DISPLAY|CONFIG_NAN[A-Z_]*' || true)
[ -z "$bad" ] || { echo "ERROR: compiled in: $bad"; exit 1; }
echo "   config: $(echo "$defs" | grep -E '^(CONFIG_|IEEE|EAP)' | tr '\n' ' ')"
finfo=$(file "$B")
if [ "$MODE" = arm ]; then
  grep -q "ELF 32-bit LSB executable, ARM, EABI5 version 1 (SYSV), statically linked, stripped" <<< "$finfo" \
    || { echo "ERROR: $finfo"; exit 1; }
  attrs=$(readelf -A "$B")
  grep -q "Tag_ABI_VFP_args: VFP registers" <<< "$attrs" || { echo "ERROR: not hard-float"; exit 1; }
  grep -qi "Tag_CPU_name: \"cortex-a7\"" <<< "$attrs" || { echo "ERROR: not built for Cortex-A7"; echo "$attrs"; exit 1; }
else
  grep -q "ELF 64-bit LSB executable, x86-64.*statically linked, stripped" <<< "$finfo" || { echo "ERROR: $finfo"; exit 1; }
fi
phdrs=$(readelf -lW "$B")
dyn=$(readelf -dW "$B" 2>&1 || true)
if grep -q "INTERP" <<< "$phdrs"; then echo "ERROR: has a program interpreter"; exit 1; fi
if grep -q "NEEDED" <<< "$dyn"; then echo "ERROR: has NEEDED entries"; exit 1; fi
# the camera kernel has no timerfd / eventfd (and nothing may need signalfd / epoll / inotify)
syms=$(readelf -sW "$W/wpa_supplicant.unstripped" | awk '$4 == "FUNC" {print $8}')
[ "$(echo "$syms" | wc -l)" -gt 1000 ] || { echo "ERROR: no symbol table in the unstripped binary"; exit 1; }
bad=$(echo "$syms" | grep -xE '(timerfd_create|timerfd_settime|eventfd|eventfd_read|eventfd_write|signalfd|epoll_create1?|epoll_ctl|epoll_p?wait|inotify_init1?|inotify_add_watch)' || true)
[ -z "$bad" ] && echo "   no timerfd/eventfd/signalfd/epoll/inotify functions linked" || { echo "ERROR: linked: $bad"; exit 1; }
for f in wpa_driver_nl80211_init wpa_driver_wext_init wpa_supplicant_ctrl_iface_init wpa_supplicant_create_ap \
         nl_socket_alloc genl_ctrl_resolve __stack_chk_fail; do
  grep -qx "$f" <<< "$syms" || { echo "ERROR: $f not linked"; exit 1; }
done
grep -aq "/home/\|$W" "$B" && { echo "ERROR: build path inside the binary"; exit 1; }
v=$($RUN "$B" -v 2>&1 | sed -n '1p')
[ "$v" = "wpa_supplicant v$VER" ] || { echo "ERROR: -v says '$v'"; exit 1; }
help=$($RUN "$B" -h 2>&1 || true)
drv=$(echo "$help" | sed -n '/^drivers:/,/^options:/p' | sed -n 's/^  \([a-z0-9]*\) = .*/\1/p' | tr '\n' ' ')
[ "$drv" = "nl80211 wext " ] || { echo "ERROR: drivers '$drv' (want nl80211 wext)"; exit 1; }
for o in "-B = run daemon in the background" "-c = Configuration file" "-D = driver name" \
         "-f = log output to debug file instead of stdout" "-i = interface name" "-P = PID file" "-d = increase debugging verbosity"; do
  grep -qF -- "$o" <<< "$help" || { echo "ERROR: -h does not list '$o'"; exit 1; }
done
echo "   $v; drivers: $drv; options -B -P -i -c -D -d -f present"

size=$(stat -c %s "$B")
sum=$(sha256sum "$B" | cut -d' ' -f1)
cp "$B" "$OUT/wpa_supplicant"
{
  echo "wpa_supplicant $VER (sha256 $SHA256, signature by $KEY_FPR)"
  echo "libnl-tiny $NL_COMMIT (source tar sha256 $NL_TAR_SHA256)"
  echo "zig $ZIG_VER, target $TGT, ${OPT//$W/<work>}"
  echo "config: wpa_supplicant.config sha256 $(sha256sum "$HERE/wpa_supplicant.config" | cut -d' ' -f1)"
  echo "source change: $SRC_CHANGE"
  echo "defines: $(echo "$defs" | tr '\n' ' ')"
  echo "binary: $size bytes, static, stripped, sha256 $sum"
} > "$OUT/build-info.txt"
echo "== built: $OUT/wpa_supplicant $size bytes (sha256 $sum)"
