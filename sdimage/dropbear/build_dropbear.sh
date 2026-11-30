#!/bin/bash
# Build Dropbear (SSH server for maintenance: public-key login only) for the cctv-sd image, in WSL.
#  - one static multi-call binary (musl, ARMv7 hard-float, zig cc from the ~/cctv-zig venv like
#    BusyBox): dropbear + dropbearkey + scp. No dbclient.
#  - source: the release tarball from matt.ucc.asn.au, checked twice before it is unpacked:
#      1. its SHA-256 must equal the value pinned below (the author's GPG-signed SHA256SUM.asc
#         lists the same value; cross-checked: the tarball's tree is identical to the
#         DROPBEAR_2026.94 tag of github.com/mkj/dropbear, commit 28216cd9af82), and
#      2. its detached signature must be a good signature by the Dropbear release signing key,
#         pinned by fingerprint and kept next to this script (dropbear-signing-key.asc, from
#         matt.ucc.asn.au/dropbear/releases/dropbear-key-2015.asc; the same key is published on
#         keyserver.ubuntu.com and in Debian's dropbear packaging as debian/upstream/signing-key.asc).
#  - compile-time options: localoptions.h (no passwords / PAM / shadow, no forwarding, no DSS,
#    no utmp/wtmp/lastlog, no zlib)
# Run:    wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/dropbear/build_dropbear.sh
# Output: /mnt/c/cctv-1/sdimage/dropbear/{dropbear,build-info.txt}
# Test-only: "build_dropbear.sh native" builds the same source + options for x86-64 into
# ~/cctv-dropbear-native/dropbear (not shipped): test_dropbear.sh runs it to cover dropbear's
# per-connection re-exec, which qemu-user cannot do for the ARM binary.
set -euo pipefail
VER=2026.94
SHA256=e098034a843699200c8c977a991fff73159735bf795d5f72ef672c41a6b1ae81
KEY_FPR=F7347EF2EE2E07A267628CA944931494F29C6773     # Dropbear SSH Release Signing <matt@ucc.asn.au>
URL=https://matt.ucc.asn.au/dropbear/releases
OUT=/mnt/c/cctv-1/sdimage/dropbear
case "${1:-arm}" in
  arm)    TGT="arm-linux-musleabihf -mcpu=cortex_a7"; HOST=arm-linux-musleabihf; RUN=qemu-arm-static
          W="$HOME/cctv-dropbear" ;;
  native) TGT=x86_64-linux-musl; HOST=x86_64-linux-musl; RUN=; W="$HOME/cctv-dropbear-native" ;;
  *)      echo "usage: build_dropbear.sh [native]"; exit 2 ;;
esac
Z="$HOME/cctv-zig"
PROGRAMS="dropbear dropbearkey scp"

if [ ! -x "$Z/bin/python" ]; then
  python3 -m venv "$Z" && "$Z/bin/pip" install -q ziglang
fi
rm -rf "$W"; mkdir -p "$W/dl" "$W/tools" "$W/src"
# own copies of the compiler wrappers (build_busybox.sh rewrites the ones in $Z)
for t in cc:"cc -target $TGT" ar:ar ranlib:ranlib; do
  printf '#!/bin/sh\nexec "%s/bin/python" -m ziglang %s "$@"\n' "$Z" "${t#*:}" > "$W/tools/z${t%%:*}"
  chmod +x "$W/tools/z${t%%:*}"
done

