#!/bin/bash
# SPDX-License-Identifier: MIT
# Integration check of sdimage/enable_sensor's diffs (integration/*.diff) against the CURRENT tree,
# on private copies only - nothing in the tree is written, sdimage/out is never touched, no camera:
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/enable_sensor/tests/integration_check.sh
#   work dir: $ES_ITEST_DIR (default ~/cctv-es-itest; deleted and re-created). About 45 min.
# Since the v0.8 integration the tree carries B and C: every copy below is made WITHOUT this
# component's edits (copy_tree reverts them and checks the result against BASES.sha256), so the
# checks start from the same base as before the integration.
#  1. the committed diffs are fresh: make_diffs.py on the current tree gives the same files (and
#     the same diff blocks in INTEGRATION.md)
#  2. each applies to a copy of the tree with no fuzz and no offset; A instead of B and after
#     `patch -R` of B; B's build.sh hunk with tools-c's pending build.sh hunk (tools-c/INTEGRATION.md)
#     in both orders: no fuzz (the hunk applied second moves by the other's lines: an offset is fine)
#  3. rootfs: build.sh of an unpatched copy and of a copy with B; the images differ only in
#     S97media and /usr/libexec/cctv/enable_sensor (+ its directories); sizes; S97media parses
#  4. the regdb component's init-script test (its current version): as it is on the current
#     overlay (control) and on the B overlay (fails exactly while B-regdb-initscripts.diff is
#     needed); with that diff on the B, A (S12_MEDIA_NO_ENABLE_SENSOR=1) and current overlays
#  5. parts: build_parts.sh unpatched, with B only (same images), with B + C, and with C on the
#     current overlay (must be refused: its S97media still runs /mnt/app/enable_sensor)
#  6. the assets component's tests: check_parts.py as it is on the B overlay (fails exactly while
#     B-assets-tests.diff is needed); the whole suite in the B state (B parts, the flashed v0.7
#     rootfs as its base) and in the C state (C parts, the B rootfs as "the flashed rootfs"), with
#     the B/C test diffs; make_test_rootfs.sh with the unpatched rootfs + the C parts must refuse
set -uo pipefail
C=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)    # sdimage/enable_sensor
SD=$(dirname "$C")                                      # sdimage
REPO=$(dirname "$SD")
W=${ES_ITEST_DIR:-$HOME/cctv-es-itest}
case "$W" in "$HOME"/?*|/tmp/?*) ;; *) echo "ES_ITEST_DIR must be below \$HOME or /tmp"; exit 2 ;; esac
rm -rf "$W"; mkdir -p "$W"
fail=0
bad() { echo "FAIL: $*"; fail=1; }
ok() { echo "   ok   $*"; }
I=$C/integration

copy_tree() {   # <dir>: a copy of sdimage (without out/ release/) and README.md, WITHOUT this
                # component's edits: the base every diff is made against (BASES.sha256). Before the
                # v0.8 integration that was the tree as it is; since then the tree carries B and C
                # (and the test diffs), which are reverted in the copy, so every check below sees
                # the same starting point as before.
  mkdir -p "$1"
  rsync -a --exclude=/out --exclude=/release "$SD/" "$1/sdimage/"
  cp "$REPO/README.md" "$1/README.md"
  local d
  for d in C-docs C-assets-tests C-build_parts.sh B-assets-tests B-regdb-initscripts B-build.sh B-S97media; do
    [ -f "$I/$d.diff" ] || continue
    if patch -p1 -R -f -s --dry-run --fuzz=0 -d "$1" < "$I/$d.diff" > /dev/null 2>&1; then
      patch -p1 -R -f -s --fuzz=0 --no-backup-if-mismatch -d "$1" < "$I/$d.diff" || { echo "cannot revert $d.diff in the copy"; exit 2; }
    fi
  done
  ( cd "$1" && sha256sum --quiet -c "$I/BASES.sha256" ) || { echo "the copy is not the base of the diffs (BASES.sha256): re-run integration/make_diffs.py"; exit 2; }
  # build.sh has no overlay override: its HERE is pointed at the copy. build_parts.sh stays
  # byte-identical (the assets suite checks its own whole-file diff of it); it is run with OVERLAY=
  # the copy's overlay, and it reads only unchanged inputs from the tree otherwise
  sed -i "s#^HERE=/mnt/c/cctv-1/sdimage\$#HERE=$1/sdimage#" "$1/sdimage/build.sh"
  grep -q "^HERE=$1/sdimage\$" "$1/sdimage/build.sh" || { echo "cannot point build.sh at the copy"; exit 2; }
  grep -q '^OVERLAY=${OVERLAY-$HERE/overlay}$' "$1/sdimage/build_parts.sh" || { echo "build_parts.sh has no OVERLAY= override any more"; exit 2; }
}
apply_strict() {   # <tree> <diff> [offset-ok]: applies exactly (no fuzz; no offset unless allowed)
  local out
  out=$(patch -p1 --fuzz=0 -d "$1" < "$2" 2>&1) || { echo "$out"; return 1; }
  if grep -qiE 'fuzz' <<< "$out"; then echo "$out"; return 1; fi
  if [ "${3:-}" != offset-ok ] && grep -qiE 'offset' <<< "$out"; then echo "$out"; return 1; fi
  grep -oiE 'offset [0-9]+ lines?' <<< "$out" | head -n 1
  return 0
}

