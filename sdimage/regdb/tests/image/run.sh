#!/bin/bash
# Build the rootfs with the real build.sh into a scratch folder and check the image (WSL):
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/tests/image/run.sh [REF_IMAGE]
# REF_IMAGE (default /mnt/c/cctv-1/sdimage/release/v0.7/rootfs.sq: the image without this
# component, which sdimage/out/rootfs.sq was until the v0.8 build replaced it) is only read. Nothing
# under sdimage/out or ~/cctv-sdimage is written: build.sh runs with OUT / WORK in $S12_SCRATCH
# (default ~/s12-rootfs/imagetest).
#  - content: the Step 1 removals are gone, /etc/mtab -> /proc/mounts, hostname / hosts / group /
#    empty mdev.conf, our S00devs / S01udev / S04gpio / rcS / S97media byte-equal to the overlay,
#    regdb files equal to regdb/SHA256SUMS and accepted by regdb_check.py (camera kernel's key)
#  - every script in the image can be started the way the camera starts it (scripts_check.py: its
#    "#!" interpreter exists in the image and is executable, the script is executable, no CR;
#    every init script has a "#!" line; the checker's self-test flags broken variants)
#  - every shell script in the image passes the image's own BusyBox "sh -n"
#  - the init-script dry run (../initscripts/run.sh) on the scripts as packed in the image (it
#    starts them with "$i start", like rcS, with the modes they have in the image)
#  - entry-by-entry comparison with REF_IMAGE (compare.py: the expected differences, nothing else
#    on owned paths); the size against the 2 MiB initrd window
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SD=/mnt/c/cctv-1/sdimage
REF=${1:-$SD/release/v0.7/rootfs.sq}
SCR=${S12_SCRATCH:-$HOME/s12-rootfs/imagetest}
FAILS=0
fail() { echo "FAIL: $*"; FAILS=$((FAILS + 1)); }
pass() { echo "PASS: $*"; }
case "$SCR" in "$HOME"/?*) ;; *) echo "S12_SCRATCH must be below \$HOME"; exit 2 ;; esac
rm -rf "$SCR"; mkdir -p "$SCR"

echo "== build (OUT=$SCR/out WORK=$SCR/work)"
if OUT="$SCR/out" WORK="$SCR/work" bash "$SD/build.sh" > "$SCR/build.log" 2>&1; then
  sed -n '/^== done/,$p' "$SCR/build.log" | sed 's/^/   /'
else
  tail -n 20 "$SCR/build.log"; echo "FAIL: build.sh"; exit 1
fi
# while regdb/RAM-TEST-PENDING exists, every build must say that it is not RAM-tested yet
if [ -e "$SD/regdb/RAM-TEST-PENDING" ]; then
  grep -q '^== NOTE: this image contains the rootfs step-1 changes, NOT yet RAM-tested' "$SCR/build.log" \
    && pass "build.sh prints the not-yet-RAM-tested note (regdb/RAM-TEST-PENDING exists)" || fail "build.sh: no RAM-test note"
else
  ! grep -q '^== NOTE: this image contains the rootfs step-1 changes' "$SCR/build.log" \
    && pass "no RAM-test note (regdb/RAM-TEST-PENDING is gone)" || fail "build.sh: RAM-test note without the marker file"
fi
IMG=$SCR/out/rootfs.sq
size=$(stat -c %s "$IMG")
echo "   rootfs.sq: $size bytes, $((2097152 - size)) bytes left in the 2 MiB initrd window"
[ "$size" -le 2097152 ] && pass "size within 2 MiB" || fail "rootfs.sq too big"
unsquashfs -q -no-xattrs -d "$SCR/new" "$IMG" >/dev/null || { echo "cannot unpack $IMG"; exit 1; }
unsquashfs -q -no-xattrs -d "$SCR/ref" "$REF" >/dev/null || { echo "cannot unpack $REF"; exit 1; }
N=$SCR/new

echo "== content"
for p in lib/firmware/rtlwifi lib/libgcc_s.so lib/libc.so.1 etc/motd etc/fs-version run/.keep; do
  [ -e "$N/$p" ] || [ -L "$N/$p" ] && fail "/$p still in the image" || echo "   gone: /$p"
done
[ "$(readlink "$N/etc/mtab")" = /proc/mounts ] && pass "/etc/mtab -> /proc/mounts" || fail "/etc/mtab"
[ "$(cat "$N/etc/hostname")" = cctv ] && pass "/etc/hostname: cctv" || fail "/etc/hostname"
if [ "$(printf '127.0.0.1\tlocalhost\n127.0.1.1\tcctv\n')" = "$(cat "$N/etc/hosts")" ] && ! grep -qi livingstyle "$N/etc/hosts"; then
  pass "/etc/hosts: localhost + cctv, no ODM name"; else fail "/etc/hosts"; fi
