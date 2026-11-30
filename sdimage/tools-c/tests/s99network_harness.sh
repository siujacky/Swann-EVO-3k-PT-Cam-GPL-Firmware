# SPDX-License-Identifier: MIT
# s99network_harness.sh FUNCS T [TEST...] - run by the image's BusyBox ash (test_s99network.sh).
# FUNCS: S99network without its final "case "$1" in ... esac; exit 0" (the definitions only),
# T: a scratch dir. Tests the Wi-Fi checks that replaced iwconfig (associated, ap_up, ap_state),
# the functions and loops that act on them (ap_start, wait_link, station_mode, try_network,
# main), the iwconfig fallback of an image without cctv-wpa, and the start-up line, against
# tests/fake_wpas.py as wpa_supplicant at /var/run/wpa_supplicant/wlan0, through the real ARM
# cctv-wpa (in PATH). Commands that would touch the radio or the network are stubbed (shell
# functions, logged in $T/calls); S99network's own state() writes /tmp/net_mode (a private tmpfs).
# Environment: HARNESS_DIR (tests/), HARNESS_BINS (test_s99network.sh's bin dirs: bin, bin-notools,
# bin-none, hostbin, startbin, hidden/cctv-wpa), NET_SCRIPT (the whole S99network).
# Exit status 0 = all passed.
FUNCS=$1 T=$2; shift 2
HERE=${HARNESS_DIR:?}
BINS=${HARNESS_BINS:?}
. "$FUNCS"
FAILS=0
ok()   { echo "   ok   $*"; }
fail() { echo "   FAIL $*"; FAILS=$((FAILS + 1)); }
now()  { cut -d' ' -f1 /proc/uptime; }
since() { awk -v a="$1" -v b="$(now)" 'BEGIN { printf "%.1f", b - a }'; }
longer() { awk -v a="$1" -v b="$2" 'BEGIN { exit !(a > b) }'; }        # $1 > $2 (seconds)
count() { n=$(grep -c "$1" "$2" 2>/dev/null); echo "${n:-0}"; }        # lines of file $2 matching $1

# ---------------------------------------------------------------- the fake wpa_supplicant
fake_start() {      # [fake_wpas.py options]: wpa_supplicant (re)started; its pid in $T/fake.pid
  fake_stop
  mkdir -p /var/run/wpa_supplicant
  python3 -I "$HERE/fake_wpas.py" /var/run/wpa_supplicant wlan0 --state-file "$T/state" --log "$T/fake.log" "$@" &
  echo $! > "$T/fake.pid"
  n=0
  while [ ! -S /var/run/wpa_supplicant/wlan0 ] && [ $n -lt 200 ]; do command sleep 0.05; n=$((n + 1)); done
}
fake_stop() {       # (also one that a backgrounded station_mode started)
  if [ -s "$T/fake.pid" ]; then
    p=$(cat "$T/fake.pid")
    kill "$p" 2>/dev/null; wait "$p" 2>/dev/null
    n=0; while kill -0 "$p" 2>/dev/null && [ $n -lt 100 ]; do command sleep 0.05; n=$((n + 1)); done
  fi
  rm -f "$T/fake.pid" /var/run/wpa_supplicant/wlan0
}
fake_state() { echo "$1" > "$T/state"; }
status_count() { count "^b'STATUS'\$" "$T/fake.log"; }       # STATUS requests the fake(s) got

