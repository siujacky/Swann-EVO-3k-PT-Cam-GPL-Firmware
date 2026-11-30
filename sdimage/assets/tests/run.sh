#!/bin/bash
# All offline tests of the "parts" component (app.sq, data.sq, RAM-test rootfs, S81mount_fs,
# S98tuning). Run in WSL; no root needed, nothing outside a temporary directory in $HOME changes:
#   bash /mnt/c/cctv-1/sdimage/assets/tests/run.sh [<parts dir> [<base rootfs.sq>]]
#   parts dir: build_parts.sh output to test (default: build it now into a temporary OUT/WORK,
#              twice - the second time with an overlay whose S97media comments name a module and a
#              program the images lack - and check that both builds are byte-identical)
#   base rootfs: the rootfs flashed on the camera (default sdimage/release/v0.7/rootfs.sq)
# Every step's whole output is printed (tee it into a log: build/tests.log).
# Needs: unsquashfs/mksquashfs, python3, qemu-arm-static, unshare (user namespaces), strings, patch,
#        libfreetype.so.6 (font test).
set -u
here=$(cd "$(dirname "$0")" && pwd)
A=$(cd "$here/.." && pwd)
SD=$(cd "$A/.." && pwd)
DUMP=/mnt/c/cctv-1/dump/sd
PARTS=${1:-}
BASE=${2:-$SD/release/v0.7/rootfs.sq}
T=$(mktemp -d "$HOME/partstests.XXXXXX"); trap 'chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"' EXIT
pass=0 fail=0
step() {   # <name> <command...>
  local name=$1; shift
  echo "== $name"
  if "$@" > "$T/step.log" 2>&1; then
    sed 's/^/   /' "$T/step.log" | grep -vE '^   *$'; echo "   -> PASS"; pass=$((pass + 1))
  else
    sed 's/^/   /' "$T/step.log"; echo "   -> FAIL"; fail=$((fail + 1))
  fi
}

