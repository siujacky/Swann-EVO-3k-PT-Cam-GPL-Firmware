#!/bin/bash
# SPDX-License-Identifier: MIT
# stack_run.sh <vfc-mock-binary> <vf-rtspd-binary> <workdir> <port> <seconds> - run the mock capture and
# vf-rtspd for a while (login admin / vf-test-pw), e.g. for a client on Windows (cv2_client.py).
set -u
CAPBIN=$1; RTSPBIN=$2; W=$3; PORT=$4; SECS=$5
VF=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cmd() { case "$1" in *arm*) echo qemu-arm-static "$1" ;; *) echo "$1" ;; esac; }
read -r -a CAPCMD <<< "$(cmd "$CAPBIN")"; read -r -a RTSPCMD <<< "$(cmd "$RTSPBIN")"
RD=$W/run; rm -rf "$RD"; mkdir -p "$RD"
export VF_RUNDIR=$RD VF_CONF=$RD/none.conf VFC_MOCK_BE=regs VFC_MOCK_REPORT=$W/report
export VFC_MOCK_H264_MAIN=/mnt/c/cctv-1/sdimage/tests/hd_8s.h264 VFC_MOCK_H264_VIEW=/mnt/c/cctv-1/sdimage/tests/qp_6s.h264
export VFC_MOCK_JPEG=$HOME/vfcap-work/t/mock.jpg
"${CAPCMD[@]}" -t "$VF/capture/data/mis4001_2304x1728_20fps.regs" -d /mnt/c/cctv-1/extract/data -c "$RD/capture.conf" > "$W/capture.log" 2>&1 &
CAP=$!
printf 'admin:vf-test-pw\n' > "$RD/rtsp.auth"
"${RTSPCMD[@]}" -p "$PORT" > "$W/rtspd.log" 2>&1 &
R=$!
sleep "$SECS"
kill -TERM $R $CAP; wait $R; wait $CAP
echo "capture exit $? ; $(grep RESULT "$W/report")"
