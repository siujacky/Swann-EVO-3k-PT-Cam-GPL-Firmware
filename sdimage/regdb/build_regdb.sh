#!/bin/bash
# Fetch and verify the wireless regulatory database for the cctv-sd rootfs, in WSL:
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/build_regdb.sh
# Output (byte-exact copies out of the release tarball):
#   /mnt/c/cctv-1/sdimage/regdb/{regulatory.db, regulatory.db.p7s, LICENSE.wireless-regdb,
#   sforshee.x509.pem, SHA256SUMS, build-info.txt}
# build.sh installs regulatory.db, regulatory.db.p7s and the licence into /lib/firmware.
#
# Why release 2023.09.01 and not the newest one: the camera's kernel (5.10.130) trusts exactly one
# regulatory signing key, Seth Forshee's (boot log: "cfg80211: Loaded X.509 cert 'sforshee:
# 00b28ddf47aef9cea7'"; regdb_check.py finds the same certificate, byte for byte, in the stock
# kernel image). From 2024.01.23 on, regulatory.db.p7s is signed by the new maintainer's key
# (CN=wens), which this kernel does not have: it would reject those files ("loaded regulatory.db
# is malformed or signature is missing/invalid"). 2023.09.01 is the last release signed with
# sforshee's key.
#
# Checks before anything is copied:
#   1. the tarball's SHA-256 equals the value pinned below (kernel.org's sha256sums.asc lists the
#      same value);
#   2. its detached signature (.tar.sign, over the uncompressed tar) is a good signature by Seth
#      Forshee's signing subkey; the key is pinned by fingerprint and kept next to this script
#      (sforshee-pgp-key.asc = keys/AB4800A62DB9F73A.asc of kernel.org's pgpkeys repository,
#      https://git.kernel.org/pub/scm/docs/kernel/pgpkeys.git);
#   3. regdb_check.py: the PKCS#7 signature verifies with the certificate the stock kernel embeds
#      (and only with it), the kernel's other PKCS#7 rules hold, and the database passes the
#      kernel's valid_regdb() structure checks; its self-test rejects broken variants.
# Everything downloaded is data: nothing from the tarball is executed.
set -euo pipefail
VER=2023.09.01
SHA256=26d4c2a727cc59239b84735aad856b7c7d0b04e30aa5c235c4f7f47f5f053491
KEY_FPR=2ABCA7498D83E1D32D51D3B5AB4800A62DB9F73A      # Seth Forshee <sforshee@kernel.org> (primary)
SUBKEY_FPR=909EDFAB280BE7113CB81DCF530399AEE5F431C9   # his signing subkey that signed this release
CERT_SERIAL=B28DDF47AEF9CEA7                          # X.509 "sforshee", the kernel's regdb key
URL=https://cdn.kernel.org/pub/software/network/wireless-regdb
HERE=/mnt/c/cctv-1/sdimage/regdb
OUT="${OUT:-$HERE}"                                   # test builds: OUT=<scratch dir>
KERNEL=/mnt/c/cctv-1/dump/sd/kernel.bin               # stock kernel partition (zImage), read only
W="$HOME/cctv-regdb"

rm -rf "$W"; mkdir -p "$W/dl" "$W/src" "$OUT"
echo "== download wireless-regdb-$VER"
cd "$W/dl"
curl -fsSLO "$URL/wireless-regdb-$VER.tar.xz"
curl -fsSLO "$URL/wireless-regdb-$VER.tar.sign"
echo "== SHA-256 (pinned)"
echo "$SHA256  wireless-regdb-$VER.tar.xz" | sha256sum -c -
echo "== GPG signature (pinned key $KEY_FPR, subkey $SUBKEY_FPR)"
G="$W/gnupg"; mkdir -m 700 "$G"
gpg --homedir "$G" --batch --quiet --import "$HERE/sforshee-pgp-key.asc"
have=$(gpg --homedir "$G" --batch --with-colons --list-keys | sed -n 's/^fpr:\{9\}\([0-9A-F]*\):.*/\1/p' | sed -n 1p)
[ "$have" = "$KEY_FPR" ] || { echo "ERROR: sforshee-pgp-key.asc is key $have, not $KEY_FPR"; exit 1; }
status=$(xz -dc "wireless-regdb-$VER.tar.xz" | gpg --homedir "$G" --batch --status-fd 1 \
           --verify "wireless-regdb-$VER.tar.sign" - 2>/dev/null || true)
