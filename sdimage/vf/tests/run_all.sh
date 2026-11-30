#!/bin/bash
# SPDX-License-Identifier: MIT
# run_all.sh [workdir] - every offline test of sdimage/vf (no camera, no network), in WSL, niced:
#   1 the shared headers (native ASan/UBSan + ARM under qemu)            include/tests/run.sh
#   2 vf-capture's algorithms and data files: MIS4001 gain table, the vendor's [DN] logs of run1-run3
#     replayed, run3's statistics against the vendor's luma, AE measure, AE decisions and [DN] lines, the
#     BE slot (the recorded vendor slots recomposed byte for byte, Q12 gains, base swap, counters, tampered
#     images refused), D/N / AE / AWB simulations, PQBin parsing, sensor-table tamper check, settings
#                                                                        capture/tests/test_algo.c
#     and the real ISP thread in closed loop with the kernel's slot / sync pipeline on a virtual clock (the
#     exposure around switches and light steps, the WB over a night, no statistics) capture/tests/test_isp.c
#   3 vf-capture against the kernel model (recorded replies of run2), native ASan/UBSan and ARM
#     under qemu: the bring-up sequence call by call, every mode (isp.be=vendor: every slot handed
#     over checked against the vendor's images), snapshots, an encoder error storm, the start guard,
#     teardown, the ISP pipe across restarts and a kill                  tests/mock_variants.sh
#   3b vf-capture's device calls against the recordings themselves (run1 + run2 decoded.json),
#     independent of spec/bringup.json and the generator: every mode    tests/xm_compare.sh
#   4 the ring end to end with an RTSP client, native and ARM: streams, login, limits (session,
#     per address, slots, lag), login file states                       tests/e2e_rtsp.sh
#   5 the test rootfs: built twice (byte-identical), <= 2 MiB          build_vf_test.sh
#   6 the init switch and vf-guard with the image's own BusyBox in a chroot   tests/init_switch.sh
#     (needs qemu-arm in binfmt_misc with flag F - once per WSL boot, as root:
#      wsl -d Ubuntu-24.04 -u root -- sh /mnt/c/cctv-1/sdimage/vf/tests/binfmt.sh on)
#   7 the onvifd change: applies, builds for ARM without warnings, unit test   onvifd/check_diff.sh
#     wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/vf/tests/run_all.sh
# About 15 minutes. Logs: <workdir>/<step>.log (default ~/vf-test-all).
set -u
VF=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
W=${1:-$HOME/vf-test-all}
rm -rf "$W"; mkdir -p "$W"
NICE="nice -n 10"
declare -a RES
run() {                         # run <name> <command...>
  local n=$1; shift
  local t0=$SECONDS
  printf '== %-14s ' "$n"
  if "$@" > "$W/$n.log" 2>&1; then RES+=("PASS  $n"); echo "PASS ($((SECONDS - t0)) s)"
  else RES+=("FAIL  $n  (log $W/$n.log)"); echo "FAIL ($((SECONDS - t0)) s) - tail of $W/$n.log:"; tail -n 15 "$W/$n.log" | sed 's/^/     /'; fi
}
# a small JPEG for the snapshot channel of the kernel model (only its FF D8 ... FF D9 frame matters)
mkdir -p "$HOME/vfcap-work/t"
[ -s "$HOME/vfcap-work/t/mock.jpg" ] || python3 -I -c 'import sys; open(sys.argv[1],"wb").write(bytes.fromhex("ffd8ffe000104a46494600010100000100010000") + bytes(range(256)) * 8 + bytes.fromhex("ffd9"))' "$HOME/vfcap-work/t/mock.jpg"

R3=/mnt/c/cctv-1/sdimage/xmtrace/captures/run3-lit      # the lit-room recording (read-only)
run headers $NICE bash "$VF/include/tests/run.sh"

