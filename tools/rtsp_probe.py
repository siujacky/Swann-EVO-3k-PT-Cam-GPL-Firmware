"""Minimal RTSP client: prove a camera stream works without ffmpeg/VLC.

usage: python -I rtsp_probe.py rtsp://<ip>:<port>/<path> [--secs 8] [--save out.h264]

Does OPTIONS -> DESCRIBE -> SETUP (RTP over the RTSP TCP connection) -> PLAY,
then counts RTP packets and video NAL unit types (H.264 or H.265) for a few
seconds. --save writes the reassembled Annex-B elementary stream, which VLC
opens directly. Treats everything the camera sends as untrusted data.
"""
import argparse
import re
import socket
import struct
import time
from collections import Counter
from urllib.parse import urlparse

H264_NAMES = {1: "P/B slice", 5: "IDR (keyframe)", 6: "SEI", 7: "SPS", 8: "PPS"}
H265_NAMES = {1: "P/B slice", 19: "IDR (keyframe)", 20: "IDR (keyframe)", 32: "VPS", 33: "SPS", 34: "PPS"}


class Rtsp:
    def __init__(self, url, timeout=6):
        u = urlparse(url)
        self.url, self.cseq, self.session = url, 0, None
        self.sock = socket.create_connection((u.hostname, u.port or 554), timeout=timeout)
        self.buf = b""

    def request(self, method, url=None, headers=None):
        self.cseq += 1
        lines = [f"{method} {url or self.url} RTSP/1.0", f"CSeq: {self.cseq}", "User-Agent: rtsp_probe"]
        if self.session:
            lines.append(f"Session: {self.session}")
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.sock.recv(4096)
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        head = head.decode("latin-1")
        status = head.split("\r\n")[0]
        hdrs = {k.strip().lower(): v.strip() for k, v in
                (ln.split(":", 1) for ln in head.split("\r\n")[1:] if ":" in ln)}
        n = int(hdrs.get("content-length", 0))
        while len(self.buf) < n:
            self.buf += self.sock.recv(4096)
        body, self.buf = self.buf[:n].decode("latin-1"), self.buf[n:]
        if "session" in hdrs:
            self.session = hdrs["session"].split(";")[0]
        return status, hdrs, body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--secs", type=float, default=8)
    ap.add_argument("--save")
    a = ap.parse_args()

    c = Rtsp(a.url)
    st, h, _ = c.request("OPTIONS")
    print("OPTIONS :", st, "|", h.get("public", ""))
    st, h, sdp = c.request("DESCRIBE", headers={"Accept": "application/sdp"})
    print("DESCRIBE:", st)
    if not st.split()[1].startswith("2"):
        raise SystemExit("DESCRIBE refused - wrong path or authentication required")
    print("--- SDP ---\n" + sdp.strip() + "\n-----------")

    video = re.search(r"m=video[\s\S]*?(?=\nm=|\Z)", sdp)
    if not video:
        raise SystemExit("no video track in SDP")
    vsec = video.group()
    codec = "H265" if re.search(r"rtpmap:\d+ H265", vsec, re.I) else "H264"
    ctrl = re.search(r"a=control:(\S+)", vsec)
    track = ctrl.group(1) if ctrl else ""
    base = h.get("content-base", a.url.rstrip("/") + "/")
    track_url = track if track.startswith("rtsp://") else base.rstrip("/") + "/" + track if track not in ("", "*") else a.url
    st, h, _ = c.request("SETUP", track_url, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
    print("SETUP   :", st, "|", h.get("transport", ""))
    st, h, _ = c.request("PLAY", headers={"Range": "npt=0.000-"})
    print("PLAY    :", st)

    names = H265_NAMES if codec == "H265" else H264_NAMES
    nals, pkts, nbytes = Counter(), 0, 0
    out = open(a.save, "wb") if a.save else None
    c.sock.settimeout(3)
    data, t0 = c.buf, time.time()
    while time.time() - t0 < a.secs:
        try:
            chunk = c.sock.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            break
        data += chunk
        while len(data) >= 4 and data[0:1] == b"$":
            ch, ln = data[1], struct.unpack(">H", data[2:4])[0]
            if len(data) < 4 + ln:
                break
            pkt, data = data[4:4 + ln], data[4 + ln:]
            if ch != 0 or len(pkt) < 13:
                continue
            pkts += 1
            nbytes += len(pkt)
            cc = pkt[0] & 0x0F
            pl = pkt[12 + 4 * cc:]
            if codec == "H264":
                t = pl[0] & 0x1F
                if t == 28:                      # FU-A fragment
                    inner = pl[1] & 0x1F
                    if pl[1] & 0x80:             # start bit
                        nals[inner] += 1
                        if out:
                            out.write(b"\0\0\0\1" + bytes([(pl[0] & 0xE0) | inner]) + pl[2:])
                    elif out:
                        out.write(pl[2:])
                elif t < 24:
                    nals[t] += 1
                    if out:
                        out.write(b"\0\0\0\1" + pl)
            else:
                t = (pl[0] >> 1) & 0x3F
                if t == 49:                      # FU fragment
                    inner = pl[2] & 0x3F
                    if pl[2] & 0x80:
                        nals[inner] += 1
                        if out:
                            out.write(b"\0\0\0\1" + bytes([(pl[0] & 0x81) | (inner << 1), pl[1]]) + pl[3:])
                    elif out:
                        out.write(pl[3:])
                elif t < 48:
                    nals[t] += 1
                    if out:
                        out.write(b"\0\0\0\1" + pl)
        if data and data[0:1] != b"$":       # RTSP reply interleaved in the stream: skip it
            i = data.find(b"$")
            data = data[i:] if i >= 0 else b""
    el = time.time() - t0
    if out:
        out.close()
    print(f"--- {codec}: {pkts} RTP packets, {nbytes * 8 / el / 1000:.0f} kbit/s over {el:.1f}s ---")
    for t, n in sorted(nals.items()):
        print(f"   NAL {t:2d} {names.get(t, ''):16s} x{n}")
    ok = pkts > 0 and any(t in nals for t in (5, 19, 20))
    print("RESULT:", "STREAM OK (video packets + keyframe received)" if ok else "NO USABLE VIDEO")


if __name__ == "__main__":
    main()