# (EXPKEYSIG: a good signature by a key that has expired since - the primary key expires in
#  2028; a release signed in 2023 stays verifiable. BADSIG / REVKEYSIG / ERRSIG always fail.)
echo "$status" | grep -qE "^\[GNUPG:\] (GOODSIG|EXPKEYSIG) " || { echo "ERROR: bad or missing signature"; echo "$status"; exit 1; }
! echo "$status" | grep -qE "^\[GNUPG:\] (BADSIG|REVKEYSIG|ERRSIG) " || { echo "ERROR: bad signature"; echo "$status"; exit 1; }
echo "$status" | grep -qE "^\[GNUPG:\] VALIDSIG $SUBKEY_FPR .* $KEY_FPR\$" \
  || { echo "ERROR: not signed by subkey $SUBKEY_FPR of $KEY_FPR"; echo "$status"; exit 1; }
echo "   good signature by $SUBKEY_FPR ($(echo "$status" | sed -n 's/^\[GNUPG:\] \(GOODSIG\|EXPKEYSIG\) [0-9A-F]* //p'))"
gpgconf --homedir "$G" --kill gpg-agent 2>/dev/null || true

echo "== unpack (into an empty folder; nothing in it is run)"
tar -xJf "wireless-regdb-$VER.tar.xz" -C "$W/src"
S="$W/src/wireless-regdb-$VER"
for f in regulatory.db regulatory.db.p7s LICENSE sforshee.x509.pem; do
  [ -f "$S/$f" ] && [ ! -L "$S/$f" ] || { echo "ERROR: $f missing in the tarball"; exit 1; }
done
serial=$(openssl x509 -in "$S/sforshee.x509.pem" -noout -serial | sed 's/^serial=//')
[ "$serial" = "$CERT_SERIAL" ] || { echo "ERROR: sforshee.x509.pem serial $serial, want $CERT_SERIAL"; exit 1; }
grep -q 'Permission to use, copy, modify, and/or distribute this software for any' "$S/LICENSE" \
  || { echo "ERROR: LICENSE is not the ISC text"; exit 1; }

echo "== checks against the camera's kernel (regdb_check.py)"
if ! python3 -I "$HERE/regdb_check.py" --self-test --kernel "$KERNEL" --cert "$S/sforshee.x509.pem" \
       "$S/regulatory.db" "$S/regulatory.db.p7s" | sed 's/^/   /'; then
  echo "ERROR: regdb_check.py failed"; exit 1
fi

echo "== install into $OUT"
install -m 644 "$S/regulatory.db" "$S/regulatory.db.p7s" "$S/sforshee.x509.pem" "$OUT/"
install -m 644 "$S/LICENSE" "$OUT/LICENSE.wireless-regdb"
( cd "$OUT" && sha256sum regulatory.db regulatory.db.p7s LICENSE.wireless-regdb > SHA256SUMS )
{
  echo "wireless-regdb $VER ($URL/wireless-regdb-$VER.tar.xz)"
  echo "tarball sha256 $SHA256, GPG signature by subkey $SUBKEY_FPR of $KEY_FPR (Seth Forshee)"
  echo "regulatory.db: $(stat -c %s "$S/regulatory.db") bytes, signed (regulatory.db.p7s, PKCS#7, sha256 + RSA)"
  echo "  by X.509 'sforshee' serial $CERT_SERIAL, the one regulatory key built into the camera's kernel"
  echo "licence: ISC (LICENSE.wireless-regdb)"
  echo "files built into the rootfs (/lib/firmware):"
  sed 's/^/  /' "$OUT/SHA256SUMS"
} > "$OUT/build-info.txt"
cat "$OUT/build-info.txt"