syntax() {
  for f in "$SD/build_parts.sh" "$A/make_test_rootfs.sh" "$A/fetch_font.sh" "$here"/*.sh; do
    bash -n "$f" || return 1; echo "bash -n ${f#$SD/}: ok"
  done
  for f in S81mount_fs S98tuning; do          # the camera's shell: the ARM BusyBox ash
    sed 's/\r$//' "$SD/overlay/etc/init.d/$f" > "$T/$f"
    qemu-arm-static "$SD/busybox/busybox" sh -n "$T/$f" || return 1; echo "busybox sh -n overlay/etc/init.d/$f: ok"
  done
  for f in "$A/make_siren.py" "$A/app_font_sim.py" "$A/init_refs.py" "$here"/*.py; do
    python3 -I -c 'import ast,sys; ast.parse(open(sys.argv[1]).read())' "$f" || return 1
  done
  echo "python syntax: ok"
}

build_twice() {
  OUT=$T/parts WORK=$T/work1 bash "$SD/build_parts.sh" || return 1
  # an overlay copy whose S97media comments name a module and a program the images do not have:
  # comments must not count (the build must pass and give the same bytes)
  mkdir -p "$T/ovc/etc"; cp -a "$SD/overlay/etc/init.d" "$T/ovc/etc/"
  sed -i '1a #  - xm_bogus: named in a comment only; so is cd /mnt/app \&\& ./no_such_tool' "$T/ovc/etc/init.d/S97media"
  grep -q '^#  - xm_bogus: named in a comment only' "$T/ovc/etc/init.d/S97media" || { echo "fixture: comment not added"; return 1; }
  OUT=$T/parts2 WORK=$T/work2 OVERLAY=$T/ovc bash "$SD/build_parts.sh" > "$T/build2.log" 2>&1 \
    || { cat "$T/build2.log"; echo "the build with comments naming xm_bogus / no_such_tool FAILED"; return 1; }
  for f in app.sq data.sq MANIFEST.app MANIFEST.data; do
    cmp "$T/parts/$f" "$T/parts2/$f" || { echo "NOT reproducible: $f"; return 1; }
  done
  echo "second build (other WORK dir; overlay with comments naming xm_bogus.ko and /mnt/app/no_such_tool):"
  echo "   accepted, and app.sq, data.sq and manifests byte-identical"
  rm -rf "$T/parts2" "$T/work1" "$T/work2" "$T/ovc"
}

stock_files() {   # the stock font and siren, read from the stock data image
  unsquashfs -q -no-xattrs -d "$T/stock" "$DUMP/data.bin" "Perfect DOS VGA 437.ttf" siren_sw.pcm >/dev/null
}

test_rootfs() {
  bash "$A/make_test_rootfs.sh" "$BASE" "$PARTS" "$T/rootfs-partstest.sq"
}

diffs() {   # the integration diffs still fit the files they are for
  local W=$T/diffs; mkdir -p "$W"
  for f in build_parts.sh overlay/etc/init.d/S81mount_fs overlay/etc/init.d/S98tuning; do
    patch -R --dry-run -F0 -o /dev/null "$SD/$f" < "$A/diffs/${f##*/}.diff" > "$W/p.log" 2>&1 \
      && ! grep -qiE 'offset|fuzz' "$W/p.log" \
      || { cat "$W/p.log"; echo "assets/diffs/${f##*/}.diff is not exactly the change of the current $f"; return 1; }
    echo "assets/diffs/${f##*/}.diff: the current $f (reverse-applies exactly: no fuzz, no offset)"
  done
  cp /mnt/c/cctv-1/README.md "$W/README.md"
  local OURS=$A/diffs/README.md.diff
  if patch -R -f --dry-run -o /dev/null "$W/README.md" < "$OURS" > "$W/p.log" 2>&1; then
    # integrated (v0.8): README.md carries it already, together with the other components' README
    # changes, so there is no order left to check
    echo "assets/diffs/README.md.diff: already in README.md (it reverse-applies$(grep -qiE 'offset|fuzz' "$W/p.log" && echo ', moved by the other README changes'))"
  else
  patch -s -o "$W/README.ours" "$W/README.md" < "$OURS" || { echo "README.md.diff does not apply"; return 1; }
  echo "assets/diffs/README.md.diff: applies to the current README.md"
  # the other components' README diffs: ours must apply before and after each of them
  for o in "$SD/regdb/README-optional.diff" "$SD/onvif/ptz/diffs/README.md.diff"; do
    [ -f "$o" ] || continue
    if ! patch -s -o "$W/README.other" "$W/README.md" < "$o" > /dev/null 2>&1; then
      echo "(${o#$SD/} does not apply to the current README.md: order not checked)"; continue
    fi
    patch -s -o "$W/README.x" "$W/README.other" < "$OURS" > "$W/p.log" 2>&1 \
      || { cat "$W/p.log"; echo "README.md.diff conflicts when applied after ${o#$SD/}"; return 1; }
    patch -s -o "$W/README.y" "$W/README.ours" < "$o" > "$W/p.log" 2>&1 \
      || { cat "$W/p.log"; echo "${o#$SD/} conflicts when applied after README.md.diff"; return 1; }
    cmp -s "$W/README.x" "$W/README.y" || { echo "README.md.diff + ${o#$SD/}: the two orders give different files"; return 1; }
    echo "assets/diffs/README.md.diff and ${o#$SD/}: apply in either order, same result"
  done
  fi
  local C=$SD/enable_sensor/integration/C-build_parts.sh.diff
  if [ -f "$C" ]; then
    if patch -R -f -s --dry-run -F0 -o /dev/null "$SD/build_parts.sh" < "$C" > /dev/null 2>&1; then
      echo "enable_sensor/integration/C-build_parts.sh.diff: applied in build_parts.sh (it reverse-applies exactly)"
    else
      patch -s --dry-run -o /dev/null "$SD/build_parts.sh" < "$C" || { echo "enable_sensor's diff C no longer applies to build_parts.sh"; return 1; }
      echo "enable_sensor/integration/C-build_parts.sh.diff: still applies to build_parts.sh"
    fi
  fi
  echo "assets/diffs/sd_boot.py.optional.diff (applied to a temporary copy; sd_boot.py is never run):"
  python3 -I "$here/sdboot_diff_check.py" /mnt/c/cctv-1/tools/sd_boot.py "$A/diffs/sd_boot.py.optional.diff" \
      "$BASE" -- "$PARTS/app.sq" "$PARTS/data.sq" "$A/font/Px437_IBM_VGA_9x16.ttf" || return 1
}

step "script syntax" syntax
step "pinned font files (fetch_font.sh check)" bash "$A/fetch_font.sh" check
if [ -z "$PARTS" ]; then
  step "build_parts.sh, twice (reproducible; comments do not count)" build_twice
  PARTS=$T/parts
fi
step "integration diffs fit the current files" diffs
step "build_parts.sh guards and cross-checks (build_checks.sh: WORK, overlay uses, OURS_APP)" bash "$here/build_checks.sh"
step "partition contents (check_parts.py, with injected defects)" python3 -I "$here/check_parts.py" "$PARTS" "$DUMP" "$SD"
stock_files
step "OSD font in the app's renderer (font_test.py, with broken fonts)" \
     python3 -I "$here/font_test.py" "$T/stock/Perfect DOS VGA 437.ttf" "$A/font/Px437_IBM_VGA_9x16.ttf"
unsquashfs -q -no-xattrs -d "$T/new" "$PARTS/data.sq" siren_sw.pcm >/dev/null
step "siren format and level (siren_test.py, with broken sirens)" \
     python3 -I "$here/siren_test.py" "$T/new/siren_sw.pcm" "$T/stock/siren_sw.pcm" "$A/make_siren.py"
step "RAM-test rootfs of the flashed rootfs (make_test_rootfs.sh)" test_rootfs
step "make_test_rootfs.sh: base kept, overlay not mixed in, refusals (test_rootfs_check.sh, with mutants)" \
     bash "$here/test_rootfs_check.sh" "$PARTS" "$BASE"
step "S81mount_fs / S98tuning at boot (test_mount.sh, qemu + namespaces, with broken scripts)" \
     bash "$here/test_mount.sh" "$PARTS" "$T/rootfs-partstest.sq" "$BASE"
echo "== parts tests: $pass passed, $fail failed"
[ "$fail" = 0 ]
