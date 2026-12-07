#!/usr/bin/env python3
"""E2E verification of cctv-mediad (native ASan/UBSan AND ARMv7 qemu-arm-static).

Runs inside a private user + network namespace (build_and_test.sh: unshare -r -n): loopback and a dummy
interface only, nothing here can reach the LAN or the camera. Standard library only.

    test_cctv_mediad.py <native binary> <arm binary> [test name ...]
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RECORDINGS = HERE.parent.parent / "sdimage" / "tests"
if not (RECORDINGS / "qp_6s.h264").exists():
    _alt = Path(os.environ.get("CACHE_REPO", "/mnt/c/cctv-1")) / "sdimage" / "tests"
    if (_alt / "qp_6s.h264").exists():
        RECORDINGS = _alt
REAL_SD_SPS = base64.b64decode("Z2QAH6wa0B4C3TcFAQVAAAD6AAAnEAE=")
REAL_HD_SPS = base64.b64decode("Z2QAMqwa0AUAHjTcFAQVAAADA+gAAJxABA==")
REAL_PPS = base64.b64decode("aO4xshs=")
LAN_IP = "10.9.8.1"  # dummy interface inside the namespace: a caller that is not loopback
RESULTS: list[bool] = []


def check(name: str, ok: object, info: object = "") -> bool:
    RESULTS.append(bool(ok))
    print(("  PASS " if ok else "  FAIL ") + name + ("" if ok else f"   -> {str(info)[:400]}"), flush=True)
    return bool(ok)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ------------------------------------------------------------------ H.264 / ISO BMFF helpers
def split_annexb(data: bytes) -> list[bytes]:
    out, starts, i = [], [], 0
    while (j := data.find(b"\x00\x00\x01", i)) >= 0:
        starts.append(j + 3)
        i = j + 3
    for k, st in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else len(data)
        while e > st and data[e - 1] == 0:
            e -= 1
        out.append(data[st:e])
    return out


def group_aus(nals: list[bytes]) -> list[list[bytes]]:
    """parameter sets, SEI, AUD belong to the next picture; a slice with first_mb_in_slice 0 starts one"""
    aus: list[list[bytes]] = []
    cur: list[bytes] = []
    seen = False
    for n in nals:
        vcl = (n[0] & 31) in (1, 5)
        if seen and (not vcl or n[1] & 0x80):
            aus.append(cur)
            cur, seen = [], False
        cur.append(n)
        seen = seen or vcl
    if cur:
        aus.append(cur)
    return aus


def sample_of(au: list[bytes]) -> bytes:
    return b"".join(struct.pack(">I", len(n)) + n for n in au if (n[0] & 31) not in (7, 8, 9))


def is_idr(au: list[bytes]) -> bool:
    return any((n[0] & 31) == 5 for n in au)


def packetize(au: list[bytes], ts: int, seq: int, maxp: int) -> tuple[list[bytes], int]:
    """RFC 6184 as vf-rtspd and the vendor server do it: single NAL if it fits, else FU-A; marker on the last"""
    pl: list[bytes] = []
    for n in au:
        if len(n) <= maxp:
            pl.append(n)
            continue
        body, step = n[1:], maxp - 2
        for o in range(0, len(body), step):
            fh = (0x80 if o == 0 else 0) | (0x40 if o + step >= len(body) else 0) | (n[0] & 31)
            pl.append(bytes([(n[0] & 0xE0) | 28, fh]) + body[o : o + step])
    out = []
    for i, p in enumerate(pl):
        m = 0x80 if i == len(pl) - 1 else 0
        out.append(struct.pack(">BBHII", 0x80, m | 98, seq & 0xFFFF, ts & 0xFFFFFFFF, 0x1111) + p)
        seq += 1
    return out, seq


def synth(n: int, gop: int, idr: int, p: int, sps: bytes = REAL_SD_SPS) -> list[list[bytes]]:
    """n access units with unique bodies, no SEI: an IDR (with its parameter sets) every gop"""
    out = []
    for k in range(n):
        size = idr if k % gop == 0 else p
        body = struct.pack(">I", k) + bytes((k * 7 + i) & 0x7F | 1 for i in range(64))
        nal = bytes([0x65 if k % gop == 0 else 0x41, 0x88]) + (body * (size // len(body) + 1))[: size - 2]
        out.append(([sps, REAL_PPS] if k % gop == 0 else []) + [nal])
    return out


def walk_boxes(buf: bytes) -> list[tuple[bytes, int, int]]:
    out, pos = [], 0
    while pos + 8 <= len(buf):
        sz, typ = struct.unpack(">I4s", buf[pos : pos + 8])
        assert sz >= 8 and pos + sz <= len(buf), f"corrupt box {typ!r} sz={sz}"
        out.append((typ, pos, sz))
        pos += sz
    assert pos == len(buf), f"trailing bytes {len(buf) - pos}"
    return out


def parse_seg(b: bytes) -> dict:
    top = walk_boxes(b)
    assert [t for t, _, _ in top] == [b"moof", b"mdat"], top
    moof = b[: top[0][2]]
    traf = {t: moof[24 + 8 + o : 24 + 8 + o + s] for t, o, s in walk_boxes(moof[32:])}
    cnt, doff, dur, size, flags = struct.unpack(">IiIII", traf[b"trun"][12:32])
    assert traf[b"tfhd"][8:] == bytes([0, 2, 0, 0, 0, 0, 0, 1]) and traf[b"trun"][8:12] == bytes([0, 0, 7, 1])
    assert cnt == 1 and doff == len(moof) + 8 and size == len(b) - len(moof) - 8
    return {
        "seq": struct.unpack(">I", moof[20:24])[0],
        "dts": struct.unpack(">Q", traf[b"tfdt"][12:20])[0],
        "dur": dur,
        "key": flags == 0x02000000,
        "data": b[len(moof) + 8 :],
    }


# ------------------------------------------------------------------ mock RTSP server
class MockRtsp:
    """One RTSP server for every scenario. aus: what to stream (None = a small synthetic stream)."""

    def __init__(self, require_auth: bool = False, aus=None, maxp: int = 1400, pace: float = 0.025, steps=None,
                 audio: bool = True, pad_every: int = 0, stop_after: int = 0, close_after: int = 0, status: int = 200,
                 silent: bool = False, alt=None, loop: bool = True, video_needed: bool = False) -> None:
        self.require_auth, self.aus, self.maxp, self.pace = require_auth, aus, maxp, pace
        self.steps = steps or [4500]
        self.audio, self.pad_every = audio, pad_every
        self.stop_after, self.close_after, self.status, self.silent = stop_after, close_after, status, silent
        self.alt, self.loop, self.video_needed = alt, loop, video_needed
        self.server = None
        self.port = 0
        self.conns = 0
        self.reqs: list[tuple[int, str, str, float]] = []
        self.talk_rtp: list[bytes] = []
        self.teardowns = 0
        self.sent: list[tuple[int, int, bytes, bool]] = []  # (conn, rtp ts, sample, is IDR)
        self.audio_sent: list[bytes] = []
        self.writers: list[asyncio.StreamWriter] = []

    def n(self, method: str, part: str = "") -> int:
        return sum(1 for _, m, u, _ in self.reqs if m == method and part in u)

    async def start(self) -> "MockRtsp":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            for w in self.writers:
                w.close()

    def _stream(self, conn: int, hd: bool):
        if self.alt is not None and conn > 0:
            return self.alt
        return self.aus if self.aus is not None else synth(40, 4, 200, 60, REAL_HD_SPS if hd else REAL_SD_SPS)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn, self.conns = self.conns, self.conns + 1
        self.writers.append(writer)
        buf = bytearray()
        ch: dict[str, int] = {}
        hd = False
        tasks: list[asyncio.Task] = []
        try:
            while True:
                data = await reader.read(8192)
                if not data:
                    break
                buf.extend(data)
                while buf:
                    if buf[0] == 0x24:
                        if len(buf) < 4:
                            break
                        ln = struct.unpack(">H", buf[2:4])[0]
                        if len(buf) < 4 + ln:
                            break
                        self.talk_rtp.append(bytes(buf[4 : 4 + ln]))
                        del buf[: 4 + ln]
                        continue
                    idx = buf.find(b"\r\n\r\n")
                    if idx < 0:
                        break
                    head = bytes(buf[:idx]).decode("latin1")
                    del buf[: idx + 4]
                    lines = head.split("\r\n")
                    method, uri = lines[0].split()[:2]
                    hdrs = {k.strip().lower(): v.strip() for k, _, v in (ln_s.partition(":") for ln_s in lines[1:])}
                    cseq = hdrs.get("cseq", "1")
                    self.reqs.append((conn, method, uri, time.monotonic()))
                    if self.silent:
                        continue
                    if self.status != 200:
                        writer.write(f"RTSP/1.0 {self.status} No\r\nCSeq: {cseq}\r\n\r\n".encode())
                        continue
                    if self.require_auth and "authorization" not in hdrs:
                        writer.write(
                            f"RTSP/1.0 401 Unauthorized\r\nCSeq: {cseq}\r\n"
                            f'WWW-Authenticate: Digest realm="cctv-sd", nonce="nonce123", qop="auth"\r\n\r\n'.encode()
                        )
                        continue
                    extra, body = "Session: s1;timeout=60\r\n", b""
                    if method == "DESCRIBE":
                        hd = "/HD" in uri
                        first = next((a for a in self._stream(conn, hd) if is_idr(a)), [])
                        sps = next((x for x in first if (x[0] & 31) == 7), REAL_SD_SPS)
                        pps = next((x for x in first if (x[0] & 31) == 8), REAL_PPS)
                        sdp = (
                            f"v=0\r\nm=video 0 RTP/AVP 98\r\na=rtpmap:98 H264/90000\r\n"
                            f"a=fmtp:98 packetization-mode=1;sprop-parameter-sets={base64.b64encode(sps).decode()},"
                            f"{base64.b64encode(pps).decode()}\r\na=control:track1\r\n"
                        )
                        if self.audio:
                            sdp += (
                                "m=audio 0 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000/1\r\na=control:track2\r\n"
                                "m=audio 0 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000/1\r\na=sendonly\r\na=control:audioback\r\n"
                            )
                        body = sdp.encode("latin1")
                        extra = "Content-Type: application/sdp\r\n"
                    elif method == "SETUP":
                        tr = hdrs.get("transport", "")
                        kind = "back" if "audioback" in uri else "audio" if "track2" in uri else "video"
                        ch[kind] = int(tr.split("interleaved=")[1].split("-")[0])
                        extra += f"Transport: {tr}\r\n"
                    elif method == "TEARDOWN":
                        self.teardowns += 1
                    writer.write(
                        f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\n{extra}Content-Length: {len(body)}\r\n\r\n".encode("latin1") + body
                    )
                    await writer.drain()
                    if method == "PLAY" and not tasks:
                        if "video" in ch:
                            tasks.append(asyncio.create_task(self._video(writer, conn, hd, ch["video"])))
                        if "audio" in ch and not (self.video_needed and "video" not in ch):
                            tasks.append(asyncio.create_task(self._audio(writer, ch["audio"])))
                    if method == "TEARDOWN":
                        return
        except Exception:
            pass
        finally:
            for t in tasks:
                t.cancel()
            writer.close()

    async def _video(self, w: asyncio.StreamWriter, conn: int, hd: bool, channel: int) -> None:
        aus = self._stream(conn, hd)
        seq, ts = random.getrandbits(16), random.getrandbits(32)
        t0, k = time.monotonic(), 0
        try:
            while True:
                if (self.stop_after and k >= self.stop_after and conn == 0) or (not self.loop and k >= len(aus)):
                    await asyncio.sleep(3600)
                au = aus[k % len(aus)]
                pkts, seq = packetize(au, ts, seq, self.maxp)
                self.sent.append((conn, ts & 0xFFFFFFFF, sample_of(au), is_idr(au)))
                w.write(b"".join(struct.pack(">BBH", 0x24, channel, len(p)) + p for p in pkts))
                await w.drain()
                ts += self.steps[k % len(self.steps)]
                k += 1
                if self.close_after and k >= self.close_after and conn == 0:
                    w.close()
                    return
                await asyncio.sleep(max(0.0, t0 + k * self.pace - time.monotonic()))
        except Exception:
            pass

    async def _audio(self, w: asyncio.StreamWriter, channel: int) -> None:
        k, t0 = 0, time.monotonic()
        try:
            while True:
                pl = bytes((k * 7 + i) & 0xFF for i in range(160))
                pad = self.pad_every and k % self.pad_every == self.pad_every - 1
                p = struct.pack(">BBHII", 0xA0 if pad else 0x80, 0, k & 0xFFFF, k * 160, 0x2222) + pl + (b"\0\0\0\x04" if pad else b"")
                self.audio_sent.append(pl)
                w.write(struct.pack(">BBH", 0x24, channel, len(p)) + p)
                await w.drain()
                k += 1
                await asyncio.sleep(max(0.0, t0 + k * 0.02 - time.monotonic()))
        except Exception:
            pass


# ------------------------------------------------------------------ minimal raw RFC 6455 client
class Ws:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.r, self.w = reader, writer

    async def recv(self, timeout: float = 5.0) -> tuple[int, bytes]:
        b0, b1 = await asyncio.wait_for(self.r.readexactly(2), timeout=timeout)
        ln = b1 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", await asyncio.wait_for(self.r.readexactly(2), timeout))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", await asyncio.wait_for(self.r.readexactly(8), timeout))[0]
        pl = await asyncio.wait_for(self.r.readexactly(ln), timeout=timeout) if ln else b""
        return b0 & 0x0F, pl

    async def collect(self, seconds: float, stop=None) -> list[tuple[int, bytes]]:
        """every message for this long (or until stop(msg) or the close); answers pings"""
        out: list[tuple[int, bytes]] = []
        end = time.monotonic() + seconds
        try:
            while (left := end - time.monotonic()) > 0:
                op, pl = await self.recv(left)
                if op == 9:
                    await self.send(10, pl)
                    continue
                out.append((op, pl))
                if op == 8 or (stop and stop((op, pl))):
                    break
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        return out

    async def closed(self, seconds: float = 3.0) -> bool:
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                await self.recv(max(0.05, end - time.monotonic()))
        except (asyncio.IncompleteReadError, ConnectionError):
            return True
        except asyncio.TimeoutError:
            return False
        return False

    async def send(self, op: int, data: bytes) -> None:
        mask = os.urandom(4)
        hdr = bytes([0x80 | op]) + (bytes([0x80 | len(data)]) if len(data) < 126 else bytes([0xFE]) + struct.pack(">H", len(data)))
        self.w.write(hdr + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))
        await self.w.drain()

    async def close(self) -> None:
        try:
            await self.send(8, b"")
        except Exception:
            pass
        self.w.close()


def text(msgs: list[tuple[int, bytes]]) -> list[dict]:
    return [json.loads(pl) for op, pl in msgs if op == 1]


# ------------------------------------------------------------------ the daemon under test
class Mediad:
    def __init__(self, cmd: list[str], rtsp_port: int, conf: str = "name=cctv-test\n", password: str = "", args=()) -> None:
        self.td = Path(tempfile.mkdtemp(prefix="mediad-test-"))
        self.conf, self.sec_path, self.log = self.td / "camera.conf", self.td / "media.secret", self.td / "log"
        self.set_conf(conf, password)
        self.secret = b""
        self.rotate()
        self.port = free_port()
        self.cmd = cmd + ["-p", str(self.port), "-b", "0.0.0.0", "-r", f"127.0.0.1:{rtsp_port}", "-c", str(self.conf),
                          "-s", str(self.sec_path), *args]
        self.proc = subprocess.Popen(self.cmd, stdout=self.log.open("wb"), stderr=subprocess.STDOUT)

    def set_conf(self, conf: str, password: str = "") -> None:
        new = self.td / "camera.conf.new"
        new.write_text(conf + (f"admin_user=admin\nadmin_pass={password}\n" if password else ""))
        os.rename(new, self.conf)

    def rotate(self) -> None:
        self.secret = os.urandom(32)
        new = self.td / "media.secret.new"
        new.write_bytes(self.secret)
        os.rename(new, self.sec_path)

    def token(self, purpose: str, ttl: int = 60, nonce: str = "", secret: bytes = b"") -> str:
        """what onvifd's GET /api/media/token hands out"""
        head = f"{purpose}.{int(time.clock_gettime(time.CLOCK_MONOTONIC)) + ttl}.{nonce or os.urandom(8).hex()}"
        return head + "." + hmac.new(secret or self.secret, head.encode(), hashlib.sha1).hexdigest()

    async def ready(self) -> "Mediad":
        for _ in range(100):
            try:
                code, _ = await self.http("/health")
                if code == 200:
                    return self
            except Exception:
                pass
            if self.proc.poll() is not None:
                break
            await asyncio.sleep(0.1)
        raise RuntimeError("cctv-mediad did not start: " + self.log.read_text(errors="replace"))

    async def http(self, path: str, ip: str = "127.0.0.1", headers: str = "") -> tuple[int, str]:
        r, w = await asyncio.open_connection(ip, self.port)
        w.write(f"GET {path} HTTP/1.1\r\nHost: {ip}:{self.port}\r\n{headers}\r\n".encode())
        await w.drain()
        raw = await asyncio.wait_for(r.read(), timeout=5)
        w.close()
        return int(raw.split()[1]), raw.decode("latin1")

    async def health(self) -> dict:
        _, raw = await self.http("/health")
        return json.loads(raw.split("\r\n\r\n", 1)[1])

    async def ws(self, path: str, token: str | None = None, origin: str | None = "same", host: str = "127.0.0.1", proto: str | None = None,
                 rcvbuf: int = 0) -> tuple[int, Ws | None]:
        """a browser's upgrade request; origin "same" = the page of the same host on port 80"""
        purpose = {"/ws/video": "v", "/ws/audio": "a", "/ws/talk": "t"}.get(path.split("?")[0], "v")
        if token is None:
            token = self.token(purpose)
        if proto is None:
            proto = f"cctv1, {token}" if token else ""
        s = socket.socket()
        if rcvbuf:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        s.setblocking(False)
        await asyncio.get_running_loop().sock_connect(s, ("127.0.0.1", self.port))
        r, w = await asyncio.open_connection(sock=s)
        key = base64.b64encode(os.urandom(16)).decode()
        h = [f"GET {path} HTTP/1.1", f"Host: {host}:{self.port}", "Upgrade: websocket", "Connection: Upgrade",
             f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if origin is not None:
            h.append("Origin: " + (f"http://{host}" if origin == "same" else origin))
        if proto:
            h.append(f"Sec-WebSocket-Protocol: {proto}")
        w.write(("\r\n".join(h) + "\r\n\r\n").encode())
        await w.drain()
        hdr = (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=8)).decode("latin1")
        code = int(hdr.split()[1])
        if code != 101:
            w.close()
            return code, None
        acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        assert f"Sec-WebSocket-Accept: {acc}" in hdr and "Sec-WebSocket-Protocol: cctv1\r\n" in hdr, hdr
        return 101, Ws(r, w)

    async def open(self, path: str, **kw) -> Ws:
        code, ws = await self.ws(path, **kw)
        assert code == 101 and ws, f"{path}: {code}"
        return ws

    def logtext(self) -> str:
        return self.log.read_text(errors="replace")

    async def stop(self, name: str) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
        try:
            self.proc.wait(8)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        check(f"[{name}] clean exit (rc 0, sanitizers silent)", self.proc.returncode == 0,
              f"rc={self.proc.returncode} " + self.logtext()[-600:])
        shutil.rmtree(self.td, ignore_errors=True)


