"""Shared by the gateway tests: a guard that lets nothing leave this computer, and mock cameras on 127.0.0.1."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import os
import re
import socket
import struct
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------- nothing but loopback
# An audit hook cannot be removed again. (On Windows the selector loop is used: its connects go through the socket
# module, which raises the events.)


def _only_loopback(event: str, args: Tuple[Any, ...]) -> None:
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        addr = args[1]
        host = addr[0] if isinstance(addr, tuple) else addr
        if isinstance(host, str) and not ipaddress.ip_address(host).is_loopback:
            raise ConnectionRefusedError(f"the tests may only use loopback, not {host}")


sys.addaudithook(_only_loopback)
if sys.platform == "win32":
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

WEBAPP = Path(__file__).resolve().parents[1]
RECORDINGS = WEBAPP.parent / "sdimage" / "tests"
if not RECORDINGS.is_dir():
    RECORDINGS = Path(os.environ.get("CACHE_REPO", str(WEBAPP.parent.parent / "cctv-1"))) / "sdimage" / "tests"
sys.path.insert(0, str(WEBAPP))

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

from server import CameraGateway, Guard, build_app  # noqa: E402
from tls_cert import create_ssl_context  # noqa: E402

SPS = base64.b64decode("Z2QAH6wa0B4C3TcFAQVAAAD6AAAnEAE=")  # 960x720, as the camera's view stream sends it
SPS_HD = base64.b64decode("Z2QAMqwa0AUAHjTcFAQVAAADA+gAAJxABA==")  # 2560x1920
PPS = base64.b64decode("aO4xshs=")
PASSWORD = "mock-camera-password"
EVIL = "http://evil.example"


def split_annexb(data: bytes) -> List[bytes]:
    out = []
    for part in re.split(b"\x00\x00\x00?\x01", data):
        part = part.rstrip(b"\x00")
        if part:
            out.append(part)
    return out


def access_units(nals: List[bytes]) -> List[List[bytes]]:
    """Group NAL units into pictures (these recordings have one slice per picture)."""
    out: List[List[bytes]] = []
    cur: List[bytes] = []
    for n in nals:
        cur.append(n)
        if n[0] & 0x1F in (1, 5):
            out.append(cur)
            cur = []
    return out


class Packetizer:
    """RFC 6184 as the camera's servers do it: a NAL over `mtu` bytes is sent in FU-A fragments."""

    def __init__(self, pt: int = 98, mtu: int = 1392) -> None:
        self.pt, self.mtu, self.seq = pt, mtu, 65500

    def rtp(self, ts: int, payload: bytes, marker: bool = False, pad: int = 0) -> bytes:
        self.seq = (self.seq + 1) & 0xFFFF
        tail = b"" if not pad else b"\x00" * (pad - 1) + bytes([pad])
        return struct.pack(">BBHII", 0x80 | (0x20 if pad else 0), (0x80 if marker else 0) | self.pt, self.seq, ts & 0xFFFFFFFF, 0x1111) + payload + tail

    def au(self, nals: List[bytes], ts: int) -> List[bytes]:
        out = []
        for i, n in enumerate(nals):
            last = i == len(nals) - 1
            if len(n) <= self.mtu:
                out.append(self.rtp(ts, n, last))
                continue
            body, pos, step = n[1:], 0, self.mtu - 2
            while pos < len(body):
                frag = body[pos : pos + step]
                end = pos + step >= len(body)
                fu = (n[0] & 0x1F) | (0x80 if pos == 0 else 0) | (0x40 if end else 0)
                out.append(self.rtp(ts, bytes([(n[0] & 0xE0) | 28, fu]) + frag, last and end))
                pos += step
        return out


