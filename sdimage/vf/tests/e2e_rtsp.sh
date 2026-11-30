#!/bin/bash
# SPDX-License-Identifier: MIT
# e2e_rtsp.sh <vfc-mock-binary> <vf-rtspd-binary> <workdir> - the ring end to end with an RTSP client:
#   vf-capture (linked with the kernel model tests/mock_hw.c: recorded replies, real H.264 in a mirrored
#   stream ring) -> VFR1 rings -> vf-rtspd -> rtsp_client.py over TCP and UDP, Digest login, bit-exact
#   comparison of every NAL unit with the source file; negative cases (wrong password, no
#   credentials, back-channel, session limit); a vf-capture restart while a client plays (the
#   server must follow the new ring generation); a login change (sessions dropped); a viewer that
#   stops reading (R1: the lag limit drops to the next IDR); the connection slots (R14: 4 per
#   address, eviction of the oldest idle one, silent connections closed after 10 s); the login
#   file states (R17: fail closed) on a second instance.
# Exit 0 = all passed. Binaries named *arm* run under qemu-arm-static.
set -u
CAPBIN=$1; RTSPBIN=$2; W=$3
VF=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CL=$VF/rtspd/tests/rtsp_client.py
MAIN_SRC=/mnt/c/cctv-1/sdimage/tests/hd_8s.h264
VIEW_SRC=/mnt/c/cctv-1/sdimage/tests/qp_6s.h264
RD=$W/run; PORT=${PORT:-8554}
mkdir -p "$W"; rm -rf "$RD"; mkdir -p "$RD"
pass=0; fail=0
ok()   { pass=$((pass + 1)); echo "  ok   $*"; }
bad()  { fail=$((fail + 1)); echo "  FAIL $*"; }
cmd()  { case "$1" in *arm*) echo qemu-arm-static "$1" ;; *) echo "$1" ;; esac; }
read -r -a CAPCMD <<< "$(cmd "$CAPBIN")"
read -r -a RTSPCMD <<< "$(cmd "$RTSPBIN")"
export VF_RUNDIR=$RD VF_CONF=$RD/none.conf
export VFC_MOCK_BE=regs VFC_MOCK_H264_MAIN=$MAIN_SRC VFC_MOCK_H264_VIEW=$VIEW_SRC VFC_MOCK_JPEG=${VFC_MOCK_JPEG:-$HOME/vfcap-work/t/mock.jpg}
export VFC_MOCK_NOSC=1                      # view packs without start codes: vf-capture adds them

start_capture() {
  VFC_MOCK_REPORT=$W/report.$1 "${CAPCMD[@]}" -t "$VF/capture/data/mis4001_2304x1728_20fps.regs" \
      -d /mnt/c/cctv-1/extract/data -c "$RD/capture.conf" > "$W/capture.$1.log" 2>&1 &
  CAP=$!
}
stop_capture() { kill -TERM $CAP 2>/dev/null; wait $CAP; local rc=$?; echo "  vf-capture ($1) exit $rc"; [ $rc = 0 ] && ok "vf-capture ($1) stopped cleanly on SIGTERM (exit 0)" || bad "vf-capture ($1) exit $rc"; }
client() { python3 "$CL" "$@"; }
jget() { python3 -c "import json,sys; d=json.loads(sys.argv[1]); print(d.get(sys.argv[2]))" "$1" "$2"; }

echo "== start: vf-capture (mock) + vf-rtspd on :$PORT, login admin / a test password in rtsp.auth"
start_capture 1
printf 'admin:vf-test-pw\n' > "$RD/rtsp.auth"; chmod 600 "$RD/rtsp.auth"
"${RTSPCMD[@]}" -p "$PORT" -v > "$W/rtspd.log" 2>&1 &
RTSPD=$!
sleep 4

echo "== streams"
o=$(client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password vf-test-pw --secs 5 --source "$VIEW_SRC" --out "$W/view_rx.h264")
echo "  $o"; [ "$(jget "$o" ok)" = True ] && [ "$(jget "$o" rtp_info_exact)" = True ] && [ "$(jget "$o" rtcp_sr)" != 0 ] &&
  ok "profile.0 (view) over TCP: bit-exact, RTP-Info exact, RTCP SR" || bad "profile.0 over TCP"