class Run:
    """async with Run(cmd, name, MockRtsp(...), password=...) as (md, rtsp): ..."""

    def __init__(self, cmd: list[str], name: str, rtsp: MockRtsp, **kw) -> None:
        self.cmd, self.name, self.rtsp, self.kw = cmd, name, rtsp, kw

    async def __aenter__(self):
        await self.rtsp.start()
        self.md = Mediad(self.cmd, self.rtsp.port, **self.kw)
        await self.md.ready()
        return self.md, self.rtsp

    async def __aexit__(self, *a):
        await self.md.stop(self.name)
        await self.rtsp.stop()
        return False


# ------------------------------------------------------------------ tests
async def t_video(cmd: list[str]) -> None:
    async with Run(cmd, "video", MockRtsp()) as (md, rtsp):
        ws1 = await md.open("/ws/video?stream=sd")
        ws2 = await md.open("/ws/video?stream=sd")
        for i, ws in enumerate((ws1, ws2)):
            msgs = await ws.collect(6, lambda m: m[0] == 2 and m[1][4:8] == b"moof")
            info = next((t for t in text(msgs) if t["type"] == "info"), {})
            bins = [pl for op, pl in msgs if op == 2]
            check(f"SD viewer {i + 1}: info, init (ftyp+moov), then media starting at an IDR",
                  info.get("width") == 960 and info.get("height") == 720 and info.get("codec") == "avc1.64001f" and len(bins) == 2
                  and [b[0] for b in walk_boxes(bins[0])] == [b"ftyp", b"moov"] and parse_seg(bins[1])["key"], msgs[:3])
        check("one shared upstream session, and only its video track (no sound is pulled for a picture)",
              rtsp.n("SETUP") == 1 and rtsp.n("SETUP", "track1") == 1, rtsp.reqs)
        await ws1.close()
        await ws2.close()
        ws = await md.open("/ws/video?stream=hd")
        msgs = await ws.collect(6, lambda m: m[0] == 2)
        info = next((t for t in text(msgs) if t["type"] == "info"), {})
        check("HD viewer: 2560x1920, avc1.640032", info.get("width") == 2560 and info.get("codec") == "avc1.640032", msgs[:2])
        await ws.close()
        await asyncio.sleep(3.6)
        h = await md.health()
        check("no viewer left: the upstream sessions end", not h["sd"]["connected"] and not h["hd"]["connected"] and rtsp.teardowns >= 2, h)