echo "== download dropbear-$VER"
cd "$W/dl"
curl -fsSLO "$URL/dropbear-$VER.tar.bz2"
curl -fsSLO "$URL/dropbear-$VER.tar.bz2.asc"
echo "== SHA-256 (pinned)"
echo "$SHA256  dropbear-$VER.tar.bz2" | sha256sum -c -
echo "== GPG signature (pinned key $KEY_FPR)"
G="$W/gnupg"; mkdir -m 700 "$G"
gpg --homedir "$G" --batch --quiet --import "$OUT/dropbear-signing-key.asc"
have=$(gpg --homedir "$G" --batch --with-colons --list-keys | sed -n 's/^fpr:\{9\}\([0-9A-F]*\):.*/\1/p' | sed -n 1p)
[ "$have" = "$KEY_FPR" ] || { echo "ERROR: dropbear-signing-key.asc is key $have, not $KEY_FPR"; exit 1; }
status=$(gpg --homedir "$G" --batch --status-fd 1 --verify "dropbear-$VER.tar.bz2.asc" "dropbear-$VER.tar.bz2" 2>/dev/null || true)
echo "$status" | grep -q "^\[GNUPG:\] GOODSIG " || { echo "ERROR: bad or missing signature"; echo "$status"; exit 1; }
echo "$status" | grep -qE "^\[GNUPG:\] VALIDSIG .* $KEY_FPR\$" || { echo "ERROR: not signed by $KEY_FPR"; echo "$status"; exit 1; }
echo "   good signature by $KEY_FPR ($(echo "$status" | sed -n 's/^\[GNUPG:\] GOODSIG [0-9A-F]* //p'))"
gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null || true    # (the private keyring's agent)

tar -xjf "dropbear-$VER.tar.bz2" -C "$W/src"
S="$W/src/dropbear-$VER"
cp "$OUT/localoptions.h" "$S/localoptions.h"
cd "$S"

echo "== configure"
# -ffunction-sections + --gc-sections drop unused code; size matters (2 MiB rootfs)
CFLAGS="-Os -ffunction-sections -fdata-sections -Wno-unused-command-line-argument" \
LDFLAGS="-Wl,--gc-sections" \
./configure --host=$HOST --build=x86_64-linux-gnu \
  CC="$W/tools/zcc" AR="$W/tools/zar" RANLIB="$W/tools/zranlib" \
  --enable-static --enable-bundled-libtom --disable-zlib --disable-pam --disable-shadow \
  --disable-lastlog --disable-utmp --disable-utmpx --disable-wtmp --disable-wtmpx \
  --disable-loginfunc --disable-pututline --disable-pututxline > "$W/configure.log" 2>&1 \
  || { tail -n 30 "$W/configure.log"; exit 1; }
grep -E "Setting |Not setting |Using bundled" "$W/configure.log" | sed 's/^/   /' || true
for d in HAVE_GETRANDOM HAVE_OPENPTY HAVE_FEXECVE; do
  grep -qE "^#define $d( |$)" config.h || { echo "ERROR: configure did not find $d"; exit 1; }
done
if grep -qE "^#define HAVE_SHADOW_H( |$)" config.h; then echo "ERROR: shadow support is on"; exit 1; fi
for d in DISABLE_LASTLOG DISABLE_UTMP DISABLE_UTMPX DISABLE_WTMP DISABLE_WTMPX DISABLE_PUTUTLINE \
         DISABLE_PUTUTXLINE DISABLE_PAM DISABLE_ZLIB; do
  grep -qE "^#define $d( |$)" config.h || { echo "ERROR: $d is not set"; exit 1; }
done
echo "   getrandom, openpty, fexecve: yes; shadow, utmp/wtmp/lastlog, zlib: no"

echo "== build ($PROGRAMS, MULTI=1)"
make -s -j"$(nproc)" PROGRAMS="$PROGRAMS" MULTI=1 > "$W/make.log" 2>&1 || { tail -n 40 "$W/make.log"; exit 1; }
# configure adds -Wundef (catches misspelled options); zig's own musl headers trip it on
# __ARMEB__ / __cplusplus - anything else would be shown here
grep -v "ziglang/lib/libc/include" "$W/make.log" | grep "warning:" | grep -vE "__ARMEB__|__cplusplus|ar: warning: creating" \
  | sed 's/^/   /' | head -n 20 || true
test -x dropbearmulti
cp dropbearmulti "$W/dropbear.unstripped"
# stripped copy: relink only (command-line LDFLAGS replace the Makefile's, so -static again)
rm -f dropbearmulti
make -s PROGRAMS="$PROGRAMS" MULTI=1 LDFLAGS="-Wl,--gc-sections -static -s" >> "$W/make.log" 2>&1
cp dropbearmulti "$W/dropbear"
file "$W/dropbear" | grep -q "statically linked, stripped" || { echo "ERROR: $(file "$W/dropbear")"; exit 1; }

