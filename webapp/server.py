"""PC companion for a cctv-sd camera: live view, sound, talk, pan/tilt and status in a browser on this computer.

    set CCTV_PASSWORD=...        (or --ask-password; only if the camera has a password)
    python server.py --camera <camera address>      then open the address it prints

The camera needs no change: video, sound and talk come from its RTSP server, the rest from its web API and ONVIF.

Who can use it (class Guard): only a browser that has the key of this launch (it is in the printed address), on a
page of this gateway (Host, Origin and Sec-Fetch-Site are checked on every request, so other web sites and DNS
rebinding cannot reach it), and only with the X-CCTV-Request header on every POST. The camera's own guards stay
in force: that header is passed on when the browser sent it and never added, and only a short list of requests is
passed on at all. Network, Wi-Fi, password, SSH, backup and restore are only on the camera's own page.
The camera is chosen on the command line and cannot be changed from a page.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hmac
import ipaddress
import json
import logging
import math
import os
import secrets
import socket
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from fmp4 import LiveFmp4Session  # noqa: E402
from g711 import generate_chime_ulaw  # noqa: E402
from onvif_client import OnvifClient  # noqa: E402
from rtsp_bridge import (  # noqa: E402
    RtspStreamFeed,
    RtspTalkbackBridge,
    build_digest_header,
    parse_digest_challenge,
)
from tls_cert import create_ssl_context, local_ips, private_dir  # noqa: E402

log = logging.getLogger("cctv.web")

MAX_REPLY = 1 << 20          # largest reply taken from the camera
SNAP_MAX_AGE_S = 0.4         # one picture for everybody who asks within this time
MJPEG_MAX_FPS = 2.0
MJPEG_MAX_VIEWERS = 4

# What is passed on to the camera. Everything else is on the camera's own page (or on none).
CAMERA_GET = ("/api/status", "/api/config", "/api/debug", "/api/events")
CAMERA_POST: Dict[str, Set[str]] = {
    "/api/config": {"name", "label", "tz", "pan_invert", "tilt_invert", "led", "ptz_calibrate", "tracking", "highlight", "ntp"},
    "/api/time": {"epoch"},
    "/api/ptz/calibrate": {"action"},
    "/api/reboot": set(),
}

# The vf settings: generated from sdimage/vf/include/vf_ctl.h by on_camera/gen_vf_rules.sh
VF_SCHEMA: List[Dict[str, Any]] = json.loads((HERE / "vf_schema.json").read_text("utf-8"))
VF_KEYS = {k["key"] for k in VF_SCHEMA}

API_CSP = "default-src 'none'; frame-ancestors 'none'; sandbox"


def _decode_annexb_to_jpeg(annexb: bytes, quality: int = 85) -> Optional[bytes]:
    """Decode one H.264 Annex-B IDR frame to JPEG bytes using OpenCV/FFmpeg (optional)."""
    try:
        import cv2
    except ImportError:
        raise RuntimeError("Stills of this camera need OpenCV (requirements-snapshot.txt)") from None

    fd, tmp_path = tempfile.mkstemp(suffix=".h264")
    try:
        os.write(fd, annexb)
        os.close(fd)
        cap = cv2.VideoCapture(tmp_path, cv2.CAP_FFMPEG)
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            return None
        ok2, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), max(20, min(98, quality))])
        return buf.tobytes() if ok2 else None
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


# ------------------------------------------------------------------ who may use the gateway


class Guard:
    """Login, Host, Origin and CSRF rules; one middleware in front of every route."""

    OPEN = ("/favicon.ico",)

    def __init__(self, port: int, names: List[str], https: bool = False, key: str = "") -> None:
        if key and len(key) < 16:
            raise ValueError("CCTV_GATEWAY_KEY needs at least 16 characters")
        self.https = https
        self.scheme = "https" if https else "http"
        self.hosts: Set[str] = set()
        for n in names:
            self.hosts.add(f"{n.lower()}:{port}")
            if port == (443 if https else 80):
                self.hosts.add(n.lower())
        self.key = key or secrets.token_urlsafe(24)     # in the printed address, for one launch
        self.session = secrets.token_urlsafe(24)        # what the browser keeps of it (cookie)
        self.cookie = f"__Host-cctv_gw_{port}" if https else f"cctv_gw_{port}"
        self._wrong: List[float] = []

    @staticmethod
    def _same(got: str, want: str) -> bool:  # (header bytes that are no UTF-8 arrive as surrogates)
        return hmac.compare_digest(got.encode("utf-8", "surrogatepass"), want.encode())

    def _bearer(self, req: web.Request) -> bool:
        a = req.headers.get("Authorization", "")
        return a.startswith("Bearer ") and self._same(a[7:], self.key)

    def logged_in(self, req: web.Request) -> bool:
        return self._same(req.cookies.get(self.cookie, ""), self.session) or self._bearer(req)

    def try_key(self, key: str) -> bool:
        now = time.monotonic()
        self._wrong = [t for t in self._wrong if now - t < 60]
        if len(self._wrong) >= 10:
            return False
        if self._same(key, self.key):
            return True
        self._wrong.append(now)
        return False

    def refuse(self, req: web.Request) -> Optional[Tuple[int, str]]:
        """None, or why this request is not served. The order matters: nothing before Host and Origin."""
        host = req.headers.get("Host", "").lower()
        if host not in self.hosts:
            return 403, "unknown Host"
        origin = req.headers.get("Origin")
        if origin is not None and origin != f"{self.scheme}://{host}":
            return 403, "foreign Origin"
        if req.path == "/" and req.method in ("GET", "HEAD"):
            return None  # the login form, or - with the session cookie, which other sites' requests do not carry - the app
        if req.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
            return 403, "request of another site"
        if req.path in self.OPEN or req.path.startswith("/static/"):
            return None
        if req.path == "/login":
            return None if req.method == "POST" and origin is not None else (403, "only from the login page")
        if not self.logged_in(req):
            return 401, "Open the address that the gateway printed when it started"
        if req.path.startswith("/ws/") and origin is None and not self._bearer(req):
            return 403, "Origin missing"
        if req.method not in ("GET", "HEAD") and req.headers.get("X-CCTV-Request") != "1":
            return 403, "X-CCTV-Request missing"
        return None

    @web.middleware
    async def middleware(self, req: web.Request, handler: Any) -> web.StreamResponse:
        why = self.refuse(req)
        if why:
            return web.json_response({"ok": False, "error": why[1]}, status=why[0])
        return await handler(req)

    def login(self, where: str = "/") -> web.Response:
        resp = web.Response(status=303, headers={"Location": where})
        resp.set_cookie(self.cookie, self.session, httponly=True, samesite="Strict", secure=self.https, path="/")
        return resp

    async def on_prepare(self, req: web.Request, resp: web.StreamResponse) -> None:
        h = resp.headers
        h["X-Frame-Options"] = "DENY"
        h["X-Content-Type-Options"] = "nosniff"
        h["Referrer-Policy"] = "same-origin"  # (no-referrer would turn the Origin of the login form into "null")
        h["Cross-Origin-Resource-Policy"] = "same-origin"
        h["Cross-Origin-Opener-Policy"] = "same-origin"
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        h.setdefault("Vary", "Sec-Fetch-Site, Origin")
        h.setdefault("Cache-Control", "no-store")
        h.setdefault("Content-Security-Policy", API_CSP)

    def ui_csp(self, host: str) -> str:
        ws = ("wss://" if self.https else "ws://") + host
        return (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            f"media-src blob:; connect-src 'self' {ws}; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark"><meta name="text-scale" content="scale">
<title>cctv-sd gateway</title><style>:root{color-scheme:light dark}body{font:16px/1.45 system-ui,sans-serif;max-width:26em;margin:4em auto;padding:0 1em}
label{display:block;font-weight:600;margin:.8em 0 .25em}input,button{font:inherit;padding:.55em;width:100%;box-sizing:border-box;margin:.3em 0}:focus-visible{outline:3px solid #0071e3;outline-offset:2px}</style></head>
<body><main><h1>cctv-sd gateway</h1><p>Open the address that the gateway printed when it started, or enter its key here.</p>
<form method="post" action="/login"><label for="gw_key">Gateway key</label><input id="gw_key" name="key" type="password" autocomplete="current-password" autofocus>
<button type="submit">Open</button></form></main></body></html>"""
LOGIN_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"


