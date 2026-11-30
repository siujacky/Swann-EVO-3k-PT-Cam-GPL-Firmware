#!/bin/bash
# SPDX-License-Identifier: MIT
# mock_variants.sh <vfc-mock-binary> <workdir> - vf-capture against the kernel model in every mode:
#   isp.be regs / zero / none (none: no statistics, a fixed exposure) and vendor (the kernel model checks
#   every slot handed over against the vendor's recorded images: dark room, bright scene with the AWB
#   gains written, a forced night and day live without an exposure overshoot or a lost white balance, the
#   fallback to regs when an image is wrong), regs without /dev/mem (the images, else none), a bright scene,
#   live settings through the owner's control file (bit rate, forced night, the sensor read-back; the
#   MJPEG channel unused with the defaults), a restart key (exit 75), snapshots on and off (D15), an
#   encoder channel that keeps failing (no busy loop, no log flood), a view channel that stops while
#   main streams (exit 69), a sensor that stops delivering frames (exit 69, all objects torn down), a
#   stream-buffer change (re-map), the ISP pipe across restarts (a graceful one leaves it closed, one a
#   killed process left open is closed and opened again: D18), the refusal guards (second instance,
#   /run/vf/vendor.lock, a process called swann_2505ac) and R17 (a fake /proc: vf-npu / vf-audio pass on
#   their own devices only).
#   The kernel model also checks every _IO value against the recording and that the recorded sensor
#   writes left out are D16's.
set -u
BIN=$1; W=$2
VF=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
RUNM=$VF/capture/tests/run_mock.sh
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "  ok   $*"; }
bad() { fail=$((fail + 1)); echo "  FAIL $*"; }
mkdir -p "$W"
rep() { sed -n "s/^$2//p" "$W/$1.report" | head -1; }
result() { grep -q '^RESULT PASS' "$W/$1.report" && ok "$1: kernel model PASS ($(rep "$1" 'bring-up calls matched: '))" || { bad "$1: kernel model"; cat "$W/$1.report"; }; }
statusget() { python3 -c "import json,sys; d=json.load(open(sys.argv[1])); k=sys.argv[2].split('.')
for x in k: d=d[x]
print(d)" "$W/$1/status/capture.json" "$2" 2>/dev/null; }
# overshoot <run> near|far: the model's "DAY -> NIGHT / NIGHT -> DAY: luma peak P low L last V in N frames" lines
# (from the 6th frame after the switch on): no undershoot at night, no overshoot by day; near = the 1/8 and 8x
# exposure jumps fit this scene (VFC_MOCK_IR): then the luma is near its end value at once in both directions
overshoot() {
  python3 - "$W/$1.report" "$2" << 'EOP'
import re, sys
t, near, ok, out = open(sys.argv[1]).read(), sys.argv[2] == "near", True, []
for name, day in (("DAY -> NIGHT", False), ("NIGHT -> DAY", True)):
    m = re.search(name + r": luma peak ([\d.]+) low ([\d.]+) last ([\d.]+) in (\d+) frames", t)
    if not m:
        sys.exit("no %s line" % name)
    p, l, v, n = float(m[1]), float(m[2]), float(m[3]), int(m[4])
    out.append("%s luma %.0f..%.0f, then %.0f" % (name, l, p, v))
    ok &= n >= 40 and (v > 40 if day else 12 < v < 24)
    ok &= p <= 1.3 * v if day or near else True
    ok &= l >= 0.7 * v if not day or near else True
print("; ".join(out))
sys.exit(0 if ok else 1)
EOP
}

echo "== isp.be=regs, dark room: AE to the limit, auto NIGHT after 3 s, sync records"
VFC_MOCK_BE=regs VFC_MOCK_REPORT=$W/regs.report bash "$RUNM" "$BIN" 9 "$W/regs" -b regs > "$W/regs.out" 2>&1; rc=$?
[ $rc = 0 ] && ok "regs: exit 0 on SIGTERM" || bad "regs: exit $rc"
result regs
grep -q 'motor: "6 0" "6 1"' "$W/regs.report" && ok "regs: motor.ko got \"6 0\" at start, then \"6 1\" (auto night)" || bad "regs: motor $(rep regs 'motor: ')"
grep -q 'via sync records [1-9]' "$W/regs.report" && grep -q 'AE writes over I2C 0' "$W/regs.report" &&
  ok "regs: exposure through the BE sync records only" || bad "regs: AE path $(rep regs 'sensor writes matched: ')"

echo "== isp.be=zero: the vendor's first BE/FE image at bring-up as well (128 of 128)"
VFC_MOCK_BE=zero VFC_MOCK_REPORT=$W/zero.report bash "$RUNM" "$BIN" 7 "$W/zero" -b zero > "$W/zero.out" 2>&1; rc=$?
[ $rc = 0 ] && ok "zero: exit 0" || bad "zero: exit $rc"
result zero

echo "== isp.be=none: mandatory bring-up BE slot only (xm_vi.ko requirement), no per-frame updates, fixed exposure"
VFC_MOCK_BE=none VFC_MOCK_REPORT=$W/none.report bash "$RUNM" "$BIN" 9 "$W/none" -b none > "$W/none.out" 2>&1 &
p=$!; sleep 3
printf 'isp.daynight=night\n' > "$W/none/capture.conf"; sleep 4
s1=$(statusget none isp.dn); el=$(statusget none isp.exp_lines); hc=$(statusget none isp.handed_code); ba=$(statusget none isp.be_active)
wait $p; rc=$?
[ $rc = 0 ] && ok "none: exit 0" || bad "none: exit $rc"
result none
grep -q 'ISP slots put 1' "$W/none.report" && grep -q 'AE writes over I2C 0' "$W/none.report" &&
  grep -q 'W isp.be=none: no per-frame BE slot (bring-up slot only): fixed exposure' "$W/none.log" &&
  [ "$(statusget none isp.be_note | cut -c1-44)" = 'no per-frame BE slot (bring-up slot only): f' ] &&
  ok "none: bring-up slot only (1 put), no per-frame updates, no AE write; the log and the status say so" ||
  bad "none: $(rep none 'frames: ') / $(rep none 'sensor writes matched: ') / $(statusget none isp.be_note)"
[ "$s1" = night ] && [ "$el" = 2245 ] && [ "$hc" = 1 ] && [ "$ba" = 0 ] &&
  ok "none: the forced night leaves the exposure at the seed ($el lines, code $hc)" || bad "none: dn $s1, $el lines, code $hc, be_active $ba"

echo "== isp.be=vendor, dark room: the vendor's images, the bring-up slot handed over, auto NIGHT = the night image"
VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/vendor.report bash "$RUNM" "$BIN" 9 "$W/vendor" -b vendor > "$W/vendor.out" 2>&1; rc=$?
[ $rc = 0 ] && ok "vendor: exit 0" || bad "vendor: exit $rc"
result vendor
grep -q '^bring-up calls matched: 128 of 128 (be=vendor)' "$W/vendor.report" &&
  grep -qE '^vendor slots: [1-9][0-9]* on the day base, [1-9][0-9]* on the night base' "$W/vendor.report" &&
  ok "vendor: $(sed -n 's/^vendor slots: //p' "$W/vendor.report")" || bad "vendor: $(grep 'vendor slots' "$W/vendor.report")"
[ "$(statusget vendor isp.be)" = vendor ] && [ "$(statusget vendor isp.dn)" = night ] &&
  grep -q 'isp.be=vendor: be_day_mis4001_2304x1728.bin' "$W/vendor.log" &&
  ok "vendor: status be=vendor, dn=night, the images' hashes logged" || bad "vendor: status $(statusget vendor isp.be) $(statusget vendor isp.dn)"

echo "== isp.be=vendor, bright scene, isp.awb_apply=1: the day image only, the AWB gains at 0x374/0x378 (Q12)"
VFC_CONF_INIT='isp.awb_apply=1\n' VFC_MOCK_RGB=0.697,0.367 VFC_MOCK_SCENE=60000 VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/vwb.report \
  bash "$RUNM" "$BIN" 7 "$W/vwb" -b vendor > "$W/vwb.out" 2>&1; rc=$?
[ $rc = 0 ] && ok "vendor + awb_apply: exit 0" || bad "vendor + awb_apply: exit $rc"
result vwb
grep -qE 'vendor slots: [1-9][0-9]* on the day base, 0 on the night base' "$W/vwb.report" &&
  grep -qE 'WB written in [1-9][0-9]*' "$W/vwb.report" &&
  ok "vendor + awb_apply: $(sed -n 's/^vendor slots: .*\(WB written in [0-9]*\).*/\1/p' "$W/vwb.report")" ||
  bad "vendor + awb_apply: $(grep 'vendor slots' "$W/vwb.report")"

echo "== isp.be=vendor, dark room, isp.awb_apply=1: the AWB gains by day, 1.0 at night (never a day gain in a night slot)"
VFC_CONF_INIT='isp.awb_apply=1\n' VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/vwbn.report \
  bash "$RUNM" "$BIN" 8 "$W/vwbn" -b vendor > "$W/vwbn.out" 2>&1; rc=$?
[ $rc = 0 ] && ok "vendor night WB: exit 0" || bad "vendor night WB: exit $rc"
result vwbn
grep -qE 'vendor slots: [1-9][0-9]* on the day base, [1-9][0-9]* on the night base' "$W/vwbn.report" &&
  grep -qE 'WB written in [1-9][0-9]*' "$W/vwbn.report" &&
  ok "vendor night WB: $(sed -n 's/^vendor slots: .*\(WB written in [0-9]*\).*/\1/p' "$W/vwbn.report"), every night WB word 1.0 (the model fails otherwise)" ||
  bad "vendor night WB: $(grep 'vendor slots' "$W/vwbn.report")"

echo "== isp.be=vendor, forced night then forced day live: the base swap follows the IR, AE jumps 1/8 and 8x and does not overshoot"
VFC_MOCK_SCENE=60000 VFC_MOCK_IR=2.4 VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/vforce.report bash "$RUNM" "$BIN" 14 "$W/vforce" -b vendor > "$W/vforce.out" 2>&1 &
p=$!; sleep 3
# the control file is re-read every 1 s and the status file rewritten every 2 s: 4 s per step
printf 'isp.daynight=night\n' > "$W/vforce/capture.conf"; sleep 4
s1=$(statusget vforce isp.dn); e1=$(statusget vforce isp.exp_us)
rg=$(statusget vforce isp.dn_rg); tk=$(statusget vforce isp.dn_ticks)
printf 'isp.daynight=day\n' > "$W/vforce/capture.conf"; sleep 4
s2=$(statusget vforce isp.dn); e2=$(statusget vforce isp.exp_us)
wait $p; rc=$?                                   # run_mock.sh stops vf-capture after 14 s
[ "$s1" = night ] && [ "$s2" = day ] && ok "vendor: forced night then day live (dn $s1 -> $s2, exposure $e1 us -> $e2 us)" || bad "vendor forced: $s1 $s2"
# R8: in a forced mode the D/N inputs are still computed for the status (IR scene: RG 1.09), but no
# tick is counted (the auto ticks before the switch stay)
[ "$rg" = 1.09 ] && [ -n "$tk" ] && ok "vendor forced night: the D/N inputs published (dn_rg $rg, auto ticks so far $tk, the decision stays off)" ||
  bad "vendor forced: D/N telemetry rg $rg ticks $tk"
result vforce
grep -qE 'vendor slots: [1-9][0-9]* on the day base, [1-9][0-9]* on the night base' "$W/vforce.report" &&
  grep -q 'motor: "6 0" "6 1" "6 0"' "$W/vforce.report" &&
  ok "vendor forced: day and night images handed over, IR 6 0 -> 6 1 -> 6 0" || bad "vendor forced: $(grep -E 'vendor slots|motor' "$W/vforce.report")"
o=$(overshoot vforce near 2>&1) && ok "vendor forced: no overshoot, no dip: $o" || bad "vendor forced: $o"

echo "== isp.be=vendor, isp.awb_apply=1, the same switches with one more frame of sensor latency: the white balance survives the night"
VFC_CONF_INIT='isp.awb_apply=1\n' VFC_MOCK_RGB=0.697,0.367 VFC_MOCK_LAT=2 VFC_MOCK_SCENE=60000 VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/vawb.report \
  bash "$RUNM" "$BIN" 14 "$W/vawb" -b vendor > "$W/vawb.out" 2>&1 &
p=$!; sleep 4
printf 'isp.awb_apply=1\nisp.daynight=night\n' > "$W/vawb/capture.conf"; sleep 3.5
printf 'isp.awb_apply=1\nisp.daynight=day\n' > "$W/vawb/capture.conf"
wait $p; rc=$?
[ $rc = 0 ] && ok "vendor awb: exit 0" || bad "vendor awb: exit $rc"
result vawb
grep -qE 'WB written in [1-9][0-9]*, .*, day WB kept over 1 night' "$W/vawb.report" &&
  ok "vendor awb: the first DAY slot after the night has the WB gains of the last one before it (the model fails otherwise)" ||
  bad "vendor awb: $(grep 'vendor slots' "$W/vawb.report")"
o=$(overshoot vawb far 2>&1) && ok "vendor awb: IR 6x, latency 5: no undershoot, no overshoot: $o" || bad "vendor awb: $o"

echo "== isp.be=vendor with a wrong image: a warning and isp.be=regs, not a stop"
rm -rf "$W/badbase"; mkdir -p "$W/badbase"; cp "$VF"/capture/data/be_*.bin "$VF"/capture/data/fe_mis4001.bin "$W/badbase/"
printf '\001' | dd of="$W/badbase/be_night_mis4001_2304x1728.bin" bs=1 seek=2242 conv=notrunc 2> /dev/null
VFC_MOCK_BE=regs VFC_MOCK_REPORT=$W/vfall.report bash "$RUNM" "$BIN" 7 "$W/vfall" -b vendor -D "$W/badbase" > "$W/vfall.out" 2>&1; rc=$?
[ $rc = 0 ] && grep -qE 'isp.be=vendor: .*sha256 .* - running as isp.be=regs' "$W/vfall.log" &&
  [ "$(statusget vfall isp.be)" = regs ] && [ -n "$(statusget vfall isp.be_note)" ] &&
  ok "vendor fallback: $(grep -oE 'isp.be=vendor: .*' "$W/vfall.log" | head -1 | cut -c1-120)" ||
  bad "vendor fallback: exit $rc, be $(statusget vfall isp.be), $(grep 'isp.be=' "$W/vfall.log" | head -2)"
result vfall

echo "== isp.be=regs without /dev/mem: the vendor's images, not silently none"
VFC_MOCK_NOMEM=1 VFC_MOCK_BE=regs VFC_MOCK_REPORT=$W/nomem.report bash "$RUNM" "$BIN" 7 "$W/nomem" -b regs > "$W/nomem.out" 2>&1; rc=$?
[ $rc = 0 ] && [ "$(statusget nomem isp.be)" = vendor ] && grep -q 'W isp.be=regs not possible: running as isp.be=vendor' "$W/nomem.log" &&
  grep -qE '^vendor slots: [1-9][0-9]* on the day base' "$W/nomem.report" &&
  ok "regs without /dev/mem: $(statusget nomem isp.be_note)" ||
  bad "regs without /dev/mem: exit $rc, be $(statusget nomem isp.be), note $(statusget nomem isp.be_note)"
result nomem
VFC_MOCK_NOMEM=1 VFC_MOCK_BE=regs VFC_MOCK_BE_DATA=/nonexistent VFC_MOCK_REPORT=$W/nomem2.report \
  bash "$RUNM" "$BIN" 7 "$W/nomem2" -b regs -D "$W/badbase" > "$W/nomem2.out" 2>&1; rc=$?
[ $rc = 0 ] && [ "$(statusget nomem2 isp.be)" = none ] && grep -q 'E isp.be=regs not possible, the vendor images neither' "$W/nomem2.log" &&
  grep -q 'ISP slots put 1' "$W/nomem2.report" &&
  ok "regs without /dev/mem and images: an E line and none: $(statusget nomem2 isp.be_note)" ||
  bad "regs without /dev/mem and images: exit $rc, be $(statusget nomem2 isp.be), $(grep 'isp.be=' "$W/nomem2.log" | tail -2)"
result nomem2

echo "== bright scene: stays DAY, AE settles on the day target"
VFC_MOCK_SCENE=60000 VFC_MOCK_REPORT=$W/bright.report bash "$RUNM" "$BIN" 9 "$W/bright" > "$W/bright.out" 2>&1 &
p=$!; sleep 7.5
st=$(statusget bright isp.dn); lu=$(statusget bright isp.ae_luma); tg=$(statusget bright isp.ae_target)
wait $p
[ "$st" = day ] && python3 -c "import sys; sys.exit(0 if abs(float('$lu') - float('$tg')) <= 3 else 1)" &&
  ok "bright: day, measure $lu at target $tg" || bad "bright: dn $st measure $lu target $tg"
result bright

echo "== owner's control file: live bit rate, forced night, sensor read-back; then a restart key"
VFC_MOCK_REPORT=$W/ctl.report bash "$RUNM" "$BIN" 0 "$W/ctl" > "$W/ctl.out" 2>&1 &
p=$!; sleep 4
printf 'venc.main.bitrate=2048\nisp.daynight=night\nisp.sensor_readback=1\n' > "$W/ctl/capture.conf"
sleep 4
s1=$(statusget ctl isp.dn); m1=$(statusget ctl isp.dn_mode)
rl=$(statusget ctl isp.sensor_lines); hl=$(statusget ctl isp.handed_lines); rr=$(statusget ctl isp.sensor_reads)
sc=$(statusget ctl isp.sensor_code); hc=$(statusget ctl isp.handed_code)
printf 'venc.main.bitrate=2048\nisp.daynight=night\nisp.be=zero\n' > "$W/ctl/capture.conf"
wait $p; rc=$?
[ "$s1" = night ] && [ "$m1" = night ] && ok "isp.daynight=night applied live (dn $s1, mode $m1)" || bad "forced night: $s1 $m1"
grep -q 'venc 0: VBR max 2048 kbit/s' "$W/ctl.log" && ok "venc.main.bitrate=2048 applied live (SET_CHN_ATTR)" || bad "live bit rate"
# the longest exposure is the seed's 2245 lines (the vendor's top step): the gain code tells the
# hand-over from the seed (2245 lines, code 1)
[ "${rr:-0}" -ge 2 ] && [ "$rl" = "$hl" ] && [ "$sc" = "$hc" ] && { [ "$rl" != 2245 ] || [ "$sc" != 1 ]; } &&
  ok "isp.sensor_readback=1: the sensor has the exposure AE handed over ($rl lines, code $sc, $rr reads)" ||
  bad "read-back: sensor $rl/$sc handed $hl/$hc reads $rr"
! grep -q 'snapshots (MJPEG channel)' "$W/ctl.log" && grep -q 'venc 2 at run time: 0 calls' "$W/ctl.report" &&
  ok "snapshots off by default (jpeg.fps=0): the MJPEG channel is never used after the bring-up" || bad "MJPEG used with the defaults"
[ $rc = 75 ] && ok "isp.be change (a restart key): exit 75 (VF_EXIT_RESTART)" || bad "restart key: exit $rc"
result ctl

echo "== snapshots on (jpeg.fps=1, DEVIATIONS.md D15), then off again"
VFC_CONF_INIT='jpeg.fps=1\n' VFC_MOCK_SNAP=1 VFC_MOCK_REPORT=$W/snap.report bash "$RUNM" "$BIN" 11 "$W/snap" > "$W/snap.out" 2>&1 &
p=$!; sleep 6
sf=$(statusget snap streams.snap.frames)
printf 'jpeg.fps=0\n' > "$W/snap/capture.conf"
wait $p; rc=$?                                   # run_mock.sh stops vf-capture (SIGTERM) after 11 s
[ $rc = 0 ] && [ "${sf:-0}" -ge 2 ] && grep -q 'snapshots (MJPEG channel) on' "$W/snap.log" &&
  grep -q 'snapshots (MJPEG channel) off' "$W/snap.log" &&
  grep -q "MJPEG): runs fixqp with the vendor.s qfactor 0" "$W/snap.log" &&
  ok "jpeg.fps=1: MJPEG channel started, fed and drained ($sf JPEGs in snap.jpg), R18's qfactor note logged; jpeg.fps=0 stops it" ||
  bad "snapshots: exit $rc, $sf JPEGs, $(grep snapshots "$W/snap.log")"
grep -qE 'venc 2 at run time: [0-9]+ calls, START_RECV 1, STOP_RECV [12], SEND_FRAME [3-9]' "$W/snap.report" &&
  ok "venc 2: $(grep 'venc 2 at run time' "$W/snap.report" | cut -d: -f2-)" || bad "venc 2 counters: $(grep 'venc 2' "$W/snap.report")"
result snap

echo "== an encoder channel that keeps failing while poll says it is ready: no busy loop, no log flood"
VFC_MOCK_VENC_FAIL=2 VFC_MOCK_REPORT=$W/spin.report bash "$RUNM" "$BIN" 9 "$W/spin" > "$W/spin.out" 2>&1; rc=$?
qe=$(sed -n 's/^venc 1 at run time: .*QUERY_STATUS errors \([0-9]*\)$/\1/p' "$W/spin.report")
nl=$(grep -c 'venc 1: QUERY_STATUS' "$W/spin.log")
[ $rc = 0 ] && [ "${qe:-0}" -gt 20 ] && [ "${qe:-0}" -lt 900 ] && [ "$nl" -le 12 ] &&
  ok "about 6 s of a failing channel: $qe failed reads (5-20 ms apart), $nl log lines, main kept streaming (exit $rc)" ||
  bad "spin: exit $rc, $qe failed reads, $nl log lines"
grep -q 'RESULT PASS' "$W/spin.report" || { bad "spin: kernel model"; cat "$W/spin.report"; }

echo "== only the view channel stops (main keeps streaming): a stall all the same, exit 69"
VFC_MOCK_VENC_FAIL=2 VFC_MOCK_REPORT=$W/vstall.report bash "$RUNM" "$BIN" 20 "$W/vstall" -s 4 > "$W/vstall.out" 2>&1; rc=$?
[ $rc = 69 ] && grep -q 'no encoded frame from venc 1 (view)' "$W/vstall.log" &&
  ok "view stalled, main alive: exit 69 ($(grep -o 'no encoded frame from venc 1 (view) for [0-9]* ms' "$W/vstall.log"))" ||
  bad "view stall: exit $rc $(grep 'no encoded frame' "$W/vstall.log")"
result vstall

echo "== the sensor stops delivering frames after 3 s: exit 69, everything torn down"
VFC_MOCK_STALL=3 VFC_MOCK_REPORT=$W/stall.report bash "$RUNM" "$BIN" 40 "$W/stall" -s 5 > "$W/stall.out" 2>&1; rc=$?
[ $rc = 69 ] && ok "stall: exit 69 (VF_EXIT_HW) after the stall timeout" || bad "stall: exit $rc"
result stall

echo "== stream buffer id changes at 3 s: vf-capture re-maps the ring (the vendor's generation check)"
VFC_MOCK_IDCHANGE=3 VFC_MOCK_REPORT=$W/remap.report bash "$RUNM" "$BIN" 7 "$W/remap" > "$W/remap.out" 2>&1
grep -q 'venc 0: stream buffer id .* re-mapped' "$W/remap.log" && grep -q 'venc 0: .* ring mmaps 3' "$W/remap.report" &&
  ok "buffer id change -> munmap + mmap of the mirrored ring" || bad "re-map: $(grep 'venc 0' "$W/remap.report")"
result remap

echo "== the ISP pipe across restarts (the kernel's state kept in a file, VFC_MOCK_KSTATE; D18)"
rm -f "$W/kstate"
VFC_CONF_INIT='isp.be=regs\n' VFC_MOCK_KSTATE=$W/kstate VFC_MOCK_BE=regs VFC_MOCK_REPORT=$W/re1.report bash "$RUNM" "$BIN" 0 "$W/re1" > "$W/re1.out" 2>&1 &
p=$!; sleep 4
printf 'isp.be=vendor\n' > "$W/re1/capture.conf"
wait $p; rc=$?
[ $rc = 75 ] && [ "$(cut -c1 "$W/kstate")" = 0 ] && grep -q '^ISP pipe: closed' "$W/re1.report" &&
  ok "restart key: exit 75, close(/dev/sys) closed the ISP pipe" || bad "restart key: exit $rc, kernel state $(cat "$W/kstate"), $(grep 'ISP pipe' "$W/re1.report")"
result re1
VFC_MOCK_KSTATE=$W/kstate VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/re2.report bash "$RUNM" "$BIN" 5 "$W/re2" -b vendor > "$W/re2.out" 2>&1; rc=$?
[ $rc = 0 ] && grep -q 'ISP_OPEN_PIPE answered 0x80010010 0 time(s), ISP_CLOSE_PIPE 0' "$W/re2.report" &&
  ok "the next instance (vendor) opens the pipe at once" || bad "after the restart: exit $rc, $(grep 'ISP pipe' "$W/re2.report")"
result re2
VFC_MOCK_KSTATE=$W/kstate VFC_MOCK_KILL9=2 VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/ki1.report bash "$RUNM" "$BIN" 12 "$W/ki1" > "$W/ki1.out" 2>&1; rc=$?
[ $rc = 137 ] && [ "$(cat "$W/kstate")" = "1 1" ] && ok "SIGKILL outside WAIT_FRAME_START: the kernel keeps the pipe open" ||
  bad "SIGKILL: exit $rc, kernel state $(cat "$W/kstate")"
VFC_MOCK_KSTATE=$W/kstate VFC_MOCK_BE=vendor VFC_MOCK_REPORT=$W/ki2.report bash "$RUNM" "$BIN" 5 "$W/ki2" > "$W/ki2.out" 2>&1; rc=$?
[ $rc = 0 ] && grep -q 'W ISP_OPEN_PIPE: 0x80010010, an earlier process left the ISP pipe open' "$W/ki2.log" &&
  grep -q 'ISP_OPEN_PIPE answered 0x80010010 1 time(s), ISP_CLOSE_PIPE 1' "$W/ki2.report" &&
  ok "the next instance closes it (ISP_CLOSE_PIPE once), opens it and runs" || bad "after SIGKILL: exit $rc, $(grep 'ISP pipe' "$W/ki2.report")"
result ki2

echo "== refusal guards (exit 79, no device touched)"
RD=$W/guard; rm -rf "$RD"; mkdir -p "$RD"
VFC_MOCK_REPORT=$W/g0.report bash "$RUNM" "$BIN" 7 "$RD" > /dev/null 2>&1 &
p=$!; sleep 3
case "$BIN" in *arm*) Q=(qemu-arm-static "$BIN") ;; *) Q=("$BIN") ;; esac
VF_RUNDIR=$RD VF_CONF=$RD/x VFC_MOCK_REPORT=$W/g1.report "${Q[@]}" -t "$VF/capture/data/mis4001_2304x1728_20fps.regs" > "$W/g1.log" 2>&1; rc=$?
wait $p
[ $rc = 79 ] && grep -q 'another vf-capture' "$W/g1.log" && grep -q 'bring-up calls matched: 0' "$W/g1.report" &&
  ok "second instance refused (lock held), no device call" || bad "second instance: exit $rc"