# ---------------------------------------------------------------- stubs (no radio, no network)
SCALE_10= SCALE_1=      # station / try / main tests: the loop's 10 s (main's 12 s) and the 1 s pauses
WPAS_START=             # what the stubbed wpa_supplicant does: fake_wpas.py options, or "none"
WPAS_RESTART=           # ... when it is started again (default: the same)
IP_DHCP=ok              # the stubbed DHCP: ok = an address at once, fail = never
setup_env() {           # after every . "$FUNCS" (S99network defines log and ip_start itself)
  P=$T/persist; CONF=$P/camera.conf; WPA=$P/wpa.conf     # not /mnt/persist/cctv
  log()      { echo "$*" >> "$T/log"; }
  ifconfig() {
    echo "ifconfig $*" >> "$T/calls"
    [ "$*" = "$IF" ] && [ -f "$T/has_ip" ] && echo "          inet addr:192.168.1.114  Bcast:192.168.1.255  Mask:255.255.255.0"
    return 0
  }
  killall()  { echo "killall $*" >> "$T/calls"; return 0; }
  hostname() { :; }
  sync()     { echo "sync" >> "$T/calls"; }     # (a real sync() also flushes WSL's /mnt/c: minutes)
  contain()  { :; }     # not under test (and it would empty /etc/resolv.conf)
  ip_start() {          # DHCP; records the wpa_state it was started in (T_PEEK: not a STATUS request)
    st=$("$BINS/hidden/cctv-wpa" -i $IF T_PEEK 2>/dev/null)
    echo "ip_start wpa_state=${st:-none}" >> "$T/calls"
    [ "$IP_DHCP" = ok ] && touch "$T/has_ip"
    return 0
  }
  wpa_supplicant() {
    echo "wpa_supplicant $*" >> "$T/calls"
    if [ -f "$T/wpas_started" ] && [ -n "$WPAS_RESTART" ]; then o=$WPAS_RESTART; else o=$WPAS_START; fi
    touch "$T/wpas_started"
    [ "$o" = none ] && return 1
    fake_start $o
  }
  sleep() {
    case $1 in
      10|12) [ -n "$SCALE_10" ] && { command sleep "$SCALE_10"; return 0; } ;;
      1) [ -n "$SCALE_1" ] && { command sleep "$SCALE_1"; return 0; } ;;
    esac
    command sleep "$@"
  }
}
setup_env
reset() {
  rm -f "$T/calls" "$T/log" "$T/has_ip" "$T/state" "$T/fake.log" "$T/wpas_started" "$REQ" \
        /tmp/net_mode /tmp/net_last_error /tmp/net.log /tmp/scan_done
  rm -rf "$P"; mkdir -p "$P"; touch "$T/calls" "$T/log"
  WPA_LINK=; WPA_MISS=; ip_started=; WPAS_START=; WPAS_RESTART=; IP_DHCP=ok; SCALE_10=; SCALE_1=
}

expect() {          # expect FUNC STATUS STATE... : FUNC returns STATUS in each state
  f=$1 want=$2; shift 2
  for s in "$@"; do
    fake_state "$s"; WPA_LINK=; WPA_MISS=
    $f; got=$?
    [ $got = "$want" ] && ok "$f in $s -> $got" || fail "$f in $s -> $got, want $want"
  done
}
seq_test() {        # seq_test NAME STATE:WANT... : associated() over a sequence, WPA_LINK carried on
  name=$1; shift; WPA_LINK=; WPA_MISS=; got=; want=
  for sw in "$@"; do
    case $sw in
      stop:*) fake_stop ;;
      start:*) fake_start; fake_state SCANNING ;;    # a new wpa_supplicant starts by scanning
      *) fake_state "${sw%:*}" ;;
    esac
    associated; got="$got$?"; want="$want${sw#*:}"
  done
  [ -s "$T/fake.pid" ] || fake_start
  [ "$got" = "$want" ] && ok "$name ($got)" || fail "$name: got $got, want $want"
}

