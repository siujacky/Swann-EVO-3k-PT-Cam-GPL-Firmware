#!/bin/bash
# Do the calibration tests catch a broken onvifd? Builds deliberately broken variants (one change
# each, applied to a copy of sdimage/onvif) and runs the scenarios that must notice it; every
# variant has to FAIL there. Nothing in the source tree changes.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ptz/mutants.sh [name ...]
# Needs the zig venv of sdimage/onvif/ptz/build_onvifd.sh (~/cctv-zig, zig 0.17.1). About 7 minutes.
set -u
here=$(cd "$(dirname "$0")" && pwd)
SRC=$(cd "$here/../.." && pwd)
Z=${ZIG_VENV:-$HOME/cctv-zig}
[ -x "$Z/bin/python" ] || Z=$(getent passwd "$(id -un)" | cut -d: -f6)/cctv-zig   # (HOME redirected)
W=$(mktemp -d "$HOME/ptz_mut.XXXXXX")
trap 'rm -rf "$W"' EXIT
# name | scenarios that must fail | python: old -> new (exact text, must occur once)
MUTANTS=(
  "no_wait|api|if (a->moving) {|if (0 && a->moving) {"
  "pan_first|api|{ { &g_tilt, \"tilt\" }, { &g_pan, \"pan\" } };|{ { &g_pan, \"pan\" }, { &g_tilt, \"tilt\" } };"
  "no_half|api|snprintf(c, sizeof c, \"2 %ld,%d\", -T / 2, CAL_US);|snprintf(c, sizeof c, \"2 %ld,%d\", -T, CAL_US);"
  "no_csrf|api|if (strcmp(csrf, \"1\")) {|if (strcmp(csrf, \"1\") && strcmp(path, \"/api/ptz/calibrate\")) {"
  "no_login|api|if (!http_authorized(authz, method, target, &stale)) {|if (strcmp(path, \"/api/ptz/calibrate\") && !http_authorized(authz, method, target, &stale)) {"
  "no_refuse|boot|if (arrow && cal_running) {|if (0) {"
  "no_onvif_refuse|boot|} else if (cal_running && (!strcmp(A, \"ContinuousMove\")|} else if (0 && (!strcmp(A, \"ContinuousMove\")"
  "setpreset_not_refused|boot|!strcmp(A, \"SetPreset\"))) {|!strcmp(A, \"SetPresetX\"))) {"
  "stop_moves_motor|boot|if (!cal_running) { ptz_stop(); return; }|{ ptz_stop(); return; }"
  "no_verify|interfere|if (a->pos != cal_expect) {|if (0) {"
  "no_zero_readback|interfere|a->pos != 0 |0 "
  "no_deadline|timeout|if (now > cal_move_until) {|if (0) {"
  "overflow|nolimits|return span > 0 && span < 10000000LL;|return a->max > a->min && a->max - a->min < 10000000L;"
  "tilt_window_1000|nolimits|long w = a->total / 2 < 1000 ? a->total / 2 : 1000;|long w = 1000;"
  "every_start|respawn|    if (last == CAL_R_OK) {|    if (0) {"
  "unreadable_state_runs|respawn|    if (last < 0) {|    if (0) {"
  "ignore_booted|modes|if (access(APP_BOOTED, F_OK) != 0) return|if (0) return"
  "blocking_wait|boot|cal_next = now + CAL_POLL_MS;\n            return;\n        }\n        if (a->pos|while (axis_read(a) && a->moving) usleep(20000);\n            cal_next = now;\n            return;\n        }\n        if (a->pos"
  "spin|boot|if (ct < timeout) timeout = ct > 0 ? (long)ct : 0;|timeout = 0; (void)ct;"
  "poll_every_pass|boot|            cal_next = now + CAL_POLL_MS;\n            return;\n        }\n        if (a->pos|            cal_next = now;\n            return;\n        }\n        if (a->pos"
  "no_run_count|crashloop|    if (!by_api) cal_auto_n++;\n|"
  "crash_leaves_moving|crashloop|    if (last == CAL_R_RUNNING) {                     /*|    if (0) {                     /*"
  "result_not_saved|truth|    cal_save(result);\n    if (retry) {|    if (retry) {"
  "no_second_try|retry|if (cal_auto_n < CAL_AUTO_MAX) retry = 1;|if (0) retry = 1;"
  "abort_keeps_retry|retry|    if (!cal_retry_at) return 0;|    if (1) return 0;"
  "no_pause|cooldown|} else if (cal_end_ms > 0 && now - cal_end_ms < cal_gap_ms) {|} else if (0) {"
  "untouched_axis_stopped|abort|    if (cal_touched & bit) {\n        axis_write(a, \"3\");|    if (1) {\n        axis_write(a, \"3\");"
)
want=("$@")
caught=0; total=0; bad=()
for m in "${MUTANTS[@]}"; do
  IFS='|' read -r name scen old new <<< "$m"
  if [ ${#want[@]} -gt 0 ] && [[ ! " ${want[*]} " == *" $name "* ]]; then continue; fi
  total=$((total + 1))
  rm -rf "$W/src"; mkdir -p "$W/src"
  cp "$SRC"/*.c "$SRC"/*.h "$W/src/"
  if ! python3 -I - "$W/src/onvifd.c" "$old" "$new" <<'PY'
import sys
p, old, new = sys.argv[1], sys.argv[2].replace("\\n", "\n"), sys.argv[3].replace("\\n", "\n")
s = open(p).read()
if s.count(old) != 1:
    sys.exit("pattern found %d times: %r" % (s.count(old), old))
open(p, "w").write(s.replace(old, new))
PY
  then echo "MUTANT $name: pattern not found - mutant list out of date"; bad+=("$name(pattern)"); continue; fi
  if ! (cd "$W/src" && "$Z/bin/python" -m ziglang cc -target arm-linux-musleabihf -mcpu=cortex_a7 -Os -static -w \
        -o "$W/onvifd.$name" onvifd.c cctv_crypto.c cctv_auth.c dhcpd_min.c dnscap_min.c mdns_min.c wpactl_min.c gpio_min.c); then
    echo "MUTANT $name: does not build"; bad+=("$name(build)"); continue
  fi
  bash "$here/run.sh" "$W/onvifd.$name" $scen > "$W/$name.log" 2>&1; rc=$?
  fails=$(grep -c '^FAIL' "$W/$name.log")
  if [ $rc -ne 0 ] && [ "$fails" -gt 0 ]; then
    caught=$((caught + 1))
    echo "MUTANT $name: caught by '$scen' ($fails failed), e.g. $(grep -m1 '^FAIL' "$W/$name.log" | cut -c1-150)"
  else
    echo "MUTANT $name: NOT caught by '$scen' (rc $rc)"; bad+=("$name")
  fi
done
echo
echo "$caught/$total broken variants caught${bad:+ - not caught: ${bad[*]}}"
[ "$caught" -eq "$total" ]
