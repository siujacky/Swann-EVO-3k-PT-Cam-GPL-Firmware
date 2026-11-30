#!/bin/bash
# SPDX-License-Identifier: MIT
# build_vf_test.sh - the vendor-free TEST rootfs (RAM test only, never flash it), run in WSL:
#     bash /mnt/c/cctv-1/sdimage/vf/build_vf_test.sh [<base rootfs.sq>]
# base: sdimage/release/v0.8/rootfs.sq (default; its md5 is checked against release/v0.8/MD5SUMS).
# The result is that base unchanged, plus:
#   /usr/bin/vf-capture, /usr/bin/vf-rtspd, /usr/bin/vf-ringcat        (built here: capture/build.sh, rtspd/build.sh)
#   /usr/share/vf/mis4001_2304x1728_20fps.regs                         (VENDOR DATA: the recorded sensor table)
#   /usr/share/vf/{be_day,be_night}_mis4001_2304x1728.bin, fe_mis4001.bin (VENDOR DATA: the recorded BE/FE images
#       for isp.be=vendor, made by capture/tools/gen_be_base.py from spec/run3/isp/replay/)
#   /etc/init.d/S99vf                                                  (starts the stack in vf mode, else nothing)
#   /etc/init.d/S99camera = the media switch; v0.8's own S99camera moves unchanged to
#       /usr/libexec/cctv/S99camera.v08 and runs exactly as before in vendor mode (the default)
#   /usr/libexec/cctv/vf-media-mode, vf-supervise, vf-guard (the video watch: vendor app fallback)
#   /etc/sd-image-version prefixed "VF RAM-TEST"
# vf mode = kernel command line cctv_media=vf (the RAM test: CAMERA_TEST.md) or camera.conf media=vf.
# Output: sdimage/vf/out/rootfs-vftest.sq (<= 2 MiB), SHA256SUMS, MD5SUMS, build-info.txt
# Reproducible: pinned file times; built twice, both must be byte-identical.
set -euo pipefail
SD=/mnt/c/cctv-1/sdimage
VF=$SD/vf
BASE=${1:-$SD/release/v0.8/rootfs.sq}
OUT=$VF/out
MAX=$((0x200000))
TIME=1795824000
S99CAMERA_V08=11082884ae5f40fb0030797ea4b62e21f755ec2aec377718bee96a04266c76b4   # v0.8's S99camera
[ -f "$BASE" ] || { echo "ERROR: base $BASE not found"; exit 1; }
if [ "$BASE" = "$SD/release/v0.8/rootfs.sq" ]; then
  want=$(sed -n 's/^\([0-9a-f]\{32\}\) \*rootfs.sq$/\1/p' "$SD/release/v0.8/MD5SUMS")
  [ "$(md5sum < "$BASE" | cut -d' ' -f1)" = "$want" ] || { echo "ERROR: $BASE is not the md5 in release/v0.8/MD5SUMS"; exit 1; }
fi
echo "== binaries"
bash "$VF/capture/build.sh" release | sed 's/^/   /'
bash "$VF/rtspd/build.sh" | sed -n 's/^\(vf-[a-z]*:.*\)/   \1/p'
for b in "$VF/capture/out/vf-capture" "$VF/rtspd/out/vf-rtspd" "$VF/rtspd/out/vf-ringcat"; do
  [ -x "$b" ] || { echo "ERROR: $b missing"; exit 1; }
  readelf -lW "$b" | grep -q INTERP && { echo "ERROR: $b is not static"; exit 1; }
done
# the vendor-data tables in the tree must be what the generator makes from the recording now
G=$(mktemp -d); mkdir -p "$G/src" "$G/data" "$G/tests"
python3 -I "$VF/capture/tools/gen_vseq.py" --spec "$VF/spec/bringup.json" --out "$G" > /dev/null
for f in src/vseq_gen.c src/vseq_gen.h data/mis4001_2304x1728_20fps.regs tests/rec_run2.c; do
  cmp -s "$G/$f" "$VF/capture/$f" || { echo "ERROR: capture/$f differs from tools/gen_vseq.py's output"; exit 1; }