async def t_fua(cmd: list[str]) -> None:
    """real recordings, packetized at 1400 B (vf-rtspd) / 1392 B (vendor server): every access unit must arrive"""
    for rec, maxp, nosei in (("qp_6s.h264", 1400, False), ("qp_6s.h264", 1392, True), ("dir_center.h264", 1400, False), ("final.h264", 1400, True)):
        rp = RECORDINGS / rec
        if rp.exists():
            aus = group_aus(split_annexb(rp.read_bytes()))
        else:
            # Standalone fallback when *.h264 camera captures are not present in repo
            aus = [[REAL_SD_SPS, REAL_PPS, b"\x65" + bytes((i * 17) & 0xFF for i in range(4200))]]
            for k in range(1, 20):
                aus.append([b"\x41" + bytes(((k * 31 + i) & 0xFF) for i in range(2900 if k % 2 else 900))])
        if nosei:
            aus = [[n for n in a if (n[0] & 31) != 6] for a in aus]
        while aus and not is_idr(aus[0]):
            aus.pop(0)
        big = sum(1 for a in aus if not is_idr(a) and any(len(n) > maxp for n in a))
        steps = [4500, 4410, 4590, 9000, 4320, 4680]
        tag = f"{rec}, {maxp} B packets{', SEI removed' if nosei else ''}"
        async with Run(cmd, f"FU-A {tag}", MockRtsp(aus=aus, maxp=maxp, pace=0.01, steps=steps, loop=False)) as (md, rtsp):
            ws = await md.open("/ws/video?stream=sd")
            msgs = await ws.collect(len(aus) * 0.012 + 2.5)
            segs = [parse_seg(pl) for op, pl in msgs if op == 2 and pl[4:8] == b"moof"]
            want = rtsp.sent[:-1]  # the last one waits for a successor's timestamp
            check(f"[{tag}] all {len(want)} access units arrive byte-exact ({big} P-frames span several packets)",
                  [g["data"] for g in segs] == [x[2] for x in want], f"got {len(segs)} of {len(want)}")
            check(f"[{tag}] sync flags = IDR, sequence numbers 1..N",
                  [g["key"] for g in segs] == [x[3] for x in want] and [g["seq"] for g in segs] == list(range(1, len(segs) + 1)))
            ts = [x[1] for x in rtsp.sent]
            check(f"[{tag}] sample duration = next timestamp - this one; tfdt = RTP time (no drift, no gap)",
                  [g["dur"] for g in segs] == [(ts[i + 1] - ts[i]) & 0xFFFFFFFF for i in range(len(segs))]
                  and [g["dts"] for g in segs] == [(ts[i] - ts[0]) & 0xFFFFFFFF for i in range(len(segs))], [(g["dts"], g["dur"]) for g in segs[:5]])


