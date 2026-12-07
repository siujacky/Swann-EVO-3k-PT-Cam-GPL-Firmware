#!/bin/bash
# SPDX-License-Identifier: MIT
# build_vfrawweb.sh - Combined v0.10 rootfs (RAM-testable in 2 MiB window AND A/B 3,392 KiB slot-ready).
# Base: freshly rebuilt sdimage/vf/out/rootfs-vftest.sq (with vf-vi-crash fix)
# Adds:
#   /usr/sbin/onvifd             v0.8 + onvifd-vf-health.diff + onvifd-nonvendor-api.diff + index_v09/setup_v09 (UI v0.10)
#   /usr/sbin/cctv-mediad        on-camera MSE video / PCMU audio / 2-way talk daemon (uid 65534, HTTP+HTTPS origins)
#   /etc/init.d/S99mediad        supervises cctv-mediad (nice -n 5, oom_score_adj 800)
#   /usr/sbin/cctv-tlsd          self-generated ECDSA P-256 CA + SAN leaf HTTPS+WSS (:443) multiplexer (uid 65534)
#   /etc/init.d/S99tlsd          supervises cctv-tlsd
#   /usr/libexec/cctv/vf-qrsetup zero-ISP sensor Wi-Fi QR scanner (AP/setup mode only)
#   /etc/init.d/S98qrsetup       runs vf-qrsetup ONLY when /mnt/persist/cctv/wpa.conf is absent
#   /usr/libexec/cctv/cam-rawcap hardened zero-ISP raw Bayer capture tool (off-PATH, never auto-started)
#   /usr/sbin/cctv-ota           brick-proof A/B Read-Only SquashFS Wi-Fi OTA writer & slot manager
#   /etc/init.d/S99ab-commit     auto-commits trial A/B slot after 60 s healthy boot
#   /mnt/stage1                  empty pivot_root mount point for A/B Stage-1 handoff
#   /etc/init.d/S81mount_fs      skips mounting mtdblock4 on /mnt/app when mtd4 is A/B "slot_a"
#   /etc/sd-image-version        "cctv-sd v0.10 ..."
set -euo pipefail
REPO=/mnt/c/cctv-1
SD=$REPO/sdimage
ON=$REPO/webapp/on_camera
RAW=$REPO/webapp/raw_isp/cam/out/cam-rawcap
QR=$REPO/webapp/qr_setup/out/vf-qrsetup
SPEAK=$REPO/webapp/qr_setup/out/cctv-speak
VOICE=$REPO/webapp/qr_setup/voice
TLSD=$REPO/webapp/tlsd/out/cctv-tlsd
OTA=$REPO/webapp/ab_ota/out/cctv-ota
STAGE1=$REPO/webapp/ab_ota/out/stage1-ab.sq
BASE=$SD/vf/out/rootfs-vftest.sq
OUT=/mnt/c/cctv-1/stage-vf
MAX=$((0x200000))
TIME=1795824000
ONVIFD_V08=748dd08c74f6e8c14d26c583ffd738cd9273f83a11ce69a7f1355efdf37ddb11
Z=$HOME/cctv-zig/bin/python

[ "$("$Z" -m ziglang version)" = 0.17.1 ] || { echo "ERROR: zig 0.17.1 needed"; exit 1; }
for f in "$BASE" "$RAW" "$QR" "$SPEAK" "$TLSD" "$OTA" "$STAGE1" \
         "$VOICE/setup_mode.ulaw" "$VOICE/looking_qr.ulaw" "$VOICE/connected.ulaw" \
         "$VOICE/ip_is.ulaw" "$VOICE/dot.ulaw" "$VOICE/d0.ulaw" "$VOICE/d9.ulaw"; do
  [ -f "$f" ] || { echo "ERROR: missing $f"; exit 1; }
done
want=$(sed -n 's/^\([0-9a-f]\{32\}\)  rootfs-vftest.sq$/\1/p' "$SD/vf/out/MD5SUMS")
[ -n "$want" ] && [ "$(md5sum < "$BASE" | cut -d' ' -f1)" = "$want" ] || { echo "ERROR: $BASE md5 mismatch"; exit 1; }
(cd "$ON/out" && sha256sum --quiet -c --ignore-missing SHA256SUMS) || { echo "ERROR: webapp/on_camera/out SHA256SUMS mismatch"; exit 1; }

mkdir -p "$OUT"
W=$(mktemp -d "$HOME/.cache/vfrawweb.XXXXXX")
trap 'rm -rf "$W"' EXIT
arm() { "$Z" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -Wall -Wextra -Werror "$@"; }