done
rm -rf "$G"
echo "   vendor-data tables = gen_vseq.py output (src/vseq_gen.c, data/*.regs, tests/rec_run2.c)"
# and the recorded BE/FE images = gen_be_base.py's output (byte copies of spec/run3/isp/replay, checked)
python3 -I "$VF/capture/tools/gen_be_base.py" --replay "$VF/spec/run3/isp/replay" --out "$VF/capture/data" --check | sed 's/^/   /'
[ "${PIPESTATUS[0]}" = 0 ] || exit 1

build_once() {   # <work dir> <out.sq>
  local W=$1 R=$1/root
  rm -rf "$W"; mkdir -p "$W"
  unsquashfs -q -no-xattrs -d "$R" "$BASE" > /dev/null
  [ ! -e "$R/etc/init.d/S99vf" ] || { echo "ERROR: $BASE is a vf test rootfs already"; exit 1; }
  [ "$(sha256sum < "$R/etc/init.d/S99camera" | cut -d' ' -f1)" = "$S99CAMERA_V08" ] ||
    { echo "ERROR: the base's S99camera is not v0.8's (sha256 $S99CAMERA_V08)"; exit 1; }
  install -d "$R/usr/libexec/cctv" "$R/usr/share/vf" "$R/usr/bin"
  install -m 755 "$R/etc/init.d/S99camera" "$R/usr/libexec/cctv/S99camera.v08"
  for f in S99camera S99vf; do sed 's/\r$//' "$VF/init/$f" > "$R/etc/init.d/$f"; chmod 755 "$R/etc/init.d/$f"; done
  for f in vf-media-mode vf-supervise vf-guard; do sed 's/\r$//' "$VF/init/$f" > "$R/usr/libexec/cctv/$f"; chmod 755 "$R/usr/libexec/cctv/$f"; done
  install -m 755 "$VF/capture/out/vf-capture" "$R/usr/bin/vf-capture"
  install -m 755 "$VF/rtspd/out/vf-rtspd" "$R/usr/bin/vf-rtspd"
  install -m 755 "$VF/rtspd/out/vf-ringcat" "$R/usr/bin/vf-ringcat"
  install -m 644 "$VF/capture/data/mis4001_2304x1728_20fps.regs" "$R/usr/share/vf/mis4001_2304x1728_20fps.regs"
  for f in be_day_mis4001_2304x1728.bin be_night_mis4001_2304x1728.bin fe_mis4001.bin; do
    install -m 644 "$VF/capture/data/$f" "$R/usr/share/vf/$f"
  done
  cat > "$R/usr/share/vf/NOTICE" <<'EON'
cctv-sd vendor-free media stack (TEST rootfs)
vf-capture, vf-rtspd, vf-ringcat: cctv-sd's own code (MIT), sdimage/vf. Built with zig cc 0.17.1 (musl).
mis4001_2304x1728_20fps.regs: VENDOR DATA - the MIS4001 register table the stock app swann_2505ac sends,
recorded with xmtrace; not cctv-sd's work.
be_day_mis4001_2304x1728.bin, be_night_mis4001_2304x1728.bin, fe_mis4001.bin: VENDOR DATA - the ISP BE/FE
images swann_2505ac wrote for the xmedia kernel, recorded byte for byte with mmzdump (run3-lit, lit day and
forced night); not cctv-sd's work. Used by vf-capture only with isp.be=vendor, and only when size and
sha256 are exactly the recorded ones.
vf-capture also uses the stock PQBin files in /mnt/data and the stock kernel modules; nothing else of the
vendor runs in vf mode.
EON
  cp "$VF/capture/data/VENDOR_DATA.txt" "$R/usr/share/vf/VENDOR_DATA.txt"; chmod 644 "$R/usr/share/vf/VENDOR_DATA.txt"
  { echo "VF build info"; cat "$VF/capture/out/build-info.txt"; cat "$VF/rtspd/out/build-info.txt"; } > "$R/usr/share/vf/build-info.txt"
  printf 'VF RAM-TEST (RAM only, never flash this rootfs; base %s v0.8; cctv_media=vf on the kernel command line = vendor-free stack) | %s\n' \
    "$(sha256sum < "$BASE" | cut -c1-12)" "$(head -n1 "$R/etc/sd-image-version")" > "$R/etc/sd-image-version.new"
  mv "$R/etc/sd-image-version.new" "$R/etc/sd-image-version"
  chmod 644 "$R/etc/sd-image-version"
  # self-checks on the tree: syntax of every changed script with the image's own BusyBox ash, the
  # binaries run, the vendor-mode path is the unchanged v0.8 script
  for s in etc/init.d/S99camera etc/init.d/S99vf usr/libexec/cctv/vf-media-mode usr/libexec/cctv/vf-supervise usr/libexec/cctv/vf-guard; do
    qemu-arm-static "$R/bin/busybox" sh -n "$R/$s" || { echo "ERROR: /$s: syntax"; exit 1; }
  done
  qemu-arm-static "$R/usr/bin/vf-capture" -V | grep -q '^vf-capture ' || { echo "ERROR: vf-capture does not run"; exit 1; }
  qemu-arm-static "$R/usr/bin/vf-rtspd" -V | grep -q '^vf-rtspd ' || { echo "ERROR: vf-rtspd does not run"; exit 1; }
  qemu-arm-static "$R/usr/bin/vf-capture" -t "$R/usr/share/vf/mis4001_2304x1728_20fps.regs" -d /mnt/c/cctv-1/extract/data -k \
    > "$W/check.log" 2>&1 || { cat "$W/check.log"; echo "ERROR: vf-capture -k (sensor table, BE/FE images, PQBin files)"; exit 1; }
  grep -q 'BE/FE base images' "$W/check.log" || { cat "$W/check.log"; echo "ERROR: vf-capture -k did not check the BE/FE images"; exit 1; }
  for f in be_day_mis4001_2304x1728.bin be_night_mis4001_2304x1728.bin fe_mis4001.bin; do
    cmp -s "$R/usr/share/vf/$f" "$VF/capture/data/$f" || { echo "ERROR: /usr/share/vf/$f"; exit 1; }
  done
  [ "$(sha256sum < "$R/usr/libexec/cctv/S99camera.v08" | cut -d' ' -f1)" = "$S99CAMERA_V08" ] || exit 1
  find "$R" -type d -perm /022 -exec chmod go-w {} +
  env -u SOURCE_DATE_EPOCH mksquashfs "$R" "$2" -comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress \
    -mkfs-time "$TIME" -all-time "$TIME"
}

