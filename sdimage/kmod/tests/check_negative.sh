#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# tools/check_modules.py must refuse broken inputs (run after build_kmod.sh, same KMOD_WORK):
#     wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/kmod/tests/check_negative.sh
#  1. the good modules pass
#  2. an import the stock kernel does not export (one export removed from the list) -> FAIL
#  3. a different vermagic (ARMv7 -> ARMv6 in a copy of motor.ko)                    -> FAIL
#  4. a struct module of another layout (cleanup_module relocation moved by 4)       -> FAIL
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
KM=$(cd "$HERE/.." && pwd)
REPO=$(cd "$KM/../.." && pwd)
W=${KMOD_WORK:-$HOME/cctv-kmod}
OUT=${KMOD_OUT:-$KM/out}
for d in "$W" "$OUT"; do
  case "$d" in /?*) ;; *) echo "ERROR: KMOD_WORK and KMOD_OUT must be absolute paths (got '$d')"; exit 1 ;; esac
done
EXP=$W/vendor/exports.txt
STOCK=$REPO/extract/data/modules
T=$W/check-negative
[ -f "$EXP" ] || { echo "ERROR: run build_kmod.sh first ($EXP missing)"; exit 1; }
rm -rf "$T"; mkdir -p "$T"
chk() { python3 "$KM/tools/check_modules.py" "$@" > "$T/last.txt" 2>&1; }
fail=0

chk "$EXP" "$STOCK" "$OUT/motor.ko" "$OUT/gpio_driver.ko" && echo "1. good modules: PASS (expected)" ||
  { echo "1. good modules FAILED"; cat "$T/last.txt"; fail=1; }

grep -v '^simple_write_to_buffer ' "$EXP" > "$T/exports-minus.txt"
if chk "$T/exports-minus.txt" "$STOCK" "$OUT/motor.ko"; then echo "2. missing export NOT caught"; fail=1
else echo "2. missing export caught: $(grep -o 'MISSING: .*' "$T/last.txt")"; fi

python3 - "$OUT/motor.ko" "$T/motor.ko" <<'PY'
import sys
d = open(sys.argv[1], "rb").read()
old = b"vermagic=5.10.130 preempt mod_unload ARMv7 thumb2 p2v8 "
assert d.count(old) == 1
open(sys.argv[2], "wb").write(d.replace(old, old.replace(b"ARMv7", b"ARMv6")))
PY
if chk "$EXP" "$STOCK" "$T/motor.ko"; then echo "3. vermagic NOT caught"; fail=1
else echo "3. vermagic caught: $(grep 'FAIL vermagic' "$T/last.txt" | sed 's/^ *//')"; fi

python3 - "$OUT/motor.ko" "$T/motor.ko" <<'PY'
import struct, sys
d = bytearray(open(sys.argv[1], "rb").read())
# move the R_ARM_ABS32 relocation of cleanup_module at offset 0x194 to 0x198
shoff, = struct.unpack_from("<I", d, 0x20)
shentsize, shnum, shstrndx = struct.unpack_from("<HHH", d, 0x2e)
sh = [struct.unpack_from("<IIIIIIIIII", d, shoff + i * shentsize) for i in range(shnum)]
names = sh[shstrndx]
def nm(i):
    o = names[4] + sh[i][0]
    return bytes(d[o:d.index(b"\0", o)]).decode()
for i, s in enumerate(sh):
    if nm(i) == ".rel.gnu.linkonce.this_module":
        for k in range(s[5] // 8):
            off, = struct.unpack_from("<I", d, s[4] + 8 * k)
            if off == 0x194:
                struct.pack_into("<I", d, s[4] + 8 * k, 0x198)
open(sys.argv[2], "wb").write(d)
PY
if chk "$EXP" "$STOCK" "$T/motor.ko"; then echo "4. struct module layout NOT caught"; fail=1
else echo "4. struct module layout caught: $(grep 'FAIL cleanup_module' "$T/last.txt" | sed 's/^ *//')"; fi

[ "$fail" = 0 ] && echo "== check_modules.py refuses every broken input" || { echo "== FAILED"; exit 1; }