echo "== 1. the committed diffs are fresh"
if python3 -I "$I/make_diffs.py" --repo "$REPO" --out "$W/gen" > "$W/gen.log" 2>&1; then
  stale=""
  for f in "$W"/gen/*; do
    ref=$I/${f##*/}; [ "${f##*/}" = INTEGRATION.md ] && ref=$C/INTEGRATION.md
    cmp -s "$f" "$ref" || stale="$stale ${f##*/}"
  done
  [ -f "$W/gen/INTEGRATION.md" ] || stale="$stale INTEGRATION.md(not refreshed)"
  for f in "$I"/*.diff; do [ -f "$W/gen/${f##*/}" ] || stale="$stale ${f##*/}(not needed any more)"; done
  if [ -z "$stale" ]; then ok "make_diffs.py on the current tree gives the committed $(ls "$I"/*.diff | wc -l) diffs, BASES.sha256 and INTEGRATION.md's diff blocks"
  else bad "stale:$stale - re-run integration/make_diffs.py"; fi
else
  bad "make_diffs.py: $(tail -n 4 "$W/gen.log")"
fi
grep -E '^(not needed|   )' "$W/gen.log" | sed 's/^/   /'

echo "== 2. the diffs apply exactly"
T2=$W/apply; copy_tree "$T2/t"
for d in B-S97media B-build.sh B-regdb-initscripts B-assets-tests C-build_parts.sh C-assets-tests C-docs; do
  [ -f "$I/$d.diff" ] || { echo "   (no $d.diff: not needed on this tree)"; continue; }
  if why=$(apply_strict "$T2/t" "$I/$d.diff"); then ok "$d.diff"; else bad "$d.diff: $why"; fi
done
for f in "$I"/*.diff; do
  case "${f##*/}" in A-S97media.diff|B-S97media.diff|B-build.sh.diff|B-regdb-initscripts.diff|B-assets-tests.diff|C-build_parts.sh.diff|C-assets-tests.diff|C-docs.diff) ;;
    *) bad "integration/${f##*/} is not checked here" ;; esac
done
ap() {   # <tree> <diff name...>: apply those of them that exist (missing = not needed on this tree)
  local t=$1 d; shift
  for d in "$@"; do [ -f "$I/$d.diff" ] || continue; apply_strict "$t" "$I/$d.diff" >/dev/null || { bad "$d.diff does not apply to $t"; return 1; }; done
}
copy_tree "$T2/a"
if why=$(apply_strict "$T2/a" "$I/A-S97media.diff"); then ok "A-S97media.diff (instead of B)"; else bad "A-S97media.diff: $why"; fi
# A after B: B's S97media diff reversed restores the base, then A applies
if (cd "$T2/t" && patch -p1 -R --fuzz=0 -s < "$I/B-S97media.diff") && why=$(apply_strict "$T2/t" "$I/A-S97media.diff"); then
  ok "A after B (patch -R B-S97media.diff, then A-S97media.diff)"
else bad "A after B: $why"; fi
# tools-c's pending build.sh hunk (its INTEGRATION.md) touches build.sh near ours: both orders, exactly
python3 -I - "$SD/tools-c/INTEGRATION.md" "$T2/toolsc-build.sh.diff" <<'PY' > "$T2/toolsc.log" 2>&1
import re, sys
t = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"```diff\n(--- a/sdimage/build\.sh\n.*?)```", t, re.S)
if not m:
    sys.exit("no build.sh diff in tools-c/INTEGRATION.md")