async def t_loss(cmd: list[str]) -> None:
    """a fragment is missing: that access unit is not shown, delivery resumes at the next IDR"""
    aus = synth(60, 10, 6000, 4000)
    rtsp = MockRtsp(aus=aus, pace=0.02, loop=False)
    orig = globals()["packetize"]

    def lossy(au, ts, seq, maxp):
        pk, s2 = orig(au, ts, seq, maxp)
        if struct.unpack(">I", au[-1][2:6])[0] == 13:
            del pk[1]
        return pk, s2

    globals()["packetize"] = lossy
    try:
        async with Run(cmd, "loss", rtsp) as (md, _):
            ws = await md.open("/ws/video?stream=sd")
            msgs = await ws.collect(3.0)
            segs = [parse_seg(pl) for op, pl in msgs if op == 2 and pl[4:8] == b"moof"]
            ks = [struct.unpack(">I", g["data"][6:10])[0] for g in segs]
            check("a P-frame with a lost fragment: it and its dependants are left out, the next IDR goes on",
                  ks == list(range(0, 13)) + list(range(20, 59)), ks)
            h = await md.health()
            check("...and it is counted", h["sd"]["dropped"] == 1, h["sd"])
    finally:
        globals()["packetize"] = orig


async def t_bigidr(cmd: list[str]) -> None:
    for idr in (270_000, 700_000, 1_000_000):
        async with Run(cmd, f"IDR {idr}", MockRtsp(aus=synth(40, 10, idr, 3000), pace=0.05)) as (md, rtsp):
            ws = await md.open("/ws/video?stream=hd")
            msgs = await ws.collect(6, lambda m: m[0] == 2 and m[1][4:8] == b"moof" and len(m[1]) < 10000)
            segs = [parse_seg(pl) for op, pl in msgs if op == 2 and pl[4:8] == b"moof"]
            check(f"an IDR of {idr} bytes reaches the viewer, then its P-frame", len(segs) >= 2 and segs[0]["key"]
                  and len(segs[0]["data"]) == idr + 4 and not segs[1]["key"], [len(g["data"]) for g in segs[:3]])


