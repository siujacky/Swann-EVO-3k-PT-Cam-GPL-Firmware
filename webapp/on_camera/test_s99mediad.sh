#!/bin/bash
# SPDX-License-Identifier: MIT
# S99mediad with the camera's own BusyBox (ARM, out of release/v0.8/rootfs.sq, under qemu-arm-static) and a stub
# cctv-mediad, in private user, pid, mount and net namespaces (killall / pidof see only this test).
#     test_s99mediad.sh <S99mediad> <rootfs.sq> <work dir>
set -u
if [ "${1:-}" != --inside ]; then
  exec unshare -r -p -f -m --mount-proc -n --kill-child bash "$0" --inside "$@"
fi
S99=$2 SQ=$3 W=$4
rm -rf "$W"; mkdir -p "$W/bin" "$W/log"
unsquashfs -q -no-xattrs -d "$W/root" "$SQ" bin/busybox > /dev/null 2>&1
BB=$W/root/bin/busybox
[ -f "$BB" ] || { echo "FAIL no busybox in $SQ"; exit 1; }
Q=$(command -v qemu-arm-static) || { echo "FAIL qemu-arm-static missing"; exit 1; }
# every applet the script uses comes from that BusyBox (a wrapper each: no binfmt registration needed)
for a in sh cat sed sleep pidof killall svlogd mkdir rm tr grep nice; do
  printf '#!/bin/sh\nexec %s %s %s "$@"\n' "$Q" "$BB" "$a" > "$W/bin/$a"; chmod +x "$W/bin/$a"
done
printf '#include <unistd.h>\nint main(void) { for (;;) pause(); }\n' > "$W/stub.c"
gcc -O1 -o "$W/cctv-mediad" "$W/stub.c"
echo 'name=x' > "$W/camera.conf"; echo 'network={}' > "$W/wpa.conf"; echo station > "$W/net_mode"
sed -e "s#^BIN=.*#BIN=$W/cctv-mediad#" -e "s#^CONF=.*#CONF=$W/camera.conf#" -e "s#^WPA=.*#WPA=$W/wpa.conf#" \
    -e "s#^OFFF=.*#OFFF=$W/off#" -e "s#^SUPF=.*#SUPF=$W/sup#" -e "s#^LOGD=.*#LOGD=$W/log/mediad#" -e "s#/tmp/net_mode#$W/net_mode#" "$S99" > "$W/S99mediad"
HOSTPATH=$PATH
s99() { PATH="$W/bin" "$Q" "$BB" sh "$W/S99mediad" "$1"; }
pids() { PATH=$HOSTPATH pgrep -x cctv-mediad | tr '\n' ' ' | sed 's/ $//'; }
nloops() { PATH=$HOSTPATH pgrep -f 'S99mediad start' | wc -l; }
wait_for() { for _ in $(seq 1 $(($2 * 10))); do if [ "$1" = up ]; then [ -n "$(pids)" ] && return 0; else [ -z "$(pids)" ] && return 0; fi; sleep 0.1; done; return 1; }
fails=0
check() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1 (pids '$(pids)', loops $(nloops))"; fails=$((fails + 1)); fi; }

s99 start > /dev/null; wait_for up 5
check "start: one daemon, two loops" '[ "$(pids | wc -w)" = 1 ] && [ "$(nloops)" = 2 ]'
p1=$(pids)
out=$(s99 start)
check "a second start does nothing" '[ "$(pids)" = "$p1" ] && [ "$(nloops)" = 2 ] && case $out in *already*) true ;; *) false ;; esac'
check "status: running" 's99 status | grep -q "running (pid $p1)"'
kill "$p1"; wait_for down 1; wait_for up 5
check "a daemon that dies is restarted" '[ -n "$(pids)" ] && [ "$(pids)" != "$p1" ]'
echo 'mediad=0' >> "$W/camera.conf"; wait_for down 7
check "mediad=0: stopped within 6 s (a daemon that does not see it by itself)" '[ -z "$(pids)" ]'
sleep 4
check "...and not restarted" '[ -z "$(pids)" ] && [ "$(nloops)" = 2 ]'
echo 'mediad=1' >> "$W/camera.conf"; wait_for up 7
check "mediad=1 (the last line counts): started again" '[ -n "$(pids)" ]'
: > "$W/off"; wait_for down 7
check "RAM off-flag stops daemon even when camera.conf says mediad=1" '[ -z "$(pids)" ]'
rm -f "$W/off"; wait_for up 7
check "removing RAM off-flag starts it again" '[ -n "$(pids)" ]'
echo 'media=0' >> "$W/camera.conf"; sleep 6
check "media= (the vf stack's own key) does not touch it" '[ -n "$(pids)" ]'
echo setup > "$W/net_mode"; wait_for down 7
check "setup hotspot open: stopped within 6 s" '[ -z "$(pids)" ]'
echo station > "$W/net_mode"; wait_for up 7
check "setup over: started again" '[ -n "$(pids)" ]'
mv "$W/wpa.conf" "$W/wpa.off"; wait_for down 7
check "no Wi-Fi configured (factory reset): stopped" '[ -z "$(pids)" ]'
mv "$W/wpa.off" "$W/wpa.conf"; wait_for up 7
out=$(s99 stop); wait_for down 1
check "stop: ended" '[ -z "$(pids)" ] && [ "$(nloops)" = 0 ]'
sleep 7
check "...and it stays stopped (the loops are gone)" '[ -z "$(pids)" ] && [ "$(nloops)" = 0 ]'
check "status: stopped, not supervised" 's99 status | grep -q "stopped, not supervised"'
sleep 60 & other=$!
echo "$other" > "$W/sup"; s99 stop > /dev/null
check "a stale pid in the pid file that is another program is left alone" 'kill -0 $other 2>/dev/null'
kill $other
s99 start > /dev/null; wait_for up 5
check "start after stop works" '[ "$(pids | wc -w)" = 1 ] && [ "$(nloops)" = 2 ]'
mkdir "$W/log/x"; cp "$W/log/mediad/config" "$W/log/x/"          # (the running svlogd holds its own directory)
for i in $(seq 1 4000); do echo "cctv-mediad: a log line that is about as long as the real ones are, $i"; done |
  PATH="$W/bin" "$Q" "$BB" svlogd -tt "$W/log/x" 2> /dev/null
n=$(cat "$W"/log/x/current "$W"/log/x/@* 2>/dev/null | wc -c)
check "the log stays within 64 KiB ($n bytes after 4000 lines)" '[ "$n" -gt 30000 ] && [ "$n" -le 65536 ]'
s99 stop > /dev/null
echo "$([ $fails = 0 ] && echo 'S99mediad: all passed' || echo "S99mediad: $fails FAILED")"
[ $fails = 0 ]