open(sys.argv[2], "w").write(m.group(1))
PY
# the base build.sh (a copy of the tree without our edits); since the v0.8 integration it carries
# tools-c's hunk as well: then both orders are checked on it without that hunk
tbase=$T2/tbase-build.sh; cp "$T2/a/sdimage/build.sh" "$tbase"
mkdir -p "$T2/o/sdimage"; cp "$tbase" "$T2/o/sdimage/build.sh"
if [ -s "$T2/toolsc-build.sh.diff" ] && (cd "$T2/o" && patch -p1 -R -f -s --dry-run --fuzz=0 < "$T2/toolsc-build.sh.diff" > /dev/null 2>&1); then
  (cd "$T2/o" && patch -p1 -R -f -s --fuzz=0 --no-backup-if-mismatch < "$T2/toolsc-build.sh.diff") && cp "$T2/o/sdimage/build.sh" "$tbase"
  echo "   (tools-c's build.sh hunk is in the tree: both orders are checked on the base build.sh without it)"
fi
if [ ! -s "$T2/toolsc-build.sh.diff" ]; then
  echo "   (tools-c/INTEGRATION.md has no build.sh diff: $(cat "$T2/toolsc.log"))"
elif ! why=$(apply_strict "$T2/o" "$T2/toolsc-build.sh.diff" offset-ok); then   # (offset: other components' blocks above it)
  echo "   (tools-c's build.sh hunk does not apply exactly to the current build.sh by itself - its owner's to"
  echo "    refresh; ours was not checked against it: $(head -c 160 <<< "$why" | tr '\n' ' '))"
else
  for order in "toolsc ours" "ours toolsc"; do
    rm -rf "$T2/o"; mkdir -p "$T2/o/sdimage"; cp "$tbase" "$T2/o/sdimage/build.sh"; r=ok; offs=""
    for p in $order; do
      d=$I/B-build.sh.diff; [ $p = toolsc ] && d=$T2/toolsc-build.sh.diff
      why=$(apply_strict "$T2/o" "$d" offset-ok) || { r="$p: $why"; break; }
      [ -n "$why" ] && offs="$offs $p: $why;"
    done
    if [ "$r" = ok ] && bash -n "$T2/o/sdimage/build.sh" && grep -q '^echo "== tools (byte-exact copy' "$T2/o/sdimage/build.sh" \
       && grep -q '^echo "== sensor clock/reset helper' "$T2/o/sdimage/build.sh"; then
      ok "with tools-c's pending build.sh hunk, order '$order': both apply without fuzz${offs:+ (${offs% ;})}, both blocks present, bash -n ok"
    else bad "with tools-c's build.sh hunk, order '$order': $r"; fi
  done
fi
rm -rf "$T2/o"

echo "== 3. rootfs: build.sh unpatched vs with B (copies, private OUT/WORK)"
T3=$W/rootfs
for v in base B; do
  copy_tree "$T3/$v"
  [ $v = B ] && { apply_strict "$T3/$v" "$I/B-S97media.diff" >/dev/null && apply_strict "$T3/$v" "$I/B-build.sh.diff" >/dev/null || bad "B does not apply"; }
  if OUT="$T3/out-$v" WORK="$T3/work-$v" bash "$T3/$v/sdimage/build.sh" > "$T3/build-$v.log" 2>&1; then
    ok "$v: $(grep '^== done' "$T3/build-$v.log")"
  else
    bad "build.sh $v failed: $(tail -n 5 "$T3/build-$v.log")"
  fi
  grep -E 'enable_sensor' "$T3/build-$v.log" | sed 's/^/        /'
  rm -rf "$T3/work-$v"
  unsquashfs -q -no-xattrs -d "$T3/img-$v" "$T3/out-$v/rootfs.sq" >/dev/null 2>&1 || bad "unsquashfs $v"
done
if [ -d "$T3/img-B" ] && [ -d "$T3/img-base" ]; then
  d=$(diff -rq --no-dereference "$T3/img-base" "$T3/img-B" 2>&1 | sed "s#$T3/img-##g")
  want="Files base/etc/init.d/S97media and B/etc/init.d/S97media differ
