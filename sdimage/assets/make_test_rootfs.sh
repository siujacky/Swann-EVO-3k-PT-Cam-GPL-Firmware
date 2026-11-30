#!/bin/bash
# Build the parts RAM-test rootfs (run in WSL):
#   bash /mnt/c/cctv-1/sdimage/assets/make_test_rootfs.sh <base rootfs.sq> <parts dir> [<out.sq>]
#   base   (required) the rootfs the new app/data images are to run under:
#          - the rootfs flashed on the camera now (e.g. sdimage/release/v0.7/rootfs.sq): tests the new
#            images before they are flashed under it (flash order "data/app first"), or
#          - the new production rootfs that build.sh made from the overlay of the same integration
#            state: tests them with the rootfs that will be flashed next.
#          The test rootfs is that base unchanged, plus /usr/share/cctv-partstest (manifests + new
#          files) and a "PARTS RAM-TEST" /etc/sd-image-version; of the overlay only S81mount_fs is
#          taken, and only over the base's own copy of the known previous version (v0.7) - so no
#          script of another version is mixed with the base's programs (an S98tuning that needs a
#          newer onvifd, an S97media that needs another enable_sensor ...).
#   parts  (required) build_parts.sh output: app.sq, data.sq, MANIFEST.app, MANIFEST.data
#   out    default <parts dir>/rootfs-partstest.sq
#   OVERLAY=<dir> where S81mount_fs comes from (default sdimage/overlay; the tests use copies)
# Checks: the manifests describe the images exactly; the base's init scripts find everything they
# use from /mnt/app and /mnt/data in the new images (assets/init_refs.py) - e.g. a base whose
# S97media runs /mnt/app/enable_sensor cannot test an app.sq without it (and must not get it
# flashed under it); the result fits the 2 MiB initrd window.
# The camera's kernel has no loop driver, so new app.sq / data.sq images cannot be mounted from the
# SD card for a RAM test. In this rootfs S81mount_fs shows /mnt/app and /mnt/data as read-only
# views equal to the new images, when booted with the serial console (sd_boot.py testboot). Boot it
# from RAM only; flashed by mistake it boots like its base (no console: no views) - flash the
# production rootfs instead.
set -euo pipefail
HERE=/mnt/c/cctv-1/sdimage
A=$HERE/assets
OVERLAY=${OVERLAY-$HERE/overlay}
if [ $# -lt 2 ] || [ $# -gt 3 ]; then
    echo "usage: make_test_rootfs.sh <base rootfs.sq> <parts dir> [<out.sq>]   (no defaults: see the header)" >&2
    exit 2
fi
BASE=$1 PARTS=$2
OUTSQ=${3:-$PARTS/rootfs-partstest.sq}
MAX=$((0x200000))                  # U-Boot's initrd window (bootarg_initrd_size)
TIME=${SOURCE_DATE_EPOCH:-1795824000}
# S81mount_fs of cctv-sd v0.7 (plain mounts only): the one version the overlay's may replace
S81_V07=ee4ff027ffc121abb4e0c5fbc6c17ba94ca746fc1897ae94749fb04479f08d33
[ -f "$BASE" ] || { echo "ERROR: base rootfs $BASE not found"; exit 1; }
[ -d "$PARTS" ] || { echo "ERROR: parts dir $PARTS not found"; exit 1; }
W=$(mktemp -d "$HOME/partstest.XXXXXX"); trap 'chmod -R u+rwX "$W" 2>/dev/null; rm -rf "$W"' EXIT
R=$W/root
PT=$R/usr/share/cctv-partstest
unsquashfs -q -no-xattrs -d "$R" "$BASE" >/dev/null
[ ! -e "$PT" ] || { echo "ERROR: $BASE is a parts RAM-test rootfs already"; exit 1; }
bsha=$(sha256sum < "$BASE" | cut -d' ' -f1)
bfw=$(grep -a -o -m1 -E 'cctv-sd v[0-9][0-9.]*[a-z0-9-]*' "$R/usr/sbin/onvifd" 2>/dev/null | head -n1 || true)
bver=$(head -n1 "$R/etc/sd-image-version" 2>/dev/null || true)
echo "== base: $BASE"
echo "   $(stat -c %s "$BASE") bytes, sha256 $bsha, md5 $(md5sum < "$BASE" | cut -d' ' -f1)"
echo "   onvifd firmware: ${bfw:-(none found)}; version: ${bver:0:72}"

# S81mount_fs: the views need the overlay's; it replaces only the base's v0.7 copy
sed 's/\r$//' "$OVERLAY/etc/init.d/S81mount_fs" > "$W/S81mount_fs"
grep -q '^PT=/usr/share/cctv-partstest$' "$W/S81mount_fs" || { echo "ERROR: $OVERLAY's S81mount_fs has no test views"; exit 1; }
s81=$(sha256sum < "$R/etc/init.d/S81mount_fs" | cut -d' ' -f1)
if cmp -s "$W/S81mount_fs" "$R/etc/init.d/S81mount_fs"; then
    echo "   = /etc/init.d/S81mount_fs: the base has the overlay's (test views included)"
elif [ "$s81" = "$S81_V07" ]; then
    install -m 755 "$W/S81mount_fs" "$R/etc/init.d/S81mount_fs"
    echo "   ~ /etc/init.d/S81mount_fs: the base's v0.7 copy (plain mounts) -> the overlay's (plain mounts + test views)"
else
    echo "ERROR: the base's S81mount_fs (sha256 $s81) is neither the overlay's nor v0.7's;"
    echo "       rebuild the base with build.sh from the current overlay"; exit 1
fi
# every other file stays the base's own; say which init scripts differ from the overlay
diffs=""
for f in "$R"/etc/init.d/* "$OVERLAY"/etc/init.d/*; do
    n=${f##*/}; case " $diffs " in *" $n "*) continue ;; esac
    [ "$n" = S81mount_fs ] && continue
    if [ ! -f "$R/etc/init.d/$n" ] || [ ! -f "$OVERLAY/etc/init.d/$n" ] \
       || ! sed 's/\r$//' "$OVERLAY/etc/init.d/$n" | cmp -s - "$R/etc/init.d/$n"; then diffs="$diffs $n"; fi