echo "== 1. Build combined onvifd (v0.8 + onvifd-vf-health.diff + onvifd-nonvendor-api.diff + index/setup v0.10)"
tree() { mkdir -p "$W/$1/sdimage"; cp -r "$SD/onvif" "$W/$1/sdimage/onvif"; rm -rf "$W/$1/sdimage/onvif/build"; }
ap() { (cd "$W/$1" && patch -p1 --fuzz=0 --dry-run < "$2" > "$W/p.log" 2>&1 && patch -p1 --fuzz=0 < "$2" > "$W/p.log" 2>&1) || { cat "$W/p.log"; exit 1; }; }
D1=$ON/onvifd-nonvendor-api.diff
D2=$SD/vf/onvifd/onvifd-vf-health.diff
tree a; ap a "$D1"; ap a "$D2"
tree b; ap b "$D2"; ap b "$D1"
cmp "$W/a/sdimage/onvif/onvifd.c" "$W/b/sdimage/onvif/onvifd.c"
bash "$ON/gen_vf_rules.sh" h > "$W/vf_rules.h"
cmp "$W/vf_rules.h" "$W/a/sdimage/onvif/vf_rules.h" || { echo "ERROR: vf_rules.h out of date"; exit 1; }
cp "$ON/index_v09.html" "$W/a/sdimage/onvif/web/index.html"
cp "$ON/setup_v09.html" "$W/a/sdimage/onvif/web/setup.html"
(cd "$W/a/sdimage/onvif" && python3 -I web/embed.py > /dev/null &&
 arm -o "$W/onvifd" onvifd.c cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c)
echo "   onvifd: $(stat -c %s "$W/onvifd") bytes"

echo "== 2. Verify all static ARMv7 binaries (0 eventfd/timerfd)"
arm -s -I"$SD/onvif" "$ON/cctv_mediad.c" "$SD/onvif/cctv_crypto.c" -lm -o "$W/cctv-mediad"
cmp "$W/cctv-mediad" "$ON/out/cctv-mediad"
for b in "$W/onvifd" "$W/cctv-mediad" "$TLSD" "$RAW" "$QR" "$SPEAK" "$OTA"; do
  file "$b" | grep -q "ARM.*statically linked" || { echo "ERROR: $b not static ARM"; exit 1; }
  if strings "$b" | grep -Eq '^(eventfd2?|timerfd_create)$'; then echo "ERROR: eventfd/timerfd in $b"; exit 1; fi
  echo "   $(basename "$b"): $(stat -c %s "$b") bytes"
done

