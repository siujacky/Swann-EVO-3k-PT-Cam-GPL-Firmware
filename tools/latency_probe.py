"""Measure the camera's own video latency (sensor -> encoder -> RTSP -> network), without any
player buffering.

usage:  python -I tools\\latency_probe.py <camera-ip> [--trials 3]

How: receive the RTSP stream (TCP) and note every frame's arrival time and size; at a known
moment start a pan (ONVIF ContinuousMove). The first frame that reflects the motion is much
bigger (H.264 P-frames grow when the whole picture moves). latency = its arrival - the command.
Includes the motor's start-up (tens of ms). Each pan is reversed, so the camera ends where it began.
"""
import argparse
import os
import re
import socket
import statistics
import struct
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rtsp_probe import Rtsp  # noqa: E402

SOAP = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>{}'
        '</s:Body></s:Envelope>')


def ptz(ip, body):
    req = urllib.request.Request(f"http://{ip}/onvif/ptz_service", data=SOAP.format(body).encode(),
                                 headers={"Content-Type": "application/soap+xml"}, method="POST")
    urllib.request.urlopen(req, timeout=5).read()


def move(ip, x):
    ptz(ip, '<tptz:ContinuousMove><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:Velocity>'
            f'<tt:PanTilt x="{x}" y="0"/></tptz:Velocity><tptz:Timeout>PT2S</tptz:Timeout></tptz:ContinuousMove>')


def stop(ip):
    ptz(ip, '<tptz:Stop><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:PanTilt>true</tptz:PanTilt></tptz:Stop>')


