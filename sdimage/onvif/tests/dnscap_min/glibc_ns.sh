#!/bin/bash
# Real-resolver interop for dnscap_min. run.sh runs it as
#     unshare -rnm bash glibc_ns.sh <test_dnscap> <workdir>
# A private user + network + mount namespace: the responder binds 192.168.4.1:53 as on
# the camera, and bind-mounted /etc/resolv.conf + /etc/nsswitch.conf make glibc's stub
# resolver (getent, getaddrinfo) - a third-party DNS client that checks ID, flags and
# the echoed question - resolve through it.
set -u
BIN=$1
WORK=$2
pass=0
fail=0
ok()  { pass=$((pass + 1)); echo "  ok    $*"; }
bad() { fail=$((fail + 1)); echo "  FAIL  $*"; }
now_ms() { echo $(( $(date +%s%N) / 1000000 )); }
addrs() { awk '{print $1}' | sort -u | tr '\n' ' '; }

# The AP address and an IPv6 ULA: getent asks with AI_ADDRCONFIG, and glibc only
# queries a family that has an address other than 127.0.0.1 / ::1.
ip link set lo up && ip addr add 192.168.4.1/24 dev lo && ip -6 addr add fd00:cc::1/64 dev lo nodad ||
    { echo "glibc_ns: cannot configure lo"; exit 1; }
printf 'nameserver 192.168.4.1\noptions timeout:2 attempts:1\n' > "$WORK/resolv.conf"
printf 'hosts: dns\n' > "$WORK/nsswitch.conf"
mount --bind "$WORK/resolv.conf" /etc/resolv.conf || exit 1
mount --bind "$WORK/nsswitch.conf" /etc/nsswitch.conf || exit 1

"$BIN" serve 192.168.4.1 53 192.168.4.1 > "$WORK/ns.port" 2> "$WORK/ns.log" &
srv=$!
for _ in $(seq 100); do
    grep -q '^PORT 53$' "$WORK/ns.port" 2>/dev/null && break
    sleep 0.05
done
if ! grep -q '^PORT 53$' "$WORK/ns.port"; then
    echo "glibc_ns: responder did not start on port 53"
    cat "$WORK/ns.log"
    kill "$srv" 2>/dev/null
    exit 1
fi

# getaddrinfo(AF_UNSPEC) sends A and AAAA together: only the IPv4 answer may come back,
# and at once - a dropped AAAA would cost the 2 s resolver timeout
t=$(now_ms); out=$(getent ahosts CaPtIvE.ApPlE.CoM); rc=$?; t=$(( $(now_ms) - t ))
if [ $rc -eq 0 ] && [ "$(echo "$out" | addrs)" = "192.168.4.1 " ]; then
    ok "getent ahosts CaPtIvE.ApPlE.CoM (A + AAAA): 192.168.4.1 only"
else
    bad "getent ahosts: rc=$rc [$out]"
fi
if [ $t -lt 1500 ]; then ok "A + AAAA answered without a resolver timeout (${t} ms)"
else bad "A + AAAA took ${t} ms"; fi

# gethostbyname2(AF_INET6) first (AAAA -> NODATA), then AF_INET
out=$(getent hosts connectivitycheck.gstatic.com); rc=$?
if [ $rc -eq 0 ] && [ "$(echo "$out" | addrs)" = "192.168.4.1 " ]; then
    ok "getent hosts (AAAA NODATA, then A)"
else
    bad "getent hosts: rc=$rc [$out]"
fi

# AF_INET6 + AI_V4MAPPED: no AAAA, so the A answer comes back v4-mapped
out=$(getent ahostsv6 www.msftconnecttest.com); rc=$?
if [ $rc -eq 0 ] && [ "$(echo "$out" | addrs)" = "::ffff:192.168.4.1 " ]; then
    ok "getent ahostsv6: v4-mapped fallback"
else
    bad "getent ahostsv6: rc=$rc [$out]"
fi

long="$(printf 'a%.0s' $(seq 63)).$(printf 'B%.0s' $(seq 63)).$(printf 'c%.0s' $(seq 63)).$(printf 'D%.0s' $(seq 61))"
out=$(getent ahostsv4 "$long"); rc=$?
if [ $rc -eq 0 ] && [ "$(echo "$out" | addrs)" = "192.168.4.1 " ]; then
    ok "getent ahostsv4, ${#long}-character name (255 bytes on the wire)"
else
    bad "long name: rc=$rc [$out]"
fi

if python3 - <<'PY'
import socket, sys
r = socket.getaddrinfo('WwW.ExAmPlE.CoM', 80, proto=socket.IPPROTO_TCP)
sys.exit(0 if {(f, a[0]) for f, _, _, _, a in r} == {(socket.AF_INET, '192.168.4.1')} else 1)
PY
then ok "python getaddrinfo(AF_UNSPEC): IPv4 192.168.4.1 only"
else bad "python getaddrinfo"; fi

# EDNS0: glibc now adds an OPT record; the reply (no OPT) must still be accepted
printf 'nameserver 192.168.4.1\noptions timeout:2 attempts:1 edns0 trust-ad\n' > "$WORK/resolv.conf"
t=$(now_ms); out=$(getent ahosts detectportal.firefox.com); rc=$?; t=$(( $(now_ms) - t ))
if [ $rc -eq 0 ] && [ "$(echo "$out" | addrs)" = "192.168.4.1 " ] && [ $t -lt 1500 ]; then
    ok "getent ahosts with edns0: 192.168.4.1 (${t} ms)"
else
    bad "edns0: rc=$rc ${t} ms [$out]"
fi

kill -TERM "$srv"
wait "$srv"
rc=$?
if [ $rc -eq 0 ]; then ok "responder exited cleanly"; else bad "responder exit status $rc"; fi
if grep -q 'Sanitizer\|runtime error' "$WORK/ns.log"; then
    bad "sanitizer report"
    cat "$WORK/ns.log"
else
    ok "no sanitizer report"
fi
echo "glibc interop: $pass passed, $fail failed"
[ $fail -eq 0 ]