async def t_slow(cmd: list[str]) -> None:
    """a viewer that takes 300 KB/s of a 430 KB/s stream, and one that stops for 6 s"""
    aus = synth(400, 20, 200_000, 12_000)
    async with Run(cmd, "slow", MockRtsp(aus=aus, pace=0.05)) as (md, rtsp):
        ws = await md.open("/ws/video?stream=hd", rcvbuf=16384)
        seq: list = []
        started, end = time.monotonic(), time.monotonic() + 14
        got = 0
        try:
            while time.monotonic() < end:
                op, pl = await ws.recv(5)
                got += len(pl)
                if op == 9:
                    await ws.send(10, pl)
                elif op == 2 and pl[4:8] == b"moof":
                    g = parse_seg(pl)
                    seq.append((struct.unpack(">I", g["data"][6:10])[0], g["key"]))
                elif op == 2:
                    seq.append("init")
                ahead = got / 300_000 - (time.monotonic() - started)
                if ahead > 0:
                    await asyncio.sleep(ahead)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass
        have: set = set()
        orphans, keys, inits = [], 0, 0
        for x in seq:
            if x == "init":
                inits += 1
                have = set()
                continue
            k, key = x
            have.add(k)
            keys += key
            if not key and (k - k % 20) not in have:
                orphans.append(k)
        h = await md.health()
        check("slow viewer: P-frames are never sent without the IDR of their GOP", seq and not orphans, (len(seq), orphans[:8]))
        check("slow viewer: it keeps getting IDRs, and the player is not restarted for it", keys >= 3 and inits == 1, (keys, inits))
        check("memory stays bounded (access units alive <= 4 MiB)", h["au_bytes"] <= 4 << 20, h["au_bytes"])
        await ws.close()


async def t_params(cmd: list[str]) -> None:
    """new parameter sets: after an upstream reconnect, and in-band"""
    async with Run(cmd, "reconnect", MockRtsp(aus=synth(400, 10, 3000, 500), alt=synth(400, 10, 3000, 500, REAL_HD_SPS), close_after=30, pace=0.02)) as (md, rtsp):
        ws = await md.open("/ws/video?stream=sd")
        msgs = await ws.collect(8, lambda m: m[0] == 1 and b'"width":2560' in m[1])
        msgs += await ws.collect(1.0)
        sizes = [t["width"] for t in text(msgs) if t["type"] == "info"]
        kinds = [(pl[4:8] if op == 2 else b"info" if b'"info"' in pl else b"-") for op, pl in msgs]
        at = kinds.index(b"info", kinds.index(b"info") + 1) if kinds.count(b"info") > 1 else -1
        check("upstream reconnect with a new SPS: new info and init, and the next segment is an IDR",
              sizes == [960, 2560] and kinds[at + 1] == b"ftyp" and parse_seg(msgs[at + 2][1])["key"], (sizes, kinds[:40]))
        check("the viewers are told that the stream is down, then live again",
              [t["live"] for t in text(msgs) if t["type"] == "status"] == [True, False, True], [t for t in text(msgs) if t["type"] == "status"])
    mixed = synth(25, 5, 3000, 500) + synth(100, 5, 3000, 500, REAL_HD_SPS)
    async with Run(cmd, "in-band SPS", MockRtsp(aus=mixed, pace=0.02)) as (md, rtsp):
        ws = await md.open("/ws/video?stream=sd")
        msgs = await ws.collect(4, lambda m: m[0] == 1 and b'"width":2560' in m[1])
        msgs += await ws.collect(0.5)
        sizes = [t["width"] for t in text(msgs) if t["type"] == "info"]
        check("an SPS that changes in the running stream: new info and init", sizes[:2] == [960, 2560] and len(sizes) == 2, sizes)


async def t_audio(cmd: list[str]) -> None:
    async with Run(cmd, "audio", MockRtsp(pad_every=10)) as (md, rtsp):
        ws = await md.open("/ws/audio")
        msgs = await ws.collect(5, lambda m: len(rtsp.audio_sent) > 60)
        fr = [pl for op, pl in msgs if op == 2]
        o = rtsp.audio_sent.index(fr[0]) if fr and fr[0] in rtsp.audio_sent else -1
        check("live PCMU, byte-exact, RTP padding removed", len(fr) >= 40 and o >= 0 and fr == rtsp.audio_sent[o : o + len(fr)],
              (len(fr), {len(x) for x in fr}))
        check("level messages", any(t["type"] == "level" for t in text(msgs)))
        check("listening pulls the sound alone, no video", rtsp.n("SETUP", "track2") == 1 and rtsp.n("SETUP") == 1, rtsp.reqs)
        await ws.close()
    async with Run(cmd, "no audio", MockRtsp(audio=False)) as (md, rtsp):
        ws = await md.open("/ws/audio")
        msgs = await ws.collect(4)
        err = [t for t in text(msgs) if t["type"] == "error"]
        check("a stream without sound (vf-rtspd today): the page is told, the socket closes", err and err[0]["code"] == "no_audio"
              and msgs[-1][0] == 8, msgs)
    async with Run(cmd, "audio fallback", MockRtsp(video_needed=True)) as (md, rtsp):
        ws = await md.open("/ws/audio")
        msgs = await ws.collect(13, lambda m: m[0] == 2)
        check("a server that plays sound only together with the video still works (second try, both tracks)",
              msgs and msgs[-1][0] == 2 and len(msgs[-1][1]) == 160 and rtsp.n("SETUP", "track1") == 1, rtsp.reqs)


