#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""fake_wpas.py - a fake wpa_supplicant control socket for the tools-c tests.

usage: fake_wpas.py CTRL_DIR IFNAME [--state NAME] [--state-file FILE] [--by-request SPEC]
                    [--scenario SPEC] [--loop] [--exit-after N [--stale]] [--log FILE] [--silent]

Binds CTRL_DIR/IFNAME (AF_UNIX, SOCK_DGRAM) and answers like wpa_supplicant 2.11 built the way
the camera's is (CONFIG_AP, no P2P, no WPS: so no p2p_device_address / uuid lines): one request
at a time, each reply sent to the requester's own socket address. STATUS prints the fields of
wpa_supplicant_ctrl_iface_status() (wpa_supplicant/ctrl_iface.c) in its order: bssid, freq,
ssid, id, mode, wifi_generation, the cipher lines only when wpa_state >= ASSOCIATED, then
wpa_state, ip_address, address.

The state STATUS describes comes from, in this order: the first line of --state-file if that
file exists and is not empty (the shell tests switch states that way); else --by-request: a
comma-separated list NAME[:COUNT], the state of the first COUNT STATUS requests, then the next
item's, the last one for ever (counted per process: a restarted fake starts again at #1); else
--scenario: a comma-separated list NAME[:SECONDS] counted from start-up, the last one lasting
for ever unless --loop repeats the list; else --state (default STATION). NAMES below, plus
four pseudo-states: SILENT (no reply), HUGE (a 70,000-byte reply: more than any client buffer),
EXIT (exit without replying: a crash; the socket file is removed) and STALE (the same, but the
socket file is left behind, as after a SIGKILL).
--exit-after N: exit right after replying to STATUS request #N (a wpa_supplicant killed between
two requests); with --stale its socket file stays. --silent never answers anything.

