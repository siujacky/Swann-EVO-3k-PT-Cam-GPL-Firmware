#!/bin/bash
# Refresh the ready-made artifacts in sdimage/assets/build (run in WSL):
#   bash /mnt/c/cctv-1/sdimage/assets/make_build.sh [<base rootfs.sq>]
#   base default /mnt/c/cctv-1/sdimage/release/v0.7/rootfs.sq: the rootfs flashed on the camera now
#   (= sdimage/out/rootfs.sq of v0.7); pass the new production rootfs to test under that one instead.
# Steps: build_parts.sh into a temporary OUT/WORK (sdimage/out is never touched), make_test_rootfs.sh
# of the base, then into assets/build: app.sq, data.sq, MANIFEST.app, MANIFEST.data,
# rootfs-partstest.sq, SHA256SUMS, MD5SUMS, build_parts.log, make_test_rootfs.log (temporary paths
# written as <OUT>/<WORK>, the home directory as ~) and tests.log (tests/run.sh on the result).
set -euo pipefail
HERE=/mnt/c/cctv-1/sdimage
B=$HERE/assets/build
BASE=${1:-$HERE/release/v0.7/rootfs.sq}
T=$(mktemp -d "$HOME/partsmake.XXXXXX"); trap 'chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"' EXIT
clean() { sed "s#$T/out#<OUT>#g; s#$T/work#<WORK>#g; s#$HOME#~#g"; }
mkdir -p "$B"
OUT=$T/out WORK=$T/work bash "$HERE/build_parts.sh" > "$T/build_parts.log" 2>&1 || { clean < "$T/build_parts.log"; exit 1; }
bash "$HERE/assets/make_test_rootfs.sh" "$BASE" "$T/out" "$T/out/rootfs-partstest.sq" > "$T/make_test_rootfs.log" 2>&1 \
    || { clean < "$T/make_test_rootfs.log"; exit 1; }
for f in app.sq data.sq MANIFEST.app MANIFEST.data rootfs-partstest.sq; do cp "$T/out/$f" "$B/$f"; done
for l in build_parts make_test_rootfs; do clean < "$T/$l.log" > "$B/$l.log"; done
( cd "$B" && sha256sum app.sq data.sq rootfs-partstest.sq MANIFEST.app MANIFEST.data > SHA256SUMS \
          && md5sum app.sq data.sq rootfs-partstest.sq > MD5SUMS && cat SHA256SUMS MD5SUMS )
echo "== tests (tests/run.sh, the images built anew twice) -> $B/tests.log"
rc=0; bash "$HERE/assets/tests/run.sh" "" "$BASE" > "$T/tests.log" 2>&1 || rc=$?
clean < "$T/tests.log" > "$B/tests.log"; tail -n 1 "$B/tests.log"
exit $rc
