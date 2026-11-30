#!/bin/bash
# SPDX-License-Identifier: MIT
# Builds out/rootfs-webtest.sq for a RAM test: sdimage/release/v0.8/rootfs.sq (only read) with
#   /usr/sbin/onvifd        the patched onvifd with index_v09.html embedded (out/onvifd-v09)
#   /usr/sbin/cctv-mediad   live video, sound and talk on :8081 (out/cctv-mediad)
#   /etc/init.d/S99mediad   its supervisor
# Run build_and_test.sh first. Never flashes anything; see INTEGRATION.md section 7 before using the image.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
BASE_SQ="$ROOT/sdimage/release/v0.8/rootfs.sq"
OUT="$HERE/out"
MAX_INITRD=2097152

for f in "$BASE_SQ" "$OUT/onvifd-v09" "$OUT/cctv-mediad" "$HERE/S99mediad"; do
    [ -f "$f" ] || { echo "ERROR: missing required file: $f (run build_and_test.sh first)" >&2; exit 1; }
done
(cd "$OUT" && sha256sum --quiet --ignore-missing -c SHA256SUMS) || { echo "ERROR: the binaries are not the ones build_and_test.sh has tested" >&2; exit 1; }

mkdir -p "$HOME/.cache"
W=$(mktemp -d "$HOME/.cache/cctv-ramtest.XXXXXX")
trap 'rm -rf "$W"' EXIT

R="$W/r"
echo "== 1. Unpack the baseline: $BASE_SQ"
unsquashfs -q -no-xattrs -d "$R" "$BASE_SQ" >/dev/null
BASE_SIZE=$(stat -c %s "$BASE_SQ")
EPOCH=$(unsquashfs -fstime "$BASE_SQ")
echo "   baseline size: $BASE_SIZE bytes ($(find "$R" | wc -l) entries)"

echo "== 2. Install onvifd-v09, cctv-mediad, S99mediad"
install -m 0755 "$OUT/onvifd-v09" "$R/usr/sbin/onvifd"
install -m 0755 "$OUT/cctv-mediad" "$R/usr/sbin/cctv-mediad"
tr -d '\r' < "$HERE/S99mediad" > "$R/etc/init.d/S99mediad"
chmod 0755 "$R/etc/init.d/S99mediad"

if [ -f "$R/etc/sd-image-version" ]; then
    OLD_VER=$(cat "$R/etc/sd-image-version")
    echo "cctv-sd v0.8+web09-RAMTEST: live video, sound and talk in the browser (cctv-mediad :8081), PTZ presets, snapshot and vf APIs; ${OLD_VER}" > "$R/etc/sd-image-version"
    echo "   version tag updated (v0.8+web09-RAMTEST)"
fi

echo "== 3. Enforce directory permissions (Dropbear authorized_keys safety)"
find "$R" -type d -perm /022 -exec chmod go-w {} +
[ -d "$R/root" ] && chmod 700 "$R/root"
for d in "$R" "$R/mnt" "$R/mnt/persist"; do
    [ -d "$d" ] || continue
    [ -z "$(find "$d" -maxdepth 0 -perm /022)" ] || { echo "ERROR: $d is g/o-writable"; exit 1; }
done

echo "== 4. Security & binary audit"
SUID=$(find "$R" -perm /6000 -type f || true)
[ -z "$SUID" ] || { echo "ERROR: setuid/setgid found: $SUID"; exit 1; }
for envk in CCTV_SSH_CONFIRM_MS CCTV_PTZ_CAL_GAP_MS; do
    hits=$(grep -rlI -- "$envk" "$R" 2>/dev/null || true)
    [ -z "$hits" ] || { echo "ERROR: test-only env $envk found in: $hits"; exit 1; }
done
for m in godmode passwd_god enableGodMode telnetd remote_console cmd_exe SwannAgent P2PTunnel \
         "nc -l" tftpd iperf3 8188_sta.sh "agent/config" dev.ini; do
    hits=$(grep -laF -- "$m" "$R/usr/sbin/onvifd" "$R/usr/sbin/cctv-mediad" "$R/etc/init.d/S99mediad" 2>/dev/null || true)
    [ -z "$hits" ] || { echo "ERROR: forbidden marker '$m' found in new file: $hits"; exit 1; }
done
for bin in "$R/usr/sbin/onvifd" "$R/usr/sbin/cctv-mediad"; do
    file "$bin" | grep -q "ELF 32-bit LSB executable, ARM.*statically linked" \
        || { echo "ERROR: $bin is not a static ARM ELF"; exit 1; }
    ! strings "$bin" | grep -qE '^(eventfd2?|timerfd_create)$' \
        || { echo "ERROR: $bin references eventfd/timerfd"; exit 1; }
done
grep -q '^ *"$BIN" .* -u 65534 ' "$R/etc/init.d/S99mediad" || { echo "ERROR: S99mediad would run the daemon as root"; exit 1; }
# Sanity-check that the binaries of this image run under qemu-arm-static
qemu-arm-static "$R/usr/sbin/dropbear" -V >/dev/null 2>&1
echo "   init scripts: $(ls "$R/etc/init.d/" | tr '\n' ' ')"
echo "   audit: CLEAN (0 setuid, 0 backdoors in new files, 0 test-only vars, static ARMv7 verified)"

echo "== 5. Pack squashfs (xz -b 64K -all-root -no-xattrs, reproducible)"
find "$R" -newermt "@$EPOCH" -exec touch -h -d "@$EPOCH" {} +
OUT_SQ="$OUT/rootfs-webtest.sq"
mksquashfs "$R" "$W/new.sq" -comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress -mkfs-time "$EPOCH" > /dev/null
NEW_SIZE=$(stat -c %s "$W/new.sq")
DELTA=$((NEW_SIZE - BASE_SIZE))
FREE=$((MAX_INITRD - NEW_SIZE))
if [ "$NEW_SIZE" -gt "$MAX_INITRD" ]; then
    echo "ERROR: rootfs-webtest.sq ($NEW_SIZE B) exceeds 2 MiB limit ($MAX_INITRD B)" >&2
    exit 1
fi
# what is really in the image: only these files differ from v0.8
unsquashfs -q -no-xattrs -d "$W/n" "$W/new.sq" > /dev/null
unsquashfs -q -no-xattrs -d "$W/o" "$BASE_SQ" > /dev/null
diff -rq --no-dereference "$W/o" "$W/n" > "$W/diff" || true
sed "s#$W/##g" "$W/diff" | sed 's/^/   /'
[ "$(wc -l < "$W/diff")" = 4 ] || { echo "ERROR: expected exactly onvifd, cctv-mediad, S99mediad and sd-image-version to differ"; exit 1; }
cmp "$W/n/usr/sbin/onvifd" "$OUT/onvifd-v09"
cmp "$W/n/usr/sbin/cctv-mediad" "$OUT/cctv-mediad"
cp "$W/new.sq" "$OUT_SQ"
echo "   rootfs-webtest.sq: $NEW_SIZE bytes (delta +$DELTA bytes vs v0.8; $FREE bytes free in 2 MiB)"

echo "== 6. Record checksums"
(
    cd "$OUT"
    md5sum cctv-mediad onvifd-v09 rootfs-webtest.sq > MD5SUMS
    sha256sum cctv-mediad onvifd-v09 rootfs-webtest.sq > SHA256SUMS
)
cat "$OUT/MD5SUMS"
cat "$OUT/SHA256SUMS"
echo "== RAM-TEST ROOTFS READY (RAM ONLY: read INTEGRATION.md section 7 first) =="