Test commands: T_STATE NAME (switch, reply OK), T_SILENT (no reply), T_SLOW MS (reply
"SLOW-REPLY" after MS), T_LEN N (a reply of exactly N bytes), T_EMPTY (an empty datagram),
T_EVENTS N (N unsolicited "<3>CTRL-EVENT-..." datagrams, then "EVENTS-DONE"), T_ECHO ... (replies
"ECHO:" + the request exactly as received), T_PEEK (replies the wpa_state, or the pseudo-state,
STATUS reports now - with --by-request: that of the last STATUS request; T_PEEK itself is not
counted), T_QUIT (reply OK and exit). Every
request is appended to --log (one line, repr) if given. SIGTERM: the socket file is removed,
exit 0.
"""
import os
import re
import signal
import socket
import sys
import time

OWN = "02:00:5e:00:12:34"           # a made-up, locally administered test MAC
ROUTER = "f8:1a:67:12:34:56"
ROUTER2 = "f8:1a:67:12:34:99"

def lines(*kv):
    return "".join("%s=%s\n" % p for p in kv)

def station(state, bssid=ROUTER, ip=True, ssid="HomeNet", extra=()):
    """a station-mode reply, as hostap prints it for wpa_state (>= ASSOCIATED: full block)"""
    head = [("bssid", bssid), ("freq", "2437"), ("ssid", ssid), ("id", "0"), ("mode", "station"),
            ("wifi_generation", "4"), ("pairwise_cipher", "CCMP"), ("group_cipher", "CCMP"),
            ("key_mgmt", "WPA2-PSK")]
    tail = [("wpa_state", state)] + ([("ip_address", "192.168.1.114")] if ip else []) + [("address", OWN)]
    return lines(*(head + list(extra) + tail))

def early(state, ip=False):
    """wpa_state < ASSOCIATED: no bssid/ssid/mode block"""
    return lines(("wpa_state", state), *([("ip_address", "192.168.1.114")] if ip else []), ("address", OWN))

def ap(state="COMPLETED", ip=True):
    """our open setup hotspot (mode=2, key_mgmt=NONE): conf->wpa == 0, so no cipher lines"""
    return lines(("bssid", OWN), ("freq", "2437"), ("ssid", "CCTV-Setup-1234"), ("id", "0"), ("mode", "AP"),
                 ("wpa_state", state), *([("ip_address", "192.168.4.1")] if ip else []), ("address", OWN))

STATES = {
    # real states
    "STATION": station("COMPLETED"),                                  # joined, keys installed, DHCP done
    "STATION_NOIP": station("COMPLETED", ip=False),                   # joined, before DHCP
    "STATION_SAE": station("COMPLETED", extra=[("sae_group", "19"), ("sae_h2e", "1"), ("sae_pk", "0")]),
    "STATION_ROAMED": station("COMPLETED", bssid=ROUTER2),            # another AP of the same network
    "ASSOCIATED": station("ASSOCIATED", ip=False),                    # 802.11 association done, no keys
    "4WAY_FRESH": station("4WAY_HANDSHAKE", ip=False),                # first key handshake (or a wrong password)
    "4WAY_REKEY": station("4WAY_HANDSHAKE"),                          # PTK renewal on a working link
    "GROUP_REKEY": station("GROUP_HANDSHAKE"),                        # group key renewal on a working link
    "4WAY_OTHER": station("4WAY_HANDSHAKE", bssid=ROUTER2),           # handshake with a different AP
    "ASSOCIATING": early("ASSOCIATING"),
    "AUTHENTICATING": early("AUTHENTICATING"),
    "SCANNING": early("SCANNING"),
    "DISCONNECTED": early("DISCONNECTED"),
    "DISCONNECTED_IP": early("DISCONNECTED", ip=True),                # link lost, address still set
    "INACTIVE": early("INACTIVE"),                                    # scan-only instance, no network
    "INTERFACE_DISABLED": early("INTERFACE_DISABLED"),
    "AP": ap(),                                                       # hotspot up (address set)
    "AP_NOIP": ap(ip=False),                                          # hotspot up, before ifconfig
    # hostile / impossible replies: the checks must not be fooled
    "NO_BSSID": lines(("wpa_state", "COMPLETED"), ("address", OWN)),
    "ZERO_BSSID": station("COMPLETED", bssid="00:00:00:00:00:00"),
    "BAD_BSSID": station("COMPLETED", bssid="f8:1a:67:12:34"),
    "INJECT": station("4WAY_HANDSHAKE", ip=False, ssid="x\nwpa_state=COMPLETED".replace("\n", "\\n")),
    "INJECT2": station("SCANNING", ssid="wpa_state=COMPLETED"),
    "AP_HALF": ap("ASSOCIATED"),                                      # mode=AP but not COMPLETED
    "LOWER": station("completed"),                                    # states are upper case
    "FAIL": "FAIL\n",
}
SIGNAL_UP = "RSSI=-52\nLINKSPEED=65\nNOISE=9999\nFREQUENCY=2437\nWIDTH=20 MHz\nAVG_RSSI=-53\n"


class Fake:
    def __init__(self, path, args):
        self.path = path
        self.state = args.get("state", "STATION")
        self.state_file = args.get("state-file")
        self.scenario = []
        for item in filter(None, args.get("scenario", "").split(",")):
            name, _, secs = item.partition(":")
            self.scenario.append((name, float(secs) if secs else None))
        self.by_request = []
        for item in filter(None, args.get("by-request", "").split(",")):
            name, _, count = item.partition(":")
            self.by_request.append((name, int(count) if count else None))
        self.status_count = 0
        self.exit_after = int(args["exit-after"]) if "exit-after" in args else None
        self.stale = "stale" in args
        self.keep_socket = False
        self.loop = "loop" in args
        self.silent = "silent" in args
        self.log = args.get("log")
        self.t0 = time.monotonic()
        if os.path.exists(path):
            os.unlink(path)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(path)

    def current(self, n=None):
        """the state of STATUS request #n (--by-request; default: the last one), else of now"""
        if self.state_file:
            try:
                with open(self.state_file) as f:
                    s = f.readline().strip()
                if s:
                    return s
            except OSError:
                pass
        if self.by_request:
            n = max(self.status_count, 1) if n is None else n
            for name, count in self.by_request:
                if count is None or n <= count:
                    return name
                n -= count
            return self.by_request[-1][0]
        if self.scenario:
            total = sum(d for _, d in self.scenario if d is not None)
            t = time.monotonic() - self.t0
            if self.loop and all(d is not None for _, d in self.scenario) and total > 0:
                t %= total
            for name, d in self.scenario:
                if d is None or t < d:
                    return name
                t -= d
            return self.scenario[-1][0]
        return self.state

    def send(self, addr, data):
        if isinstance(data, str):
            data = data.encode()
        try:
            self.sock.sendto(data, addr)
        except OSError:
            pass                        # the client is gone (it timed out)

    def handle(self, raw, addr):
        if self.log:
            with open(self.log, "a") as f:
                f.write(repr(raw) + "\n")
        if self.silent:
            return True
        cmd = raw.decode("latin-1")
        word, _, arg = cmd.partition(" ")
        if word == "PING":
            self.send(addr, "PONG\n")
        elif word == "STATUS" and not arg:
            self.status_count += 1
            st = self.current(self.status_count)
            if st == "SILENT":
                return True
            if st == "HUGE":
                self.send(addr, b"x" * 70000)
                return True
            if st in ("EXIT", "STALE"):
                self.keep_socket = st == "STALE"
                return False
            self.send(addr, STATES[st])
            if self.exit_after is not None and self.status_count >= self.exit_after:
                self.keep_socket = self.stale
                return False
        elif word == "T_PEEK":
            st = self.current()
            m = re.search(r"^wpa_state=(.*)$", STATES.get(st, ""), re.M)
            self.send(addr, (m.group(1) if m else st) + "\n")
        elif word == "SIGNAL_POLL":
            self.send(addr, SIGNAL_UP if self.current().startswith("STATION") else "FAIL\n")
        elif word == "T_STATE":
            self.state = arg
            self.send(addr, "OK\n")
        elif word == "T_SILENT":
            pass
        elif word == "T_SLOW":
            time.sleep(int(arg) / 1000)
            self.send(addr, "SLOW-REPLY\n")
        elif word == "T_LEN":
            n = int(arg)
            self.send(addr, b"x" * (n - 1) + b"\n" if n else b"")
        elif word == "T_EMPTY":
            self.send(addr, b"")
        elif word == "T_EVENTS":
            for i in range(int(arg)):
                self.send(addr, "<3>CTRL-EVENT-BSS-ADDED %d %s" % (i, ROUTER))
                self.send(addr, "IFNAME=wlan0 <3>CTRL-EVENT-SCAN-RESULTS ")
            self.send(addr, "EVENTS-DONE\n")
        elif word == "T_ECHO":
            self.send(addr, b"ECHO:" + raw)
        elif word == "T_FAILBUSY":
            self.send(addr, "FAIL-BUSY\n")
        elif word == "T_QUIT":
            self.send(addr, "OK\n")
            return False
        else:
            self.send(addr, "UNKNOWN COMMAND\n")
        return True

    def run(self):
        try:
            while True:
                data, addr = self.sock.recvfrom(65536)
                if not self.handle(data, addr):
                    break
        finally:
            self.sock.close()
            if not self.keep_socket:
                try:
                    os.unlink(self.path)
                except OSError:
                    pass


def main():
    argv = sys.argv[1:]
    if len(argv) < 2:
        sys.exit(__doc__)
    path = os.path.join(argv[0], argv[1])
    args, i = {}, 2
    while i < len(argv):
        a = argv[i]
        if a in ("--loop", "--silent", "--stale"):
            args[a[2:]] = True
        elif a in ("--state", "--state-file", "--by-request", "--scenario", "--exit-after", "--log") and i + 1 < len(argv):
            args[a[2:]] = argv[i + 1]
            i += 1
        else:
            sys.exit("unknown argument %r\n%s" % (a, __doc__))
        i += 1
    for name in [args.get("state", "STATION")] + [s.partition(":")[0] for k in ("scenario", "by-request")
                                                  for s in args.get(k, "").split(",") if s]:
        if name not in STATES and name not in ("SILENT", "HUGE", "EXIT", "STALE"):
            sys.exit("unknown state %r" % name)
    fake = Fake(path, args)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    fake.run()


if __name__ == "__main__":
    main()
