#!/bin/bash
# SPDX-License-Identifier: MIT
# xm_compare.sh <workdir> - vf-capture's device calls against the stock app's, straight from the
# xmtrace recordings (sdimage/xmtrace/captures/run1 + run2 decoded.json), independent of
# spec/bringup.json and tools/gen_vseq.py (which make both vf-capture's argument images and the
# kernel model's reference). Builds vf-capture with tests/trace_shim.c between it and the kernel
# model (capture/build.sh trace), runs it in every mode and checks each trace with
# capture/tests/xm_compare.py: the bring-up call by call (open flags, _IO values, input words), the
# run-time requests, the sensor writes, the teardown; only DEVIATIONS.md's differences may appear.
set -u
W=$1
VF=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CAPT=/mnt/c/cctv-1/sdimage/xmtrace/captures
RUNM=$VF/capture/tests/run_mock.sh
pass=0; fail=0
mkdir -p "$W"
bash "$VF/capture/build.sh" trace "$W/vfc-trace" || { echo "FAIL: trace build"; exit 1; }
for f in run1 run2; do
  [ -s "$CAPT/$f/decoded.json" ] || { echo "FAIL: $CAPT/$f/decoded.json missing"; exit 1; }
  echo "   $f: $(sha256sum < "$CAPT/$f/decoded.json" | cut -c1-16) decoded.json"
done
one() {                                   # one <name> <secs> <compare args> -- <vf-capture args>
  local n=$1 s=$2; shift 2
  local ca=() va=()
  while [ $# -gt 0 ] && [ "$1" != -- ]; do ca+=("$1"); shift; done
  [ $# -gt 0 ] && shift
  va=("$@")
  VFC_TRACE=$W/$n.trace VFC_MOCK_REPORT=$W/$n.report bash "$RUNM" "$W/vfc-trace" "$s" "$W/$n" "${va[@]}" > "$W/$n.out" 2>&1
  local rc=$?
  python3 -I "$VF/capture/tests/xm_compare.py" --run1 "$CAPT/run1/decoded.json" --run2 "$CAPT/run2/decoded.json" \
      --trace "$W/$n.trace" "${ca[@]}" > "$W/$n.compare" 2>&1
  local cr=$?
  if [ $rc = 0 ] && [ $cr = 0 ] && grep -q '^RESULT PASS' "$W/$n.report"; then
    pass=$((pass + 1)); echo "  ok   $n: $(head -n 1 "$W/$n.compare" | cut -c1-150)"
  else
    fail=$((fail + 1)); echo "  FAIL $n: vf-capture exit $rc, compare $cr"; cat "$W/$n.compare"; tail -n 5 "$W/$n.report"
  fi
}
echo "== traced runs, each compared with the recordings"
VFC_MOCK_BE=regs one regs 7 --be regs -- -b regs
VFC_MOCK_BE=zero one zero 7 --be zero -- -b zero
VFC_MOCK_BE=none one none 8 --be none -- -b none
VFC_MOCK_BE=vendor one vendor 7 --be vendor -- -b vendor
VFC_MOCK_BE=vendor VFC_MOCK_SNAP=1 VFC_CONF_INIT='jpeg.fps=1\n' one snap 7 --be vendor --snap 1 --
VFC_MOCK_BE=vendor VFC_CONF_INIT='isp.sensor_readback=1\n' one readback 7 --be vendor --
echo "== documented differences (vendor run)"
sed -n '/^documented differences seen:/,/^== xm_compare/p' "$W/vendor.compare" | sed 's/^/  /'
echo "== xm_compare: $pass passed, $fail failed"
[ $fail = 0 ]
