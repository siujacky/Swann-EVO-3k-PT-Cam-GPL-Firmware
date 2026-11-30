#!/bin/bash
# SPDX-License-Identifier: MIT
# init_switch.sh <unpacked rootfs-vftest tree> <workdir> - the media switch of the vf test rootfs, run
# by the image's own BusyBox (ARM, through binfmt: tests/binfmt.sh on) in a chroot inside a user +
# mount + pid + net namespace. Each scenario gets fresh /run, /tmp, /var, /mnt/persist, a kernel
# command line of its own (bind-mounted over /proc/cmdline) and a stub vendor app in /mnt/app:
#   1 default (no cctv_media, no media=):  v0.8 behaviour - the vendor app starts, S99vf does nothing
#   2 cctv_media=vf:                        the vendor app does NOT start; vf-capture + vf-rtspd run under
#                                           vf-supervise; vf-capture (no hardware here) exits 69 and is
#                                           scheduled again in 30 s; vf-rtspd listens; /tmp/booted exists
#   3 camera.conf media=vf, no console:     vf + the crash guard file; the next boot is vendor (guard),
#                                           the one after vf again
#   4 media=vf + console=ttyAMA0:           vf, no guard file
#   5 cctv_media=vendor + media=vf:         vendor
#   6 back-off by exit code (stub daemon):  1 -> 1 s, 1 -> 2 s, 75 -> 0 s, 79 -> 10 s; S99vf stop ends all
#   7 S99vf start while swann_2505ac runs:  refused
#   8 no wpa.conf (setup mode):             nothing starts until Wi-Fi is configured, then the stack
#   9 media=vf flash boot, no video:        vf-guard hands the boot to the vendor app (S99vf stop, vendor.lock,
#                                           S99camera.v08), keeps vf-trying: the next boot is a vendor boot
#  10 media=vf flash boot, video (stubs):   "video up", crash guard passed (vf-trying removed); then the
#                                           frames stop: after VF_GUARD_DOWN_S the vendor app takes over
#  11 cctv_media=vf, no video:              vf-guard only reports ("no fallback"), the stack keeps running
#  12 media=vf, vf-capture cannot be stopped: vf-guard reboots instead of starting the vendor app next to it
set -u
TREE=$1; W=$2
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "  ok   $*"; }
bad() { fail=$((fail + 1)); echo "  FAIL $*"; }
[ -e /proc/sys/fs/binfmt_misc/vf-qemu-arm ] || { echo "ERROR: qemu-arm is not in binfmt_misc (tests/binfmt.sh on, as root)"; exit 2; }
[ -x "$TREE/bin/busybox" ] || { echo "ERROR: $TREE is not an unpacked rootfs"; exit 2; }
mkdir -p "$W"
# stub daemons that write healthy status files (the guard only reads the daemons' own counters)
mkdir -p "$W/stubs"
cat > "$W/stubs/capture-ok" <<'EOS'
#!/bin/sh
# stub vf-capture: status every second, main + view frames +20 (frozen while /tmp/stall exists)
mkdir -p /run/vf/status
n=0
trap "exit 0" TERM
while :; do
  [ -e /tmp/stall ] || n=$((n + 20))
  m=$(awk '{ printf "%d", $1 * 1000 }' /proc/uptime)
  printf '{"v":1,"daemon":"capture","pid":%d,"state":"running","mono_ms":%s,"streams":{"main":{"w":2304,"frames":%d},"view":{"w":960,"frames":%d},"snap":{"frames":0}},"isp":{}}\n' $$ "$m" $n $n > /run/vf/status/capture.json.t
  mv /run/vf/status/capture.json.t /run/vf/status/capture.json
  sleep 1
done
EOS
cat > "$W/stubs/rtspd-ok" <<'EOS'
#!/bin/sh
mkdir -p /run/vf/status
trap "exit 0" TERM
while :; do
  m=$(awk '{ printf "%d", $1 * 1000 }' /proc/uptime)
  printf '{"v":1,"daemon":"rtspd","pid":%d,"state":"running","mono_ms":%s,"port":554,"clients":[]}\n' $$ "$m" > /run/vf/status/rtspd.json.t
  mv /run/vf/status/rtspd.json.t /run/vf/status/rtspd.json
  sleep 1