def login_page(status: int) -> web.Response:
    return web.Response(text=LOGIN_PAGE, status=status, content_type="text/html", headers={"Content-Security-Policy": LOGIN_CSP})


# ------------------------------------------------------------------ the camera


def resolve_camera(name: str) -> str:
    """The camera's IPv4 address, looked up once: password digests must not follow a name that changes its address."""
    ip = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    if not ipaddress.ip_address(ip).is_private:
        raise ValueError(f"{name} ({ip}) is not an address of the local network")
    return ip


class CameraGateway:
    """The camera: address and login (fixed for the whole run), HTTP/ONVIF clients, RTSP feeds and talk channel."""

    def __init__(
        self,
        camera_host: str,
        http_port: int = 80,
        rtsp_port: int = 554,
        username: str = "admin",
        password: str = "",
        sd_path: str = "/live/profile.0",
        hd_path: str = "/live/HD",
    ) -> None:
        self.camera_host = resolve_camera(camera_host)
        self.http_port = http_port
        self.rtsp_port = rtsp_port
        self.username = username
        self.password = password

        self.http_session: Optional[aiohttp.ClientSession] = None
        self.onvif: Optional[OnvifClient] = None
        self.feeds: Dict[str, RtspStreamFeed] = {
            "sd": RtspStreamFeed("sd", sd_path, self.rtsp_target),
            "hd": RtspStreamFeed("hd", hd_path, self.rtsp_target),
        }
        self.talkback = RtspTalkbackBridge(self.rtsp_target, path=sd_path)
        self._digest_cache: Optional[Dict[str, str]] = None
        self._digest_nc = 0
        self._snap_cache: Dict[str, Tuple[float, bytes, str]] = {}
        self._snap_lock: Dict[str, asyncio.Lock] = {"sd": asyncio.Lock(), "hd": asyncio.Lock()}
        self._no_native_snap_until = 0.0
        self._talk_state: Tuple[float, str] = (-1e9, "")
        self.mjpeg_viewers = 0

    def http_target(self) -> Tuple[str, int, str, str]:
        return self.camera_host, self.http_port, self.username, self.password

    def rtsp_target(self) -> Tuple[str, int, str, str]:
        return self.camera_host, self.rtsp_port, self.username, self.password

    async def start(self) -> None:
        self.http_session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=8))
        self.onvif = OnvifClient(self.http_session, self.http_target)

    async def stop(self) -> None:
        await self.talkback.stop()
        for f in self.feeds.values():
            await f.stop()
        if self.http_session is not None:
            await self.http_session.close()
            self.http_session = None

    async def camera_request(
        self,
        method: str,
        path: str,
        data: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 6.0,
    ) -> Tuple[int, str, bytes]:
        """(status, content type, body). Logs in with the camera's password; follows no redirect, adds no X-CCTV-Request."""
        assert self.http_session is not None
        url = f"http://{self.camera_host}:{self.http_port}{path}"
        hdrs = dict(headers or {})
        if self._digest_cache and self.password:
            self._digest_nc += 1
            hdrs["Authorization"] = build_digest_header(
                method, path, self.username or "admin", self.password, self._digest_cache, self._digest_nc
            )
        t = aiohttp.ClientTimeout(total=timeout)
        for attempt in (0, 1):
            async with self.http_session.request(method, url, data=data, headers=hdrs, timeout=t, allow_redirects=False) as r:
                body = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    body += chunk
                    if len(body) > MAX_REPLY:
                        raise RuntimeError("the camera's reply is too large")
                ch = parse_digest_challenge(r.headers.get("WWW-Authenticate", "")) if r.status == 401 else {}
                if attempt == 0 and ch and self.password:
                    self._digest_cache, self._digest_nc = ch, 1
                    hdrs["Authorization"] = build_digest_header(method, path, self.username or "admin", self.password, ch, 1)
                    continue
                return r.status, r.headers.get("Content-Type", "").split(";")[0].strip().lower(), bytes(body)
        raise RuntimeError("unreachable")

    async def talk_refused(self, fresh: bool = False) -> str:
        """"" when talking is allowed, or why not: only a camera with a password may be talked into."""
        if not self.password:
            return "Talking needs a camera password: set one on the camera's page and start the gateway with it"
        now = time.monotonic()
        if fresh or now - self._talk_state[0] > 10:
            try:
                st, _, body = await self.camera_request("GET", "/api/config", timeout=3.0)
                ok = st == 200 and json.loads(body).get("auth_enabled") is True
                why = "" if ok else "Talking needs a camera password, and the gateway needs the same one"
            except Exception:
                why = "The camera does not answer"
            self._talk_state = (now, why)
        return self._talk_state[1]

    async def get_snapshot_jpeg(self, stream: str = "sd") -> Tuple[bytes, str]:
        """(jpeg, source). One producer per stream: everybody who waits gets the same picture."""
        stream = "hd" if stream == "hd" else "sd"
        async with self._snap_lock[stream]:
            cached = self._snap_cache.get(stream)
            if cached and time.monotonic() - cached[0] < SNAP_MAX_AGE_S:
                return cached[1], cached[2]
            jpg, source = await self._fetch_snapshot(stream)
            self._snap_cache[stream] = (time.monotonic(), jpg, source)
            return jpg, source

    async def _fetch_snapshot(self, stream: str) -> Tuple[bytes, str]:
        # the camera's own JPEG (vf boots); one without it (v0.8) is asked again only after a minute
        if time.monotonic() >= self._no_native_snap_until:
            try:
                st, _, body = await self.camera_request("GET", "/api/snapshot.jpg", timeout=1.5)
                if st == 200 and body.startswith(b"\xff\xd8\xff"):
                    return body, "camera-native"
            except Exception:
                pass
            self._no_native_snap_until = time.monotonic() + 60
        annexb = await self.feeds[stream].grab_idr_annexb(timeout=6.0)
        if not annexb:
            raise RuntimeError("No keyframe received from the camera")
        jpg = await asyncio.to_thread(_decode_annexb_to_jpeg, annexb, 85)
        if not jpg:
            raise RuntimeError("The keyframe could not be decoded")
        return jpg, f"rtsp-{stream}"