async def t_talk(cmd: list[str]) -> None:
    async with Run(cmd, "talk", MockRtsp(), password="SecretPass99") as (md, rtsp):
        ws = await md.open("/ws/talk")
        msgs = await ws.collect(5, lambda m: True)
        check("talk: ready", text(msgs)[0]["type"] == "ready", msgs)
        ws2 = await md.open("/ws/talk")
        m2 = await ws2.collect(3)
        check("a second talker is refused: error 'busy', close 4009",
              text(m2)[0].get("code") == "busy" and m2[-1] == (8, struct.pack(">H", 4009)), m2)
        sent = bytes((i * 13) & 0x7F | 0x80 for i in range(160 * 20))
        for k in range(20):
            await ws.send(2, sent[k * 160 : (k + 1) * 160])
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.4)
        await ws.send(1, b'{"type":"stop"}')
        await asyncio.sleep(0.4)
        pk = rtsp.talk_rtp
        check("the microphone bytes arrive as 20 ms PCMU packets, in order", b"".join(p[12:] for p in pk).rstrip(b"\xff") == sent.rstrip(b"\xff")
              and all(len(p) == 172 and p[0] == 0x80 and p[1] & 0x7F == 0 for p in pk), len(pk))
        seqs = [struct.unpack(">HI", p[2:8]) for p in pk]
        check("RTP sequence +1, timestamp +160", all((b[0] - a[0]) & 0xFFFF == 1 and (b[1] - a[1]) & 0xFFFFFFFF == 160 for a, b in zip(seqs, seqs[1:])))
        check("stop: TEARDOWN at once (the speaker is released)", rtsp.teardowns == 1 and not (await md.health())["talk"]["active"])
        ws = await md.open("/ws/talk")
        await ws.collect(5, lambda m: b"ready" in m[1])
        t0 = time.monotonic()
        msgs = await ws.collect(14)
        check("no sound for 10 s: talk ends, the page is told, the socket closes, the speaker is released",
              any(t.get("code") == "idle" for t in text(msgs)) and 9 < time.monotonic() - t0 < 12.5 and rtsp.teardowns == 2, msgs)
        ws = await md.open("/ws/talk")
        check("...and talk is free again", text(await ws.collect(5, lambda m: True))[0]["type"] == "ready")
        md.set_conf("name=cctv-test\n")
        gone = await ws.closed(2.5)
        await asyncio.sleep(0.2)
        check("the password is removed: the running talk ends within 2 s", gone and rtsp.teardowns == 3, (gone, rtsp.teardowns))
    async with Run(cmd, "talk open", MockRtsp()) as (md, rtsp):
        code, ws = await md.ws("/ws/talk")
        check("no camera password: /ws/talk is refused with 403 even with a valid token", code == 403, code)
        ws and await ws.close()
        await asyncio.sleep(0.2)
        code, ws = await md.ws("/ws/audio")
        check("...listening and video work from the camera's own page", code == 101, code)
        ws and await ws.close()
    async with Run(cmd, "talk no server", MockRtsp(silent=True), password="SecretPass99") as (md, rtsp):
        ws = await md.open("/ws/talk")
        t0 = time.monotonic()
        msgs = await ws.collect(11)
        check("a camera that does not answer: talk gives up after 8 s and says so",
              text(msgs) and text(msgs)[0]["type"] == "error" and 7 < time.monotonic() - t0 < 10, msgs)


async def t_origin(cmd: list[str]) -> None:
    """who may connect: the default (no password) first, then with a password"""
    host = socket.gethostname()
    for pw in ("", "SecretPass99"):
        tag = "password" if pw else "no password"
        async with Run(cmd, f"origin, {tag}", MockRtsp(), password=pw, conf="name=x\nweb_origin=https://cam.example.org\n") as (md, rtsp):
            evil = "http://evil.example"
            for path in ("/ws/audio", "/ws/video?stream=sd", "/ws/talk"):
                cases = [
                    ("another site's page", dict(origin=evil)),
                    ("another site's https page", dict(origin="https://evil.example")),
                    ("DNS rebinding (Host and Origin are the attacker's)", dict(host="attacker.example", origin="same")),
                    ("DNS rebinding with our Origin", dict(host="attacker.example", origin="http://127.0.0.1")),
                    ("Origin: null (sandboxed page)", dict(origin="null")),
                    ("no Origin (not a browser page)", dict(origin=None)),
                    ("Origin with our address as a prefix", dict(origin="http://127.0.0.1.evil.example")),
                    ("another device's page", dict(origin="http://192.168.1.77")),
                    ("a user part in Origin", dict(origin="http://127.0.0.1@evil.example")),
                ]
                for name, kw in cases:
                    code, ws = await md.ws(path, **kw)
                    check(f"[{tag}] {path}: {name} -> 403", code == 403, code)
                    ws and await ws.close()
            p = "/ws/audio"
            for name, kw in (("by address", {}), ("on-camera https:// by IP", dict(host="127.0.0.1", origin="https://127.0.0.1")),
                             ("http://localhost (a relay on the PC, other port)", dict(host="localhost", origin="http://localhost:8080")),
                             (f"{host}.local", dict(host=f"{host}.local")), (f"https://{host}.local", dict(host=f"{host}.local", origin=f"https://{host}.local")),
                             ("a name without a dot", dict(host="cctv-7d21")),
                             ("behind the owner's web_origin proxy", dict(host="127.0.0.1", origin="https://cam.example.org")),
                             ("web_origin proxy that passes its Host on", dict(host="cam.example.org", origin="https://cam.example.org"))):
                code, ws = await md.ws(p, **kw)
                check(f"[{tag}] {p}: the camera's own page, {name} -> 101", code == 101, code)
                ws and await ws.close()
                await asyncio.sleep(0.05)
            check(f"[{tag}] web_origin is one exact origin: http:// of the same name is refused",
                  (await md.ws(p, host="127.0.0.1", origin="http://cam.example.org"))[0] == 403)

            good = md.token("a")
            bad = {
                "no token": "", "audio token of another secret": md.token("a", secret=b"x" * 32), "expired": md.token("a", ttl=-2),
                "valid for longer than 60 s": md.token("a", ttl=600), "video token": md.token("v"), "talk token": md.token("t"),
                "tampered": good[:-1] + ("0" if good[-1] != "0" else "1"), "truncated": good[:-1], "longer": good + "0",
            }
            for name, tok in bad.items():
                code, ws = await md.ws(p, token=tok)
                check(f"[{tag}] {name} -> 401", code == 401, code)
                ws and await ws.close()
            code, ws = await md.ws(p + "?token=" + md.token("a"), token="")
            check(f"[{tag}] a token in the URL is not accepted (it would end up in logs)", code == 401, code)
            tok = md.token("a")
            code1, ws1 = await md.ws(p, token=tok)
            code2, ws2 = await md.ws(p, token=tok)
            check(f"[{tag}] a token works once", (code1, code2) == (101, 401), (code1, code2))
            ws1 and await ws1.close()
            code, _ = await md.ws(p, proto=md.token("a"))
            check(f"[{tag}] the sub-protocol name is required", code == 401, code)
            if pw:
                codes = [(await md.ws("/ws/talk", token=md.token(x)))[0] for x in ("a", "v")]
                check("[password] a listen or video token cannot talk", codes == [401, 401], codes)
            code, raw = await md.http("/ws/audio", headers="Origin: http://127.0.0.1\r\n")
            check(f"[{tag}] a plain GET of /ws/audio gets an error", code == 401, code)