Only in B/usr: libexec"
  if [ "$d" = "$want" ]; then ok "the images differ only in /etc/init.d/S97media and the new /usr/libexec (cctv/enable_sensor)"
  else bad "image differences: $d"; fi
  find "$T3/img-B/usr/libexec" -printf '        %M %u %s %P\n' | sort -k4
  es=$T3/img-B/usr/libexec/cctv/enable_sensor
  want_sha=$(sed -n 's/^sha256: //p' "$C/build-info.txt")
  [ "$(sha256sum < "$es" | cut -d' ' -f1)" = "$want_sha" ] && [ "$(stat -c %a "$es")" = 755 ] \
    && ok "/usr/libexec/cctv/enable_sensor: mode 755, sha256 = build-info.txt" || bad "installed binary: $(stat -c '%a %s' "$es")"
  for dd in usr/libexec usr/libexec/cctv; do [ "$(stat -c %a "$T3/img-B/$dd")" = 755 ] || bad "/$dd mode $(stat -c %a "$T3/img-B/$dd")"; done
  # off the PATH: no PATH the image sets names /usr/libexec
  if grep -rn 'PATH=.*libexec' "$T3/img-B/etc" 2>/dev/null; then bad "a PATH in the image names libexec"; else ok "no PATH in the image's /etc names /usr/libexec"; fi
  qemu-arm-static "$T3/img-B/bin/busybox" sh -n "$T3/img-B/etc/init.d/S97media" && ok "the image's S97media parses (its own BusyBox sh -n)" || bad "S97media sh -n"
  b0=$(stat -c %s "$T3/out-base/rootfs.sq"); b1=$(stat -c %s "$T3/out-B/rootfs.sq")
  ok "rootfs.sq: $b0 -> $b1 bytes ($((b1 - b0)) more; limit 2097152, $((2097152 - b1)) left)"
  ok "S97media: $(stat -c %s "$T3/img-base/etc/init.d/S97media") -> $(stat -c %s "$T3/img-B/etc/init.d/S97media") bytes"
fi

echo "== 4. the regdb init-script test (its current version), as it is and with B-regdb-initscripts.diff"
T4=$W/regdb; mkdir -p "$T4"
# the overlay and the regdb test as they are without this component's edits ("current" = that base:
# the tree itself before the v0.8 integration, a copy with B and the test diff reverted since)
copy_tree "$T4/base"; SDB=$T4/base/sdimage
for v in B A current; do
  O=$T4/ovl-$v; cp -a "$SDB/overlay" "$O"
  case $v in B|A) (cd "$O/etc/init.d" && patch -s --fuzz=0 S97media < "$I/$v-S97media.diff") || bad "$v-S97media.diff" ;; esac
done
# the regdb test with this component's diff, in a copy (its run.sh finds its helpers next to itself)
P=$T4/patched; mkdir -p "$P/sdimage/regdb/tests"; cp -a "$SDB/regdb/tests/initscripts" "$P/sdimage/regdb/tests/"
RD=$I/B-regdb-initscripts.diff
if [ -f "$RD" ]; then
  apply_strict "$P" "$RD" >/dev/null || bad "B-regdb-initscripts.diff does not apply to a copy of the regdb test"
fi
regdb_run() {   # <label> <run.sh> <overlay> <want: pass|fail> [VAR=value]
  local label=$1 rs=$2 O=$3 want=$4 rc res; shift 4
  env "$@" bash "$rs" "$O" > "$T4/$label.log" 2>&1; rc=$?
  res=$(grep -E 'ALL PASSED|FAILURE' "$T4/$label.log" | tail -n 1)
  if { [ $want = pass ] && [ $rc = 0 ]; } || { [ $want = fail ] && [ $rc != 0 ]; }; then
    ok "$label${*:+ ($*)}: $res (want $want)"
  else
    bad "regdb init-script test, $label${*:+ ($*)}: rc=$rc $res (want $want)"
  fi
  grep -E '^FAIL|^PASS: S97media|not applicable' "$T4/$label.log" | head -n 8 | sed 's/^/        /'
}
regdb_run "as-is, current overlay" "$SDB/regdb/tests/initscripts/run.sh" "$T4/ovl-current" pass
if [ -f "$RD" ]; then
  # the diff is only there while the test needs it: without it, the B overlay must fail
  regdb_run "as-is, B overlay" "$SDB/regdb/tests/initscripts/run.sh" "$T4/ovl-B" fail
  RS=$P/sdimage/regdb/tests/initscripts/run.sh; tag="with the diff, "