done
EOS
cat > "$W/stubs/vf-capture" <<'EOS'
#!/bin/sh
# a process called vf-capture that no pid file knows and that ignores TERM (stands in for one stuck in the kernel)
trap "" TERM
while :; do sleep 1; done
EOS
chmod 755 "$W/stubs/"*

# scenario <name> <cmdline> <camera.conf media or -> <inner commands (run by the image's sh)>
scenario() {
  local name=$1 cmdline=$2 media=$3 body=$4 S=$W/$1
  rm -rf "$S"; mkdir -p "$S/root" "$S/run" "$S/tmp" "$S/var" "$S/persist/cctv" "$S/out"
  [ -d "$W/persist.$name" ] && cp -a "$W/persist.$name/." "$S/persist/"
  cp -a "$TREE/." "$S/root/"
  cp -a "$W/stubs" "$S/root/stubs"
  echo "$cmdline" > "$S/cmdline"
  printf 'admin_user=admin\n' > "$S/persist/cctv/camera.conf"
  [ "$media" != - ] && echo "media=$media" >> "$S/persist/cctv/camera.conf"
  printf 'network={\n}\n' > "$S/persist/cctv/wpa.conf"
  printf '#!/bin/sh\necho started > /tmp/vendor.ran\nexec sleep 600\n' > "$S/root/mnt/app/swann_2505ac"
  chmod 755 "$S/root/mnt/app/swann_2505ac"
  : > "$S/console.log"; : > "$S/kmsg.log"
  printf '%s\n' "$body" > "$S/root/test.sh"
  unshare -r -m -p -f -n bash -c '
    S=$1; R=$S/root
    mount -t proc proc "$R/proc" && mount --bind "$S/cmdline" "$R/proc/cmdline" || exit 90
    for d in run tmp var; do mount --bind "$S/$d" "$R/$d"; done
    mount --bind "$S/persist" "$R/mnt/persist"
    mount --bind "$S/out" "$R/out" 2>/dev/null || { mkdir -p "$R/out"; mount --bind "$S/out" "$R/out"; }
    mount --rbind /dev "$R/dev"                    # the host devtmpfs (a new tmpfs would be nodev)
    mount --bind "$S/console.log" "$R/dev/console"
    mount --bind "$S/kmsg.log" "$R/dev/kmsg"
    ip link set lo up 2>/dev/null
    chroot "$R" /bin/sh /test.sh > "$S/out/stdout.txt" 2>&1
    echo $? > "$S/out/rc"
  ' _ "$S"
}

echo "== 1: default - v0.8 behaviour"
scenario s1 "mem=67M console=null root=/dev/ram0" - '
/etc/init.d/S99camera start
/etc/init.d/S99vf start
sleep 2
cat /run/vf/media.mode > /out/mode
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor
pidof vf-capture vf-rtspd > /out/vfpids
[ -e /run/vf/vendor.lock ] && echo yes > /out/vlock
'
S=$W/s1/out
grep -q '^vendor default' "$S/mode" 2>/dev/null && ok "mode: vendor (default)" || bad "mode: $(cat "$S/mode" 2>/dev/null)"
[ -s "$S/vendor" ] && ok "the vendor app was started (v0.8's S99camera unchanged)" || bad "vendor app not started: $(cat "$S/stdout.txt")"
[ ! -s "$S/vfpids" ] && ok "S99vf started nothing" || bad "vf daemons running in vendor mode"
[ -s "$S/vlock" ] && ok "/run/vf/vendor.lock marks the vendor boot" || bad "no vendor.lock"

