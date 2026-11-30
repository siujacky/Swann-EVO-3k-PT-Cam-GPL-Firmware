#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""rtsp_client.py - a small RTSP/RTP test client for vf-rtspd (standard library only).

usage: rtsp_client.py URL [--user U --password P] [--udp] [--secs S] [--out file.h264]
                          [--source file.h264] [--expect-fail 401|403|453|503|551] [--require backchannel]
                          [--bind ADDR] [--stall S --rcvbuf N]
Prints one JSON object: status codes, packets, access units, seq gaps, marker/timestamp checks,
RTCP sender reports, RTP-Info, and (with --source) whether every received NAL unit equals the
source stream's NAL units in order (cyclic). --bind: the client's source address (127.0.0.x, for
the server's per-address limit). --stall: stop reading 1 s after PLAY for S seconds (TCP; a small
--rcvbuf makes the server's queue fill sooner); "ts_gaps" counts timestamp jumps of more than 1.5
frame intervals (access units the server dropped) and "ts_gaps_not_idr" those not followed by an
IDR (R1: after a drop the server waits for the next IDR). Exit 0 = all checks passed.
"""
import argparse
import hashlib
import json
import os
import re
import socket
import struct
import sys
import time


def md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class Rtsp:
    def __init__(self, url, user=None, pw=None, bind=None, rcvbuf=None):
        m = re.match(r"rtsp://([^/:]+)(?::(\d+))?(/.*)?$", url)
        self.host, self.port, self.path = m.group(1), int(m.group(2) or 554), m.group(3) or "/"
        self.url = url
        self.user, self.pw = user, pw
        self.s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if rcvbuf:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        if bind:
            self.s.bind((bind, 0))
        self.s.settimeout(10)
        self.s.connect((self.host, self.port))
        self.cseq = 0
        self.auth = None
        self.buf = b""
        self.interleaved = []          # (channel, payload) received while waiting for a reply

    def _read_reply(self):
        while True:
            while self.buf.startswith(b"$"):
                if len(self.buf) < 4:
                    break
                n = struct.unpack(">H", self.buf[2:4])[0]
                if len(self.buf) < 4 + n:
                    break
                self.interleaved.append((self.buf[1], self.buf[4:4 + n]))
                self.buf = self.buf[4 + n:]
            i = self.buf.find(b"\r\n\r\n")
            if i >= 0 and not self.buf.startswith(b"$"):
                head = self.buf[:i].decode("latin1")
                hdrs = {}
                for line in head.split("\r\n")[1:]:
                    k, _, v = line.partition(":")
                    hdrs[k.strip().lower()] = v.strip()
                n = int(hdrs.get("content-length", "0"))
                if len(self.buf) >= i + 4 + n:
                    body = self.buf[i + 4:i + 4 + n].decode("latin1")
                    self.buf = self.buf[i + 4 + n:]
                    code = int(head.split(" ")[1])
                    return code, hdrs, body
            d = self.s.recv(65536)
            if not d:
                raise ConnectionError("closed")
            self.buf += d

    def request(self, method, url=None, headers=None, retry_auth=True):
        url = url or self.url
        self.cseq += 1
        h = {"CSeq": str(self.cseq), "User-Agent": "vf-rtspd-test"}
        if self.auth:
            h["Authorization"] = self._authz(method, url)
        h.update(headers or {})
        msg = "%s %s RTSP/1.0\r\n" % (method, url) + "".join("%s: %s\r\n" % kv for kv in h.items()) + "\r\n"
        self.s.sendall(msg.encode())
        code, hdrs, body = self._read_reply()
        if code == 401 and retry_auth and self.user is not None:
            ch = hdrs.get("www-authenticate", "")
            m = re.match(r'Digest realm="([^"]*)", nonce="([^"]*)"(.*)$', ch)
            if not m:
                raise ValueError("challenge not in live555 order: %r" % ch)
            self.auth = {"realm": m.group(1), "nonce": m.group(2), "qop": "qop=" in m.group(3)}
            return self.request(method, url, headers, retry_auth=False)
        return code, hdrs, body

    def _authz(self, method, url):
        a = self.auth
        ha1 = md5("%s:%s:%s" % (self.user, a["realm"], self.pw))
        ha2 = md5("%s:%s" % (method, url))
        resp = md5("%s:%s:%s" % (ha1, a["nonce"], ha2))     # RFC 2069 (what live555 sends)
        return 'Digest username="%s", realm="%s", nonce="%s", uri="%s", response="%s"' % (
            self.user, a["realm"], a["nonce"], url, resp)


def nal_units(data):
    out, idx = [], [m.start() for m in re.finditer(b"\x00\x00\x01", data)]
    for k, i in enumerate(idx):
        s = i + 3
        e = idx[k + 1] if k + 1 < len(idx) else len(data)
        n = data[s:e].rstrip(b"\x00")
        if n:
            out.append(n)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--user")
    ap.add_argument("--password")
    ap.add_argument("--udp", action="store_true")
    ap.add_argument("--secs", type=float, default=4.0)
    ap.add_argument("--out")
    ap.add_argument("--source")
    ap.add_argument("--expect-fail", type=int)
    ap.add_argument("--require")
    ap.add_argument("--no-teardown", action="store_true")
    ap.add_argument("--bind")
    ap.add_argument("--stall", type=float, default=0)
    ap.add_argument("--rcvbuf", type=int)
    a = ap.parse_args()
    res = {"url": a.url, "ok": False}
    r = Rtsp(a.url, a.user, a.password, a.bind, a.rcvbuf)
    code, hdrs, _ = r.request("OPTIONS")
    res["options"] = code
    extra = {"Accept": "application/sdp"}
    if a.require:
        extra["Require"] = a.require
    code, hdrs, sdp = r.request("DESCRIBE", headers=extra)
    res["describe"] = code
    if a.expect_fail:
        res["ok"] = code == a.expect_fail
        res["challenge"] = hdrs.get("www-authenticate", "")
        print(json.dumps(res))
        return 0 if res["ok"] else 1
    if code != 200:
        print(json.dumps(res))
        return 1
    res["sdp_sprop"] = "sprop-parameter-sets" in sdp
    res["sdp_dims"] = (re.search(r"x-dimensions:(\d+,\d+)", sdp) or [None, None])[1]
    base = hdrs.get("content-base", a.url + "/")
    track = base + "track0"
    if a.udp:
        u1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u1.bind((a.bind or "0.0.0.0", 0))
        p = u1.getsockname()[1]
        u2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            u2.bind((a.bind or "0.0.0.0", p + 1))
        except OSError:
            u2.bind((a.bind or "0.0.0.0", 0))
        tr = "RTP/AVP;unicast;client_port=%d-%d" % (p, u2.getsockname()[1])
    else:
        tr = "RTP/AVP/TCP;unicast;interleaved=0-1"
    code, hdrs, _ = r.request("SETUP", track, {"Transport": tr})
    res["setup"] = code
    if code != 200:
        print(json.dumps(res))
        return 1
    sess = hdrs["session"].split(";")[0]
    res["transport"] = hdrs.get("transport", "")
    t0 = time.time()
    code, hdrs, _ = r.request("PLAY", base, {"Session": sess, "Range": "npt=0.000-"})
    res["play"] = code
    res["play_delay_ms"] = int((time.time() - t0) * 1000)
    res["rtp_info"] = hdrs.get("rtp-info", "")
    pkts, rtcp = [], 0
    end = time.time() + a.secs
    if a.udp:
        u1.settimeout(0.5)
        u2.setblocking(False)
        while time.time() < end:
            try:
                d, _ = u1.recvfrom(65536)
                pkts.append(d)
            except socket.timeout:
                pass
            try:
                while True:
                    d2, _ = u2.recvfrom(2048)
                    if len(d2) >= 8 and d2[1] == 200:
                        rtcp += 1
            except (BlockingIOError, OSError):
                pass
    else:
        r.s.settimeout(0.5)
        stall_at = time.time() + 1.0 if a.stall else None
        while time.time() < end:
            if stall_at and time.time() >= stall_at:
                time.sleep(a.stall)                  # a viewer that stops reading (R1: the lag limit)
                stall_at = None
            for ch, p in r.interleaved:
                if ch == 0:
                    pkts.append(p)
                elif len(p) >= 2 and p[1] == 200:
                    rtcp += 1
            r.interleaved = []
            try:
                d = r.s.recv(262144)
                if not d:
                    break
                r.buf += d
            except socket.timeout:
                continue
            while r.buf.startswith(b"$") and len(r.buf) >= 4:
                n = struct.unpack(">H", r.buf[2:4])[0]
                if len(r.buf) < 4 + n:
                    break
                r.interleaved.append((r.buf[1], r.buf[4:4 + n]))
                r.buf = r.buf[4 + n:]
    # depacketize
    seqs, gaps, aus, cur, cur_ts, ts_back, markers = [], 0, [], [], None, 0, 0
    fu = None
    first_ts = None
    for p in pkts:
        if len(p) < 13 or p[0] >> 6 != 2:
            continue
        m, seq, ts = p[1] >> 7, struct.unpack(">H", p[2:4])[0], struct.unpack(">I", p[4:8])[0]
        if first_ts is None:
            first_ts = (seq, ts)
        if seqs and (seq - seqs[-1]) & 0xffff != 1:
            gaps += 1
        seqs.append(seq)
        if cur_ts is not None and ts != cur_ts and cur:
            aus.append(cur)          # AU without a marker
            cur = []
        if cur_ts is not None and ((ts - cur_ts) & 0xffffffff) > 0x80000000:
            ts_back += 1
        cur_ts = ts
        pl = p[12:]
        t = pl[0] & 0x1f
        if t == 28:
            if pl[1] & 0x80:
                fu = bytes([(pl[0] & 0xe0) | (pl[1] & 0x1f)]) + pl[2:]
            elif fu is not None:
                fu += pl[2:]
            if pl[1] & 0x40 and fu is not None:
                cur.append(fu)
                fu = None
        elif t < 24:
            cur.append(bytes(pl))
        if m:
            markers += 1
            aus.append(cur)
            cur = []
    nals = [n for au in aus for n in au]
    res.update({"packets": len(pkts), "seq_gaps": gaps, "aus": len(aus), "markers": markers, "ts_backwards": ts_back,
                "rtcp_sr": rtcp, "nals": len(nals)})
    # access units the server dropped: a timestamp jump of more than 1.5 frame intervals (20 fps)
    au_ts, last = [], None
    for p in pkts:
        if len(p) >= 13 and p[0] >> 6 == 2 and p[1] >> 7:
            au_ts.append(struct.unpack(">I", p[4:8])[0])
    tsg = tsg_bad = 0
    for k in range(1, min(len(au_ts), len(aus))):
        if ((au_ts[k] - au_ts[k - 1]) & 0xffffffff) > 6750:
            tsg += 1
            if not any((n[0] & 0x1f) == 5 for n in aus[k]):
                tsg_bad += 1
    res.update({"ts_gaps": tsg, "ts_gaps_not_idr": tsg_bad})
    if first_ts and res["rtp_info"]:
        mi = re.search(r"seq=(\d+);rtptime=(\d+)", res["rtp_info"])
        res["rtp_info_exact"] = bool(mi) and int(mi.group(1)) == first_ts[0] and int(mi.group(2)) == first_ts[1]
    if aus:
        res["first_au_idr"] = any((n[0] & 0x1f) == 5 for n in aus[0])
    if a.out:
        with open(a.out, "wb") as f:
            for n in nals:
                f.write(b"\x00\x00\x00\x01" + n)
    if a.source:
        src = nal_units(open(a.source, "rb").read())
        ok = False
        if nals:
            for p0 in [i for i in range(len(src)) if src[i] == nals[0]]:
                if all(nals[k] == src[(p0 + k) % len(src)] for k in range(len(nals))):
                    ok = True
                    break
        res["bit_exact"] = ok
    if not a.no_teardown:
        try:
            code, _, _ = r.request("TEARDOWN", base, {"Session": sess})
            res["teardown"] = code
        except Exception:
            res["teardown"] = None
    res["ok"] = (res["play"] == 200 and len(aus) > 5 and gaps == 0 and ts_back == 0 and res.get("first_au_idr", False)
                 and tsg_bad == 0 and (not a.source or res.get("bit_exact")))
    print(json.dumps(res))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