async def t_health(cmd: list[str]) -> None:
    async with Run(cmd, "health", MockRtsp(), password="SecretPass99") as (md, rtsp):
        code, raw = await md.http("/health", ip=LAN_IP, headers="Origin: http://evil.example\r\n")
        body = raw.split("\r\n\r\n", 1)[1]
        check("/health from the network: only {\"ok\":true}", code == 200 and body == '{"ok":true}', raw)
        check("no CORS header on any answer", "access-control" not in raw.lower() and "access-control" not in (await md.http("/nix"))[1].lower())
        h = await md.health()
        check("/health on the camera itself: diagnostics", h["auth"] is True and {"sd", "hd", "audio", "talk"} <= set(h), h)
        for path, want in (("/", 404), ("/ws/nix", 404)):
            check(f"GET {path} -> {want}", (await md.http(path))[0] == want)
        r, w = await asyncio.open_connection("127.0.0.1", md.port)
        w.write(b"POST /health HTTP/1.1\r\nHost: x\r\n\r\n")
        check("POST -> 405", (await asyncio.wait_for(r.read(), 3)).startswith(b"HTTP/1.1 405"))
        r, w = await asyncio.open_connection("127.0.0.1", md.port)
        w.write(b"GET /health HTTP/1.1\r\nX: " + b"a" * 9000)
        check("an endless request head is refused", (await asyncio.wait_for(r.read(), 3)).startswith(b"HTTP/1.1 400"))


async def t_auth(cmd: list[str]) -> None:
    async with Run(cmd, "auth", MockRtsp()) as (md, rtsp):
        ws = await md.open("/ws/video?stream=sd")
        await ws.collect(5, lambda m: m[0] == 2)
        md.rotate()
        check("no password: a new media secret (onvifd restarted) does not end running views", not await ws.closed(2.2) and rtsp.teardowns == 0)
        ws2 = await md.open("/ws/audio")
        md.set_conf("name=cctv-test\n", "SecretPass99")
        check("password set: every session ends within 2 s", await ws.closed(2.5) and await ws2.closed(1), md.logtext()[-300:])
        ws = await md.open("/ws/video?stream=sd")
        await ws.collect(5, lambda m: m[0] == 2)
        md.rotate()
        check("with a password: a new media secret ends the sessions", await ws.closed(2.5))
        old = md.token("v")
        md.set_conf("name=cctv-test\n", "OtherPass77")
        await asyncio.sleep(1.4)
        check("password changed, same secret: an unused token of before still proves the login it was issued for (60 s)",
              (await md.ws("/ws/video?stream=sd", token=old))[0] == 101)
        md.rotate()
        await asyncio.sleep(1.4)
        check("...onvifd makes a new secret with every password change: it is void then", (await md.ws("/ws/video?stream=sd", token=old))[0] == 401)

        ws = await md.open("/ws/audio")
        saved = md.conf.read_text()
        md.conf.unlink()
        md.conf.mkdir()  # stat works, reading fails (like a flash read error)
        await asyncio.sleep(1.4)
        check("camera.conf unreadable: nobody new gets in (503), even with a token", (await md.ws("/ws/audio"))[0] == 503)
        check("...a session that was let in before goes on", not await ws.closed(0.5))
        md.conf.rmdir()
        await asyncio.sleep(1.4)
        check("camera.conf absent: the same", (await md.ws("/ws/audio"))[0] == 503)
        md.conf.write_text(saved)
        await asyncio.sleep(1.4)
        check("readable again: the password is still asked for", (await md.ws("/ws/audio", token=""))[0] == 401 and (await md.ws("/ws/audio"))[0] == 101)
        md.sec_path.rename(md.td / "gone")
        await asyncio.sleep(1.4)
        check("no media secret: nobody gets in (503)", (await md.ws("/ws/audio"))[0] == 503)
        (md.td / "gone").rename(md.sec_path)
        await asyncio.sleep(1.4)
        check("...and back", (await md.ws("/ws/audio"))[0] == 101)
        md.set_conf("name=x\nmediad=0\n", "OtherPass77")
        for _ in range(30):
            if md.proc.poll() is not None:
                break
            await asyncio.sleep(0.1)
        check("camera.conf mediad=0: the daemon ends by itself within 3 s", md.proc.poll() == 0, md.proc.poll())
    td = Path(tempfile.mkdtemp(prefix="mediad-test-"))
    (td / "c").write_text("mediad=0\n")
    rc = subprocess.run(cmd + ["-p", str(free_port()), "-c", str(td / "c"), "-s", str(td / "s")], capture_output=True, timeout=10).returncode
    check("mediad=0 at start: it does not start", rc == 0, rc)
    (td / "c").write_text("name=x\n")
    r = subprocess.run(cmd + ["-p", str(free_port()), "-c", str(td / "c"), "-s", str(td / "s"), "-u", "65534"], capture_output=True, timeout=10)
    check("-u 65534 where the uid cannot be taken: it refuses to run as root", r.returncode == 1, (r.returncode, r.stderr[-200:]))
    shutil.rmtree(td, ignore_errors=True)
    md = Mediad(cmd, 9, conf="name=x\n")
    try:
        os.unlink(md.conf)
    except OSError:
        pass
    await md.ready()
    await asyncio.sleep(1.3)
    check("started without a camera.conf: nobody gets in", (await md.ws("/ws/audio"))[0] == 503)
    await md.stop("no conf")


async def t_slots(cmd: list[str]) -> None:
    async with Run(cmd, "slots", MockRtsp()) as (md, rtsp):
        idle = [socket.create_connection(("127.0.0.1", md.port)) for _ in range(40)]
        await asyncio.sleep(0.3)
        check("40 connections that send nothing: /health still answers", (await md.http("/health"))[0] == 200)
        code, ws = await md.ws("/ws/audio")
        check("...and a viewer still gets in", code == 101, code)
        ws and await ws.close()
        s = socket.create_connection(("127.0.0.1", md.port))
        s.settimeout(8)
        t0 = time.monotonic()
        got = await asyncio.to_thread(s.recv, 10)
        check("a connection without a request is closed after 5 s", got == b"" and 4 < time.monotonic() - t0 < 7, (got, time.monotonic() - t0))
        for x in idle:
            x.close()
        await asyncio.sleep(0.3)
        wss = []
        codes = []
        for path in ("/ws/video?stream=sd", "/ws/video?stream=hd", "/ws/audio") * 3:
            code, w = await md.ws(path)
            codes.append(code)
            wss.append(w)
        check("one address gets at most 6 sockets", codes == [101] * 6 + [503] * 3, codes)
        for w in wss:
            w and await w.close()
        await asyncio.sleep(0.3)
        check("...and they are free again when it leaves", (await md.ws("/ws/audio"))[0] == 101)
        r, w = await asyncio.open_connection("127.0.0.1", md.port)
        w.write(f"GET /ws/audio HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: http://127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: x\r\nSec-WebSocket-Protocol: cctv1, {md.token('a')}\r\n\r\n".encode())
        await r.readuntil(b"\r\n\r\n")
        w.write(b"\x82\x05hello")  # unmasked
        ws = Ws(r, w)
        check("an unmasked frame ends the connection", await ws.closed(3))


