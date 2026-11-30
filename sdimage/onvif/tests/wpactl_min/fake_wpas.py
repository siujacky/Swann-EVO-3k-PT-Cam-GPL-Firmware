#!/usr/bin/env python3
"""fake_wpas.py - fake wpa_supplicant control socket for the wpactl_min tests.

usage: fake_wpas.py CTRL_DIR IFNAME

Binds CTRL_DIR/IFNAME (AF_UNIX, SOCK_DGRAM) and answers like wpa_supplicant 2.11: one
request at a time (a slow request delays the next one), each reply sent to the
requester's own socket. Some replies come after unsolicited "<3>CTRL-EVENT-..."
messages, as an ATTACHed client would see them. Commands starting with T_ are test
hooks used by test_wpactl.c.

Environment (onvifd_e2e.sh): FAKE_WPAS_HOSTILE=1 adds the HOSTILE networks to SCAN_RESULTS,
FAKE_WPAS_SILENT=1 never answers anything.
"""
import os
import random
import socket
import struct
import sys
import time

# bssid, freq, signal, flags, ssid as printf_encode()d by wpa_supplicant
RESULTS = [
    ("f8:1a:67:00:00:01", 2437, -61, "[WPA2-PSK-CCMP][WPS][ESS]", r"HomeNet"),
    ("f8:1a:67:00:00:02", 5180, -44, "[WPA2-PSK-CCMP][ESS]", r"HomeNet"),
    ("F8:1A:67:00:00:03", 2412, -70, "[WPA2-PSK-CCMP][ESS]", r"HomeNet"),
    ("aa:bb:cc:00:00:04", 2462, -55, "[WPA2-SAE-CCMP][SAE-H2E][ESS]", r"Caf\xc3\xa9"),
    ("aa:bb:cc:00:00:05", 2412, -80, "[ESS]", r"Open Lounge"),
    ("aa:bb:cc:00:00:06", 5745, -66, "[WPA2-EAP-CCMP][ESS]", r"Corp"),
    ("aa:bb:cc:00:00:07", 2437, -73, "[WEP][ESS]", r"OldRouter"),
    ("aa:bb:cc:00:00:08", 2437, -50, "[WPA2-PSK+SAE-CCMP][ESS]", r"tab\there"),
    ("aa:bb:cc:00:00:09", 2437, -52, "[WPA-PSK-TKIP][WPA2-PSK-CCMP+TKIP][ESS]", r'say \"hi\" \\o/'),
    ("aa:bb:cc:00:00:0a", 2437, -40, "[WPA2-PSK-CCMP][ESS]", r"nul\x00inside"),
    ("aa:bb:cc:00:00:0b", 2437, -41, "[WPA2-PSK-CCMP][ESS]", r""),
    ("aa:bb:cc:00:00:0c", 2437, -42, "[WPA2-PSK-CCMP][ESS]", r"\x00\x00\x00\x00"),
    ("aa:bb:cc:00:00:0d", 2437, -67, "[RSN-SAE-CCMP][ESS]", "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"),
    ("aa:bb:cc:00:00:0e", 2437, -68, "[WPA2-PSK-CCMP][ESS]", "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456"),
]
# SSIDs a neighbour can broadcast, printf_encode()d (see onvifd_e2e.py for what must come out)
HOSTILE = [
    ("02:00:00:00:00:a1", 2412, -47, "[WPA2-PSK-CCMP][ESS]", r"<script>alert(1)</script>"),
    ("02:00:00:00:00:a2", 2412, -48, "[ESS]", r'\"},{\"ssid\":\"x'),
    ("02:00:00:00:00:a3", 2412, -49, "[ESS]", r"\xff\xfe\xfd"),
    ("02:00:00:00:00:a4", 2412, -51, "[ESS]", r"a\xe2\x80\xa8b"),
    ("02:00:00:00:00:a5", 2412, -53, "[ESS]", r"\x01\e\x7f"),
    ("02:00:00:00:00:a6", 2412, -54, "[ESS]", r"\xff" * 32),
]
MALFORMED = (
    "zz:bb:cc:00:00:0f\t2437\t-30\t[ESS]\tBadBssid\n"
    "aa:bb:cc:00:00:10\t24x7\t-30\t[ESS]\tBadFreq\n"
    "garbage line\n"
    "aa:bb:cc:00:00:11\t2437\t-30\t[ESS]\tbad\\qescape\n"
)
STATUS_UP = (
    "bssid=f8:1a:67:00:00:02\nfreq=5180\nssid=Caf\\xc3\\xa9 \\\"5G\\\"\nid=0\nmode=station\n"
    "wifi_generation=5\npairwise_cipher=CCMP\ngroup_cipher=CCMP\nkey_mgmt=WPA2-PSK\n"
    "wpa_state=COMPLETED\nip_address=192.168.1.114\np2p_device_address=02:11:22:33:44:56\n"
    "address=02:11:22:33:44:55\nuuid=1d5a7a3e-0000-5000-8000-021122334455\n"
)
STATUS_DOWN = (
    "wpa_state=DISCONNECTED\np2p_device_address=02:11:22:33:44:56\n"
    "address=02:11:22:33:44:55\nuuid=1d5a7a3e-0000-5000-8000-021122334455\n"
)
SIGNAL_UP = ("RSSI=-52\nLINKSPEED=65\nNOISE=9999\nFREQUENCY=5180\nWIDTH=80 MHz\n"
             "CENTER_FRQ1=5210\nAVG_RSSI=-53\n")