# ------------------------------------------------------------------ aiohttp routes

GW_KEY = web.AppKey("gw", CameraGateway)


def _err(text: str, status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "error": text}, status=status)


def _num(post: Any, key: str, default: float, lo: float, hi: float) -> float:
    v = float(post.get(key, "") or default)
    if not math.isfinite(v):
        raise ValueError(key)
    return max(lo, min(hi, v))


def build_app(gw: CameraGateway, guard: Guard) -> web.Application:
    app = web.Application(client_max_size=64 * 1024, middlewares=[guard.middleware])
    app[GW_KEY] = gw
    app.on_response_prepare.append(guard.on_prepare)

    async def on_startup(_app: web.Application) -> None:
        await gw.start()

    async def on_cleanup(_app: web.Application) -> None:
        await gw.stop()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    static_dir = HERE / "static"

    # ---------- login, page ----------
    async def handle_index(req: web.Request) -> web.StreamResponse:
        if "k" in req.query and req.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none"):
            return guard.login() if guard.try_key(req.query["k"]) else login_page(401)
        if not guard.logged_in(req):
            return login_page(200)
        return web.FileResponse(
            static_dir / "index.html",
            headers={
                "Content-Security-Policy": guard.ui_csp(req.headers["Host"]),
                "Permissions-Policy": "camera=(), microphone=(self), geolocation=(), payment=(), usb=()",
            },
        )

    async def handle_login(req: web.Request) -> web.StreamResponse:
        post = await req.post()
        return guard.login() if guard.try_key(str(post.get("key", "")).strip()) else login_page(401)

    async def handle_favicon(_req: web.Request) -> web.Response:
        return web.Response(status=204)

    # ---------- gateway info ----------
    async def handle_gateway_info(_req: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "camera_host": gw.camera_host,
                "http_port": gw.http_port,
                "rtsp_port": gw.rtsp_port,
                "has_credentials": bool(gw.password),
                "username": gw.username,
                "https": guard.https,
                "talk_refused": await gw.talk_refused(),
                "streams": {k: v.stats() for k, v in gw.feeds.items()},
                "talkback": gw.talkback.status(),
            }
        )

    # ---------- pan / tilt ----------
    async def handle_ptz_presets_get(_req: web.Request) -> web.Response:
        assert gw.onvif is not None
        try:
            presets = await gw.onvif.get_presets()
            return web.json_response({"ok": True, "source": "onvif", "presets": presets, "status": await gw.onvif.get_ptz_status()})
        except Exception as exc:
            return _err(str(exc), 502)

    async def handle_ptz_presets_post(req: web.Request) -> web.Response:
        post = await req.post()
        action = str(post.get("action") or "").strip().lower()
        token = str(post.get("token") or "").strip()
        try:
            speed = _num(post, "speed", 0.9, 0.1, 1.0)
        except ValueError:
            return _err("speed must be a number")
        if action not in ("goto", "set", "remove"):
            return _err("action must be goto, set, or remove")
        if action != "set" and not token:
            return _err("token required")
        assert gw.onvif is not None
        try:
            if action == "goto":
                await gw.onvif.goto_preset(token, speed=speed)
                return web.json_response({"ok": True, "msg": f"Moving to Preset {token}"})
            if action == "set":
                token = await gw.onvif.set_preset(token or None)
                msg = f"Saved Preset {token}"
            else:
                await gw.onvif.remove_preset(token)
                msg = f"Removed Preset {token}"
            return web.json_response({"ok": True, "token": token, "msg": msg, "presets": await gw.onvif.get_presets()})
        except Exception as exc:
            return _err(str(exc), 502)

    async def handle_ptz_post(req: web.Request) -> web.Response:
        post = await req.post()
        move = str(post.get("move") or "").strip().lower()
        assert gw.onvif is not None
        try:
            speed = _num(post, "speed", 0.8, 0.1, 1.0)
            if move == "abs":
                args = (_num(post, "pan", 0, -1, 1), _num(post, "tilt", 0, -1, 1))
            elif move == "rel":
                args = (_num(post, "dx", 0, -2, 2), _num(post, "dy", 0, -2, 2))
            elif move in ("left", "right", "up", "down", "stop", "home"):
                return await _proxy_post(gw, req, "/api/ptz", {"move": move, "speed": f"{speed:g}"})
            elif move != "set_home":
                return _err("unknown move")
        except ValueError:
            return _err("not a number")
        try:
            if move == "set_home":
                await gw.onvif.set_home_position()
                return web.json_response({"ok": True, "msg": "Current position saved as Home"})
            if move == "abs":
                await gw.onvif.absolute_move(args[0], args[1], speed)
                return web.json_response({"ok": True, "msg": f"Moving to ({args[0]:.2f}, {args[1]:.2f})"})
            await gw.onvif.relative_move(args[0], args[1], speed)
            return web.json_response({"ok": True, "msg": f"Relative move ({args[0]:+.2f}, {args[1]:+.2f})"})
        except Exception as exc:
            return _err(str(exc), 502)

    async def handle_onvif_info(_req: web.Request) -> web.Response:
        assert gw.onvif is not None
        try:
            return web.json_response({"ok": True, **await gw.onvif.get_summary()})
        except Exception as exc:
            return _err(str(exc), 502)

    # ---------- stills ----------
    async def handle_snapshot(req: web.Request) -> web.Response:
        try:
            jpg, source = await gw.get_snapshot_jpeg(req.query.get("stream", "sd"))
        except Exception as exc:
            return _err(str(exc), 503)
        return web.Response(body=jpg, content_type="image/jpeg", headers={"X-CCTV-Snapshot-Source": source})

    async def handle_mjpeg(req: web.Request) -> web.StreamResponse:
        stream = "hd" if req.query.get("stream") == "hd" else "sd"
        try:
            fps = _num(req.query, "fps", 1.0, 0.1, MJPEG_MAX_FPS)
        except ValueError:
            return _err("fps must be a number")
        if gw.mjpeg_viewers >= MJPEG_MAX_VIEWERS:
            return _err("too many MJPEG viewers", 503)
        gw.mjpeg_viewers += 1
        try:
            resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=cctvframe"})
            await resp.prepare(req)
            while True:
                t0 = time.monotonic()
                try:
                    jpg, _ = await gw.get_snapshot_jpeg(stream)
                except Exception:
                    await asyncio.sleep(1.0)
                    continue
                head = f"--cctvframe\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpg)}\r\n\r\n".encode("ascii")
                await resp.write(head + jpg + b"\r\n")
                await asyncio.sleep(max(0.01, 1.0 / fps - (time.monotonic() - t0)))
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            gw.mjpeg_viewers -= 1
        return resp

    # ---------- vendor-free stack (sdimage/vf) ----------
    async def handle_vf_schema(_req: web.Request) -> web.Response:
        status: Optional[Dict[str, Any]] = None
        values: Dict[str, Any] = {}
        try:
            st, _, body = await gw.camera_request("GET", "/api/vf/status", timeout=1.5)
            if st == 200:
                status = json.loads(body)
                st, _, body = await gw.camera_request("GET", "/api/vf/config", timeout=1.5)
                values = json.loads(body).get("values", {}) if st == 200 else {}
        except Exception:
            pass
        return web.json_response(
            {"ok": True, "available": status is not None, "status": status, "values": values, "schema": VF_SCHEMA}
        )

    async def handle_vf_config_post(req: web.Request) -> web.Response:
        fields = {k: str(v) for k, v in (await req.post()).items()}
        bad = sorted(set(fields) - VF_KEYS)
        if bad or not fields:
            return _err("unknown setting: " + ", ".join(bad) if bad else "nothing to change")
        return await _proxy_post(gw, req, "/api/vf/config", fields)

    # ---------- talk: only with a camera password ----------
    async def handle_talk_chime(_req: web.Request) -> web.Response:
        why = await gw.talk_refused(fresh=True)
        if why:
            return _err(why, 403)
        owner = f"chime-{uuid.uuid4().hex[:8]}"
        try:
            await gw.talkback.start(owner)
            payload = generate_chime_ulaw()
            for i in range(0, len(payload), 800):  # 100 ms at a time: the sender keeps at most 200 ms
                gw.talkback.enqueue_ulaw(owner, payload[i : i + 800])
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.2)
            sent = gw.talkback.packets_sent
            return web.json_response({"ok": True, "packets_sent": sent, "msg": f"Chime played ({sent} packets)"})
        except Exception as exc:
            return _err(str(exc), 409 if "already in use" in str(exc) else 502)
        finally:
            await gw.talkback.stop(owner)

    async def handle_ws_talk(req: web.Request) -> web.StreamResponse:
        why = await gw.talk_refused(fresh=True)
        if why:
            return _err(why, 403)
        ws = web.WebSocketResponse(heartbeat=10.0, max_msg_size=8192, compress=False)
        await ws.prepare(req)
        owner = f"ws-{uuid.uuid4().hex[:8]}"
        try:
            try:
                await gw.talkback.start(owner)
            except Exception as exc:
                await ws.send_json({"type": "error", "error": str(exc)})
                return ws
            await ws.send_json({"type": "ready", "codec": "pcmu", "sample_rate": 8000, "frame_bytes": 160})
            last_stat = time.monotonic()
            while not ws.closed:
                try:
                    msg = await ws.receive(timeout=1.0)
                except asyncio.TimeoutError:
                    if not gw.talkback.owned_by(owner):  # ended by its own time limits, or the camera closed it
                        await ws.send_json({"type": "error", "error": "Talk has ended"})
                        break
                    continue
                if msg.type == aiohttp.WSMsgType.BINARY:
                    gw.talkback.enqueue_ulaw(owner, msg.data)
                    now = time.monotonic()
                    if now - last_stat >= 0.3:
                        last_stat = now
                        if not gw.talkback.owned_by(owner):
                            await ws.send_json({"type": "error", "error": "Talk has ended"})
                            break
                        await ws.send_json(
                            {"type": "stats", "packets": gw.talkback.packets_sent, "mic_dbfs": gw.talkback.mic_dbfs}
                        )
                elif msg.type == aiohttp.WSMsgType.TEXT:
                    if '"stop"' in msg.data:
                        break
                else:
                    break
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            await gw.talkback.stop(owner)
            if not ws.closed:
                await ws.close()
        return ws

    # ---------- live video (fMP4 for MSE) and sound (PCMU) ----------
    async def handle_ws_video(req: web.Request) -> web.WebSocketResponse:
        stream = "hd" if req.query.get("stream") == "hd" else "sd"
        ws = web.WebSocketResponse(heartbeat=10.0, max_msg_size=4096, compress=False)
        await ws.prepare(req)
        feed = gw.feeds[stream]
        q = feed.subscribe_video()
        mux = LiveFmp4Session()

        async def reader() -> None:
            async for _ in ws:
                pass

        reader_task = asyncio.create_task(reader())
        try:
            while not ws.closed:
                try:
                    au = await asyncio.wait_for(q.get(), timeout=3.0)
                except asyncio.TimeoutError:
                    await ws.send_json({"type": "status", "live": False, "error": feed.last_error})
                    continue
                for chunk in mux.feed_au(au.nals, au.rtp_ts, au.sps, au.pps):
                    if chunk[4:8] == b"ftyp" and mux.info is not None:
                        await ws.send_json(
                            {
                                "type": "info",
                                "stream": stream,
                                "codec": mux.info.codec_string,
                                "width": mux.info.width,
                                "height": mux.info.height,
                            }
                        )
                    await ws.send_bytes(chunk)
        except (ConnectionResetError, asyncio.CancelledError, ValueError):
            pass
        finally:
            reader_task.cancel()
            feed.unsubscribe_video(q)
            if not ws.closed:
                await ws.close()
        return ws

    async def handle_ws_audio(req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=10.0, max_msg_size=4096, compress=False)
        await ws.prepare(req)
        feed = gw.feeds["hd" if req.query.get("stream") == "hd" else "sd"]
        q = feed.subscribe_audio()

        async def reader() -> None:
            async for _ in ws:
                pass

        reader_task = asyncio.create_task(reader())
        cnt = 0
        try:
            await ws.send_json({"type": "info", "codec": "pcmu", "sample_rate": 8000, "channels": 1})
            while not ws.closed:
                try:
                    pkt = await asyncio.wait_for(q.get(), timeout=4.0)
                except asyncio.TimeoutError:
                    if feed.connected and not feed.has_audio:
                        await ws.send_json({"type": "error", "error": "The camera's stream has no sound"})
                        break
                    continue
                await ws.send_bytes(pkt)
                cnt += 1
                if (cnt % 15) == 0:
                    await ws.send_json({"type": "level", "dbfs": feed.audio_dbfs})
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            reader_task.cancel()
            feed.unsubscribe_audio(q)
            if not ws.closed:
                await ws.close()
        return ws

    # ---------- what is passed on to the camera ----------
    async def handle_camera_get(req: web.Request) -> web.Response:
        return await _proxy(gw, "GET", req.path)

    async def handle_camera_post(req: web.Request) -> web.Response:
        fields = {k: str(v) for k, v in (await req.post()).items()}
        bad = sorted(set(fields) - CAMERA_POST[req.path])
        if bad:
            return _err("only on the camera's own page: " + ", ".join(bad))
        return await _proxy_post(gw, req, req.path, fields)

    app.router.add_get("/", handle_index)
    app.router.add_post("/login", handle_login)
    app.router.add_get("/favicon.ico", handle_favicon)
    app.router.add_static("/static", static_dir, show_index=False)

    app.router.add_get("/api/gateway/info", handle_gateway_info)
    app.router.add_get("/api/ptz/presets", handle_ptz_presets_get)
    app.router.add_post("/api/ptz/presets", handle_ptz_presets_post)
    app.router.add_post("/api/ptz", handle_ptz_post)
    app.router.add_get("/api/onvif/info", handle_onvif_info)
    app.router.add_get("/api/snapshot.jpg", handle_snapshot)
    app.router.add_get("/api/mjpeg", handle_mjpeg)
    app.router.add_get("/api/vf/schema", handle_vf_schema)
    app.router.add_post("/api/vf/config", handle_vf_config_post)
    app.router.add_post("/api/talk/chime", handle_talk_chime)
    app.router.add_get("/ws/video", handle_ws_video)
    app.router.add_get("/ws/audio", handle_ws_audio)
    app.router.add_get("/ws/talk", handle_ws_talk)
    for path in CAMERA_GET:
        app.router.add_get(path, handle_camera_get)
    for path in CAMERA_POST:
        app.router.add_post(path, handle_camera_post)
    return app