echo "== 2: cctv_media=vf on the kernel command line"
scenario s2 "mem=67M console=ttyAMA0,115200 cctv_media=vf" - '
/etc/init.d/S99camera start > /out/s99camera.txt
/etc/init.d/S99vf start > /out/s99vf.txt
sleep 6
cat /run/vf/media.mode > /out/mode
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor
[ -e /tmp/booted ] && echo yes > /out/booted
pidof vf-rtspd > /out/rtspd
cat /var/log/vf-capture/current > /out/caplog 2>/dev/null
cat /var/log/vf-rtspd/current > /out/rtsplog 2>/dev/null
netstat -ltn > /out/netstat 2>/dev/null
/etc/init.d/S99vf stop > /out/stop.txt
sleep 1
pidof vf-rtspd vf-capture vf-supervise vf-guard > /out/after_stop
'
S=$W/s2/out
grep -q '^vf kernel command line' "$S/mode" 2>/dev/null && ok "mode: vf (cctv_media=vf)" || bad "mode: $(cat "$S/mode" 2>/dev/null)"
[ ! -s "$S/vendor" ] && ok "the vendor app was NOT started" || bad "vendor app started in vf mode"
grep -q 'swann_2505ac is not started' "$S/s99camera.txt" && ok "S99camera says why" || bad "S99camera: $(cat "$S/s99camera.txt")"
[ -s "$S/booted" ] && ok "/tmp/booted made (onvifd calibrates pan/tilt)" || bad "no /tmp/booted"
[ -s "$S/rtspd" ] && grep -q ':554 ' "$S/netstat" && ok "vf-rtspd runs and listens on :554" || bad "vf-rtspd: $(cat "$S/rtsplog") $(cat "$S/netstat")"
grep -q 'vf-capture: E open /dev/i2c-0\|sensor probe' "$S/caplog" && grep -q 'exited with 69 .* restart in 30 s' "$S/caplog" &&
  ok "vf-capture ran (no hardware here: exit 69, next try in 30 s)" || bad "vf-capture log: $(cat "$S/caplog")"
[ ! -s "$S/after_stop" ] && ok "S99vf stop: supervisors, daemons and vf-guard gone" || bad "after stop: $(cat "$S/after_stop")"

echo "== 3: camera.conf media=vf (flash boot: crash guard)"
scenario s3 "mem=67M console=null" vf '
/etc/init.d/S99camera start; /etc/init.d/S99vf start; sleep 1
cat /run/vf/media.mode > /out/mode; ls /mnt/persist/cctv > /out/persist
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor
'
S=$W/s3/out
grep -q '^vf camera.conf media=vf$' "$S/mode" && grep -q '^vf-trying$' "$S/persist" && [ ! -s "$S/vendor" ] &&
  ok "boot 1: vf, crash-guard file /mnt/persist/cctv/vf-trying" || bad "boot 1: $(cat "$S/mode") / $(cat "$S/persist")"
mkdir -p "$W/persist.s3b"; cp -a "$W/s3/persist/." "$W/persist.s3b/"
scenario s3b "mem=67M console=null" vf '
/etc/init.d/S99camera start; /etc/init.d/S99vf start; sleep 1
cat /run/vf/media.mode > /out/mode; ls /mnt/persist/cctv > /out/persist
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor
'
S=$W/s3b/out
grep -q '^vendor crash guard' "$S/mode" && ! grep -q vf-trying "$S/persist" && [ -s "$S/vendor" ] &&
  grep -q 'last vf boot did not run 10 minutes with video' "$W/s3b/kmsg.log" &&
  ok "boot 2 (boot 1 ended early): vendor app, guard file removed, kmsg line" || bad "boot 2: $(cat "$S/mode") $(cat "$S/persist")"
mkdir -p "$W/persist.s3c"; cp -a "$W/s3b/persist/." "$W/persist.s3c/"
scenario s3c "mem=67M console=null" vf '
/etc/init.d/S99camera start; sleep 1; cat /run/vf/media.mode > /out/mode
'
grep -q '^vf camera.conf media=vf$' "$W/s3c/out/mode" && ok "boot 3: vf again" || bad "boot 3: $(cat "$W/s3c/out/mode")"

