#!/bin/bash
# Offline checks of the shipped wireless regulatory database (WSL):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/tests/regdb/run.sh [--fetch]
#  - regdb/SHA256SUMS matches the files build.sh installs
#  - regdb_check.py: the stock kernel (dump/sd/kernel.bin) embeds sforshee.x509.pem byte for byte,
#    the PKCS#7 signature verifies with that key alone, the kernel's PKCS#7 rules and its
#    valid_regdb() structure checks hold; --self-test: a flipped bit, a truncated file, a bad
#    magic / version and a signature by a foreign key are all rejected
#  - LICENSE.wireless-regdb is the ISC text
#  --fetch (needs the network): build_regdb.sh again into a scratch folder; the result must be
#    byte-identical to the committed files (the pinned tarball, signature and checks reproduce)
set -u
RD=/mnt/c/cctv-1/sdimage/regdb
FAILS=0
fail() { echo "FAIL: $*"; FAILS=$((FAILS + 1)); }
pass() { echo "PASS: $*"; }
( cd "$RD" && sha256sum --quiet -c SHA256SUMS ) && pass "SHA256SUMS" || fail "SHA256SUMS"
if python3 -I "$RD/regdb_check.py" --self-test --kernel /mnt/c/cctv-1/dump/sd/kernel.bin \
     --cert "$RD/sforshee.x509.pem" "$RD/regulatory.db" "$RD/regulatory.db.p7s"; then
  pass "regdb_check.py (camera kernel's key, kernel rules, broken variants rejected)"
else fail "regdb_check.py"; fi
grep -q '^Permission to use, copy, modify, and/or distribute this software for any$' "$RD/LICENSE.wireless-regdb" \
  && pass "licence text is ISC" || fail "licence text"
if [ "${1:-}" = --fetch ]; then
  S=$(mktemp -d "$HOME/s12-regdb-fetch.XXXXXX")
  if OUT="$S" bash "$RD/build_regdb.sh" > "$S.log" 2>&1; then
    same=1
    for f in regulatory.db regulatory.db.p7s LICENSE.wireless-regdb sforshee.x509.pem SHA256SUMS build-info.txt; do
      cmp -s "$S/$f" "$RD/$f" || { same=0; echo "   differs: $f"; }
    done
    [ $same = 1 ] && pass "build_regdb.sh reproduces the committed files byte for byte" || fail "build_regdb.sh output differs"
  else
    tail -n 15 "$S.log"; fail "build_regdb.sh"
  fi
  rm -rf "$S" "$S.log"
fi
echo
if [ "$FAILS" = 0 ]; then echo "ALL PASSED"; exit 0; fi
echo "$FAILS FAILURE(S)"; exit 1