done
if [ -n "$diffs" ]; then
    echo "   NOTE: the base's init scripts differ from $OVERLAY in:$diffs"
    echo "         this test rootfs runs the base's own ones (the new images are tested under that rootfs)"
else
    echo "   the base's init scripts are the overlay's (a production rootfs of this integration state)"
fi

mkdir -p "$PT"
sums=""
for n in app data; do
    m=$PARTS/MANIFEST.$n
    [ -f "$m" ] && [ -f "$PARTS/$n.sq" ] || { echo "ERROR: $PARTS/$n.sq / MANIFEST.$n missing (run build_parts.sh)"; exit 1; }
    unsquashfs -q -no-xattrs -d "$W/$n" "$PARTS/$n.sq" >/dev/null
    # the manifest must describe this image exactly: same entries, types, contents, link targets
    ( cd "$W/$n" && find . -mindepth 1 -printf '%P\n' | LC_ALL=C sort ) > "$W/$n.list"
    cut -d' ' -f6- "$m" | grep -vx '\.' > "$W/$n.mlist"
    diff "$W/$n.list" "$W/$n.mlist" >/dev/null || { echo "ERROR: MANIFEST.$n does not list $n.sq's entries"; exit 1; }
    : > "$W/$n.sha"; nt=0; bytes=0
    while read -r type mode size sha src path; do
        case "$type" in
            d) [ -d "$W/$n/$path" ] && [ ! -L "$W/$n/$path" ] || { echo "ERROR: $path is not a directory"; exit 1; } ;;
            l) [ "$(readlink "$W/$n/$path")" = "$src" ] || { echo "ERROR: link $path"; exit 1; } ;;
            f) [ -f "$W/$n/$path" ] && [ ! -L "$W/$n/$path" ] || { echo "ERROR: $path is not a file"; exit 1; }
               echo "$sha  $W/$n/$path" >> "$W/$n.sha"
               if [ "$src" = test ]; then
                   install -D -m "$mode" "$W/$n/$path" "$PT/$n/$path"
                   nt=$((nt + 1)); bytes=$((bytes + size))
                   echo "   + /usr/share/cctv-partstest/$n/$path ($size bytes)"
               fi ;;
            *) echo "ERROR: bad MANIFEST.$n line"; exit 1 ;;
        esac
    done < "$m"
    sha256sum -c --quiet "$W/$n.sha" || { echo "ERROR: $n.sq content differs from MANIFEST.$n"; exit 1; }
    install -m 644 "$m" "$PT/MANIFEST.$n"
    nf=$(grep -c '^f' "$m")
    echo "   $n: $nf files in the view, $nt carried here ($bytes bytes), the rest from flash"
    printf '[sd] %s: RAM-TEST view of the new image mounted (%s files: %s from the test rootfs, %s from flash, all SHA-256 OK)\n' \
        "$n" "$nf" "$nt" "$((nf - nt))" >> "$W/expect"
    sums="$sums $n.sq $(sha256sum "$PARTS/$n.sq" | cut -c1-12)"
done

echo "== the base's init scripts vs the new images (assets/init_refs.py)"
if ! python3 -I "$A/init_refs.py" "$R/etc/init.d" --app "$PARTS/MANIFEST.app" --data "$PARTS/MANIFEST.data" \
        --label "base init scripts" --quiet; then
    echo "ERROR: the base rootfs uses files the new images do not have (MISSING above): with this rootfs"
    echo "       on the camera these images must not be flashed, and this base cannot RAM-test them."
    echo "       Use a base whose scripts no longer need them (the production rootfs of the same"
    echo "       integration state), and flash that rootfs before these images."
    exit 1
fi

printf 'PARTS RAM-TEST (RAM only, never flash this rootfs; base %s %s;%s) | %s\n' \
    "${bsha:0:12}" "${bfw:-?}" "$sums" "$bver" > "$R/etc/sd-image-version"

echo "== pack"
env -u SOURCE_DATE_EPOCH mksquashfs "$R" "$OUTSQ" -comp xz -b 64K -all-root -noappend -no-xattrs -quiet -no-progress \
    -mkfs-time "$TIME" -all-time "$TIME"
size=$(stat -c %s "$OUTSQ")
echo "   $OUTSQ: $size bytes (base $(stat -c %s "$BASE"), +$((size - $(stat -c %s "$BASE"))); limit $MAX, $(( (MAX - size) / 1024 )) KiB left)"
[ "$size" -le "$MAX" ] || { echo "ERROR: over the 2 MiB initrd window"; exit 1; }
echo "   sha256 $(sha256sum "$OUTSQ" | cut -d' ' -f1)"
echo "   md5    $(md5sum "$OUTSQ" | cut -d' ' -f1)   (sd_boot.py stage --md5)"
echo "== expected on the serial console at boot (sd_boot.py testboot --from-sd):"
echo "   [sd] $(cut -c1-110 "$R/etc/sd-image-version")..."
sed 's/^/   /' "$W/expect"