echo "== 4: media=vf with the serial console (RAM test / maintenance): no guard"
scenario s4 "mem=67M console=ttyAMA0,115200" vf '
/etc/init.d/S99camera start; sleep 1; cat /run/vf/media.mode > /out/mode; ls /mnt/persist/cctv > /out/persist
'
grep -q '^vf camera.conf media=vf (serial console' "$W/s4/out/mode" && ! grep -q vf-trying "$W/s4/out/persist" &&
  ok "vf without a guard file" || bad "s4: $(cat "$W/s4/out/mode")"

echo "== 5: cctv_media=vendor wins over media=vf"
scenario s5 "mem=67M console=null cctv_media=vendor" vf '
/etc/init.d/S99camera start; /etc/init.d/S99vf start; sleep 1; cat /run/vf/media.mode > /out/mode
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor; pidof vf-rtspd > /out/rtspd
'
grep -q '^vendor kernel command line' "$W/s5/out/mode" && [ -s "$W/s5/out/vendor" ] && [ ! -s "$W/s5/out/rtspd" ] &&
  ok "vendor" || bad "s5: $(cat "$W/s5/out/mode")"

echo "== 6: vf-supervise back-off (stub daemon: exit 1, 1, 75, 79, then runs)"
scenario s6 "mem=67M console=null cctv_media=vf" - '
cat > /usr/bin/vf-capture <<EOS
#!/bin/sh
n=\$(cat /tmp/n 2>/dev/null || echo 0); n=\$((n + 1)); echo \$n > /tmp/n
echo "stub run \$n at \$(cut -d. -f1 /proc/uptime)"
case \$n in 1|2) exit 1 ;; 3) exit 75 ;; 4) exit 79 ;; esac
trap "echo stub got TERM; exit 0" TERM
while :; do sleep 1; done
EOS
chmod 755 /usr/bin/vf-capture
/etc/init.d/S99camera start; /etc/init.d/S99vf start
sleep 16
cat /var/log/vf-capture/current > /out/log
/etc/init.d/S99vf stop > /out/stop.txt
sleep 1
cat /var/log/vf-capture/current > /out/log2
pidof vf-supervise > /out/after
'
S=$W/s6/out
grep -q 'exited with 1 after .* restart in 1 s' "$S/log" && grep -q 'exited with 1 after .* restart in 2 s' "$S/log" &&
  grep -q 'exited with 75 after .* restart in 0 s' "$S/log" && grep -q 'exited with 79 after .* restart in 10 s' "$S/log" &&
  grep -q 'stub run 5' "$S/log" && ok "back-off 1 s, 2 s, 0 s (75), 10 s (79), then running" || bad "back-off: $(cat "$S/log")"
grep -q 'stub got TERM' "$S/log2" && [ ! -s "$S/after" ] && ok "S99vf stop: TERM reached the daemon, supervisors ended" || bad "stop: $(cat "$S/log2") / $(cat "$S/after")"

echo "== 7: S99vf start while swann_2505ac runs"
scenario s7 "mem=67M console=null cctv_media=vf" - '
cat > /mnt/app/swann_2505ac <<EOS
#!/bin/sh
while :; do sleep 1; done
EOS
/mnt/app/swann_2505ac < /dev/null > /dev/null 2>&1 &
sleep 1
pidof swann_2505ac > /out/vendorpid
/etc/init.d/S99vf start > /out/s99vf.txt; sleep 1; pidof vf-rtspd > /out/rtspd
'
[ -s "$W/s7/out/vendorpid" ] && grep -q 'swann_2505ac runs - the vendor-free stack is NOT started' "$W/s7/out/s99vf.txt" &&
  [ ! -s "$W/s7/out/rtspd" ] && ok "refused next to the vendor app" || bad "s7: $(cat "$W/s7/out/s99vf.txt" "$W/s7/out/stdout.txt")"