# ---------------------------------------------------------------- tests
t_associated() {
  echo "-- associated(): wpa_state=COMPLETED with a bssid, nothing else"
  reset; fake_start
  expect associated 0 STATION STATION_NOIP STATION_SAE STATION_ROAMED
  expect associated 1 ASSOCIATED 4WAY_FRESH 4WAY_REKEY GROUP_REKEY ASSOCIATING AUTHENTICATING SCANNING \
    DISCONNECTED DISCONNECTED_IP INACTIVE INTERFACE_DISABLED AP AP_NOIP AP_HALF NO_BSSID ZERO_BSSID \
    BAD_BSSID INJECT INJECT2 LOWER FAIL
  fake_stop
  t0=$(now); associated; got=$?; dt=$(since "$t0")
  [ $got = 1 ] && ! longer "$dt" 1.5 && ok "no wpa_supplicant -> 1 at once (${dt} s)" || fail "no wpa_supplicant -> $got in $dt s"
  python3 -I -c 'import socket; s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.bind("/var/run/wpa_supplicant/wlan0")'
  t0=$(now); associated; got=$?; dt=$(since "$t0")
  [ $got = 1 ] && ! longer "$dt" 1.5 && ok "socket of a killed wpa_supplicant -> 1 at once (${dt} s)" || fail "stale socket -> $got in $dt s"
  rm -f /var/run/wpa_supplicant/wlan0
  fake_start; fake_state SILENT; WPA_LINK=; WPA_MISS=
  t0=$(now); associated; got=$?; dt=$(since "$t0")
  [ $got = 1 ] && longer "$dt" 2.9 && ! longer "$dt" 5.5 && ok "wpa_supplicant not answering -> 1 after the 3 s timeout (${dt} s)" ||
    fail "silent wpa_supplicant -> $got in $dt s"
}

t_rekey() {
  echo "-- associated() over time: a key renewal on the joined link is no disconnect"
  reset; fake_start
  seq_test "PTK and group key renewal" STATION:0 4WAY_REKEY:0 GROUP_REKEY:0 STATION:0 4WAY_REKEY:0 STATION:0
  seq_test "handshake with another AP" STATION:0 4WAY_OTHER:1 STATION:0
  seq_test "roamed, then renewal with the old AP" STATION_ROAMED:0 4WAY_REKEY:1
  seq_test "disconnect in between" STATION:0 DISCONNECTED:1 4WAY_REKEY:1 STATION:0
  seq_test "hotspot in between" STATION:0 AP:1 4WAY_REKEY:1
  seq_test "bssid gone in between" STATION:0 NO_BSSID:1 4WAY_REKEY:1
  seq_test "wpa_supplicant restarted" STATION:0 stop:1 start:1 4WAY_REKEY:1
  seq_test "first handshake (wrong password)" SCANNING:1 4WAY_FRESH:1 4WAY_FRESH:1 DISCONNECTED:1
}

t_miss() {
  echo "-- associated(): no reply just after a joined check counts as joined once, never twice in a row"
  reset; fake_start
  seq_test "one late reply" STATION:0 SILENT:0 STATION:0
  [ "$(cat "$T/log")" = "no reply from wpa_supplicant (cctv-wpa exit 4) - still counted as joined" ] &&
    ok "it is logged: $(cat "$T/log")" || fail "log: '$(cat "$T/log")'"
  seq_test "late replies with answers in between" STATION:0 SILENT:0 STATION:0 SILENT:0 STATION:0
  seq_test "two late replies in a row" STATION:0 SILENT:0 SILENT:1 STATION:0
  seq_test "three in a row" STATION:0 SILENT:0 SILENT:1 SILENT:1 STATION:0
  seq_test "late reply before any joined check" SILENT:1 STATION:0
  seq_test "late reply after a disconnect" STATION:0 DISCONNECTED:1 SILENT:1
  seq_test "late reply during a key renewal" STATION:0 4WAY_REKEY:0 SILENT:0 STATION:0
  seq_test "reply too large (cctv-wpa exit 5) once" STATION:0 HUGE:0 HUGE:1 STATION:0
  seq_test "wpa_supplicant gone (exit 3) is never forgiven" STATION:0 stop:1 start:1
}