echo "== checks"
# the camera kernel has no timerfd / eventfd / signalfd / epoll / inotify (and no IPv6, which
# Dropbear handles: a failing AF_INET6 socket() is skipped): none of them may be linked in
syms=$(readelf -sW "$W/dropbear.unstripped" | awk '$4 == "FUNC" {print $8}')
[ "$(echo "$syms" | wc -l)" -gt 500 ] || { echo "ERROR: no symbol table in the unstripped binary"; exit 1; }
bad=$(echo "$syms" | grep -xE '(timerfd_create|timerfd_settime|eventfd|eventfd_read|eventfd_write|signalfd|epoll_create1?|epoll_ctl|epoll_p?wait|inotify_init1?|inotify_add_watch)' || true)
[ -z "$bad" ] || { echo "ERROR: linked: $bad"; exit 1; }
echo "   no timerfd/eventfd/signalfd/epoll/inotify functions linked"
mkdir -p "$W/bin"
for p in dropbear dropbearkey scp; do ln -s ../dropbear "$W/bin/$p"; done      # multi-call names
$RUN "$W/bin/dropbear" -V 2>&1 | sed 's/^/   /'
# the algorithm sets must be exactly the intended ones (localoptions.h)
declare -A WANT=(
  [kex]="curve25519-sha256 curve25519-sha256@libssh.org sntrup761x25519-sha512 sntrup761x25519-sha512@openssh.com"
  [sig]="ecdsa-sha2-nistp256 ecdsa-sha2-nistp384 ecdsa-sha2-nistp521 rsa-sha2-256 sk-ecdsa-sha2-nistp256@openssh.com sk-ssh-ed25519@openssh.com ssh-ed25519"
  [cipher]="aes128-ctr aes256-ctr chacha20-poly1305@openssh.com"
  [mac]="hmac-sha2-256 hmac-sha2-512"
  [compress]="none")
algos=""
for a in kex sig cipher mac compress; do
  have=$($RUN "$W/bin/dropbear" -Q "$a" 2>&1 | sort | tr '\n' ' ' | sed 's/ $//')
  [ "$have" = "${WANT[$a]}" ] || { echo "ERROR: $a algorithms: '$have', want '${WANT[$a]}'"; exit 1; }
  algos="$algos$a: $have"$'\n'
done
printf '%s' "$algos" | sed 's/^/   /'
# compiled out (evaluated by the preprocessor with the real config.h + localoptions.h)
for d in DROPBEAR_SVR_PASSWORD_AUTH DROPBEAR_SVR_PAM_AUTH DROPBEAR_SVR_LOCALANYFWD DROPBEAR_SVR_REMOTEANYFWD \
         DROPBEAR_SVR_AGENTFWD DROPBEAR_X11FWD DROPBEAR_DSS DROPBEAR_DELAY_HOSTKEY INETD_MODE DO_MOTD \
         DROPBEAR_SFTPSERVER "MIN_RSA_KEYLEN != 2048" "!DROPBEAR_DO_REEXEC"; do
  e=$(printf '#include "includes.h"\nint v = %s;\n' "$d" | "$W/tools/zcc" -I. -Isrc -Ilibtomcrypt/src/headers \
      -DLOCALOPTIONS_H_EXISTS -E -x c - 2>/dev/null | sed -n 's/^int v = \(.*\);$/\1/p')
  [ -n "$e" ] && [ "$(( e ))" = 0 ] || { echo "ERROR: $d is '$e' (want 0)"; exit 1; }
done
echo "   password/PAM auth, TCP + unix-socket forwarding, agent, X11, DSS, -R, inetd, MOTD, sftp: compiled out"

if [ "$HOST" != arm-linux-musleabihf ]; then
  echo "== built (test only, not shipped): $W/dropbear $(stat -c %s "$W/dropbear") bytes"
  exit 0
fi
cp "$W/dropbear" "$OUT/dropbear"
{
  echo "Dropbear $VER (sha256 $SHA256, signature by $KEY_FPR)"
  echo "programs: $PROGRAMS (multi-call: the name it is started as picks the program)"
  echo "size: $(stat -c %s "$W/dropbear") bytes, static, stripped"
  printf '%s' "$algos"
} > "$OUT/build-info.txt"
echo "== built: $OUT/dropbear $(stat -c %s "$OUT/dropbear") bytes (sha256 $(sha256sum "$OUT/dropbear" | cut -d' ' -f1))"