echo "== 8: setup mode (no wpa.conf): the stack waits, as v0.8's vendor app does, and starts once Wi-Fi is configured"
scenario s8 "mem=67M console=null cctv_media=vf" - '
rm -f /mnt/persist/cctv/wpa.conf
/etc/init.d/S99camera start; /etc/init.d/S99vf start; sleep 3
pidof vf-rtspd > /out/before
echo "network={" > /mnt/persist/cctv/wpa.conf; sleep 8
pidof vf-rtspd > /out/after
/etc/init.d/S99vf stop > /dev/null; sleep 1
pidof vf-rtspd vf-supervise > /out/stopped
'
[ ! -s "$W/s8/out/before" ] && [ -s "$W/s8/out/after" ] && [ ! -s "$W/s8/out/stopped" ] &&
  ok "no RTSP server while no Wi-Fi is configured; started within 8 s of wpa.conf; stop ends it" ||
  bad "s8: before '$(cat "$W/s8/out/before")' after '$(cat "$W/s8/out/after")' stopped '$(cat "$W/s8/out/stopped")'"

echo "== 9: camera.conf media=vf (flash boot), no video (no hardware here): the vendor app takes over"
scenario s9 "mem=67M console=null" vf '
export VF_GUARD_PERIOD=1 VF_GUARD_FIRST_S=5
/etc/init.d/S99camera start > /out/s99camera.txt; /etc/init.d/S99vf start > /out/s99vf.txt
sleep 3; [ -e /tmp/booted ] && echo yes > /out/booted_before
sleep 13
cat /run/vf/media.mode > /out/mode; ls /mnt/persist/cctv > /out/persist
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor
[ -e /run/vf/vendor.lock ] && echo yes > /out/vlock
[ -e /tmp/booted ] && echo yes > /out/booted_after
pidof vf-rtspd vf-capture vf-supervise vf-guard > /out/vfpids
cat /var/log/vf-guard.log > /out/guardlog 2>/dev/null
'
S=$W/s9/out
grep -q '^vendor fallback (vf boot without video: ' "$S/mode" && [ -s "$S/vendor" ] && [ -s "$S/vlock" ] && [ ! -s "$S/vfpids" ] &&
  ok "no video within 5 s (VF_GUARD_FIRST_S): vf stack stopped, vendor.lock, the vendor app started ($(cat "$S/mode"))" ||
  bad "s9 fallback: mode '$(cat "$S/mode")' vendor '$(cat "$S/vendor" 2>/dev/null)' vf '$(cat "$S/vfpids")' $(cat "$S/guardlog")"
grep -q '^vf-trying$' "$S/persist" && grep -q 'the vendor app takes over for this boot' "$W/s9/kmsg.log" &&
  grep -q 'main app started' "$W/s9/console.log" && ok "vf-trying kept (next boot: vendor), kernel log + console say why" ||
  bad "s9: persist '$(cat "$S/persist")' kmsg '$(cat "$W/s9/kmsg.log")'"
[ -s "$S/booted_before" ] && [ ! -s "$S/booted_after" ] && ok "/tmp/booted (made for the vf stack) removed: the vendor app calibrates as in v0.8" ||
  bad "s9 /tmp/booted: before '$(cat "$S/booted_before" 2>/dev/null)' after '$(cat "$S/booted_after" 2>/dev/null)'"
mkdir -p "$W/persist.s9b"; cp -a "$W/s9/persist/." "$W/persist.s9b/"
scenario s9b "mem=67M console=null" vf '
/etc/init.d/S99camera start; sleep 1; cat /run/vf/media.mode > /out/mode
'
grep -q '^vendor crash guard' "$W/s9b/out/mode" && ok "the boot after the fallback: vendor (crash guard)" || bad "s9b: $(cat "$W/s9b/out/mode")"