R2=$W/guard2; rm -rf "$R2"; mkdir -p "$R2"; : > "$R2/vendor.lock"
VF_RUNDIR=$R2 VF_CONF=$R2/x VFC_MOCK_REPORT=$W/g2.report "${Q[@]}" -t "$VF/capture/data/mis4001_2304x1728_20fps.regs" > "$W/g2.log" 2>&1; rc=$?
[ $rc = 79 ] && grep -q 'vendor.lock exists' "$W/g2.log" && ok "/run/vf/vendor.lock refused" || bad "vendor.lock: exit $rc"
R3=$W/guard3; rm -rf "$R3"; mkdir -p "$R3"
cp /bin/sleep "$W/swann_2505ac"; "$W/swann_2505ac" 20 & sp=$!
sleep 0.5
VF_RUNDIR=$R3 VF_CONF=$R3/x VFC_MOCK_REPORT=$W/g3.report "${Q[@]}" -t "$VF/capture/data/mis4001_2304x1728_20fps.regs" > "$W/g3.log" 2>&1; rc=$?
kill $sp 2>/dev/null; wait $sp 2>/dev/null
[ $rc = 79 ] && grep -q 'swann_2505ac' "$W/g3.log" && ok "a running swann_2505ac refused" || bad "vendor process: exit $rc $(cat "$W/g3.log")"
echo "== R17: vf's own daemons next to vf-capture (a fake /proc tree, VFC_MOCK_PROC)"
FP=$W/fp; RF=$W/guardfp
fakeproc() {                         # fakeproc <pid> <comm> <device>... - one process holding these devices
  local pid=$1 comm=$2; shift 2
  mkdir -p "$FP/$pid/fd"; printf '%s\n' "$comm" > "$FP/$pid/comm"; printf '%s\0' "$comm" > "$FP/$pid/cmdline"
  local n=3 d; for d in "$@"; do ln -s "$d" "$FP/$pid/fd/$n"; n=$((n + 1)); done
}
guardrun() {                         # guardrun <name> <seconds> [file=text]...: rc in $grc
  local n=$1 secs=$2; shift 2
  VFC_RUN_FILES="$*" VFC_MOCK_PROC=$FP VFC_MOCK_REPORT=$W/$n.report \
    bash "$RUNM" "$BIN" "$secs" "$RF" > "$W/$n.out" 2>&1; grc=$?
}
rm -rf "$FP"; mkdir -p "$FP"
fakeproc 4242 vf-npu /dev/npu.0 /dev/vgs /dev/mmz_userdev
fakeproc 4243 vf-audio /dev/ai /dev/ao /dev/acomm
guardrun r17a 7 npu.pid=4242 audio.pid=4243
[ "$grc" = 0 ] && grep -q 'bring-up calls matched: 128 of 128' "$W/r17a.report" &&
  ok "vf-npu and vf-audio on their own devices: vf-capture starts (exit 0, bring-up 128 of 128)" ||
  { bad "R17 a: exit $grc"; tail -4 "$W/r17a.out"; tail -3 "$W/r17a.report"; }