o=$(client rtsp://127.0.0.1:$PORT/live/HD --user admin --password vf-test-pw --udp --secs 5 --source "$MAIN_SRC" --out "$W/main_rx.h264")
echo "  $o"; [ "$(jget "$o" ok)" = True ] && [ "$(jget "$o" sdp_dims)" = "2304,1728" ] &&
  ok "/live/HD (main 2304x1728) over UDP: bit-exact" || bad "/live/HD over UDP"
o=$(client rtsp://127.0.0.1:$PORT/live/profile.1 --user admin --password vf-test-pw --secs 3 --source "$VIEW_SRC")
[ "$(jget "$o" ok)" = True ] && [ "$(jget "$o" sdp_dims)" = "960,720" ] && ok "profile.1 = view" || bad "profile.1: $o"

echo "== login"
o=$(client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password wrong --expect-fail 401)
[ "$(jget "$o" ok)" = True ] && ok "wrong password -> 401" || bad "wrong password: $o"
o=$(client rtsp://127.0.0.1:$PORT/live/profile.0 --expect-fail 401)
ch=$(jget "$o" challenge)
[ "$(jget "$o" ok)" = True ] && [[ "$ch" == 'Digest realm="cctv-sd", nonce="'* ]] && ! [[ "$ch" == *Basic* ]] &&
  ok "no credentials -> 401, challenge in live555 order, no Basic" || bad "challenge: $o"
o=$(client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password vf-test-pw --require www.onvif.org/ver20/backchannel --expect-fail 551)
[ "$(jget "$o" ok)" = True ] && ok "back-channel -> 551" || bad "back-channel: $o"

echo "== session limit (6 playing, the 7th gets 453; 2 viewers per source address: R14 allows 4)"
pids=()
for i in 1 2 3 4 5 6; do client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password vf-test-pw --secs 6 \
    --bind 127.0.0.$((2 + (i - 1) / 2)) > "$W/multi.$i" & pids+=($!); done
sleep 2.5
o=$(python3 - "$PORT" <<'EOF'
import sys, socket, re, hashlib
sys.path.insert(0, "/mnt/c/cctv-1/sdimage/vf/rtspd/tests")
import rtsp_client as rc
r = rc.Rtsp("rtsp://127.0.0.1:%s/live/profile.0" % sys.argv[1], "admin", "vf-test-pw", bind="127.0.0.5")
c, h, b = r.request("DESCRIBE")
c, h, b = r.request("SETUP", h.get("content-base") + "track0", {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
print(c)
EOF
)
[ "$o" = 453 ] && ok "7th session -> 453" || bad "7th session got $o"
for p in "${pids[@]}"; do wait $p; done
n=0; for i in 1 2 3 4 5 6; do [ "$(jget "$(cat "$W/multi.$i")" ok)" = True ] && n=$((n + 1)); done
[ $n = 6 ] && ok "6 parallel viewers all complete" || bad "only $n of 6 parallel viewers ok"

echo "== vf-capture restart while a client plays (new ring generation)"
client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password vf-test-pw --secs 14 > "$W/restart.json" &
CLP=$!
sleep 3
stop_capture 1
sleep 1
start_capture 2
wait $CLP
o=$(cat "$W/restart.json"); echo "  $o"
aus=$(jget "$o" aus)
[ "${aus:-0}" -gt 120 ] && ok "client kept receiving after the restart ($aus AUs in 14 s)" || bad "after restart: $o"
grep -q 'generation 2' "$W/capture.2.log" && ok "restarted capture wrote ring generation 2" || bad "no generation 2 in capture.2.log"

echo "== login change drops sessions"
client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password vf-test-pw --secs 6 --no-teardown > "$W/chg.json" &
CLP=$!
sleep 2.5
printf 'admin:new-pw\n' > "$RD/rtsp.auth"
wait $CLP
o=$(cat "$W/chg.json")
aus=$(jget "$o" aus)
[ "${aus:-999}" -lt 90 ] && ok "session ended after the password change ($aus AUs)" || bad "password change did not end the session: $o"
o=$(client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password new-pw --secs 2)
[ "$(jget "$o" ok)" = True ] && ok "new password works" || bad "new password: $o"

echo "== a viewer that stops reading for 8 s (R1: the queue holds at most about 1 s, then the next IDR)"
o=$(client rtsp://127.0.0.1:$PORT/live/profile.0 --user admin --password new-pw --secs 14 --stall 8 --rcvbuf 4096 --bind 127.0.0.6)
echo "  $o"
ld=$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d.get('lag_drops', 0))" "$RD/status/rtspd.json")
[ "$(jget "$o" ok)" = True ] && [ "$(jget "$o" ts_gaps)" -ge 1 ] && [ "$(jget "$o" ts_gaps_not_idr)" = 0 ] && [ "${ld:-0}" -gt 0 ] &&
  ok "stalled viewer: $ld access units dropped while lagging, every gap resumes with an IDR, no RTP sequence gap" ||
  bad "stalled viewer: lag_drops $ld, $o"

echo "== connection slots (R14)"
o=$(python3 "$VF/rtspd/tests/slots_test.py" "$PORT"); echo "  $o"
[ "$(jget "$o" ok)" = True ] && ok "4 per address, the oldest idle one gives way when all 10 are taken, silent ones closed after $(jget "$o" silent_connection_closed_s) s" ||
  bad "slots: $o"

echo "== login file states, second instance on :$((PORT + 1)) (R17: fail closed)"
R2=$W/run2; rm -rf "$R2"; mkdir -p "$R2"
CC=$W/cam.conf; rm -f "$CC"
VF_RUNDIR=$R2 "${RTSPCMD[@]}" -p $((PORT + 1)) -c "$CC" -a "$R2/rtsp.auth" > "$W/rtspd2.log" 2>&1 &
R2PID=$!
auth2() { sleep 2.6; python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['auth'])" "$R2/status/rtspd.json" 2>/dev/null; }
a1=$(auth2)
printf 'admin_user=admin\n' > "$CC"; a2=$(auth2)
chmod 000 "$CC"; a3=$(auth2)
chmod 644 "$CC"; printf 'admin_user=admin\nadmin_pass=x1\n' > "$CC"; a4=$(auth2)
printf 'no-colon\n' > "$R2/rtsp.auth"; a5=$(auth2)
o5=$(client rtsp://127.0.0.1:$((PORT + 1))/live/profile.0 --user admin --password x1 --expect-fail 503 --bind 127.0.0.7)
rm -f "$R2/rtsp.auth"; a6=$(auth2)
kill -TERM $R2PID; wait $R2PID
echo "  missing $a1, no password $a2, unreadable $a3, password $a4, bad rtsp.auth $a5 (DESCRIBE $(jget "$o5" describe)), rtsp.auth gone $a6"
if [ "$(id -u)" = 0 ]; then a3=refused; fi          # root reads a mode-000 file: that state is not testable here
[ "$a1 $a2 $a3 $a4 $a5 $a6" = "refused open refused digest refused digest" ] && [ "$(jget "$o5" ok)" = True ] &&
  grep -q 'streams refused (fail closed)' "$W/rtspd2.log" &&
  ok "refused when camera.conf is missing or unreadable or rtsp.auth is not user:password; open only for a readable camera.conf without a password" ||
  bad "login states: $a1 $a2 $a3 $a4 $a5 $a6 / $o5 / $(cat "$W/rtspd2.log")"

echo "== decode (OpenCV, if this python has it) + status files"
if python3 -c "import cv2" 2>/dev/null; then
  for f in view_rx main_rx; do
    n=$(python3 -c "import cv2,sys; c=cv2.VideoCapture(sys.argv[1]); k=0
while c.read()[0]: k+=1
print(k)" "$W/$f.h264")
    [ "${n:-0}" -gt 30 ] && ok "$f.h264 decodes ($n frames)" || bad "$f.h264 decode: $n"
  done
else
  echo "  (no cv2 in this python: decode check skipped here; run_all.sh decodes on Windows)"
fi
grep -q '"daemon":"rtspd"' "$RD/status/rtspd.json" && ok "rtspd.json status file" || bad "rtspd.json"
grep -q '"state":"running"' "$RD/status/capture.json" && ok "capture.json status file" || bad "capture.json"

kill -TERM $RTSPD; wait $RTSPD; echo "  vf-rtspd exit $?"
stop_capture 2
for k in 1 2; do
  if grep -q '^RESULT PASS' "$W/report.$k"; then ok "kernel model report $k: PASS ($(sed -n 's/^bring-up calls matched: //p' "$W/report.$k"))"
  else bad "kernel model report $k:"; cat "$W/report.$k"; fi
done
grep -q '"state":"stopping"\|"state":"failed"' "$RD/status/capture.json" && ok "capture.json final state written" || bad "capture.json final state"
echo "== e2e_rtsp: $pass passed, $fail failed"
[ $fail = 0 ]
