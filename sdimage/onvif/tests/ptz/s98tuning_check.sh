#!/bin/bash
# The INTEGRATION.md change to S98tuning: does it switch the vendor app's own pan/tilt calibration
# off (/tmp/booted made before the app starts) unless camera.conf says ptz_calibrate=app - and
# only when /usr/sbin/onvifd is one that calibrates (its binary names /tmp/cctv_ptz_cal; v0.7's
# does not, and with it the app must keep calibrating)? Runs the script with the image's BusyBox
# (ARM, under qemu-arm-static) in a private user/mount namespace (tmpfs over /tmp, /mnt and
# /usr/sbin); nothing outside changes. Before the change is applied this FAILS.
#   wsl -d Ubuntu-24.04 -- bash /mnt/c/cctv-1/sdimage/onvif/tests/ptz/s98tuning_check.sh \
#       [S98tuning] [busybox] [onvifd that calibrates] [onvifd that does not (v0.7)]
set -u
S98=$(readlink -f "${1:-/mnt/c/cctv-1/sdimage/overlay/etc/init.d/S98tuning}")
BB=$(readlink -f "${2:-/mnt/c/cctv-1/sdimage/busybox/busybox}")
NEW=$(readlink -f "${3:-/mnt/c/cctv-1/sdimage/onvif/build/onvifd}")
OLD=$(readlink -f "${4:-/mnt/c/cctv-1/sdimage/release/v0.7/onvifd}")
T=$(mktemp -d "$HOME/s98check.XXXXXX")
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
cp "$BB" "$T/busybox"                         # (BB may live under /mnt, which the test covers)
cp "$NEW" "$T/onvifd.new"; cp "$OLD" "$T/onvifd.old"
for a in sh sed mkdir mount cat cmp echo rm grep; do
  printf '#!/bin/sh\nexec qemu-arm-static %s %s "$@"\n' "$T/busybox" "$a" > "$T/bin/$a"; chmod +x "$T/bin/$a"
done
cp "$S98" "$T/S98tuning"
unshare -rm bash -c '
  T='"$T"'
  export PATH=$T/bin:/usr/bin:/bin
  pass=0; fail=0
  ck() { if [ "$2" = 1 ]; then echo "PASS $1"; pass=$((pass+1)); else echo "FAIL $1"; fail=$((fail+1)); fi; }
  run() {                                     # $1 = camera.conf content ("-" = no file), $2 = onvifd (new|old|none)
    for d in /tmp /mnt /usr/sbin; do umount -l $d 2>/dev/null; mount -t tmpfs none $d; done
    mkdir -p /mnt/sdcard/boot /mnt/config /mnt/persist/cctv /mnt/data
    printf "{\"Motion Tracking\":0,\"Highlight Detection\":1,\"Live Video Quality\":0}" > /mnt/config/swann_config.dat
    [ "$1" = "-" ] || printf "%b" "$1" > /mnt/persist/cctv/camera.conf
    [ "${2:-new}" = none ] || cp $T/onvifd.${2:-new} /usr/sbin/onvifd
    $T/bin/sh $T/S98tuning start > $T/out.txt 2>&1
  }
  run "name=cam\n"
  ck "default (no ptz_calibrate): /tmp/booted made (vendor app calibration off)" $([ "$(cat /tmp/booted 2>/dev/null)" = 123 ] && echo 1)
  ck "default: boot line says ptz_calibrate=auto" $(grep -q "ptz_calibrate=auto)" $T/out.txt && echo 1)
  ck "rest of S98tuning still works (curated dev.ini, Live Video Quality 2)" $(grep -q "bitrateSd=1536" /tmp/devini/dev.ini \
     && grep -q "\"Live Video Quality\":2" /mnt/config/swann_config.dat && echo 1)
  run "ptz_calibrate=app\ntracking=1\n"
  ck "ptz_calibrate=app: no /tmp/booted (the vendor app calibrates, as before)" $([ ! -e /tmp/booted ] && echo 1)
  ck "ptz_calibrate=app: boot line says so; tracking still applied" $(grep -q "ptz_calibrate=app)" $T/out.txt \
     && grep -q "\"Motion Tracking\":1" /mnt/config/swann_config.dat && echo 1)
  run "ptz_calibrate=off\n"
  ck "ptz_calibrate=off: /tmp/booted made" $([ -e /tmp/booted ] && echo 1)
  run "ptz_calibrate=app\nptz_calibrate=auto\n"
  ck "the last ptz_calibrate line wins (as onvifd reads it)" $([ -e /tmp/booted ] && echo 1)
  run "ptz_calibrate=app \n"
  ck "a malformed value counts as auto, as in onvifd (file made)" $([ -e /tmp/booted ] && echo 1)
  run "-"
  ck "no camera.conf (after a factory reset): /tmp/booted made" $([ -e /tmp/booted ] && echo 1)
  run "name=cam\n" old
  ck "v0.7 onvifd (does not calibrate): no /tmp/booted - the vendor app keeps calibrating; boot line says why" \
     $([ ! -e /tmp/booted ] && grep -q "ptz_calibrate=app (this onvifd does not calibrate)" $T/out.txt && echo 1)
  run "ptz_calibrate=off\n" old
  ck "v0.7 onvifd with ptz_calibrate=off: no /tmp/booted either" $([ ! -e /tmp/booted ] && echo 1)
  run "name=cam\n" none
  ck "no /usr/sbin/onvifd: no /tmp/booted" $([ ! -e /tmp/booted ] && echo 1)
  echo; echo "$pass/$((pass+fail)) passed"
  [ $fail -eq 0 ]
'