else
  RS=$SDB/regdb/tests/initscripts/run.sh; tag="as-is (no diff needed), "
fi
regdb_run "${tag}B overlay" "$RS" "$T4/ovl-B" pass
regdb_run "${tag}A overlay" "$RS" "$T4/ovl-A" pass S12_MEDIA_NO_ENABLE_SENSOR=1
if [ -f "$RD" ]; then regdb_run "${tag}current overlay" "$RS" "$T4/ovl-current" pass; fi

echo "== 5. parts: build_parts.sh unpatched, with B only, with B + C, and with C on the current overlay"
T5=$W/parts
copy_tree "$T5/base"
copy_tree "$T5/B";     ap "$T5/B" B-S97media B-build.sh B-regdb-initscripts B-assets-tests
copy_tree "$T5/C";     ap "$T5/C" B-S97media B-build.sh B-regdb-initscripts B-assets-tests C-build_parts.sh C-assets-tests C-docs
copy_tree "$T5/Conly"; ap "$T5/Conly" C-build_parts.sh
for v in base B C Conly; do
  OUT="$T5/out-$v" WORK="$HOME/cctv-es-itest-parts-$v" OVERLAY="$T5/$v/sdimage/overlay" \
    bash "$T5/$v/sdimage/build_parts.sh" > "$T5/$v.log" 2>&1; rc=$?
  rm -rf "$HOME/cctv-es-itest-parts-$v"
  case $v in
    Conly) if [ $rc != 0 ] && grep -q 'MISSING S97media: /mnt/app/enable_sensor' "$T5/$v.log"; then
             ok "C with the current overlay (S97media still runs /mnt/app/enable_sensor): refused by build_parts.sh"
           else bad "C with the current overlay: rc=$rc (want: refused for /mnt/app/enable_sensor)"; tail -n 5 "$T5/$v.log"; fi ;;
    *) if [ $rc = 0 ]; then ok "$v: $(grep -E 'app.sq:' "$T5/$v.log" | sed 's/^ *//')"; else bad "build_parts.sh $v: rc=$rc $(tail -n 5 "$T5/$v.log")"; fi ;;
  esac
done
if [ -f "$T5/out-B/app.sq" ] && [ -f "$T5/out-base/app.sq" ]; then
  same=1; for f in app.sq data.sq MANIFEST.app MANIFEST.data; do cmp -s "$T5/out-base/$f" "$T5/out-B/$f" || same=0; done
  [ $same = 1 ] && ok "B alone does not change the parts (app.sq, data.sq, manifests byte-identical)" || bad "B changes the parts"
fi
if [ -f "$T5/out-C/app.sq" ] && [ -f "$T5/out-base/app.sq" ]; then
  a0=$(stat -c %s "$T5/out-base/app.sq"); a1=$(stat -c %s "$T5/out-C/app.sq")
  ok "app.sq: $a0 -> $a1 bytes ($((a0 - a1)) less); MANIFEST.app files: $(grep -c '^f' "$T5/out-base/MANIFEST.app") -> $(grep -c '^f' "$T5/out-C/MANIFEST.app")"
  cmp -s "$T5/out-base/data.sq" "$T5/out-C/data.sq" && ok "data.sq byte-identical" || bad "data.sq differs with C"
  d=$(diff "$T5/out-base/MANIFEST.app" "$T5/out-C/MANIFEST.app" | grep '^[<>]' | awk '{print $1, $NF}' | tr '\n' ' ')
  [ "$d" = "< enable_sensor " ] && ok "MANIFEST.app: only enable_sensor left" || bad "MANIFEST.app changes: $d"
fi