t_ap_up() {
  echo "-- ap_up(): mode=AP and wpa_state=COMPLETED; ap_state() for the log"
  reset; fake_start
  expect ap_up 0 AP AP_NOIP
  expect ap_up 1 AP_HALF STATION STATION_NOIP DISCONNECTED SCANNING INACTIVE ASSOCIATING NO_BSSID FAIL LOWER
  for c in "AP:mode=AP wpa_state=COMPLETED" "DISCONNECTED:mode=none wpa_state=DISCONNECTED" \
           "STATION:mode=station wpa_state=COMPLETED" "AP_HALF:mode=AP wpa_state=ASSOCIATED"; do
    fake_state "${c%%:*}"; got=$(ap_state)
    [ "$got" = "${c#*:}" ] && ok "ap_state in ${c%%:*}: $got" || fail "ap_state in ${c%%:*}: '$got'"
  done
  fake_stop
  got=$(ap_state)
  [ "$got" = "mode=none wpa_state=none" ] && ok "ap_state without wpa_supplicant: $got" || fail "ap_state without wpa_supplicant: '$got'"
  ap_up; [ $? = 1 ] && ok "ap_up without wpa_supplicant -> 1" || fail "ap_up without wpa_supplicant"
}

ap_case() {         # ap_case NAME WPAS_START LOG-SUFFIX MIN-S MAX-S
  reset; fake_stop
  WPAS_START=$2
  t0=$(now); ap_start; dt=$(since "$t0")
  want="setup hotspot \"CCTV-Setup-1234\" $3"
  [ "$(cat "$T/log" 2>/dev/null)" = "$want" ] && ok "$1: log '$want'" || fail "$1: log '$(cat "$T/log" 2>/dev/null)', want '$want'"
  longer "$dt" "$4" && ! longer "$dt" "$5" && ok "$1: ap_start took $dt s ($4..$5)" || fail "$1: ap_start took $dt s, want $4..$5"
}
t_ap_start() {
  echo "-- ap_start(): waits for the hotspot (at most 15 polls), then sets 192.168.4.1"
  ap_case "hotspot up after 2 s" "--scenario DISCONNECTED:2,AP_NOIP" "mode=AP wpa_state=COMPLETED" 1.5 6
  want="killall wpa_supplicant
ifconfig wlan0 0.0.0.0 up
wpa_supplicant -B -D nl80211 -i wlan0 -c /tmp/wpa-ap.conf -P /var/run/wpa_ap.pid
ifconfig wlan0 192.168.4.1 netmask 255.255.255.0 up"
  [ "$(cat "$T/calls")" = "$want" ] && ok "commands, in order" || fail "commands: $(cat "$T/calls" | tr '\n' '|')"
  grep -q '^	ssid="CCTV-Setup-1234"$' /tmp/wpa-ap.conf && grep -q '^	mode=2$' /tmp/wpa-ap.conf &&
    ok "/tmp/wpa-ap.conf: open hotspot CCTV-Setup-1234" || fail "/tmp/wpa-ap.conf: $(cat /tmp/wpa-ap.conf)"
  ap_case "hotspot up after 6 s" "--scenario DISCONNECTED:6,AP_NOIP" "mode=AP wpa_state=COMPLETED" 5.5 10
  ap_case "station mode instead (wrong driver mode)" "--state STATION_NOIP" "mode=station wpa_state=COMPLETED" 14.5 30
  ap_case "never up" "--state DISCONNECTED" "mode=none wpa_state=DISCONNECTED" 14.5 30
  ap_case "wpa_supplicant did not start" none "mode=none wpa_state=none" 14.5 30
  fake_stop
}