class Receiver(threading.Thread):
    """frames: list of (arrival perf_counter of the first packet, bytes, is_idr)"""

    def __init__(self, url, save=None):
        super().__init__(daemon=True)
        self.out = open(save, "wb") if save else None
        self.c = Rtsp(url)
        st, h, sdp = self.c.request("DESCRIBE", headers={"Accept": "application/sdp"})
        vsec = re.search(r"m=video[\s\S]*?(?=\nm=|\Z)", sdp).group()
        ctrl = re.search(r"a=control:(\S+)", vsec)
        base = h.get("content-base", url.rstrip("/") + "/")
        track = ctrl.group(1) if ctrl else ""
        turl = track if track.startswith("rtsp://") else base.rstrip("/") + "/" + track
        self.c.request("SETUP", turl, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
        self.c.request("PLAY", headers={"Range": "npt=0.000-"})
        self.frames, self.running = [], True

    def run(self):
        s, data, cur = self.c.sock, self.c.buf, None
        s.settimeout(2)
        while self.running:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            now = time.perf_counter()
            data += chunk
            while len(data) >= 4 and data[0:1] == b"$":
                ch, ln = data[1], struct.unpack(">H", data[2:4])[0]
                if len(data) < 4 + ln:
                    break
                pkt, data = data[4:4 + ln], data[4 + ln:]
                if ch != 0 or len(pkt) < 13:
                    continue
                ts = struct.unpack(">I", pkt[4:8])[0]
                pl = pkt[12 + 4 * (pkt[0] & 0x0F):]
                nal = pl[0] & 0x1F
                inner = pl[1] & 0x1F if nal == 28 and len(pl) > 1 else nal
                if self.out:                                   # Annex B copy for decoding
                    if nal == 28 and len(pl) > 2:
                        if pl[1] & 0x80:
                            self.out.write(b"\0\0\0\1" + bytes([(pl[0] & 0xE0) | inner]) + pl[2:])
                        else:
                            self.out.write(pl[2:])
                    elif nal < 24:
                        self.out.write(b"\0\0\0\1" + pl)
                if cur is None or cur[0] != ts:
                    if cur:
                        self.frames.append((cur[1], cur[2], cur[3]))
                    cur = [ts, now, 0, False]
                cur[2] += len(pl)
                cur[3] = cur[3] or inner == 5
            if data and data[0:1] != b"$":
                i = data.find(b"$")
                data = data[i:] if i >= 0 else b""


def phase_shift(a, b, win):
    """Global translation (dx, dy) in pixels of picture b against picture a, by phase correlation with
    parabolic sub-pixel refinement. A pan shifts the whole picture; people moving only change parts of it,
    so this ignores them, unlike a plain picture difference."""
    import numpy as np
    r = np.fft.irfft2(np.fft.rfft2(a * win) * np.conj(np.fft.rfft2(b * win)) /
                      (np.abs(np.fft.rfft2(a * win) * np.conj(np.fft.rfft2(b * win))) + 1e-9), s=a.shape)
    h, w = r.shape
    py, px = np.unravel_index(int(np.argmax(r)), r.shape)
    c = r[py, px]
    dx = float(px if px <= w // 2 else px - w)
    dy = float(py if py <= h // 2 else py - h)
    lft, rgt, up, dn = r[py, (px - 1) % w], r[py, (px + 1) % w], r[(py - 1) % h, px], r[(py + 1) % h, px]
    if lft - 2 * c + rgt:
        dx += 0.5 * (lft - rgt) / (lft - 2 * c + rgt)
    if up - 2 * c + dn:
        dy += 0.5 * (up - dn) / (up - 2 * c + dn)
    return dx, dy


def decode_gray(clip):
    """Decode every picture of an Annex-B clip, in order and without dropping any (OpenCV/FFmpeg),
    as 480x340 grayscale (the bottom OSD rows cut off)."""
    import cv2
    cap = cv2.VideoCapture(clip, cv2.CAP_FFMPEG)
    out = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        out.append(cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (480, 360)).astype("float32")[:340])
    cap.release()
    return out


def pan_onsets(grays, arrival, cmds, stops, dump):
    """Per pan: when the whole picture starts moving (vs the move command) and when it stops moving
    (vs the stop command). Moving = the whole picture shifted by more than the quiet-time jitter."""
    import numpy as np
    win = np.outer(np.hanning(340), np.hanning(480)).astype(np.float32)
    dxs = [0.0] + [phase_shift(grays[k - 1], grays[k], win)[0] for k in range(1, len(grays))]
    starts, ends = [], []
    for n, (t0, t1) in enumerate(zip(cmds, stops)):
        quiet = sorted(abs(d) for d, t in zip(dxs, arrival) if t and t0 - 1.2 < t < t0)
        q80 = quiet[int(0.8 * (len(quiet) - 1))] if quiet else 0.0
        thr = max(0.75, 2.5 * q80)
        seq = [(t, d) for d, t in zip(dxs, arrival) if t and t0 < t < t0 + 4.0]
        if dump and n < 2:
            print(f"--- pan {n}: ms after the move command: horizontal shift px (stop sent at {1000 * (t1 - t0):.0f} ms)")
            print("   " + "  ".join(f"{1000 * (t - t0):.0f}:{d:+.1f}" for t, d in seq[:60]))
        # a stepper moves in jerks: start = a shifted frame followed by >= 3 shifted frames among the next 5
        on = next((i for i in range(len(seq) - 5) if abs(seq[i][1]) > thr
                   and sum(abs(d) > thr for _, d in seq[i + 1:i + 6]) >= 3), None)
        if on is None:
            print(f"pan {n}: no clear start (threshold {thr:.2f} px)")
            continue
        off = next((i for i in range(on + 3, len(seq) - 2) if all(abs(d) < thr / 2 for _, d in seq[i:i + 3])), None)
        starts.append((seq[on][0] - t0) * 1000)
        msg = f"pan {n}: picture starts moving {starts[-1]:.0f} ms after the move command"
        if off is not None:
            ends.append((seq[off][0] - t1) * 1000)
            msg += f", stops moving {ends[-1]:.0f} ms after the stop command"
        print(msg + f"  (shift {seq[on][1]:+.1f} px/frame, quiet jitter {q80:.2f})")
    if starts:
        print(f"START: median {statistics.median(starts):.0f} ms (min {min(starts):.0f}, max {max(starts):.0f}) "
              f"over {len(starts)} pans - includes the motor's start-up")
    if ends:
        print(f"STOP:  median {statistics.median(ends):.0f} ms (min {min(ends):.0f}, max {max(ends):.0f}) "
              f"over {len(ends)} pans - includes the motor's slow-down")


def decode_mode(a):
    """Exact method: decode every frame and find when the whole picture starts and stops moving."""
    tmp = os.path.join(os.environ.get("TEMP", "."), "latency_probe")
    os.makedirs(tmp, exist_ok=True)
    clip = os.path.join(tmp, "clip.h264")
    r = Receiver(f"rtsp://{a.ip}:554/{a.path}", save=clip)
    r.start()
    time.sleep(3)
    cmds, stops = [], []
    for i in range(a.trials):
        for x in (1.0, -1.0):
            time.sleep(3.0)
            cmds.append(time.perf_counter())
            move(a.ip, x)
            time.sleep(1.0)
            stops.append(time.perf_counter())
            stop(a.ip)
    time.sleep(3.0)
    r.running = False
    time.sleep(0.5)
    r.out.close()
    frames = r.frames
    first_idr = next(i for i, f in enumerate(frames) if f[2])
    grays = decode_gray(clip)
    # Picture k is frame k, or frame first_idr + k if the decoder skipped the frames before the first
    # keyframe (FFmpeg's default). The receiver never lists the frame still arriving when it stopped
    # (+1); the decoder may drop the last incomplete frames (-1, -2).
    offset = next((o for o in (first_idr, 0) if -2 <= len(grays) - (len(frames) - o) <= 1), None)
    if offset is None:
        raise SystemExit(f"decoded {len(grays)} pictures but received {len(frames)} frames (first keyframe "
                         f"#{first_idr}) - timing would be misaligned")
    grays = grays[:len(frames) - offset]
    print(f"decoded {len(grays)} pictures, received {len(frames)} frames (first keyframe #{first_idr}, "
          f"picture 0 = frame #{offset})")
    arrival = [frames[offset + k][0] for k in range(len(grays))]
    pan_onsets(grays, arrival, cmds, stops, bool(os.environ.get("LAT_DUMP")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ip")
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--decode", action="store_true", help="exact method: decode every frame (OpenCV)")
    ap.add_argument("--path", default="live/profile.0", help="stream path (live/HD for the 2560x1920 stream)")
    a = ap.parse_args()
    if a.decode:
        return decode_mode(a)
    r = Receiver(f"rtsp://{a.ip}:554/live/profile.0")
    r.start()
    time.sleep(4)
    lat = []
    for i in range(a.trials):
        for x in (0.6, -0.6):                      # pan, then back
            time.sleep(2.5)                        # settle: baseline frames
            base = [b for t, b, idr in r.frames[-30:] if not idr]
            t0 = time.perf_counter()
            move(a.ip, x)
            time.sleep(1.2)
            stop(a.ip)
            time.sleep(0.8)
            if os.environ.get("LAT_DUMP") and i == 0 and x > 0:
                print("  t-t0(ms)  bytes  idr")
                for t, b, idr in r.frames:
                    if -0.6 < t - t0 < 1.6:
                        print(f"  {1000 * (t - t0):8.0f} {b:6d}  {'I' if idr else ''}")
            # change point: first non-IDR frame clearly above the baseline's spread
            mu, sd = statistics.mean(base), statistics.pstdev(base)
            thr = max(mu + 4 * sd, 1.6 * mu)
            hit = next(((t, b) for t, b, idr in r.frames if t > t0 and not idr and b > thr), None)
            if hit:
                lat.append((hit[0] - t0) * 1000)
                print(f"trial {len(lat)}: first moving frame {hit[0] - t0:.3f} s after the command "
                      f"({hit[1]} B vs baseline median {statistics.median(base):.0f} B)", flush=True)
            else:
                print("trial: no clear motion frame (scene too uniform?)", flush=True)
    r.running = False
    fr = r.frames
    ts = [t for t, _, _ in fr]
    gaps = [b - a2 for a2, b in zip(ts, ts[1:])]
    idr = [i for i, (_, _, k) in enumerate(fr) if k]
    print(f"\nframes received: {len(fr)}, mean rate {len(fr) / (ts[-1] - ts[0]):.1f} fps, "
          f"inter-arrival median {statistics.median(gaps) * 1000:.0f} ms, max {max(gaps) * 1000:.0f} ms")
    if len(idr) > 1:
        print(f"keyframe interval: {statistics.median([b - a2 for a2, b in zip(idr, idr[1:])])} frames")
    if lat:
        print(f"CAMERA LATENCY (command -> first moving frame on this PC): median {statistics.median(lat):.0f} ms "
              f"(min {min(lat):.0f}, max {max(lat):.0f}) over {len(lat)} pans")


if __name__ == "__main__":
    main()