echo "== rootfs (built twice)"
mkdir -p "$OUT"
build_once "$HOME/vftest.1" "$OUT/rootfs-vftest.sq"
build_once "$HOME/vftest.2" "$HOME/vftest.2.sq"
cmp -s "$OUT/rootfs-vftest.sq" "$HOME/vftest.2.sq" || { echo "ERROR: rootfs-vftest.sq is not reproducible"; exit 1; }
rm -rf "$HOME/vftest.2" "$HOME/vftest.2.sq"
size=$(stat -c %s "$OUT/rootfs-vftest.sq")
[ "$size" -le "$MAX" ] || { echo "ERROR: $size bytes, over the 2 MiB initrd window"; exit 1; }
cp "$HOME/vftest.1/root/usr/share/vf/build-info.txt" "$OUT/build-info.txt"
( cd "$OUT" && sha256sum rootfs-vftest.sq > SHA256SUMS && md5sum rootfs-vftest.sq > MD5SUMS )
echo "== $OUT/rootfs-vftest.sq: $size bytes (base $(stat -c %s "$BASE"), +$((size - $(stat -c %s "$BASE"))); limit $MAX, $(( (MAX - size) / 1024 )) KiB left)"
echo "   sha256 $(cut -d' ' -f1 "$OUT/SHA256SUMS")"
echo "   md5    $(cut -d' ' -f1 "$OUT/MD5SUMS")   (sd_boot.py stage --md5)"
echo "   unpacked tree for the init tests: $HOME/vftest.1/root"
