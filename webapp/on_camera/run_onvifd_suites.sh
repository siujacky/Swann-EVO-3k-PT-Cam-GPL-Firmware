#!/bin/bash
# SPDX-License-Identifier: MIT
# The existing onvifd suites (sdimage/onvif/tests: integration, http_stall, ptz, and the end-to-end parts of gpio_min
# and wpactl_min) against the patched ARM onvifd, under qemu-arm-static in private namespaces. Required before a RAM test. sdimage/ is only read: the runners with
# a fixed work directory run as copies with one of their own (so that another run of them is not disturbed).
#     bash webapp/on_camera/run_onvifd_suites.sh [onvifd, default out/onvifd-v09]        (about 8 minutes)
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SD=$(cd "$HERE/../../sdimage" && pwd)
BIN=$(readlink -f "${1:-$HERE/out/onvifd-v09}")
W=$(mktemp -d "$HOME/.cache/cctv-suites.XXXXXX")
trap 'rm -rf "$W"' EXIT
echo "== $(md5sum "$BIN")"
fail=0
report() {   # <name> <log> <exit code>
  local p f; p=$(grep -c '^PASS' "$2"); f=$(grep -c '^FAIL' "$2")
  echo "$1: $p passed, $f failed, exit code $3"
  grep '^FAIL' "$2" | head -20
  if [ "$3" != 0 ] || [ "$f" != 0 ] || [ "$p" = 0 ]; then fail=1; tail -n 15 "$2"; fi
}
sed "s#^T=\$HOME/cctv-ittest#T=$W/it#" "$SD/onvif/tests/integration/run.sh" > "$W/it.sh"
grep -q "^T=$W/it" "$W/it.sh" || { echo "integration/run.sh has changed: T= not found"; exit 1; }
timeout 900 bash "$W/it.sh" "$BIN" > "$W/it.log" 2>&1; report integration "$W/it.log" $?
mkdir "$W/st"; cp "$SD/onvif/tests/http_stall/stall.py" "$W/st/"
sed "s#^T=\$HOME/cctv-stalltest#T=$W/stall#" "$SD/onvif/tests/http_stall/run.sh" > "$W/st/run.sh"
grep -q "^T=$W/stall" "$W/st/run.sh" || { echo "http_stall/run.sh has changed: T= not found"; exit 1; }
timeout 400 bash "$W/st/run.sh" "$BIN" > "$W/st.log" 2>&1; report http_stall "$W/st.log" $?
timeout 1300 bash "$SD/onvif/tests/ptz/run.sh" "$BIN" > "$W/ptz.log" 2>&1; report ptz "$W/ptz.log" $?
for t in gpio_min wpactl_min; do
  timeout 300 bash "$SD/onvif/tests/$t/onvifd_e2e.sh" "$BIN" > "$W/$t.log" 2>&1; report "$t" "$W/$t.log" $?
done
[ $fail = 0 ] && echo "== ALL ONVIFD SUITES PASSED" || echo "== FAILED"
exit $fail