once() {
  local R=$W/r$1
  unsquashfs -q -no-xattrs -d "$R" "$BASE" > /dev/null
  [ "$(sha256sum < "$R/usr/sbin/onvifd" | cut -d' ' -f1)" = "$ONVIFD_V08" ] || { echo "ERROR: base onvifd is not v0.8"; exit 1; }
  install -m 755 "$W/onvifd" "$R/usr/sbin/onvifd"
  install -m 755 "$W/cctv-mediad" "$R/usr/sbin/cctv-mediad"
  install -m 755 "$TLSD" "$R/usr/sbin/cctv-tlsd"
  install -m 755 "$OTA" "$R/usr/sbin/cctv-ota"
  install -m 755 "$RAW" "$R/usr/libexec/cctv/cam-rawcap"
  tr -d '\r' < "$REPO/webapp/raw_isp/cam/rawisp-ctl" > "$R/usr/libexec/cctv/rawisp-ctl"; chmod 755 "$R/usr/libexec/cctv/rawisp-ctl"
  install -m 755 "$QR" "$R/usr/libexec/cctv/vf-qrsetup"
  install -m 755 "$SPEAK" "$R/usr/libexec/cctv/cctv-speak"
  mkdir -p "$R/usr/share/cctv/voice"
  for vf in setup_mode looking_qr connected ip_is dot d0 d1 d2 d3 d4 d5 d6 d7 d8 d9; do
    install -m 644 "$VOICE/${vf}.ulaw" "$R/usr/share/cctv/voice/${vf}.ulaw"
  done
  tr -d '\r' < "$ON/openapi.json" > "$R/usr/share/cctv/openapi.json"; chmod 644 "$R/usr/share/cctv/openapi.json"
  tr -d '\r' < "$ON/docs_v010.html" > "$R/usr/share/cctv/docs.html"; chmod 644 "$R/usr/share/cctv/docs.html"
  python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); assert s.get("openapi")=="3.0.3" and len(s.get("paths",{}))>=25' "$R/usr/share/cctv/openapi.json"
  tr -d '\r' < "$SD/overlay/etc/init.d/S99network" > "$R/etc/init.d/S99network"; chmod 755 "$R/etc/init.d/S99network"
  tr -d '\r' < "$SD/overlay/etc/udhcpc-lan.script" > "$R/etc/udhcpc-lan.script"; chmod 755 "$R/etc/udhcpc-lan.script"
  tr -d '\r' < "$ON/S99mediad" > "$R/etc/init.d/S99mediad"; chmod 755 "$R/etc/init.d/S99mediad"
  tr -d '\r' < "$REPO/webapp/tlsd/S99tlsd" > "$R/etc/init.d/S99tlsd"; chmod 755 "$R/etc/init.d/S99tlsd"
  tr -d '\r' < "$REPO/webapp/qr_setup/S98qrsetup" > "$R/etc/init.d/S98qrsetup"; chmod 755 "$R/etc/init.d/S98qrsetup"
  tr -d '\r' < "$REPO/webapp/ab_ota/S99ab-commit" > "$R/etc/init.d/S99ab-commit"; chmod 755 "$R/etc/init.d/S99ab-commit"
  mkdir -p "$R/mnt/stage1"

  # Guard S81mount_fs so mtdblock4 is NOT mounted at /mnt/app when booted in A/B layout (mtd4 = slot_a)
  sed -i 's|plain app /dev/mtdblock4 /mnt/app|grep -q "\"app\"" /proc/mtd 2>/dev/null \&\& plain app /dev/mtdblock4 /mnt/app|' "$R/etc/init.d/S81mount_fs"

  printf 'cctv-sd v0.10 RAM-TEST (vf-capture + web v0.10 + HTTPS :443 + QR voice setup + Swagger + A/B OTA + cam-rawcap; base %s)\n' \
    "$(sha256sum < "$BASE" | cut -c1-12)" > "$R/etc/sd-image-version"
  printf 'v0.10\n' > "$R/etc/cctv-fw-ver"; chmod 644 "$R/etc/cctv-fw-ver"

  for s in S81mount_fs S98qrsetup S99network S99mediad S99tlsd S99ab-commit; do
    qemu-arm-static "$R/bin/busybox" sh -n "$R/etc/init.d/$s"
  done
  qemu-arm-static "$R/bin/busybox" sh -n "$R/usr/libexec/cctv/rawisp-ctl"
  grep -q ' -u 65534' "$R/etc/init.d/S99mediad" || { echo "ERROR: S99mediad missing -u 65534"; exit 1; }
  grep -q -- '--uid 65534' "$R/etc/init.d/S99tlsd" || { echo "ERROR: S99tlsd missing --uid 65534"; exit 1; }
  if ls "$R/etc/init.d/" | grep -qi rawcap; then echo "ERROR: cam-rawcap must never auto-start"; exit 1; fi
  [ -z "$(find "$R" -perm /6000 -type f)" ] || { echo "ERROR: setuid binary found"; exit 1; }
  find "$R" -type d -perm /022 -exec chmod go-w {} +
  env -u SOURCE_DATE_EPOCH mksquashfs "$R" "$2" -comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress \
    -mkfs-time $TIME -all-time $TIME > /dev/null
}

echo "== 3. Build reproducible rootfs-vfrawweb.sq (built twice, byte-compared)"
once 1 "$W/1.sq"
once 2 "$W/2.sq"
cmp "$W/1.sq" "$W/2.sq" || { echo "ERROR: not reproducible"; exit 1; }

size=$(stat -c %s "$W/1.sq")
[ "$size" -le $MAX ] || { echo "ERROR: $size bytes exceeds 2 MiB RAM-test initrd limit"; exit 1; }
cp "$W/1.sq" "$OUT/rootfs-vfrawweb.sq"
cp "$W/1.sq" "$OUT/rootfs-slot-v010.sq"
cp "$STAGE1" "$OUT/stage1-ab.sq"
cp "$BASE" "$OUT/rootfs-vftest.sq"
(cd "$OUT" && md5sum rootfs-vfrawweb.sq rootfs-slot-v010.sq stage1-ab.sq rootfs-vftest.sq > MD5SUMS &&
 sha256sum rootfs-vfrawweb.sq rootfs-slot-v010.sq stage1-ab.sq rootfs-vftest.sq > SHA256SUMS && cat MD5SUMS)
echo "== SUCCESS: $OUT/rootfs-vfrawweb.sq: $size bytes ($(( (MAX - size) / 1024 )) KiB free in 2 MiB RAM window; $(( (3473408 - size) / 1024 )) KiB free in 3,392 KiB A/B slot!)."
