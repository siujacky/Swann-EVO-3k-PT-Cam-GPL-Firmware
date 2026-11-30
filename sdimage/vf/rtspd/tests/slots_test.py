#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""slots_test.py PORT - vf-rtspd's connection slots (R14), against a running server on 127.0.0.1:
  1 per address: 4 idle connections from 127.0.0.20 are kept, a 5th from it is closed at once,
    while one from 127.0.0.21 is served (OPTIONS 200)
  2 all 10 slots taken by idle connections (4 + 4 + 2 from three addresses): a new client is still
    served - the oldest connection without a session is closed for it
  3 a connection that sends nothing is closed about 10 s after it was opened (no session)
Prints one JSON object; exit 0 = all three hold. Leaves no connection open.
"""
import json
import socket
import sys
import time

PORT = int(sys.argv[1])


def conn(src):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((src, 0))
    s.settimeout(5)
    s.connect(("127.0.0.1", PORT))
    return s


def closed_by_server(s, wait):
    """True when the server closes s within `wait` seconds"""
    s.settimeout(wait)
    try:
        return s.recv(1) == b""
    except socket.timeout:
        return False
    except OSError:
        return True


def options(s):
    s.settimeout(5)
    s.sendall(b"OPTIONS rtsp://127.0.0.1/live/profile.0 RTSP/1.0\r\nCSeq: 1\r\n\r\n")
    d = b""
    while b"\r\n\r\n" not in d:
        c = s.recv(4096)
        if not c:
            return 0
        d += c
    return int(d.split(b" ")[1])


res = {}
# 1 per address
keep = [conn("127.0.0.20") for _ in range(4)]
time.sleep(0.3)
fifth = conn("127.0.0.20")
res["fifth_from_one_address_closed"] = closed_by_server(fifth, 2.0)
other = conn("127.0.0.21")
res["other_address_served"] = options(other) == 200
res["first_four_still_open"] = not any(closed_by_server(s, 0.05) for s in keep)
for s in keep + [fifth, other]:
    s.close()
time.sleep(0.5)
# 2 eviction
idle = []
for src, n in (("127.0.0.30", 4), ("127.0.0.31", 4), ("127.0.0.32", 2)):
    for _ in range(n):
        idle.append(conn(src))
        time.sleep(0.05)
time.sleep(0.3)
new = conn("127.0.0.33")
res["served_with_all_slots_taken"] = options(new) == 200
res["oldest_idle_closed_for_it"] = closed_by_server(idle[0], 1.0)
for s in idle + [new]:
    s.close()
time.sleep(0.5)
# 3 a silent connection
t0 = time.time()
quiet = conn("127.0.0.40")
gone = closed_by_server(quiet, 15)
res["silent_connection_closed_s"] = round(time.time() - t0, 1) if gone else None
quiet.close()
res["ok"] = (res["fifth_from_one_address_closed"] and res["other_address_served"] and res["first_four_still_open"]
             and res["served_with_all_slots_taken"] and res["oldest_idle_closed_for_it"]
             and res["silent_connection_closed_s"] is not None and 9 <= res["silent_connection_closed_s"] <= 13)
print(json.dumps(res))
sys.exit(0 if res["ok"] else 1)