async def _proxy_post(gw: CameraGateway, req: web.Request, path: str, fields: Dict[str, str]) -> web.Response:
    hdrs = {"Content-Type": "application/x-www-form-urlencoded"}
    if "X-CCTV-Request" in req.headers:  # the camera's CSRF guard: passed on, never added
        hdrs["X-CCTV-Request"] = req.headers["X-CCTV-Request"]
    return await _proxy(gw, "POST", path, urlencode(fields).encode("ascii"), hdrs)


async def _proxy(
    gw: CameraGateway, method: str, path: str, data: Optional[bytes] = None, headers: Optional[Dict[str, str]] = None
) -> web.Response:
    """One request to the camera. Only JSON comes back to the browser: never a page, a script or a login prompt."""
    try:
        status, ctype, body = await gw.camera_request(method, path, data=data, headers=headers)
    except Exception as exc:
        return _err(f"Camera unreachable ({gw.camera_host}): {exc}", 502)
    if status == 401:
        return _err("The camera asks for a login: start the gateway with its password (CCTV_PASSWORD)", 502)
    if ctype != "application/json" or not 200 <= status < 600 or 300 <= status < 400:
        return _err(f"Unexpected reply of the camera (HTTP {status})", 502)
    return web.Response(body=body, status=status, content_type="application/json")