algo() (
  cd "$VF/capture" &&
  $NICE gcc -std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -Wno-unused-parameter -O1 -g -fsanitize=address,undefined \
      -fno-sanitize-recover=all -o "$W/test_algo" tests/test_algo.c src/algo.c src/bebase.c src/pqbin.c src/conf.c \
      src/sensor.c src/vseq_gen.c ../../onvif/cctv_crypto.c -lm -pthread &&
  $NICE "$W/test_algo" ../spec /mnt/c/cctv-1/extract/data . &&
  $NICE gcc -std=c11 -D_GNU_SOURCE -Wall -Wextra -Werror -Wshadow -Wno-unused-parameter -O1 -g -fsanitize=address,undefined \
      -fno-sanitize-recover=all -o "$W/test_isp" tests/test_isp.c src/algo.c src/bebase.c src/pqbin.c src/conf.c \
      ../../onvif/cctv_crypto.c -lm -pthread &&
  $NICE "$W/test_isp" /mnt/c/cctv-1/extract/data . &&
  python3 -I tools/gen_be_base.py --replay ../spec/run3/isp/replay --out data --check &&
  python3 -I tools/gen_run3_fixtures.py --capture "$R3" --ticks ../spec/run3/trace/dn_ticks_run3.csv --out tests/data --check &&
  for f in A1_litday A2_litday; do python3 -I tools/be_dump_check.py --dump "$R3/isp_$f.mmz" || exit 1; done
)
run algo algo

run mock-build bash -c "bash '$VF/capture/build.sh' native-mock '$W/vfc-mock-x86' && bash '$VF/capture/build.sh' mock '$W/vfc-mock-arm'"
run mock-native $NICE bash "$VF/tests/mock_variants.sh" "$W/vfc-mock-x86" "$W/mv-native"
run mock-arm $NICE bash "$VF/tests/mock_variants.sh" "$W/vfc-mock-arm" "$W/mv-arm"
run xm-compare $NICE bash "$VF/tests/xm_compare.sh" "$W/xmc"

run rtspd-build bash -c "bash '$VF/rtspd/build.sh' native '$W/rtspd-x86' && bash '$VF/rtspd/build.sh'"
run e2e-native env PORT=18554 $NICE bash "$VF/tests/e2e_rtsp.sh" "$W/vfc-mock-x86" "$W/rtspd-x86/vf-rtspd-x86" "$W/e2e-native"
cp "$VF/rtspd/out/vf-rtspd" "$W/vf-rtspd-arm"
run e2e-arm env PORT=18555 $NICE bash "$VF/tests/e2e_rtsp.sh" "$W/vfc-mock-arm" "$W/vf-rtspd-arm" "$W/e2e-arm"

run rootfs $NICE bash "$VF/build_vf_test.sh"
if [ -e /proc/sys/fs/binfmt_misc/vf-qemu-arm ]; then
  run init-switch $NICE bash "$VF/tests/init_switch.sh" "$HOME/vftest.1/root" "$W/init"
else
  RES+=("FAIL  init-switch  (NOT RUN: as root once per WSL boot: sh $VF/tests/binfmt.sh on)"); echo "== init-switch    NOT RUN (binfmt)"
fi
run onvifd-diff $NICE bash "$VF/onvifd/check_diff.sh" "$W/onvifd" "$W/e2e-native/run/status/capture.json"

echo
echo "== summary"
nf=0
for r in "${RES[@]}"; do echo "   $r"; case "$r" in FAIL*) nf=$((nf + 1)) ;; esac; done
for f in "$W"/*.log; do
  s=$(grep -E '^== [a-z_ -]+: [0-9]+ passed, [0-9]+ failed|checks?, [0-9]+ fail|^RESULT|== onvifd vf health|^== xm_compare' "$f" | tail -n 3 | tr '\n' ' ')
  [ -n "$s" ] && echo "   $(basename "$f" .log): $s"
done
grep -h 'rootfs-vftest.sq:\|sha256 \|md5 ' "$W/rootfs.log" 2>/dev/null | sed 's/^/   /'
[ $nf = 0 ] && echo "ALL PASSED" || echo "$nf STEP(S) FAILED"
[ $nf = 0 ]
