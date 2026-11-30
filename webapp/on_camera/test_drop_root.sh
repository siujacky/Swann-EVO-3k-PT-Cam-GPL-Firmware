#!/bin/bash
# SPDX-License-Identifier: MIT
# cctv-mediad -u 65534: is it really unprivileged, and does it still see password changes? Needs root (a uid
# change cannot be tested in a one-uid user namespace), so it is not part of build_and_test.sh's default run:
#     wsl -d Ubuntu-24.04 -u root -e bash /mnt/c/cctv-1/webapp/on_camera/test_drop_root.sh <binary> [<binary> ...]
# Private network namespace: nothing leaves this script's loopback.
set -u
[ "$(id -u)" = 0 ] || { echo "SKIPPED: needs root"; exit 3; }
if [ "${1:-}" != --inside ]; then
  D=$(mktemp -d); trap 'rm -rf "$D"' EXIT; L=()              # (copies: the namespace mounts a tmpfs over /mnt, and so over /mnt/c)
  for b in "$@"; do cp "$b" "$D/${#L[@]}-$(basename "$b")" || exit 2; L+=("$D/${#L[@]}-$(basename "$b")"); done
  unshare -n -m bash "$0" --inside "${L[@]}"
  exit $?
fi
shift
ip link set lo up
mount -t tmpfs tmpfs /mnt
fails=0
check() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1 (got '$2', want '$3')"; fails=$((fails + 1)); fi; }
for BIN in "$@"; do
  T=/mnt/t.$RANDOM; mkdir -m 755 "$T" "$T/persist"
  cp "$BIN" "$T/cctv-mediad"; chmod 755 "$T/cctv-mediad"
  printf 'name=x\n' > "$T/persist/camera.conf"; chmod 600 "$T/persist/camera.conf"
  head -c 32 /dev/urandom > "$T/secret"; chmod 600 "$T/secret"
  chmod 700 "$T/persist"                                     # not even listable for others, as a worst case
  run=; file -L "$BIN" | grep -q ARM && run=qemu-arm-static
  echo "== $BIN ${run:+($run)}"
  mkfifo "$T/logpipe"; cat "$T/logpipe" > "$T/log" &          # stderr is a pipe (svlogd), as on the camera
  export ASAN_OPTIONS=detect_leaks=0                          # (its tracer is a new process: RLIMIT_NPROC)
  $run "$T/cctv-mediad" -p 18081 -b 127.0.0.1 -r 127.0.0.1:9 -c "$T/persist/camera.conf" -s "$T/secret" -P "$T/pid" -u 65534 2> "$T/logpipe" &
  p=$!
  sleep 1.5
  st() { sed -n "s/^$1:[[:space:]]*//p" "/proc/$p/status"; }
  check "runs as uid 65534 (real, effective, saved, fs)" "$(st Uid | tr '\t' ' ')" "65534 65534 65534 65534"
  check "runs as gid 65534" "$(st Gid | tr '\t' ' ')" "65534 65534 65534 65534"
  check "no supplementary groups" "$(st Groups | tr -d ' ')" ""
  check "only CAP_DAC_READ_SEARCH (bit 2) is left" "$(st CapEff)$(st CapPrm)$(st CapInh)" "000000000000000400000000000000040000000000000000"
  check "no new privileges" "$(st NoNewPrivs)" "1"
  check "cannot start programs (RLIMIT_NPROC 0)" "$(sed -n 's/^Max processes *\([0-9]*\).*/\1/p' /proc/$p/limits)" "0"
  check "cannot grow files (RLIMIT_FSIZE 0)" "$(sed -n 's/^Max file size *\([0-9]*\).*/\1/p' /proc/$p/limits)" "0"
  check "pid file written before the change" "$(cat "$T/pid")" "$p"
  check "log names the uid" "$(grep -c 'uid 65534, camera password not set' "$T/log")" "1"
  python3 -I - "$T" <<'PY'
import base64, hashlib, hmac, os, socket, sys, time
T = sys.argv[1]
def up(path, purpose):
    head = f"{purpose}.{int(time.clock_gettime(time.CLOCK_MONOTONIC)) + 30}.{os.urandom(8).hex()}"
    tok = head + "." + hmac.new(open(T + "/secret", "rb").read(), head.encode(), hashlib.sha1).hexdigest()
    s = socket.create_connection(("127.0.0.1", 18081), 3)
    s.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:18081\r\nOrigin: http://127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n"
               f"Sec-WebSocket-Protocol: cctv1, {tok}\r\n\r\n").encode())
    code = int(s.recv(4096).split()[1])
    s.close()
    return code
def put(name, data):
    fd = os.open(T + "/persist/new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, data); os.close(fd); os.rename(T + "/persist/new", name)
r = [("a listener gets in (the 0600 secret was read)", up("/ws/audio", "a") == 101), ("no password: talk allowed with valid token", up("/ws/talk", "t") == 101)]
put(T + "/persist/camera.conf", b"name=x\nadmin_pass=SecretPass99\n")
time.sleep(1.5)
r.append(("after the change it still reads the root-only camera.conf (talk allowed with the new password)", up("/ws/talk", "t") == 101))
put(T + "/persist/camera.conf", b"name=x\nadmin_pass=SecretPass99\nmediad=0\n")
for n, ok in r: print(("PASS " if ok else "FAIL ") + n)
sys.exit(0 if all(ok for _, ok in r) else 1)
PY
  [ $? = 0 ] || fails=$((fails + 1))
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30; do [ -d /proc/$p ] || break; sleep 0.1; done
  wait $p; check "mediad=0 ends it" "$?" "0"
  rm -rf "$T"
done
echo "$([ $fails = 0 ] && echo 'ALL PASSED' || echo "$fails FAILED")"
[ $fails = 0 ]
