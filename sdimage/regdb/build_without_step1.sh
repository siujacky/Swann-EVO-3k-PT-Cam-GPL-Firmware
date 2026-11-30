#!/bin/bash
# Build the rootfs WITHOUT this component's step-1 changes: what build.sh made before them, with
# every other component's current files. For a hotfix build while the RAM test of the step-1
# changes is still pending (regdb/RAM-TEST-PENDING), in WSL:
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/regdb/build_without_step1.sh [OUT_DIR]
# OUT_DIR (default ~/cctv-sdimage-nostep1/out) gets zImage, rootfs.sq and SHA256SUMS, like
# sdimage/out. Nothing in the live tree changes, and neither sdimage/out nor ~/cctv-sdimage is
# touched: a shadow copy of the inputs (build.sh, overlay/, links to busybox, logo, onvif,
# dropbear and - since the v0.8 integration - kmod, wpa, libs, tools-c, enable_sensor) gets the
# "full rollback" of INTEGRATION.md section 3 - owned-files-applied.diff reversed, the 7 new
# overlay files removed - and its own build.sh builds it, with HOME and WORK in a scratch folder.
# The other components' changes stay (their build.sh blocks, kmod's and enable_sensor's lines in
# S97media). tests/rollback/run.sh checks the result ("helper").
set -euo pipefail
LIVE=/mnt/c/cctv-1/sdimage
DIFF=$LIVE/regdb/owned-files-applied.diff
DEST=${1:-$HOME/cctv-sdimage-nostep1/out}
case "$DEST" in /?*) ;; *) echo "ERROR: OUT_DIR must be an absolute path"; exit 1 ;; esac
case "$DEST" in "$LIVE"/out|"$LIVE"/out/|"$HOME"/cctv-sdimage|"$HOME"/cctv-sdimage/*)
    echo "ERROR: OUT_DIR must not be sdimage/out or ~/cctv-sdimage (the live build's folders)"; exit 1 ;; esac
W=$(mktemp -d "$HOME/s12-nostep1.XXXXXX")
trap 'rm -rf "$W"' EXIT
S=$W/tree/sdimage
mkdir -p "$S" "$W/home"
sed 's/\r$//' "$LIVE/build.sh" > "$S/build.sh"
cp -r "$LIVE/overlay" "$S/overlay"
for d in busybox logo onvif dropbear kmod wpa libs tools-c enable_sensor; do ln -s "$LIVE/$d" "$S/$d"; done
echo "== full rollback of the rootfs step-1 changes (shadow copy in $W)"
( cd "$W/tree" && patch -s -R -p1 < "$DIFF" ) || { echo "ERROR: $DIFF does not reverse-apply (the owned files changed since)"; exit 1; }
rm -f "$S"/overlay/etc/init.d/{S00devs,S01udev,S04gpio} "$S"/overlay/etc/{hostname,hosts,group,mdev.conf}
grep -q '^HERE=/mnt/c/cctv-1/sdimage$' "$S/build.sh" || { echo "ERROR: unexpected HERE line in build.sh"; exit 1; }
sed -i "s#^HERE=/mnt/c/cctv-1/sdimage\$#HERE=$S#" "$S/build.sh"
echo "== build"
HOME="$W/home" OUT="$S/out" WORK="$W/work" bash "$S/build.sh"
mkdir -p "$DEST"
# the rolled-back build.sh writes to its own $HERE/out
cp "$S/out/zImage" "$S/out/rootfs.sq" "$S/out/SHA256SUMS" "$DEST/"
echo "== done: $DEST (without the rootfs step-1 changes)"
( cd "$DEST" && sha256sum -c --quiet SHA256SUMS && cat SHA256SUMS )