wl_case() {         # wl_case NAME FAKE-OPTIONS|later|none SECONDS WANT-RC WANT-CALLS MIN-S MAX-S
  reset; fake_stop
  case $2 in
    later) ( sleep 3; exec python3 -I "$HERE/fake_wpas.py" /var/run/wpa_supplicant wlan0 --state STATION_NOIP ) & late=$! ;;
    none) ;;
    *) fake_start $2 ;;
  esac
  t0=$(now); wait_link "$3"; rc=$?; dt=$(since "$t0")
  [ "$2" = later ] && { kill $late 2>/dev/null; wait $late 2>/dev/null; rm -f /var/run/wpa_supplicant/wlan0; }
  calls=$(grep '^ip_start' "$T/calls" 2>/dev/null | tr '\n' ' ')
  [ $rc = "$4" ] && ok "$1: wait_link -> $rc" || fail "$1: wait_link -> $rc, want $4"
  [ "$calls" = "$5" ] && ok "$1: DHCP started: '${calls:-never}'" || fail "$1: DHCP: '$calls', want '$5'"
  longer "$dt" "$6" && ! longer "$dt" "$7" && ok "$1: $dt s ($6..$7)" || fail "$1: took $dt s, want $6..$7"
}
t_wait_link() {
  echo "-- wait_link(): DHCP only once joined (COMPLETED); waiting while wpa_supplicant is not there yet"
  wl_case "joining" "--scenario SCANNING:1,ASSOCIATING:0.5,4WAY_FRESH:1.5,STATION_NOIP" 20 0 \
    "ip_start wpa_state=COMPLETED " 2.5 8
  wl_case "wrong password" "--scenario SCANNING:1,ASSOCIATING:0.5,4WAY_FRESH:2,DISCONNECTED:1 --loop" 8 1 "" 7.5 20
  wl_case "stuck in the key handshake" "--state 4WAY_FRESH" 5 1 "" 4.5 15
  wl_case "wpa_supplicant starts 3 s late" later 15 0 "ip_start wpa_state=COMPLETED " 2.5 9
  wl_case "no wpa_supplicant at all" none 4 1 "" 3.5 10
  # each poll then waits 3 s for the reply plus the 1 s pause: wait_link N takes about 4N s
  wl_case "wpa_supplicant never answers (5 polls: about 20 s)" "--silent" 5 1 "" 18 26
  reset; fake_start --state SCANNING; echo try > "$REQ"
  wait_link 10; rc=$?
  [ $rc = 2 ] && ok "new request while waiting -> 2" || fail "new request while waiting -> $rc"
  reset; fake_stop
}

st_case() {   # st_case NAME FAKE-OPTIONS STATUS-REQUESTS RESTART-OPTIONS WANT [NOIP-AT]: station_mode
              # in the background until the fake wpa_supplicant(s) got that many STATUS requests
              # (NOIP-AT: the address disappears after that many); then its decisions are checked
  reset; fake_stop
  printf '#ssid=HomeNet\nnetwork={\n\tssid="HomeNet"\n}\n' > "$WPA"
  WPAS_START=$2; WPAS_RESTART=$4; SCALE_10=0.3; SCALE_1=0.1
  station_mode > /dev/null 2>&1 &
  sm=$!
  t0=$(now); noip=${6:-}
  while [ "$(status_count)" -lt "$3" ] && ! longer "$(since "$t0")" 60; do
    [ -n "$noip" ] && [ "$(status_count)" -ge "$noip" ] && { rm -f "$T/has_ip"; noip=; }
    command sleep 0.1
  done
  command sleep 1.5               # the loop acts on the last reply
  kill $sm 2>/dev/null; wait $sm 2>/dev/null
  fake_stop
  SCALE_10= SCALE_1=
  got="wpa_supplicant=$(count '^wpa_supplicant -B' "$T/calls")"
  got="$got ip_start=$(count '^ip_start' "$T/calls")/$(count '^ip_start wpa_state=COMPLETED$' "$T/calls")"
  got="$got late=$(count 'still counted as joined$' "$T/log")"
  got="$got wifi_restart=$(count '^not associated - restarting Wi-Fi$' "$T/log")"
  got="$got ip_restart=$(count '^associated but no address - restarting the IP setup$' "$T/log")"
  got="$got mode=$(cat /tmp/net_mode 2>/dev/null)"
  [ "$got" = "$5" ] && ok "$1: $got" || fail "$1: $got, want $5"
}
t_station() {
  echo "-- station_mode(): which checks restart the IP setup or Wi-Fi (ip_start=all/in COMPLETED)"
  ok0="wpa_supplicant=1 ip_start=1/1 late=0 wifi_restart=0 ip_restart=0 mode=station"
  st_case "joined, nothing happens" "--state STATION" 5 "" "$ok0"
  st_case "a PTK renewal in a check" "--by-request STATION:2,4WAY_REKEY:1,STATION" 5 "" "$ok0"
  st_case "one late reply: no reconnect" "--by-request STATION:2,SILENT:1,STATION" 5 "" \
    "wpa_supplicant=1 ip_start=1/1 late=1 wifi_restart=0 ip_restart=0 mode=station"
  st_case "late replies, answers in between" "--by-request STATION:2,SILENT:1,STATION:1,SILENT:1,STATION" 6 "" \
    "wpa_supplicant=1 ip_start=1/1 late=2 wifi_restart=0 ip_restart=0 mode=station"
  st_case "two late replies in a row: no reconnect" "--by-request STATION:2,SILENT:2,STATION" 6 "" \
    "wpa_supplicant=1 ip_start=1/1 late=1 wifi_restart=0 ip_restart=0 mode=station"
  st_case "three late replies in a row: Wi-Fi restarted" "--by-request STATION:2,SILENT:3,STATION" 7 "--state STATION" \
    "wpa_supplicant=2 ip_start=2/2 late=1 wifi_restart=1 ip_restart=0 mode=station"
  st_case "wpa_supplicant killed: Wi-Fi restarted" "--state STATION --exit-after 2" 4 "--state STATION" \
    "wpa_supplicant=2 ip_start=2/2 late=0 wifi_restart=1 ip_restart=0 mode=station"
  st_case "killed with SIGKILL (socket left): Wi-Fi restarted" "--state STATION --exit-after 2 --stale" 4 "--state STATION" \
    "wpa_supplicant=2 ip_start=2/2 late=0 wifi_restart=1 ip_restart=0 mode=station"
  st_case "link lost: Wi-Fi restarted" "--by-request STATION:2,DISCONNECTED:2,STATION" 6 "--by-request SCANNING:1,STATION" \
    "wpa_supplicant=2 ip_start=2/2 late=0 wifi_restart=1 ip_restart=0 mode=station"
  st_case "address lost: IP setup restarted" "--state STATION" 6 "" \
    "wpa_supplicant=1 ip_start=2/2 late=0 wifi_restart=0 ip_restart=1 mode=station" 3
}