# ------------------------------------------------------------------ command line


def is_loopback(bind: str) -> bool:
    return bind == "localhost" or ipaddress.ip_address(bind).is_loopback


def check_bind(bind: str, https: bool) -> str:
    """"" or why this --bind is refused."""
    try:
        if bind != "localhost" and ipaddress.ip_address(bind).version != 4:
            return "--bind: an IPv4 address"
    except ValueError:
        return "--bind: an IPv4 address"
    if not is_loopback(bind) and not https:
        return "--bind beyond this computer needs --https: without it the key and the room's sound cross the network in clear text"
    return ""


def own_names(bind: str, extra: List[str]) -> List[str]:
    """The host names under which a browser may address this gateway (its Host header must be one of them)."""
    if is_loopback(bind):
        names = ["localhost", "127.0.0.1", bind]
    elif bind == "0.0.0.0":
        names = ["localhost", "127.0.0.1"] + local_ips()
    else:
        names = [bind]
    return list(dict.fromkeys(names + extra))


def main() -> None:
    p = argparse.ArgumentParser(description="cctv-sd PC companion: live view, sound, talk and pan/tilt in a browser")
    p.add_argument("--camera", default=os.environ.get("CCTV_CAMERA"), help="camera address (or CCTV_CAMERA)")
    p.add_argument("--http-port", type=int, default=80, help="camera HTTP/ONVIF port (default 80)")
    p.add_argument("--rtsp-port", type=int, default=554, help="camera RTSP port (default 554)")
    p.add_argument("--user", default=os.environ.get("CCTV_USER", "admin"), help="camera user")
    p.add_argument("--ask-password", action="store_true", help="ask for the camera password (or set CCTV_PASSWORD)")
    p.add_argument("--bind", default="127.0.0.1", help="address to listen on (beyond this computer only with --https)")
    p.add_argument("--port", type=int, default=8088, help="web port (default 8088)")
    p.add_argument("--name", action="append", default=[], help="further host name browsers may use for this gateway")
    p.add_argument("--https", action="store_true", help="HTTPS with a self-signed certificate (needed beyond this computer)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    if not args.camera:
        p.error("--camera (or CCTV_CAMERA) is needed")
    why = check_bind(args.bind, args.https)
    if why:
        p.error(why)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    password = getpass.getpass("Camera password: ") if args.ask_password else os.environ.get("CCTV_PASSWORD", "")
    try:
        gw = CameraGateway(args.camera, args.http_port, args.rtsp_port, args.user, password)
        guard = Guard(args.port, own_names(args.bind, args.name), args.https, os.environ.get("CCTV_GATEWAY_KEY", ""))
    except (OSError, ValueError) as exc:
        p.error(str(exc))
    ssl_ctx = create_ssl_context(private_dir() / "tls", own_names(args.bind, args.name)) if args.https else None
    host = "localhost" if args.bind in ("127.0.0.1", "0.0.0.0") else args.bind
    print(f"Listening on {args.bind}:{args.port} ({'this computer only' if is_loopback(args.bind) else 'THE WHOLE NETWORK'}), camera {gw.camera_host}")
    print(f"Open  {guard.scheme}://{host}:{args.port}/?k={guard.key}")
    if not is_loopback(args.bind):
        others = [n for n in own_names(args.bind, args.name) if n not in ("localhost", "127.0.0.1")]
        print("From other devices: " + "  ".join(f"https://{n}:{args.port}/" for n in others) + "  (they ask for the key)")
    print("This key gives access to the room's video and sound. It is valid until the gateway is stopped.")
    print("The camera's own RTSP server (port 554) has no login on v0.8: neither this gateway nor a camera password protects it.")
    web.run_app(build_app(gw, guard), host=args.bind, port=args.port, ssl_context=ssl_ctx, print=None, access_log=None)


if __name__ == "__main__":
    main()