class MockRtsp:
    """TCP-interleaved RTSP server: video (a real recording, FU-A), audio (PCMU, some packets padded), audioback."""

    def __init__(self, recording: str = "p1_6s.h264", fps: float = 60.0) -> None:
        self.aus = access_units(split_annexb((RECORDINGS / recording).read_bytes()))
        self.fps = fps
        self.stall_after: Optional[int] = None
        self.with_audio = True
        self.password = ""
        self.back: List[bytes] = []
        self.methods: List[str] = []
        self.sent_aus = 0
        self.talk_open = 0
        self.conns = 0
        self.port = 0
        self._writers: List[asyncio.StreamWriter] = []

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.server.close()
        for w in self._writers:
            w.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.conns += 1
        self._writers.append(writer)
        tracks: List[str] = []
        task: Optional[asyncio.Task[None]] = None
        talk = False
        try:
            while True:
                b = await reader.readexactly(1)
                if b == b"$":
                    hdr = await reader.readexactly(3)
                    self.back.append(await reader.readexactly(struct.unpack(">H", hdr[1:])[0]))
                    continue
                head = (b + await reader.readuntil(b"\r\n\r\n")).decode("latin1")
                method, uri = head.split()[:2]
                self.methods.append(f"{method} {uri.rsplit('/', 1)[-1]}")
                cseq = re.search(r"(?i)cseq:\s*(\d+)", head).group(1)
                extra, body = "Session: mock;timeout=60\r\n", ""
                if method == "DESCRIBE":
                    extra = ""
                    body = "v=0\r\nm=video 0 RTP/AVP 98\r\na=rtpmap:98 H264/90000\r\na=control:track1\r\n"
                    if self.with_audio:
                        body += "m=audio 0 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000/1\r\na=control:track2\r\n"
                    body += "m=audio 0 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000/1\r\na=sendonly\r\na=control:audioback\r\n"
                elif method == "SETUP":
                    name = uri.rsplit("/", 1)[-1]
                    ch = {"track1": "0-1", "track2": "2-3", "audioback": "0-1"}[name]
                    tracks.append(name)
                    extra += f"Transport: RTP/AVP/TCP;interleaved={ch}\r\n"
                    if name == "audioback":
                        talk = True
                        self.talk_open += 1
                elif method == "PLAY" and "track1" in tracks:
                    task = asyncio.create_task(self._stream(writer))
                writer.write(f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\n{extra}Content-Length: {len(body)}\r\n\r\n{body}".encode("latin1"))
                if method == "TEARDOWN":
                    break
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if talk:
                self.talk_open -= 1
            if task:
                task.cancel()
            writer.close()

    async def _stream(self, w: asyncio.StreamWriter) -> None:
        p, a = Packetizer(), Packetizer(pt=0)
        ts, n = 4294967295 - 40000, 0  # (wraps after half a second)
        while True:
            if self.stall_after is None or n < self.stall_after:
                for pkt in p.au(self.aus[n % len(self.aus)], ts):
                    w.write(struct.pack(">BBH", 0x24, 0, len(pkt)) + pkt)
                self.sent_aus += 1
            pkt = a.rtp(n * 160, b"\x28\xa8" * 80, pad=4 if n % 10 == 3 else 0)
            if self.with_audio:
                w.write(struct.pack(">BBH", 0x24, 2, len(pkt)) + pkt)
            await w.drain()
            n += 1
            ts += 4500
            await asyncio.sleep(1 / self.fps)


def md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


class MockCamera:
    """onvifd as far as the gateway sees it: Digest login when a password is set, X-CCTV-Request on /api POSTs."""

    def __init__(self, password: str = "") -> None:
        self.password = password
        self.log: List[Dict[str, Any]] = []
        self.snapshot: Optional[bytes] = None
        self.answer: Optional[web.Response] = None  # sent instead of everything, if set
        self.nonces: set[str] = set()

    async def start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        await self.runner.cleanup()

    def _login_ok(self, req: web.Request) -> bool:
        a = req.headers.get("Authorization", "")
        f = {m.group(1): m.group(2) or m.group(3) for m in re.finditer(r'(\w+)=(?:"([^"]*)"|([^,\s]+))', a[7:])}
        if not a.startswith("Digest ") or f.get("nonce") not in self.nonces:
            return False
        ha1 = md5(f"{f.get('username')}:cctv-sd:{self.password}")
        return f.get("response") == md5(f"{ha1}:{f['nonce']}:{f.get('nc')}:{f.get('cnonce')}:auth:" + md5(f"{req.method}:{f.get('uri')}"))

    async def _handle(self, req: web.Request) -> web.StreamResponse:
        body = (await req.read()).decode("latin1")
        e = {"method": req.method, "path": req.path_qs, "headers": dict(req.headers), "body": body, "status": 0}
        self.log.append(e)
        r = self._answer(req, body)
        e["status"] = r.status
        return r

    def _answer(self, req: web.Request, body: str) -> web.Response:
        if self.answer is not None:
            a = self.answer
            return web.Response(status=a.status, body=a.body, headers=a.headers)
        if self.password and not self._login_ok(req):
            nonce = os.urandom(8).hex()
            self.nonces.add(nonce)
            return web.Response(status=401, headers={"WWW-Authenticate": f'Digest realm="cctv-sd", nonce="{nonce}", qop="auth"'})
        if req.method == "POST" and req.path.startswith("/api/") and req.headers.get("X-CCTV-Request") != "1":
            return web.json_response({"ok": False, "error": "missing X-CCTV-Request: 1 header"}, status=403)
        if req.path == "/api/snapshot.jpg" and self.snapshot:
            return web.Response(body=self.snapshot, content_type="image/jpeg")
        if req.path.startswith("/onvif/"):
            return web.Response(text=self._soap(body), content_type="application/soap+xml")
        table: Dict[str, Any] = {
            "/api/status": {"firmware": "cctv-sd v0.8", "name": "cctv-test", "pan": 0.1, "tilt": -0.2},
            "/api/config": {"name": "cctv-test", "auth_enabled": bool(self.password), "ptz_calibrate": "auto"},
            "/api/debug": {"time_utc": "x"},
            "/api/events": {"events": []},
            "/api/vf/status": {"mode": "vf"},
            "/api/vf/config": {"ok": True, "values": {"isp.daynight": "auto"}},
        }
        if req.method == "POST":
            return web.json_response({"ok": True})
        if req.path in table:
            return web.json_response(table[req.path])
        if req.path == "/api/export":
            return web.Response(text="[camera.conf]\nadmin_pass=MOCK\n", content_type="text/plain")
        return web.json_response({"ok": False, "error": "not found"}, status=404)

    @staticmethod
    def _soap(body: str) -> str:
        act = re.search(r"<s:Body><\w+:(\w+)", body)
        name = act.group(1) if act else "?"
        inner = {
            "GetDeviceInformation": "<tds:Manufacturer>cctv-sd</tds:Manufacturer><tds:Model>SWIFI-SE3KPT</tds:Model>",
            "GetProfiles": '<trt:Profiles token="Profile_1"><tt:Name>Main</tt:Name><tt:Width>960</tt:Width><tt:Height>720</tt:Height></trt:Profiles>',
            "GetStreamUri": "<trt:MediaUri><tt:Uri>rtsp://127.0.0.1/live/profile.0</tt:Uri></trt:MediaUri>",
            "GetServiceCapabilities": '<trt:Capabilities SnapshotUri="true"/>',
            "GetStatus": '<tt:Position><tt:PanTilt x="0.100" y="-0.200"/></tt:Position>',
            "GetPresets": '<tptz:Preset token="1"><tt:Name>Preset 1</tt:Name><tt:PTZPosition><tt:PanTilt x="0.25" y="-0.1"/></tt:PTZPosition></tptz:Preset>',
            "SetPreset": "<tptz:PresetToken>2</tptz:PresetToken>",
        }.get(name, "")
        return (
            '<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
            ' xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:trt="http://www.onvif.org/ver10/media/wsdl"'
            ' xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
            f"<s:Body><tptz:{name}Response>{inner}</tptz:{name}Response></s:Body></s:Envelope>"
        )

    def soap_actions(self) -> List[str]:
        return [m.group(1) for e in self.log if e["path"].startswith("/onvif/") for m in [re.search(r"<s:Body><\w+:(\w+)", e["body"])] if m]

    def posts(self, path: str) -> List[Dict[str, Any]]:
        return [e for e in self.log if e["method"] == "POST" and e["path"] == path and e["status"] == 200]


class GatewayCase(unittest.IsolatedAsyncioTestCase):
    """One mock camera, one gateway, one browser (self.http) that has opened the printed address."""

    password = ""  # of the camera
    gw_password: Optional[str] = None  # what the gateway was started with (default: the same)
    https = False

    async def asyncSetUp(self) -> None:
        self.cam = MockCamera(self.password)
        await self.cam.start()
        self.rtsp = MockRtsp()
        await self.rtsp.start()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        self.gw = CameraGateway(
            "127.0.0.1", self.cam.port, self.rtsp.port, "admin", self.password if self.gw_password is None else self.gw_password
        )
        self.guard = Guard(self.port, ["localhost", "127.0.0.1"], self.https)
        self.tls = None
        if self.https:
            self.certs = tempfile.TemporaryDirectory()
            self.tls = create_ssl_context(Path(self.certs.name) / "tls", ["localhost", "127.0.0.1"])
        self.runner = web.AppRunner(build_app(self.gw, self.guard), access_log=None)
        await self.runner.setup()
        await web.SockSite(self.runner, sock, ssl_context=self.tls).start()
        self.base = f"{self.guard.scheme}://127.0.0.1:{self.port}"
        self.http = self._client()
        async with self.http.get(self.base + "/", params={"k": self.guard.key}, allow_redirects=False) as r:
            assert r.status == 303, r.status
            self.login_headers = dict(r.headers)
        self.cookie = f"{self.guard.cookie}={self.guard.session}"

    @staticmethod
    def _client(**kw: Any) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False), **kw)  # (the certificate is self-signed)

    async def asyncTearDown(self) -> None:
        await self.http.close()
        await self.runner.cleanup()
        await self.rtsp.stop()
        await self.cam.stop()
        if self.tls:
            self.certs.cleanup()

    async def req(self, method: str, path: str, data: Any = None, headers: Optional[Dict[str, str]] = None, cookie: bool = True,
                  own: bool = True) -> Tuple[int, Dict[str, str], bytes]:
        """A request as the gateway's page sends it; own=False: without Origin, X-CCTV-Request and cookie."""
        h: Dict[str, str] = {}
        if own:
            h.update({"Sec-Fetch-Site": "same-origin"})
            if cookie:
                h["Cookie"] = self.cookie
            if method == "POST":
                h.update({"Origin": self.base, "X-CCTV-Request": "1"})
        for k, v in (headers or {}).items():
            if v is None:
                h.pop(k, None)
            else:
                h[k] = v
        async with self._client(cookie_jar=aiohttp.DummyCookieJar()) as s:
            async with s.request(method, self.base + path, data=data, headers=h, allow_redirects=False) as r:
                return r.status, dict(r.headers), await r.read()

    def ws(self, path: str, origin: Optional[str] = "", headers: Optional[Dict[str, str]] = None) -> Any:
        h = {"Cookie": self.cookie}
        h.update(headers or {})
        return self.http.ws_connect(self.base.replace("http", "ws", 1) + path, origin=self.base if origin == "" else origin,
                                    headers={k: v for k, v in h.items() if v is not None})

    async def ws_status(self, path: str, origin: Optional[str] = "", headers: Optional[Dict[str, str]] = None) -> int:
        try:
            async with self._client(cookie_jar=aiohttp.DummyCookieJar()) as s:
                h = {"Cookie": self.cookie}
                h.update(headers or {})
                async with s.ws_connect(self.base.replace("http", "ws", 1) + path, origin=self.base if origin == "" else origin,
                                        headers={k: v for k, v in h.items() if v is not None}):
                    return 101
        except aiohttp.WSServerHandshakeError as e:
            return e.status