try_case() {        # try_case NAME WPAS-OPTIONS DHCP: try_network with $P/wpa.conf.try; -> TRY_RC
  reset; fake_stop
  printf '#ssid=OldNet\nnetwork={\n\tssid="OldNet"\n}\n' > "$WPA"
  printf '#ssid=TestNet\nnetwork={\n\tssid="TestNet"\n}\n' > "$P/wpa.conf.try"
  WPAS_START=$2; IP_DHCP=$3; SCALE_10=0.3; SCALE_1=0.1
}
try_check() {       # try_check NAME WANT-RC WANT-SAVED(TestNet|OldNet) WANT-TRY(kept|gone) WANT-ERROR WANT-DHCP
  saved=$(sed -n 's/^#ssid=//p' "$WPA" 2>/dev/null)
  [ -f "$P/wpa.conf.try" ] && try=kept || try=gone
  e=$(cat /tmp/net_last_error 2>/dev/null)
  dhcp=$(grep '^ip_start' "$T/calls" | tr '\n' ' ')
  got="rc=$TRY_RC saved=$saved try=$try error='$e' dhcp='$dhcp'"
  want="rc=$2 saved=$3 try=$4 error='$5' dhcp='$6'"
  [ "$got" = "$want" ] && ok "$1: $got" || fail "$1: $got, want $want"
  SCALE_10= SCALE_1=
}
t_try() {
  echo "-- try_network(): a network from the setup page / web UI is kept only once joined with an address"
  try_case joins "--by-request SCANNING:1,ASSOCIATING:1,4WAY_FRESH:1,STATION_NOIP" ok
  try_network > /dev/null 2>&1; TRY_RC=$?
  try_check "joins" 0 TestNet gone "" "ip_start wpa_state=COMPLETED "
  grep -q '^trying network "TestNet"$' "$T/log" && grep -q '^joined "TestNet" - saved$' "$T/log" &&
    ok "joins: logged" || fail "joins: log $(tr '\n' '|' < "$T/log")"
  try_case "wrong password" "--by-request SCANNING:1,ASSOCIATING:1,4WAY_FRESH:3,DISCONNECTED:2,SCANNING:1,ASSOCIATING:1,4WAY_FRESH:3,DISCONNECTED" ok
  try_network > /dev/null 2>&1; TRY_RC=$?
  try_check "wrong password" 1 OldNet gone 'Could not join "TestNet" - check the password, or move the camera closer to the router' ""
  try_case "no address from the router" "--state STATION_NOIP" fail
  try_network > /dev/null 2>&1; TRY_RC=$?
  try_check "no address from the router" 1 OldNet gone 'Joined "TestNet" but got no IP address from its router' "ip_start wpa_state=COMPLETED "
  try_case "a newer request" "--state SCANNING" ok
  echo try > "$REQ"
  try_network > /dev/null 2>&1; TRY_RC=$?
  try_check "a newer request" 1 OldNet kept "" ""
  # joined to the old network (WPA_LINK set), then the new network's wpa_supplicant does not
  # answer its first STATUS: that must not count as joined (wpa_start forgets the old link)
  try_case "first reply late, after a joined link" "--by-request SILENT:1,SCANNING:2,4WAY_FRESH:1,STATION_NOIP" ok
  fake_start --state STATION; associated || fail "setup: not joined"
  try_network > /dev/null 2>&1; TRY_RC=$?
  try_check "first reply late, after a joined link" 0 TestNet gone "" "ip_start wpa_state=COMPLETED "
  [ "$(count 'still counted as joined' "$T/log")" = 0 ] && ok "first reply late: not counted as joined" ||
    fail "first reply late: $(tr '\n' '|' < "$T/log")"
  fake_stop
}