class FakeWpas:
    def __init__(self, path):
        self.path = path
        self.connected = True
        self.count = {}
        self.sock = self.listen()

    def listen(self):
        if os.path.exists(self.path):
            os.unlink(self.path)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.bind(self.path)
        # blocking sends wait while the client's queue is full (floods), but not forever
        s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", 3, 0))
        return s

    def send(self, addr, data):
        if isinstance(data, str):
            data = data.encode("ascii")
        try:
            self.sock.sendto(data, addr)
        except OSError:
            pass        # requester gone, e.g. its socket was replaced after a timeout

    def handle(self, cmd, addr):
        word, _, arg = cmd.partition(" ")
        self.count[word] = n = self.count.get(word, 0) + 1
        if os.environ.get("FAKE_WPAS_SILENT"):
            return True
        if word == "PING":
            if n % 3 == 0:
                self.send(addr, "<3>CTRL-EVENT-SCAN-RESULTS ")
            self.send(addr, "PONG\n")
        elif word == "SCAN":
            self.send(addr, "<3>CTRL-EVENT-SCAN-STARTED ")
            self.send(addr, "OK\n")
        elif word == "SCAN_RESULTS":
            if n % 2:
                self.send(addr, "<3>CTRL-EVENT-SCAN-RESULTS ")
                self.send(addr, "IFNAME=wlan0 <3>CTRL-EVENT-BSS-ADDED 0 f8:1a:67:00:00:01")
            extra = HOSTILE if os.environ.get("FAKE_WPAS_HOSTILE") else []
            self.send(addr, "bssid / frequency / signal level / flags / ssid\n"
                      + "".join("%s\t%d\t%d\t%s\t%s\n" % r for r in RESULTS + extra) + MALFORMED)
        elif word == "STATUS":
            if n % 2:
                self.send(addr, "<2>CTRL-EVENT-CONNECTED - Connection to f8:1a:67:00:00:02 completed")
            self.send(addr, STATUS_UP if self.connected else STATUS_DOWN)
        elif word == "SIGNAL_POLL":
            self.send(addr, SIGNAL_UP if self.connected else "FAIL\n")
        elif word in ("T_CONNECT", "T_DISCONNECT"):
            self.connected = word == "T_CONNECT"
            self.send(addr, "OK\n")
        elif word == "T_SILENT":
            pass
        elif word == "T_SLOW":              # a busy daemon: later requests wait too
            time.sleep(int(arg) / 1000)
            self.send(addr, "SLOW-REPLY\n")
        elif word == "T_LEN":               # reply of exactly that many bytes
            size = int(arg)
            self.send(addr, "x" * (size - 1) + "\n" if size else b"")
        elif word == "T_EMPTY":
            self.send(addr, b"")
        elif word == "T_FLOOD":
            for i in range(int(arg)):
                self.send(addr, "<2>CTRL-EVENT-BSS-ADDED %d aa:bb:cc:dd:ee:%02x" % (i, i & 0xff))
            self.send(addr, "FLOOD-DONE\n")
        elif word == "T_ENDLESS":           # events for a while, never a reply
            stop = time.monotonic() + int(arg) / 1000
            i = 0
            while time.monotonic() < stop:
                self.send(addr, "<2>CTRL-EVENT-BSS-ADDED %d aa:bb:cc:dd:ee:ff" % i)
                i += 1
        elif word == "T_TRICKLE":           # events spread out in time
            count, gap = (int(x) for x in arg.split())
            for _ in range(count):
                self.send(addr, "<3>CTRL-EVENT-SCAN-STARTED ")
                time.sleep(gap / 1000)
            self.send(addr, "TRICKLE-DONE\n")
        elif word == "T_IFNAME":            # events as a global control socket sends them
            self.send(addr, "IFNAME=wlan0 <3>CTRL-EVENT-SCAN-RESULTS ")
            self.send(addr, "IFNAME=wlan0 <4>WPS-AP-AVAILABLE ")
            self.send(addr, "IFNAME-DONE\n")
        elif word == "T_LT":                # '<' without a digit is not an event
            self.send(addr, "<x>not an event\n")
        elif word == "T_STALE":             # an extra datagram after the reply
            self.send(addr, "OK\n")
            time.sleep(0.03)
            self.send(addr, "STALE\n")
        elif word == "T_RAND":              # random events, then a reply the client can verify
            seed, size = (int(x) for x in arg.split())
            rnd = random.Random(seed)
            for _ in range(rnd.randint(0, 3)):
                ev = b"<%d>" % rnd.randint(0, 9) + bytes(rnd.randrange(256) for _ in range(rnd.randint(0, 300)))
                self.send(addr, b"IFNAME=wlan0 " + ev if rnd.random() < 0.3 else ev)
            body = bytes((seed * 7 + i * 131) & 0xff for i in range(size))
            self.send(addr, b"R" + body[1:] if size else b"")
        elif word == "T_RESTART":           # a new socket at the same path
            self.send(addr, "OK\n")
            self.sock.close()
            self.sock = self.listen()
        elif word == "T_GONE":              # no socket at all for a while
            self.send(addr, "OK\n")
            self.sock.close()
            os.unlink(self.path)
            time.sleep(int(arg) / 1000)
            self.sock = self.listen()
        elif word == "T_QUIT":
            self.send(addr, "OK\n")
            return False
        else:
            self.send(addr, "UNKNOWN COMMAND\n")
        return True

    def run(self):
        while True:
            data, addr = self.sock.recvfrom(65536)
            if not self.handle(data.decode("latin-1"), addr):
                break
        self.sock.close()
        os.unlink(self.path)


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    FakeWpas(os.path.join(sys.argv[1], sys.argv[2])).run()


if __name__ == "__main__":
    main()