echo "== 6. the assets component's tests in the B state and in the C state; make_test_rootfs.sh guard"
T6=$W/assets; mkdir -p "$T6"
V07=$SD/release/v0.7/rootfs.sq                     # the rootfs flashed on the camera now (their default base)
suite() {   # <label> <tree> <parts> <base>: the assets suite; every step must pass, except the one
            # check of its own build_parts.sh documentation diff where the copy's build_parts.sh is
            # not the tree's: that diff describes the tree's file (before the v0.8 integration the
            # tree had no C, so the C state could not match it; since then the tree has C and the
            # B state cannot)
  local label=$1 t=$2 parts=$3 base=$4 log=$T6/$1.log rc res failed
  # the copy's build_parts.sh keeps the tree's HERE (see copy_tree): OVERLAY= points every script of
  # the suite that builds parts (build_parts.sh, its build_checks.sh copies) at the copy's overlay
  OVERLAY="$t/sdimage/overlay" bash "$t/sdimage/assets/tests/run.sh" "$parts" "$base" > "$log" 2>&1; rc=$?
  res=$(grep -E '^== parts tests' "$log" | tail -n 1)
  failed=$(awk '/^== /{s=substr($0,4)} /^   -> FAIL$/{print s}' "$log")
  local unexpected
  unexpected=$(grep -vxF 'integration diffs fit the current files' <<< "$failed" | grep . || true)
  if [ -n "$failed" ] && [ -z "$unexpected" ] && ! cmp -s "$t/sdimage/build_parts.sh" "$SD/build_parts.sh" \
     && grep -q 'assets/diffs/build_parts.sh.diff is not exactly the change of the current build_parts.sh' "$log"; then
    ok "$label: $res - the one FAIL is the assets documentation diff of build_parts.sh, which describes the tree's build_parts.sh (this state's differs)"
  elif [ $rc = 0 ]; then
    ok "$label: $res"
  else
    bad "assets tests, $label: rc=$rc $res; failing steps: $(tr '\n' ';' <<< "$failed")"
    grep -E 'FAIL|Error' "$log" | head -n 12 | sed 's/^/        /'
  fi
}
# check_parts.py as it is, B state: fails exactly while B-assets-tests.diff is still needed
if [ -f "$I/B-assets-tests.diff" ] && [ -f "$T5/out-B/app.sq" ]; then
  python3 -I "$T5/base/sdimage/assets/tests/check_parts.py" "$T5/out-B" "$REPO/dump/sd" "$T5/B/sdimage" > "$T6/cp-as-is-B.log" 2>&1; rc=$?
  if [ $rc != 0 ]; then ok "check_parts.py as it is, B overlay: fails (rc=$rc: $(grep -m1 -oE 'AssertionError.*|FAIL defect.*' "$T6/cp-as-is-B.log" | cut -c1-90)) - the diff is needed"
  else bad "check_parts.py as it is passes on the B overlay: B-assets-tests.diff is not needed any more"; fi
fi
if [ -f "$T5/out-B/app.sq" ] && [ -f "$V07" ]; then suite B-state "$T5/B" "$T5/out-B" "$V07"
else bad "no B parts or no $V07"; fi
if [ -f "$T5/out-C/app.sq" ] && [ -f "$T3/out-B/rootfs.sq" ]; then
  suite C-state "$T5/C" "$T5/out-C" "$T3/out-B/rootfs.sq"
  grep -hE 'RAM-TEST view of the new image mounted' "$T6/C-state.log" | head -n 2 | sed 's/^ */        /'
  bash "$SD/assets/make_test_rootfs.sh" "$T3/out-base/rootfs.sq" "$T5/out-C" "$T6/t-base.sq" > "$T6/mtr-base.log" 2>&1; rc=$?
  if [ $rc != 0 ] && grep -q 'MISSING S97media: /mnt/app/enable_sensor' "$T6/mtr-base.log"; then
    ok "make_test_rootfs.sh <unpatched rootfs> <C parts>: refused (MISSING S97media: /mnt/app/enable_sensor)"
  else bad "make_test_rootfs.sh accepted the unpatched rootfs with the C parts (rc=$rc)"; fi
  bash "$SD/assets/make_test_rootfs.sh" "$T3/out-B/rootfs.sq" "$T5/out-C" "$T6/t-B.sq" > "$T6/mtr-B.log" 2>&1; rc=$?
  if [ $rc = 0 ]; then ok "make_test_rootfs.sh <B rootfs> <C parts>: $(grep -E 't-B.sq: ' "$T6/mtr-B.log" | head -n 1 | sed 's/^ *//')"
  else bad "make_test_rootfs.sh <B rootfs> <C parts>: rc=$rc $(tail -n 4 "$T6/mtr-B.log")"; fi
  grep -A3 '== expected on the serial console' "$T6/mtr-B.log" | sed 's/^/        /'
else
  bad "no C parts or B rootfs to test"
fi

if [ "$fail" = 0 ]; then echo "== integration check: PASS"; else echo "== integration check: FAILED"; fi
exit $fail