rm -rf "$FP"; mkdir -p "$FP"; fakeproc 4242 vf-npu /dev/npu.0
guardrun r17b 4
[ "$grc" = 79 ] && grep -q '/dev/npu.0' "$W/r17b.out" &&
  ok "vf-npu without /run/vf/npu.pid: refused (79)" || { bad "R17 b: exit $grc"; tail -4 "$W/r17b.out"; }
rm -rf "$FP"; mkdir -p "$FP"; fakeproc 4242 vf-npu /dev/vi
guardrun r17c 4 npu.pid=4242
[ "$grc" = 79 ] && grep -q '/dev/vi - not a device of that vf daemon' "$W/r17c.out" &&
  ok "vf-npu holding /dev/vi (not its device): refused (79)" || { bad "R17 c: exit $grc"; tail -4 "$W/r17c.out"; }
rm -rf "$FP"; mkdir -p "$FP"; fakeproc 4242 python3 /dev/npu.0
guardrun r17d 4 npu.pid=4242
[ "$grc" = 79 ] && ok "a process named python3 in npu.pid holding /dev/npu.0: refused (79)" ||
  { bad "R17 d: exit $grc"; tail -4 "$W/r17d.out"; }
rm -rf "$FP"; mkdir -p "$FP"; fakeproc 4242 vf-npu /dev/npu.0; fakeproc 4300 swann_2505ac /dev/vi
guardrun r17e 4 npu.pid=4242
[ "$grc" = 79 ] && grep -q 'swann_2505ac' "$W/r17e.out" &&
  ok "the vendor app next to vf-npu: still refused (79)" || { bad "R17 e: exit $grc"; tail -4 "$W/r17e.out"; }
rm -rf "$FP"
echo "== mock_variants: $pass passed, $fail failed"
[ $fail = 0 ]