async def t_dead(cmd: list[str]) -> None:
    """viewers that vanish without closing: one that takes nothing, one that answers no ping"""
    async with Run(cmd, "dead viewers", MockRtsp(aus=synth(100, 10, 60_000, 8000), pace=0.03)) as (md, rtsp):
        stuck = await md.open("/ws/video?stream=hd", rcvbuf=4096)
        mute = await md.open("/ws/audio")
        t0 = time.monotonic()
        stuck_at = mute_at = 0.0
        pings = 0
        while time.monotonic() - t0 < 40 and not (stuck_at and mute_at):
            try:
                t1 = time.monotonic()
                while time.monotonic() - t1 < 0.2:
                    op, _ = await mute.recv(0.2)
                    pings += op == 9
            except asyncio.TimeoutError:
                pass
            except (asyncio.IncompleteReadError, ConnectionError):
                mute_at = mute_at or time.monotonic() - t0
                await asyncio.sleep(0.2)
            h = await md.health()
            if not stuck_at and h["hd"]["viewers"] == 0:
                stuck_at = time.monotonic() - t0
        check("a viewer that takes no data is closed after ~20 s", 18 < stuck_at < 26, stuck_at)
        check("a viewer that answers no ping is pinged and closed after ~30 s", 28 < mute_at < 36 and pings >= 1, (mute_at, pings))
        await asyncio.sleep(3.5)
        check("...and its upstream session ends", not (await md.health())["hd"]["connected"])


async def t_upstream(cmd: list[str]) -> None:
    async with Run(cmd, "stall", MockRtsp(stop_after=40)) as (md, rtsp):
        ws = await md.open("/ws/video?stream=sd")
        t0 = time.monotonic()
        msgs = await ws.collect(16, lambda m: m[0] == 1 and b'"live":false' in m[1])
        dt = time.monotonic() - t0
        check("a server that stops sending (TCP open): the viewer is told within ~6 s of the last picture", text(msgs)[-1]["live"] is False and dt < 8.5, (dt, text(msgs)[-1]))
        msgs = await ws.collect(8, lambda m: m[0] == 1 and b'"live":true' in m[1])
        check("...the session is replaced and the picture comes back", msgs and text(msgs)[-1].get("live") is True and rtsp.conns == 2, rtsp.conns)
        check("...with one log line for it", md.logtext().count("no media comes") == 1, md.logtext())
    async with Run(cmd, "503", MockRtsp(status=503)) as (md, rtsp):
        ws = await md.open("/ws/video?stream=sd")
        msgs = await ws.collect(16)
        t = [x for c, m, u, x in rtsp.reqs if m == "DESCRIBE"]
        gaps = [round(b - a) for a, b in zip(t, t[1:])]
        check("a server that refuses: the retries back off (2, 4, 8 s...)", gaps[:3] == [2, 4, 8], gaps)
        check("...one log line, not one per try", md.logtext().count("answers 503") == 1, md.logtext())
        check("...and the viewer is told", [x["live"] for x in text(msgs)] == [False] * len(text(msgs)) and len(text(msgs)) >= 3, text(msgs))
        ws2 = await md.open("/ws/video?stream=sd")
        n = rtsp.conns
        m2 = await ws2.collect(1.0)
        check("a new viewer does not bypass the back-off, and is told how long", rtsp.conns == n and text(m2)[0].get("retry_s", 0) > 0, (rtsp.conns, n, m2))
    async with Run(cmd, "silent", MockRtsp(silent=True)) as (md, rtsp):
        ws = await md.open("/ws/video?stream=sd")
        msgs = await ws.collect(12, lambda m: m[0] == 1)
        check("a server that accepts and never answers: given up after 8 s", text(msgs) and text(msgs)[0]["live"] is False, msgs)
    async with Run(cmd, "server restart", MockRtsp()) as (md, rtsp):
        await rtsp.stop()
        ws = await md.open("/ws/video?stream=sd")
        await ws.collect(13)
        rtsp.server = await asyncio.start_server(rtsp._handle, "127.0.0.1", rtsp.port)
        t0 = time.monotonic()
        msgs = await ws.collect(8, lambda m: m[0] == 2)
        check("a server that was not running for 13 s (vendor app restart): the picture is back within 3 s of it",
              msgs and msgs[-1][0] == 2 and time.monotonic() - t0 < 3.5, (time.monotonic() - t0, msgs[-2:]))
        check("...with one log line for the outage", md.logtext().count("cannot connect") == 1, md.logtext())
    async with Run(cmd, "digest", MockRtsp(require_auth=True), password="SecretPass99") as (md, rtsp):
        ws = await md.open("/ws/video?stream=sd")
        msgs = await ws.collect(5, lambda m: m[0] == 2)
        check("RTSP Digest login upstream (vf-rtspd)", any(x.get("width") == 960 for x in text(msgs)), msgs)
        wa = await md.open("/ws/audio")
        check("...for the sound alone", any(op == 2 for op, _ in await wa.collect(5, lambda m: m[0] == 2)))
        wt = await md.open("/ws/talk")
        check("...and for talk", text(await wt.collect(5, lambda m: True))[0]["type"] == "ready")


TESTS = {
    "video": t_video, "fua": t_fua, "loss": t_loss, "bigidr": t_bigidr, "slow": t_slow, "params": t_params, "audio": t_audio,
    "talk": t_talk, "origin": t_origin, "health": t_health, "auth": t_auth, "slots": t_slots, "dead": t_dead, "upstream": t_upstream,
}


async def main() -> int:
    for c in (["ip", "link", "add", "lan0", "type", "dummy"], ["ip", "addr", "add", LAN_IP + "/24", "dev", "lan0"], ["ip", "link", "set", "lan0", "up"]):
        subprocess.run(c, capture_output=True)
    only = sys.argv[3:]
    ok = True
    for label, cmd in (("native ASan/UBSan", [sys.argv[1]]), ("ARMv7 static qemu-arm-static", ["qemu-arm-static", sys.argv[2]])):
        if cmd[-1] == "-":
            continue
        print(f"=== cctv-mediad ({label})", flush=True)
        first = len(RESULTS)
        for name, fn in TESTS.items():
            if only and name not in only:
                continue
            print(f"-- {name}", flush=True)
            try:
                await asyncio.wait_for(fn(cmd), 240)
            except Exception as e:
                check(f"{name}: no exception", False, repr(e))
        n = RESULTS[first:]
        print(f"=== {label}: {sum(n)}/{len(n)} passed", flush=True)
        ok = ok and all(n) and len(n) > 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