bg_wait() {         # bg_wait SECONDS CONDITION...: poll CONDITION every 0.2 s
  w=$1; shift; t0=$(now)
  until "$@" || longer "$(since "$t0")" "$w"; do command sleep 0.2; done
}
logged() { grep -q "$1" "$T/log"; }
answered() { [ "$(status_count)" -ge "$1" ]; }
mode_is() { [ "$(cat /tmp/net_mode 2>/dev/null)" = "$1" ]; }
t_main() {
  echo "-- main(): a saved network -> station mode, none -> setup mode, a request -> try it"
  reset; fake_stop
  printf '#ssid=HomeNet\nnetwork={\n\tssid="HomeNet"\n}\n' > "$WPA"
  WPAS_START="--state STATION"; SCALE_10=0.3; SCALE_1=0.1
  main > /dev/null 2>&1 & m=$!
  bg_wait 30 answered 3
  [ "$(cat /tmp/net_mode 2>/dev/null)" = station ] && grep -q '^wpa_supplicant -B -D nl80211 -i wlan0 -c /tmp/wpa.conf$' "$T/calls" &&
    ok "saved network: station mode" || fail "saved network: mode '$(cat /tmp/net_mode 2>/dev/null)', calls $(tr '\n' '|' < "$T/calls")"
  printf '#ssid=TestNet\nnetwork={\n\tssid="TestNet"\n}\n' > "$P/wpa.conf.try"; echo try > "$REQ"
  bg_wait 40 logged '^joined "TestNet" - saved$'
  bg_wait 15 mode_is station      # (try_network left "connecting"; station_mode's first pass sets it)
  [ "$(sed -n 's/^#ssid=//p' "$WPA")" = TestNet ] && [ "$(cat /tmp/net_mode 2>/dev/null)" = station ] &&
    ok "request to try TestNet: joined, saved, station mode" || fail "request: log $(tr '\n' '|' < "$T/log"), mode '$(cat /tmp/net_mode 2>/dev/null)'"
  kill $m 2>/dev/null; wait $m 2>/dev/null; fake_stop
  reset
  WPAS_START="--state AP_NOIP"; SCALE_10=0.3; SCALE_1=0.1
  main > /dev/null 2>&1 & m=$!
  bg_wait 40 logged '^setup hotspot '
  kill $m 2>/dev/null; wait $m 2>/dev/null; fake_stop
  want='no Wi-Fi configured - setup hotspot up
setup hotspot "CCTV-Setup-1234" mode=AP wpa_state=COMPLETED'
  [ "$(cat "$T/log")" = "$want" ] && [ "$(cat /tmp/net_mode 2>/dev/null)" = setup ] &&
    grep -q '^wpa_supplicant -B -D nl80211 -i wlan0 -c /tmp/wpa-scan.conf$' "$T/calls" &&
    ok "no saved network: scan, then the setup hotspot" || fail "no saved network: log $(tr '\n' '|' < "$T/log"), mode '$(cat /tmp/net_mode 2>/dev/null)'"
  SCALE_10= SCALE_1=
}

