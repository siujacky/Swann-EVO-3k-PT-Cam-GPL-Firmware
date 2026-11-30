#!/bin/bash
# run_mock.sh <binary> <seconds> <rundir> [vf-capture options...]  - one mock run; prints the log tail
# and the mock report; exit status = vf-capture's exit status. Environment: VFC_MOCK_* (mock_hw.c),
# VFC_CONF_INIT (text for <rundir>/capture.conf before vf-capture starts), VFC_RUN_FILES ("name=text
# name2=text" : files created in <rundir> before vf-capture starts, e.g. npu.pid=4242).
set -u
bin=$1; secs=$2; rd=$3; shift 3
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
CAP=$(cd "$HERE/.." && pwd)
rm -rf "$rd"; mkdir -p "$rd"
[ -n "${VFC_CONF_INIT:-}" ] && printf '%b' "$VFC_CONF_INIT" > "$rd/capture.conf"
for kv in ${VFC_RUN_FILES:-}; do printf '%s\n' "${kv#*=}" > "$rd/${kv%%=*}"; done
export VF_RUNDIR=$rd VF_CONF=$rd/vf.conf.none
: "${VFC_MOCK_REPORT:=$rd.report}"; export VFC_MOCK_REPORT
: "${VFC_MOCK_H264_MAIN:=/mnt/c/cctv-1/sdimage/tests/hd_8s.h264}"; export VFC_MOCK_H264_MAIN
: "${VFC_MOCK_H264_VIEW:=/mnt/c/cctv-1/sdimage/tests/qp_6s.h264}"; export VFC_MOCK_H264_VIEW
: "${VFC_MOCK_JPEG:=$HOME/vfcap-work/t/mock.jpg}"; export VFC_MOCK_JPEG
: "${VFC_MOCK_BE_DATA:=$CAP/data}"; export VFC_MOCK_BE_DATA          # the vendor base images (isp.be=vendor)
case "$bin" in *arm*) run=(qemu-arm-static "$bin") ;; *) run=("$bin") ;; esac
"${run[@]}" -t "$CAP/data/mis4001_2304x1728_20fps.regs" -d /mnt/c/cctv-1/extract/data -c "$rd/capture.conf" "$@" \
    > "$rd.log" 2>&1 &
pid=$!
if [ "$secs" != 0 ]; then
  for ((i = 0; i < secs * 10; i++)); do kill -0 $pid 2>/dev/null || break; sleep 0.1; done
  kill -TERM $pid 2>/dev/null
fi
wait $pid; rc=$?
echo "== vf-capture exit $rc"
tail -n 25 "$rd.log"
echo "== mock report"
cat "$VFC_MOCK_REPORT" 2>/dev/null
exit $rc