[ "$(cat "$N/etc/group")" = "root:x:0:" ] && pass "/etc/group" || fail "/etc/group"
[ -f "$N/etc/mdev.conf" ] && [ ! -s "$N/etc/mdev.conf" ] && pass "/etc/mdev.conf empty (no rules)" || fail "/etc/mdev.conf"
for s in rcS S00devs S01udev S04gpio S08mdev S97media; do
  if sed 's/\r$//' "$SD/overlay/etc/init.d/$s" | cmp -s - "$N/etc/init.d/$s" && [ -x "$N/etc/init.d/$s" ]; then
    echo "   /etc/init.d/$s = overlay, mode $(stat -c %a "$N/etc/init.d/$s")"
  else fail "/etc/init.d/$s differs from the overlay or is not executable"; fi
done
# not even in a comment: build_parts.sh wants a data-partition file for every module word in it
! grep -qE '\bxm_(otp|pm|fb)\b' "$N/etc/init.d/S97media" \
  && pass "S97media does not name xm_otp / xm_pm / xm_fb (does not load them)" || fail "S97media module list"
( cd "$SD/regdb" && sed "s#  #  $N/lib/firmware/#" SHA256SUMS | sha256sum --quiet -c - ) \
  && pass "/lib/firmware regdb files = regdb/SHA256SUMS" || fail "regdb files in the image"
if python3 -I "$SD/regdb/regdb_check.py" --kernel /mnt/c/cctv-1/dump/sd/kernel.bin --cert "$SD/regdb/sforshee.x509.pem" \
     "$N/lib/firmware/regulatory.db" "$N/lib/firmware/regulatory.db.p7s" > "$SCR/regdb_check.txt" 2>&1; then
  pass "image's regulatory.db + .p7s verify with the key the camera's kernel embeds"
else fail "regdb_check on the image copy: $(tail -n 3 "$SCR/regdb_check.txt")"; fi
# the essential paths build.sh asserts, and our scripts' modes
for p in bin/sh sbin/init sbin/mdev bin/mknod bin/mount sbin/ifconfig bin/fw_printenv etc/init.d/rcS; do
  [ -e "$N/$p" ] || fail "/$p missing"
done

echo "== scripts start the way the camera starts them (#! interpreter in the image, modes, CR)"
if python3 -I "$HERE/scripts_check.py" --self-test > "$SCR/scripts_selftest.txt" 2>&1; then
  pass "scripts_check.py self-test: $(grep -c '^  ok' "$SCR/scripts_selftest.txt") cases (each broken variant flagged, the good one not)"
else cat "$SCR/scripts_selftest.txt"; fail "scripts_check.py self-test"; fi
if python3 -I "$HERE/scripts_check.py" "$N" > "$SCR/scripts_check.txt" 2>&1; then
  pass "every script in the image: $(tail -n 1 "$SCR/scripts_check.txt" | sed 's/^ *//')"
else grep PROBLEM "$SCR/scripts_check.txt"; fail "scripts that the camera cannot start"; fi

echo "== sh -n with the image's BusyBox (every shell script in the image)"
L=$SCR/lint; mkdir -p "$L/bin" "$L/usr/libexec" "$L/tmp"
cp "$N/bin/busybox" "$L/bin/busybox.arm"; cp /usr/bin/qemu-arm-static "$L/usr/libexec/"
n=0
while IFS= read -r -d '' f; do
  head -c 2 "$f" | grep -q '#!' || continue
  interp=$(sed -n '1s/^#! *\([^ ]*\).*/\1/p' "$f" | tr -d '\r')
  case "$interp" in /bin/sh|/bin/ash) ;; *) echo "   not a BusyBox shell script: ${f#$N} (#!$interp)"; continue ;; esac
  if out=$(qemu-arm-static "$L/bin/busybox.arm" "${interp##*/}" -n "$f" 2>&1); then n=$((n + 1)); else fail "sh -n ${f#$N}: $out"; fi
done < <(find "$N/etc" "$N/sbin" "$N/bin" "$N/usr" -type f -print0)
pass "$n shell scripts parse"

echo "== init-script dry run on the scripts as packed in the image"
if bash "$HERE/../initscripts/run.sh" "$N" > "$SCR/initscripts.log" 2>&1; then
  pass "initscripts/run.sh on the image: $(grep -c '^PASS' "$SCR/initscripts.log") checks"
else
  grep -E '^(FAIL|UNEXPECTED)' "$SCR/initscripts.log" | head -n 20; fail "initscripts/run.sh on the image"
fi

echo "== entries vs $REF"
if python3 -I "$HERE/compare.py" "$N" "$SCR/ref"; then pass "differences = the expected ones"; else fail "unexpected differences"; fi
echo "== unsquashfs -ll: entries only in one image (dates ignored)"
ll() { unsquashfs -ll "$1" | grep ' squashfs-root' | awk '{p=$6; for(i=7;i<=NF;i++) p=p" "$i; print $1, $3, p}' \
       | sed 's# squashfs-root# #' | sort -k3; }
ll "$IMG" > "$SCR/new.ll"; ll "$REF" > "$SCR/ref.ll"
diff <(cut -d' ' -f3- "$SCR/ref.ll" | sort) <(cut -d' ' -f3- "$SCR/new.ll" | sort) | grep '^[<>]' | sed 's/^/   /'

echo
if [ "$FAILS" = 0 ]; then echo "ALL PASSED (image: $IMG, sha256 $(sha256sum "$IMG" | cut -c1-16)...)"; exit 0; fi
echo "$FAILS FAILURE(S)"; exit 1