t_no_tools() {
  echo "-- an image without cctv-wpa: the v0.7 iwconfig checks (iwconfig emulated from STATUS)"
  ( PATH=$BINS/bin-notools:$BINS/hostbin; IWCONFIG_EMU_WPA=$BINS/hidden/cctv-wpa; export IWCONFIG_EMU_WPA
    . "$FUNCS"; setup_env; FAILS=0
    [ "$WIFI_CHECK" = iwconfig ] && ok "WIFI_CHECK=iwconfig" || fail "WIFI_CHECK='$WIFI_CHECK', want iwconfig"
    reset; fake_start
    expect associated 0 STATION STATION_NOIP ASSOCIATED 4WAY_FRESH        # v0.7: the association counts
    expect associated 1 DISCONNECTED SCANNING INACTIVE ZERO_BSSID
    wl_case "joined" "--state STATION_NOIP" 10 0 "ip_start wpa_state=COMPLETED " 0 6
    ap_case "setup hotspot" "--scenario DISCONNECTED:2,AP_NOIP" "Mode:Master" 1.5 7
    fake_stop
    exit $FAILS )
  FAILS=$((FAILS + $?))
  echo "-- an image with neither cctv-wpa nor iwconfig: never joined"
  ( PATH=$BINS/bin-none:$BINS/hostbin
    . "$FUNCS"; setup_env; FAILS=0
    [ "$WIFI_CHECK" = none ] && ok "WIFI_CHECK=none" || fail "WIFI_CHECK='$WIFI_CHECK', want none"
    reset; fake_start --state STATION
    associated; [ $? = 1 ] && ok "associated -> 1" || fail "associated with neither -> 0"
    fake_stop
    exit $FAILS )
  FAILS=$((FAILS + $?))
}

t_start() {
  echo "-- S99network start: the start-up line about the Wi-Fi checks (/tmp/net.log, console)"
  for c in "bin:" "bin-notools:cctv-wpa missing (image built without tools-c): Wi-Fi checks use iwconfig, as in v0.7" \
           "bin-none:ERROR: neither cctv-wpa nor iwconfig - the Wi-Fi state cannot be read"; do
    d=${c%%:*} want=${c#*:}
    rm -f /tmp/net.log "$T/start.out"; : > /dev/console
    # startbin: hostname does nothing, sleep parks the manager loop (main's first "sleep 12")
    PATH=$BINS/startbin:$BINS/$d:$BINS/hostbin IWCONFIG_EMU_WPA=$BINS/hidden/cctv-wpa sh "$NET_SCRIPT" start > "$T/start.out" 2>/dev/null
    rc=$?
    got=$(sed 's/^[0-9-]* [0-9:]* //' /tmp/net.log 2>/dev/null)
    con=$(cat /dev/console)
    [ $rc = 0 ] && [ "$(cat "$T/start.out")" = "[sd] network manager started" ] && [ "$got" = "$want" ] &&
      { [ -z "$want" ] && [ -z "$con" ] || [ "$con" = "[sd] net: $want" ]; } &&
      ok "$d: '${got:-no line}'" || fail "$d: rc $rc, out '$(cat "$T/start.out")', log '$got', console '$con', want '$want'"
  done
}

TESTS=${*:-associated rekey miss ap_up ap_start wait_link station try main no_tools start}
mkdir -p /var/run/wpa_supplicant
reset
for t in $TESTS; do "t_$t"; done
fake_stop
echo "== $FAILS failure(s)"
[ $FAILS = 0 ]
