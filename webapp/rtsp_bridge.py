"""Async RTSP-over-TCP client, RFC 6184 H.264 depacketizer, multi-viewer hub, and ONVIF audioback sender."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import struct
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple

from fmp4 import SpsInfo, annexb_from_nals, parse_sps
from g711 import ULAW_SILENCE, ulaw_rms_dbfs

log = logging.getLogger("cctv.rtsp")


# ------------------------------------------------------------------ SDP & Digest helpers

@dataclass
class SdpTrack:
    media: str  # "video" or "audio"
    control: str
    payload_type: int
    codec: str
    clock_rate: int
    direction: str = "recvonly"  # "sendonly" for ONVIF audioback
    sps: Optional[bytes] = None
    pps: Optional[bytes] = None


def parse_sdp(sdp: str) -> List[SdpTrack]:
    tracks: List[SdpTrack] = []
    cur: Optional[SdpTrack] = None
    for raw in sdp.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("m="):
            parts = line[2:].split()
            if len(parts) >= 4:
                media = parts[0].lower()
                pt = int(parts[3]) if parts[3].isdigit() else 96
                cur = SdpTrack(
                    media=media,
                    control="",
                    payload_type=pt,
                    codec="PCMU" if (media == "audio" and pt == 0) else ("H264" if media == "video" else ""),
                    clock_rate=8000 if media == "audio" else 90000,
                )
                tracks.append(cur)
        elif cur is not None:
            if line.startswith("a=control:"):
                cur.control = line.split(":", 1)[1].strip()
            elif line.startswith("a=sendonly"):
                cur.direction = "sendonly"
            elif line.startswith("a=recvonly"):
                cur.direction = "recvonly"
            elif line.startswith("a=sendrecv"):
                cur.direction = "sendrecv"
            elif line.startswith("a=rtpmap:"):
                rest = line.split(":", 1)[1].strip()
                m = re.match(r"(\d+)\s+([^/\s]+)/(\d+)", rest)
                if m and int(m.group(1)) == cur.payload_type:
                    cur.codec = m.group(2).upper()
                    cur.clock_rate = int(m.group(3))
            elif line.startswith("a=fmtp:"):
                m = re.search(r"sprop-parameter-sets=([^;\s]+)", line)
                if m:
                    sets = m.group(1).split(",")
                    try:
                        if len(sets) >= 1 and sets[0]:
                            cur.sps = base64.b64decode(sets[0])
                        if len(sets) >= 2 and sets[1]:
                            cur.pps = base64.b64decode(sets[1])
                    except Exception:
                        pass
    return tracks


def resolve_track_url(base_url: str, control: str) -> str:
    if not control or control == "*":
        return base_url
    if control.lower().startswith("rtsp://"):
        return control
    return base_url.rstrip("/") + "/" + control.lstrip("/")


def parse_digest_challenge(header_val: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not header_val.lower().startswith("digest "):
        return out
    body = header_val[7:]
    for m in re.finditer(r'([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^,\s]+))', body):
        out[m.group(1).lower()] = m.group(2) if m.group(2) is not None else m.group(3)
    return out


def build_digest_header(
    method: str,
    uri: str,
    username: str,
    password: str,
    challenge: Dict[str, str],
    nc: int = 1,
) -> str:
    realm = challenge.get("realm", "")
    nonce = challenge.get("nonce", "")
    qop_raw = challenge.get("qop", "")
    opaque = challenge.get("opaque")
    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode("utf-8")).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode("utf-8")).hexdigest()

    qop_opts = [q.strip().lower() for q in qop_raw.split(",") if q.strip()]
    if "auth" in qop_opts:
        cnonce = os.urandom(8).hex()
        nc_str = f"{nc:08x}"
        resp = hashlib.md5(f"{ha1}:{nonce}:{nc_str}:{cnonce}:auth:{ha2}".encode("utf-8")).hexdigest()
        hdr = (
            f'Digest username="{username}", realm="{realm}", nonce="{nonce}", '
            f'uri="{uri}", response="{resp}", qop=auth, nc={nc_str}, cnonce="{cnonce}"'
        )
    else:
        resp = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode("utf-8")).hexdigest()
        hdr = f'Digest username="{username}", realm="{realm}", nonce="{nonce}", uri="{uri}", response="{resp}"'
    if opaque is not None:
        hdr += f', opaque="{opaque}"'
    return hdr


# ------------------------------------------------------------------ RFC 6184 H.264 depacketizer

@dataclass
class H264AccessUnit:
    nals: List[bytes]
    rtp_ts: int
    is_keyframe: bool
    sps: Optional[bytes]
    pps: Optional[bytes]
    wall_time: float


def rtp_payload(packet: bytes) -> bytes:
    """The payload of an RTP packet without header, CSRCs, extension and padding (b"" if there is none)."""
    if len(packet) < 12 or (packet[0] >> 6) != 2:
        return b""
    off = 12 + (packet[0] & 0x0F) * 4
    if packet[0] & 0x10:
        if off + 4 > len(packet):
            return b""
        off += 4 + struct.unpack(">H", packet[off + 2 : off + 4])[0] * 4
    end = len(packet)
    if packet[0] & 0x20 and end > off and 0 < packet[-1] <= end - off:
        end -= packet[-1]
    return packet[off:end] if off < end else b""


class H264RtpDepacketizer:
    """RFC 6184 H.264 RTP depacketizer (Single NAL, STAP-A, FU-A) -> complete Access Units.

    The access unit's timestamp is taken from every packet, not from every finished NAL: a frame that starts with a
    fragment would otherwise lose all its other fragments. After a lost packet the damaged access unit and
    everything that depends on it (up to the next keyframe) are dropped.
    """

    MAX_AU = 2 * 1024 * 1024

    def __init__(self, sps: Optional[bytes] = None, pps: Optional[bytes] = None) -> None:
        self.sps = sps
        self.pps = pps
        self._fu_buf = bytearray()
        self._fu_active = False
        self._cur_ts: Optional[int] = None
        self._cur_nals: List[bytes] = []
        self._cur_size = 0
        self._cur_key = False
        self._cur_bad = False
        self._need_key = False
        self._next_seq: Optional[int] = None

    def _emit_cur(self, out: List[H264AccessUnit]) -> None:
        nals, key, bad = self._cur_nals, self._cur_key, self._cur_bad or self._fu_active
        self._cur_nals, self._cur_key, self._cur_bad, self._cur_size = [], False, False, 0
        self._fu_active = False
        self._fu_buf.clear()
        if bad:
            self._need_key = True
        elif nals and (key or not self._need_key):
            self._need_key = False
            assert self._cur_ts is not None
            out.append(H264AccessUnit(nals, self._cur_ts, key, self.sps, self.pps, time.monotonic()))

    def _add_nal(self, nal: bytes) -> None:
        if not nal:
            return
        ntype = nal[0] & 0x1F
        if ntype == 7:
            self.sps = bytes(nal)
        elif ntype == 8:
            self.pps = bytes(nal)
        elif ntype == 5:
            self._cur_key = True
        self._cur_nals.append(bytes(nal))

    def feed_rtp(self, packet: bytes) -> List[H264AccessUnit]:
        """Feed one raw RTP packet; returns the access units it completes."""
        out: List[H264AccessUnit] = []
        payload = rtp_payload(packet)
        if not payload:
            return out
        marker = bool(packet[1] & 0x80)
        seq, rtp_ts = struct.unpack(">HI", packet[2:8])
        lost = self._next_seq is not None and seq != self._next_seq
        self._next_seq = (seq + 1) & 0xFFFF
        if lost:  # the end of the last access unit, the start of this one, or anything between them
            self._cur_bad = True
        if self._cur_ts is not None and rtp_ts != self._cur_ts:
            self._emit_cur(out)
            self._cur_bad = lost
        self._cur_ts = rtp_ts
        self._cur_size += len(payload)
        if self._cur_size > self.MAX_AU:
            self._cur_bad = True
            self._cur_nals = []
            self._fu_buf.clear()

        nal_hdr = payload[0]
        nal_type = nal_hdr & 0x1F
        if nal_type != 28:
            if self._fu_active:
                self._cur_bad = True
            self._fu_active = False
            self._fu_buf.clear()
        if 1 <= nal_type <= 23:
            self._add_nal(payload)
        elif nal_type == 24:  # STAP-A
            pos = 1
            while pos + 2 <= len(payload):
                sz = struct.unpack(">H", payload[pos : pos + 2])[0]
                pos += 2
                if pos + sz > len(payload):
                    self._cur_bad = True
                    break
                self._add_nal(payload[pos : pos + sz])
                pos += sz
        elif nal_type == 28 and len(payload) >= 2:  # FU-A
            fu_hdr = payload[1]
            if fu_hdr & 0x80:
                if self._fu_active:
                    self._cur_bad = True
                self._fu_buf.clear()
                self._fu_buf.append((nal_hdr & 0xE0) | (fu_hdr & 0x1F))
                self._fu_active = True
            if self._fu_active:
                self._fu_buf.extend(payload[2:])
                if fu_hdr & 0x40:
                    self._add_nal(bytes(self._fu_buf))
                    self._fu_active = False
                    self._fu_buf.clear()
            else:
                self._cur_bad = True
        if marker:
            self._emit_cur(out)
        return out


# ------------------------------------------------------------------ Async RTSP TCP framing

class RtspTcpConnection:
    """Low-level async RTSP/1.0 TCP client with Digest auth and interleaved binary framing."""

    def __init__(
        self,
        host: str,
        port: int = 554,
        username: str = "",
        password: str = "",
        timeout: float = 6.0,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self.reader: Optional[asyncio.StreamReader] = None
        self.writer: Optional[asyncio.StreamWriter] = None
        self.cseq = 0
        self.session: str = ""
        self.session_timeout: int = 60
        self.challenge: Optional[Dict[str, str]] = None
        self._nc = 0
        self._buf = bytearray()

    async def connect(self) -> None:
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout=self.timeout
        )

    async def close(self) -> None:
        if self.writer is not None:
            try:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), timeout=1.5)
            except Exception:
                pass
        self.reader = None
        self.writer = None

    async def _fill(self, min_bytes: int = 1, timeout: Optional[float] = None) -> None:
        assert self.reader is not None
        t = self.timeout if timeout is None else timeout
        while len(self._buf) < min_bytes:
            chunk = await asyncio.wait_for(self.reader.read(65536), timeout=t)
            if not chunk:
                raise ConnectionError("RTSP connection closed by peer")
            self._buf.extend(chunk)

    async def _read_response(self) -> Tuple[int, Dict[str, str], bytes]:
        """Read next RTSP response, skipping any interleaved '$' packets already in flight."""
        while True:
            await self._fill(1)
            if self._buf[0] == 0x24:  # '$' interleaved packet arrived before RTSP reply
                await self._fill(4)
                ln = struct.unpack(">H", self._buf[2:4])[0]
                await self._fill(4 + ln)
                del self._buf[: 4 + ln]
                continue
            idx = self._buf.find(b"\r\n\r\n")
            if idx < 0:
                if len(self._buf) > 65536:
                    raise ConnectionError("RTSP reply too large")
                await self._fill(len(self._buf) + 1)
                continue
            head_raw = bytes(self._buf[:idx])
            del self._buf[: idx + 4]
            lines = head_raw.decode("latin1", "replace").split("\r\n")
            if not lines or not lines[0].upper().startswith("RTSP/"):
                continue
            parts = lines[0].split(None, 2)
            code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 500
            hdrs: Dict[str, str] = {}
            for ln_s in lines[1:]:
                if ":" in ln_s:
                    k, v = ln_s.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()
            cl = int(hdrs.get("content-length", "0") or "0")
            if not 0 <= cl <= 65536:
                raise ConnectionError("RTSP reply too large")
            body = b""
            if cl > 0:
                await self._fill(cl)
                body = bytes(self._buf[:cl])
                del self._buf[:cl]
            if "session" in hdrs:
                sp = hdrs["session"].split(";")
                self.session = sp[0].strip()
                for param in sp[1:]:
                    if param.strip().lower().startswith("timeout="):
                        try:
                            self.session_timeout = max(10, int(param.split("=", 1)[1].strip()))
                        except ValueError:
                            pass
            return code, hdrs, body

    async def request(
        self,
        method: str,
        uri: str,
        extra_headers: Optional[Dict[str, str]] = None,
        allow_auth_retry: bool = True,
    ) -> Tuple[int, Dict[str, str], bytes]:
        assert self.writer is not None
        self.cseq += 1
        hdrs: Dict[str, str] = {"CSeq": str(self.cseq), "User-Agent": "cctv-sd-webapp/1.0"}
        if self.session:
            hdrs["Session"] = self.session
        if extra_headers:
            hdrs.update(extra_headers)
        if self.challenge and self.password:
            self._nc += 1
            hdrs["Authorization"] = build_digest_header(
                method, uri, self.username or "admin", self.password, self.challenge, self._nc
            )
        req = f"{method} {uri} RTSP/1.0\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
        self.writer.write(req.encode("latin1"))
        await asyncio.wait_for(self.writer.drain(), timeout=self.timeout)
        code, resp_hdrs, body = await self._read_response()
        if code == 401 and allow_auth_retry and self.password:
            www = resp_hdrs.get("www-authenticate", "")
            ch = parse_digest_challenge(www)
            if ch:
                self.challenge = ch
                return await self.request(method, uri, extra_headers, allow_auth_retry=False)
        return code, resp_hdrs, body

    async def read_interleaved(self, timeout: float = 5.0) -> Tuple[int, bytes]:
        """Read next TCP interleaved ($ ch len payload) packet; ignores asynchronous RTSP replies."""
        while True:
            await self._fill(1, timeout=timeout)
            if self._buf[0] == 0x24:
                await self._fill(4, timeout=timeout)
                ch = self._buf[1]
                ln = struct.unpack(">H", self._buf[2:4])[0]
                await self._fill(4 + ln, timeout=timeout)
                payload = bytes(self._buf[4 : 4 + ln])
                del self._buf[: 4 + ln]
                return ch, payload
            # Handle RTSP keepalive reply interleaved with stream data
            if self._buf.startswith(b"RTSP/"):
                idx = self._buf.find(b"\r\n\r\n")
                if idx < 0:
                    if len(self._buf) > 65536:
                        raise ConnectionError("RTSP keepalive reply too large")
                    await self._fill(len(self._buf) + 1, timeout=timeout)
                    continue
                head = bytes(self._buf[:idx]).decode("latin1", "replace")
                del self._buf[: idx + 4]
                cl = 0
                for line in head.split("\r\n")[1:]:
                    if line.lower().startswith("content-length:"):
                        try:
                            cl = int(line.split(":", 1)[1].strip())
                        except ValueError:
                            cl = 0
                if not 0 <= cl <= 65536:
                    raise ConnectionError("RTSP keepalive reply too large")
                if cl > 0:
                    await self._fill(cl, timeout=timeout)
                    del self._buf[:cl]
                continue
            # Resync to next '$' or 'RTSP/'
            i1 = self._buf.find(b"\x24")
            i2 = self._buf.find(b"RTSP/")
            picks = [i for i in (i1, i2) if i > 0]
            if picks:
                del self._buf[: min(picks)]
            else:
                self._buf.clear()

    async def send_interleaved(self, channel: int, payload: bytes) -> None:
        assert self.writer is not None
        frame = struct.pack(">BBH", 0x24, channel & 0xFF, len(payload)) + payload
        self.writer.write(frame)
        await asyncio.wait_for(self.writer.drain(), timeout=2.0)

    async def send_keepalive_nowait(self, uri: str) -> None:
        """Fire a non-blocking GET_PARAMETER keepalive while media is streaming."""
        if not self.writer or not self.session:
            return
        self.cseq += 1
        hdrs = f"GET_PARAMETER {uri} RTSP/1.0\r\nCSeq: {self.cseq}\r\nSession: {self.session}\r\n"
        if self.challenge and self.password:
            self._nc += 1
            auth = build_digest_header(
                "GET_PARAMETER", uri, self.username or "admin", self.password, self.challenge, self._nc
            )
            hdrs += f"Authorization: {auth}\r\n"
        hdrs += "\r\n"
        self.writer.write(hdrs.encode("latin1"))
        await asyncio.wait_for(self.writer.drain(), timeout=2.0)


# ------------------------------------------------------------------ Multi-viewer RTSP stream fan-out

VIDEO_STALL_S = 8.0  # no picture for this long: the upstream session is replaced


class ViewerQueue(asyncio.Queue):
    """One viewer's access units. A full queue is emptied and refilled from the next keyframe on: never P-frames
    without their reference."""

    need_key = False

    def offer(self, au: H264AccessUnit) -> None:
        if self.full():
            while not self.empty():
                self.get_nowait()
            self.need_key = True
        if self.need_key and not au.is_keyframe:
            return
        self.need_key = False
        self.put_nowait(au)


class RtspStreamFeed:
    """Shares one upstream RTSP session across any number of video/audio subscribers."""

    def __init__(
        self,
        name: str,
        path: str,
        get_target: Callable[[], Tuple[str, int, str, str]],
        idle_grace_s: float = 5.0,
    ) -> None:
        self.name = name
        self.path = path
        self._get_target = get_target
        self.idle_grace_s = idle_grace_s

        self._video_subs: Set[ViewerQueue] = set()
        self._audio_subs: Set[asyncio.Queue[bytes]] = set()
        self._task: Optional[asyncio.Task[None]] = None
        self._idle_since: Optional[float] = None
        self._stop_event = asyncio.Event()

        # Live stats & snapshot cache
        self.connected = False
        self.last_error = ""
        self.sps: Optional[bytes] = None
        self.pps: Optional[bytes] = None
        self.sps_info: Optional[SpsInfo] = None
        self.has_audio = False
        self.has_backchannel = False
        self.video_frames = 0
        self.audio_packets = 0
        self.audio_dbfs = -96.0
        self.fps = 0.0
        self.kbps = 0.0
        self.last_idr_au: Optional[H264AccessUnit] = None
        self.last_frame_at: float = 0.0
        self._idr_event = asyncio.Event()
        self._retry = asyncio.Event()
        self._last_try = 0.0

    def _ensure_running(self) -> None:
        self._idle_since = None
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(), name=f"rtsp-{self.name}")
        elif not self.connected and time.monotonic() - self._last_try > 2.0:
            self._retry.set()  # a new viewer does not wait for the end of a long back-off

    def subscribe_video(self) -> ViewerQueue:
        q = ViewerQueue(maxsize=60)
        self._video_subs.add(q)
        self._ensure_running()
        return q

    def unsubscribe_video(self, q: ViewerQueue) -> None:
        self._video_subs.discard(q)
        if not self._video_subs and not self._audio_subs:
            self._idle_since = time.monotonic()

    def subscribe_audio(self) -> asyncio.Queue[bytes]:
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=64)
        self._audio_subs.add(q)
        self._ensure_running()
        return q

    def unsubscribe_audio(self, q: asyncio.Queue[bytes]) -> None:
        self._audio_subs.discard(q)
        if not self._video_subs and not self._audio_subs:
            self._idle_since = time.monotonic()

    async def grab_idr_annexb(self, timeout: float = 6.0) -> Optional[bytes]:
        """Return a fresh Annex-B keyframe (SPS+PPS+IDR) for JPEG snapshot decoding."""
        now = time.monotonic()
        if self.last_idr_au and (now - self.last_idr_au.wall_time) < 2.5 and self.sps and self.pps:
            return annexb_from_nals(self.sps, self.pps, self.last_idr_au.nals, include_params=True)
        q = self.subscribe_video()
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                rem = max(0.1, deadline - time.monotonic())
                try:
                    au = await asyncio.wait_for(q.get(), timeout=rem)
                except asyncio.TimeoutError:
                    break
                if au.is_keyframe and au.sps and au.pps:
                    return annexb_from_nals(au.sps, au.pps, au.nals, include_params=True)
            return None  # never an old one: a still must not show a room as it was some time ago
        finally:
            self.unsubscribe_video(q)

    def stats(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "path": self.path,
            "connected": self.connected,
            "viewers": len(self._video_subs),
            "audio_listeners": len(self._audio_subs),
            "width": self.sps_info.width if self.sps_info else 0,
            "height": self.sps_info.height if self.sps_info else 0,
            "codec": self.sps_info.codec_string if self.sps_info else "",
            "has_audio": self.has_audio,
            "has_backchannel": self.has_backchannel,
            "video_frames": self.video_frames,
            "audio_packets": self.audio_packets,
            "audio_dbfs": self.audio_dbfs,
            "last_frame_age_s": round(time.monotonic() - self.last_frame_at, 1) if self.last_frame_at else None,
            "fps": round(self.fps, 1),
            "kbps": round(self.kbps, 1),
            "last_error": self.last_error,
        }

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self.connected = False

    def _broadcast_video(self, au: H264AccessUnit) -> None:
        if au.sps and au.sps != self.sps:
            self.sps = au.sps
            try:
                self.sps_info = parse_sps(au.sps)
            except Exception:
                pass
        if au.pps:
            self.pps = au.pps
        if au.is_keyframe:
            self.last_idr_au = au
            self._idr_event.set()
        self.video_frames += 1
        self.last_frame_at = au.wall_time
        for q in list(self._video_subs):
            q.offer(au)

    def _broadcast_audio(self, pcmu: bytes) -> None:
        self.audio_packets += 1
        if (self.audio_packets % 5) == 1:
            self.audio_dbfs = ulaw_rms_dbfs(pcmu)
        for q in list(self._audio_subs):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(pcmu)
            except asyncio.QueueFull:
                pass

    async def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            if not self._video_subs and not self._audio_subs:
                if self._idle_since is not None and (time.monotonic() - self._idle_since) >= self.idle_grace_s:
                    break
            host, port, user, password = self._get_target()
            url = f"rtsp://{host}:{port}{self.path}"
            conn = RtspTcpConnection(host, port, user, password, timeout=6.0)
            self._last_try = time.monotonic()
            try:
                await conn.connect()
                code, _, body = await conn.request("DESCRIBE", url, {"Accept": "application/sdp"})
                if code != 200:
                    raise RuntimeError(f"DESCRIBE failed: HTTP/RTSP {code}")
                tracks = parse_sdp(body.decode("latin1", "replace"))
                vtrack = next((t for t in tracks if t.media == "video"), None)
                atrack = next((t for t in tracks if t.media == "audio" and t.direction != "sendonly"), None)
                btrack = next((t for t in tracks if t.media == "audio" and t.direction == "sendonly"), None)
                if vtrack is None:
                    raise RuntimeError("No video track in SDP")

                self.has_audio = atrack is not None
                self.has_backchannel = btrack is not None
                if vtrack.sps:
                    self.sps = vtrack.sps
                    try:
                        self.sps_info = parse_sps(vtrack.sps)
                    except Exception:
                        pass
                if vtrack.pps:
                    self.pps = vtrack.pps

                v_url = resolve_track_url(url, vtrack.control)
                code, _, _ = await conn.request("SETUP", v_url, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
                if code != 200:
                    raise RuntimeError(f"SETUP video failed: {code}")

                audio_ch = -1
                if atrack is not None:
                    a_url = resolve_track_url(url, atrack.control)
                    acode, _, _ = await conn.request(
                        "SETUP", a_url, {"Transport": "RTP/AVP/TCP;unicast;interleaved=2-3"}
                    )
                    if acode == 200:
                        audio_ch = 2

                code, _, _ = await conn.request("PLAY", url, {"Range": "npt=0.000-"})
                if code != 200:
                    raise RuntimeError(f"PLAY failed: {code}")

                self.connected = True
                self.last_error = ""
                depack = H264RtpDepacketizer(self.sps, self.pps)
                next_ka = time.monotonic() + max(10.0, conn.session_timeout * 0.45)
                win_t0 = time.monotonic()
                win_frames = 0
                win_bytes = 0
                last_video = time.monotonic()

                while not self._stop_event.is_set():
                    if not self._video_subs and not self._audio_subs:
                        if self._idle_since is None:
                            self._idle_since = time.monotonic()
                        elif (time.monotonic() - self._idle_since) >= self.idle_grace_s:
                            break
                    ch, pkt = await conn.read_interleaved(timeout=6.0)
                    win_bytes += len(pkt)
                    if ch == 0:
                        for au in depack.feed_rtp(pkt):
                            win_frames += 1
                            self._broadcast_video(au)
                            last_video = time.monotonic()
                            backoff = 1.0
                    elif ch == audio_ch:
                        pcmu = rtp_payload(pkt)
                        if pcmu:
                            self._broadcast_audio(pcmu)

                    now = time.monotonic()
                    if now - last_video > VIDEO_STALL_S:
                        raise RuntimeError(f"no picture for {VIDEO_STALL_S:.0f} s")
                    if now - win_t0 >= 2.0:
                        dt = now - win_t0
                        self.fps = win_frames / dt
                        self.kbps = (win_bytes * 8.0) / (dt * 1000.0)
                        win_t0 = now
                        win_frames = 0
                        win_bytes = 0
                    if now >= next_ka:
                        await conn.send_keepalive_nowait(url)
                        next_ka = now + max(10.0, conn.session_timeout * 0.45)

                try:
                    await conn.request("TEARDOWN", url)
                except Exception:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err = str(exc) or type(exc).__name__
                if err != self.last_error:
                    log.warning("RTSP feed %s error: %s", self.name, err)
                self.last_error = err
            finally:
                self.connected = False
                self.fps = 0.0
                self.kbps = 0.0
                await conn.close()

            if not self._video_subs and not self._audio_subs:
                break
            self._retry.clear()
            try:
                await asyncio.wait_for(self._retry.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 1.7, 60.0)


# ------------------------------------------------------------------ Dedicated ONVIF RTSP Talk-back

TALK_IDLE_S = 10.0  # no sound from the browser: the speaker channel is closed
TALK_MAX_S = 300.0  # ... and after this long in any case


class RtspTalkbackBridge:
    """Single-owner ONVIF RTSP back-channel (audioback, PCMU 8 kHz) sender with 20 ms pacing."""

    def __init__(self, get_target: Callable[[], Tuple[str, int, str, str]], path: str = "/live/profile.0") -> None:
        self._get_target = get_target
        self.path = path
        self._lock = asyncio.Lock()
        self._owner_id: Optional[str] = None
        self._conn: Optional[RtspTcpConnection] = None
        self._url = ""
        self._seq = int.from_bytes(os.urandom(2), "big")
        self._ts = int.from_bytes(os.urandom(4), "big")
        self._ssrc = int.from_bytes(os.urandom(4), "big")
        self._tx_buf = bytearray()
        self._pump_task: Optional[asyncio.Task[None]] = None
        self._last_rx_at = 0.0
        self.packets_sent = 0
        self.bytes_sent = 0
        self.mic_dbfs = -96.0
        self.active = False

    def status(self) -> Dict[str, object]:
        return {
            "active": self.active,
            "owner": self._owner_id or "",
            "packets_sent": self.packets_sent,
            "bytes_sent": self.bytes_sent,
            "mic_dbfs": self.mic_dbfs,
        }

    def owned_by(self, owner_id: str) -> bool:
        return self.active and self._owner_id == owner_id

    async def start(self, owner_id: str) -> None:
        async with self._lock:
            if self.active and self._owner_id != owner_id:
                raise RuntimeError("Talk-back is already in use by another viewer")
            if self.active and self._owner_id == owner_id:
                return
            host, port, user, password = self._get_target()
            self._url = f"rtsp://{host}:{port}{self.path}"
            conn = RtspTcpConnection(host, port, user, password, timeout=5.0)
            try:
                await conn.connect()
                req_hdr = {"Require": "www.onvif.org/ver20/backchannel", "Accept": "application/sdp"}
                code, _, body = await conn.request("DESCRIBE", self._url, req_hdr)
                if code != 200:
                    raise RuntimeError(f"Talkback DESCRIBE failed: {code}")
                tracks = parse_sdp(body.decode("latin1", "replace"))
                btrack = next((t for t in tracks if t.media == "audio" and t.direction == "sendonly"), None)
                if btrack is None:
                    raise RuntimeError("Camera SDP does not advertise an audio back-channel (sendonly)")
                b_url = resolve_track_url(self._url, btrack.control)
                code, _, _ = await conn.request(
                    "SETUP",
                    b_url,
                    {
                        "Require": "www.onvif.org/ver20/backchannel",
                        "Transport": "RTP/AVP/TCP;unicast;interleaved=0-1",
                    },
                )
                if code != 200:
                    raise RuntimeError(f"Talkback SETUP failed: {code}")
                code, _, _ = await conn.request(
                    "PLAY",
                    self._url,
                    {"Require": "www.onvif.org/ver20/backchannel", "Range": "npt=0.000-"},
                )
                if code != 200:
                    raise RuntimeError(f"Talkback PLAY failed: {code}")
            except Exception:
                await conn.close()
                raise

            self._conn = conn
            self._owner_id = owner_id
            self._tx_buf.clear()
            self._last_rx_at = time.monotonic()
            self.packets_sent = 0
            self.bytes_sent = 0
            self.mic_dbfs = -96.0
            self.active = True
            self._pump_task = asyncio.create_task(self._pump_loop(), name="rtsp-talkback")

    def enqueue_ulaw(self, owner_id: str, ulaw_bytes: bytes) -> None:
        if not self.active or self._owner_id != owner_id or not ulaw_bytes:
            return
        self._last_rx_at = time.monotonic()
        self.mic_dbfs = ulaw_rms_dbfs(ulaw_bytes)
        # Keep latency bounded to <= 200 ms (1600 bytes at 8 kHz)
        if len(self._tx_buf) + len(ulaw_bytes) > 1600:
            drop = (len(self._tx_buf) + len(ulaw_bytes)) - 1600
            del self._tx_buf[: min(drop, len(self._tx_buf))]
        self._tx_buf.extend(ulaw_bytes)

    async def _pump_loop(self) -> None:
        next_tick = started = time.monotonic()
        next_ka = next_tick + 20.0
        try:
            while self.active and self._conn is not None:
                now = time.monotonic()
                if now - self._last_rx_at > TALK_IDLE_S or now - started > TALK_MAX_S:
                    log.info("Talkback ended: %s", "idle" if now - started <= TALK_MAX_S else "time limit")
                    break
                if len(self._tx_buf) >= 160:
                    chunk = bytes(self._tx_buf[:160])
                    del self._tx_buf[:160]
                    await self._send_rtp(chunk)
                elif len(self._tx_buf) > 0 and (now - self._last_rx_at) > 0.06:
                    chunk = bytes(self._tx_buf) + bytes([ULAW_SILENCE]) * (160 - len(self._tx_buf))
                    self._tx_buf.clear()
                    await self._send_rtp(chunk)

                if now >= next_ka and self._conn is not None:
                    await self._conn.send_keepalive_nowait(self._url)
                    next_ka = now + 20.0

                next_tick += 0.020
                sleep_s = next_tick - time.monotonic()
                if sleep_s > 0:
                    await asyncio.sleep(sleep_s)
                else:
                    next_tick = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Talkback pump error: %s", exc)
        finally:
            await self._cleanup()

    async def _send_rtp(self, pcmu_160: bytes) -> None:
        assert self._conn is not None
        self._seq = (self._seq + 1) & 0xFFFF
        hdr = struct.pack(">BBHII", 0x80, 0x00, self._seq, self._ts & 0xFFFFFFFF, self._ssrc)
        self._ts = (self._ts + len(pcmu_160)) & 0xFFFFFFFF
        await self._conn.send_interleaved(0, hdr + pcmu_160)
        self.packets_sent += 1
        self.bytes_sent += len(pcmu_160)

    async def _cleanup(self) -> None:
        conn = self._conn
        self._conn = None
        self.active = False
        self._owner_id = None
        self.mic_dbfs = -96.0
        self._tx_buf.clear()
        if conn is not None:
            try:
                await conn.request("TEARDOWN", self._url)
            except Exception:
                pass
            await conn.close()

    async def stop(self, owner_id: Optional[str] = None) -> None:
        async with self._lock:
            if owner_id is not None and self._owner_id != owner_id:
                return
            self.active = False
            task = self._pump_task
            self._pump_task = None
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await self._cleanup()