echo "== 10: camera.conf media=vf, video (stub daemons): crash guard passed; then the frames stop"
scenario s10 "mem=67M console=null" vf '
export VF_GUARD_PERIOD=2 VF_GUARD_PASS_S=0 VF_GUARD_DOWN_S=6
cp /stubs/capture-ok /usr/bin/vf-capture; cp /stubs/rtspd-ok /usr/bin/vf-rtspd
/etc/init.d/S99camera start; /etc/init.d/S99vf start
sleep 9
ls /mnt/persist/cctv > /out/persist1; cat /run/vf/guard.state > /out/state1
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor1
: > /tmp/stall
sleep 14
cat /run/vf/media.mode > /out/mode; ls /mnt/persist/cctv > /out/persist2
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor2
pidof vf-supervise vf-guard > /out/vfpids
'
S=$W/s10/out
grep -q 'video up' "$W/s10/var/log/vf-guard.log" && grep -q 'crash guard passed' "$W/s10/var/log/vf-guard.log" && ! grep -q vf-trying "$S/persist1" &&
  [ ! -s "$S/vendor1" ] && ok "video up: \"$(cat "$S/state1")\", vf-trying removed, no vendor app" ||
  bad "s10 healthy: persist '$(cat "$S/persist1")' guard log '$(cat "$W/s10/var/log/vf-guard.log")'"
grep -q '^vendor fallback (vf boot without video: no new frames' "$S/mode" && [ -s "$S/vendor2" ] && grep -q '^vf-trying$' "$S/persist2" &&
  [ ! -s "$S/vfpids" ] && ok "frames stopped for 6 s (VF_GUARD_DOWN_S): vendor app, vf-trying made again" ||
  bad "s10 down: mode '$(cat "$S/mode")' vendor '$(cat "$S/vendor2" 2>/dev/null)' persist '$(cat "$S/persist2")' pids '$(cat "$S/vfpids")'"

echo "== 11: cctv_media=vf (RAM test), no video: vf-guard reports, no fallback"
scenario s11 "mem=67M console=ttyAMA0,115200 cctv_media=vf" - '
export VF_GUARD_PERIOD=1 VF_GUARD_FIRST_S=4
/etc/init.d/S99camera start; /etc/init.d/S99vf start
sleep 9
cat /run/vf/media.mode > /out/mode; pidof vf-rtspd > /out/rtspd
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor
/etc/init.d/S99vf status > /out/status
/etc/init.d/S99vf stop > /dev/null
'
S=$W/s11/out
grep -q 'no fallback, the stack keeps trying' "$W/s11/console.log" && [ ! -s "$S/vendor" ] && [ -s "$S/rtspd" ] &&
  grep -q '^vf kernel command line' "$S/mode" && grep -q 'vf-guard: running; last: no video for' "$S/status" &&
  ok "reported on the console, the stack keeps running, no vendor app" || bad "s11: $(cat "$W/s11/console.log") / $(cat "$S/status")"

echo "== 12: camera.conf media=vf, no video, and a vf-capture that cannot be stopped: reboot instead of the vendor app"
scenario s12 "mem=67M console=null" vf '
export VF_GUARD_PERIOD=1 VF_GUARD_FIRST_S=3 VF_GUARD_REBOOT="touch /out/rebooted"
mkdir -p /tmp/x; cp /stubs/vf-capture /tmp/x/vf-capture; /tmp/x/vf-capture < /dev/null > /dev/null 2>&1 &
/etc/init.d/S99camera start; /etc/init.d/S99vf start
sleep 25
[ -e /tmp/vendor.ran ] && echo yes > /out/vendor; ls /mnt/persist/cctv > /out/persist
kill -KILL $(pidof vf-capture) 2>/dev/null
'
S=$W/s12/out
[ -e "$S/rebooted" ] && [ ! -s "$S/vendor" ] && grep -q '^vf-trying$' "$S/persist" &&
  grep -q 'does not exit (stuck in the kernel): rebooting' "$W/s12/kmsg.log" &&
  ok "reboot requested, the vendor app not started next to it, vf-trying kept" || bad "s12: $(cat "$W/s12/kmsg.log") vendor '$(cat "$S/vendor" 2>/dev/null)'"

echo "== init_switch: $pass passed, $fail failed"
[ $fail = 0 ]
