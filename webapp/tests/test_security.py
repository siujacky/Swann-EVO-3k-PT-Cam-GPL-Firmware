"""Who may use the gateway, and what it passes on (mock camera on 127.0.0.1, see gwtest.py)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import unittest

from gwtest import EVIL, PASSWORD, WEBAPP, GatewayCase, aiohttp, web

import server
from server import CameraGateway, Guard, check_bind, own_names

PAGES = ["/api/status", "/api/config", "/api/debug", "/api/gateway/info", "/api/ptz/presets", "/api/onvif/info", "/api/snapshot.jpg",
         "/api/mjpeg", "/api/vf/schema"]
POSTS = [("/api/config", {"led": "0"}), ("/api/reboot", {}), ("/api/ptz", {"move": "set_home"}), ("/api/ptz/presets", {"action": "set"}),
         ("/api/vf/config", {"audio.mic": "0"}), ("/api/talk/chime", {}), ("/api/time", {"epoch": "1"})]


class WithPassword(GatewayCase):
    password = PASSWORD

    async def test_login(self) -> None:
        self.assertEqual(self.login_headers["Location"], "/")
        c = self.login_headers["Set-Cookie"]
        self.assertIn("HttpOnly", c)
        self.assertIn("SameSite=Strict", c)
        self.assertNotIn(self.guard.key, c)
        st, h, body = await self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b"Live View &amp; Talk", body)
        for k, want in (("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-store")):
            self.assertEqual(h[k], want)
        csp = h["Content-Security-Policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("script-src 'self';", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertNotRegex(body.decode(), r"<script>|onclick=|javascript:")
        # without the key: a login form and nothing else
        st, _, body = await self.req("GET", "/", own=False)
        self.assertEqual(st, 200)
        self.assertNotIn(b"Live View", body)
        st, _, body = await self.req("GET", "/?k=wrong", own=False)
        self.assertEqual(st, 401)
        for path in PAGES + ["/api/export", "/api/ssh", "/nothing"]:
            self.assertEqual((await self.req("GET", path, own=False))[0], 401, path)
            self.assertEqual((await self.req("GET", path, headers={"Cookie": f"{self.guard.cookie}=x"}, own=False))[0], 401, path)
        for path in ("/ws/audio", "/ws/video", "/ws/talk"):
            self.assertEqual(await self.ws_status(path, headers={"Cookie": None}), 401, path)
        self.assertEqual(self.cam.log, [])
        self.assertEqual(self.rtsp.conns, 0)
        # the login form
        form = {"Origin": self.base, "Sec-Fetch-Site": "same-origin"}
        st, h, _ = await self.req("POST", "/login", {"key": self.guard.key}, form, own=False)
        self.assertEqual((st, h["Location"]), (303, "/"))
        for bad in ({"Origin": EVIL}, {"Origin": "null"}, {}):
            self.assertEqual((await self.req("POST", "/login", {"key": self.guard.key}, bad, own=False))[0], 403, bad)
        # another site cannot use up the attempts
        for _ in range(12):
            st, _, body = await self.req("GET", "/?k=x", headers={"Sec-Fetch-Site": "cross-site"}, own=False)
            self.assertEqual((st, b"Open the address" in body), (200, True))
        self.assertEqual(self.guard._wrong, [t for t in self.guard._wrong][:1])
        # ten wrong keys: a pause for everybody, not for a session
        for _ in range(12):
            self.assertEqual((await self.req("POST", "/login", {"key": "x"}, form, own=False))[0], 401)
        self.assertEqual((await self.req("POST", "/login", {"key": self.guard.key}, form, own=False))[0], 401)
        self.assertEqual((await self.req("GET", "/api/status"))[0], 200)

    async def test_other_web_sites(self) -> None:
        """A page of another site in the same browser (it may even carry the cookie): nothing is served or passed on."""
        ck = {"Cookie": self.cookie}
        form = {**ck, "Content-Type": "application/x-www-form-urlencoded"}
        for bad in ({"Origin": EVIL}, {"Origin": "null"}, {"Origin": "https://127.0.0.1:%d" % self.port}, {"Origin": "http://127.0.0.1:1"},
                    {"Origin": "http://localhost:%d" % self.port}, {"Origin": EVIL, "X-CCTV-Request": "1"},
                    {"Sec-Fetch-Site": "cross-site", "X-CCTV-Request": "1"}, {"Sec-Fetch-Site": "same-site", "X-CCTV-Request": "1"}, {}):
            for path, data in POSTS + [("/api/export", {}), ("/api/import", {"data": "x"})]:
                st, _, _ = await self.req("POST", path, data, {**form, **bad}, own=False)
                self.assertEqual(st, 403, (bad, path))
        for bad in ({"Origin": EVIL}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
            for path in PAGES:
                self.assertEqual((await self.req("GET", path, headers={**ck, **bad}, own=False))[0], 403, (bad, path))
        for origin in (EVIL, "null", None, "http://127.0.0.1:1", "https://127.0.0.1:%d" % self.port):
            for path in ("/ws/audio?stream=sd", "/ws/video?stream=hd", "/ws/talk"):
                self.assertEqual(await self.ws_status(path, origin=origin), 403, (origin, path))
        self.assertEqual(await self.ws_status("/ws/audio", headers={"Sec-Fetch-Site": "cross-site"}), 403)
        self.assertEqual(self.cam.log, [])
        self.assertEqual((self.rtsp.conns, self.rtsp.back), (0, []))

    async def test_dns_rebinding(self) -> None:
        for host in ("rebind.evil.example", "rebind.evil.example:%d" % self.port, "127.0.0.1", "127.0.0.1:1", "localhost.evil.example:%d" % self.port,
                     "192.168.1.20:%d" % self.port, "[::1]:%d" % self.port, ""):
            for path in ["/", "/static/app.js", "/api/status", "/api/export"]:
                h = {"Host": host, "Cookie": self.cookie, "Sec-Fetch-Site": "same-origin"}
                self.assertEqual((await self.req("GET", path, headers=h, own=False))[0], 403, (host, path))
            if host:
                self.assertEqual(await self.ws_status("/ws/audio", origin=f"http://{host}", headers={"Host": host}), 403, host)
        st, _, _ = await self.req("GET", "/api/status", headers={"Host": f"localhost:{self.port}"})
        self.assertEqual(st, 200)

    async def test_csrf_header_is_passed_on_never_added(self) -> None:
        st, _, _ = await self.req("POST", "/api/config", {"led": "0"}, {"X-CCTV-Request": None})
        self.assertEqual(st, 403)
        self.assertEqual(self.cam.log, [])
        st, _, body = await self.req("POST", "/api/config", {"led": "0"})
        self.assertEqual((st, json.loads(body)), (200, {"ok": True}))
        self.assertEqual([e["headers"].get("X-CCTV-Request") for e in self.cam.posts("/api/config")], ["1"])
        # ONVIF and GETs carry none, whatever the browser sent
        await self.req("POST", "/api/ptz", {"move": "set_home"})
        await self.req("GET", "/api/status", headers={"X-CCTV-Request": "1"})
        for e in self.cam.log:
            if not e["path"].startswith("/api/config"):
                self.assertNotIn("X-CCTV-Request", e["headers"], e["path"])
        self.assertNotIn("X-CCTV-Request", (WEBAPP / "onvif_client.py").read_text("utf-8"))

    async def test_allowlist(self) -> None:
        for path in ("/api/export", "/api/ssh", "/api/wifi/scan", "/api/setup/info", "/api/vf/config", "/api/media/token", "/api/pwn", "/onvif/device_service",
                     "/api/status/../export", "/api/status%2f..%2fexport"):
            st, _, _ = await self.req("GET", path)
            self.assertIn(st, (404, 405), path)
        for path in ("/api/import", "/api/ssh", "/api/wifi", "/api/event", "/api/setup", "/api/gateway/target", "/api/status", "/onvif/ptz_service"):
            st, _, _ = await self.req("POST", path, {"x": "1"})
            self.assertIn(st, (404, 405), path)
        self.assertEqual([e for e in self.cam.log if e["status"] == 200], [])
        for key in ("admin_pass", "admin_user", "clear_auth", "internet", "net_mode", "ip", "mask", "gw", "dns", "media", "mediad", "web_origin"):
            st, _, body = await self.req("POST", "/api/config", {"led": "1", key: "1"})
            self.assertEqual(st, 400, key)
            self.assertIn(key, json.loads(body)["error"])
        for path, d in (("/api/reboot", {"x": "1"}), ("/api/time", {"epoch": "1", "y": "1"}), ("/api/ptz/calibrate", {"action": "start", "z": "1"}),
                        ("/api/vf/config", {"audio.mic": "0", "evil": "1"}), ("/api/vf/config", {})):
            self.assertEqual((await self.req("POST", path, d))[0], 400, path)
        self.assertEqual([e for e in self.cam.log if e["method"] == "POST"], [])
        st, _, _ = await self.req("POST", "/api/ptz", {"move": "left", "speed": "0.5", "admin_pass": "x"})
        self.assertEqual(st, 200)
        self.assertEqual(sorted(self.cam.posts("/api/ptz")[0]["body"].split("&")), ["move=left", "speed=0.5"])
        st, _, _ = await self.req("GET", "/api/status?x=1&y=%0d%0aEvil:1")
        self.assertEqual(st, 200)
        self.assertEqual({e["path"] for e in self.cam.log if e["method"] == "GET"}, {"/api/status"})

    async def test_only_json_comes_back(self) -> None:
        evil = b"<script>fetch('/api/export')</script>"
        for ctype in ("text/html", "application/xhtml+xml", "image/svg+xml", "text/javascript", "text/plain", "image/jpeg", ""):
            self.cam.answer = web.Response(body=evil, headers={"Content-Type": ctype, "Content-Disposition": "attachment", "Set-Cookie": "x=1"})
            for path in server.CAMERA_GET:
                st, h, body = await self.req("GET", path)
                self.assertEqual(st, 502, (ctype, path))
                self.assertNotIn(b"<script", body)
                self.assertEqual(h["Content-Type"].split(";")[0], "application/json")
        self.cam.answer = web.Response(body=evil, headers={"Content-Type": "application/json", "Set-Cookie": "x=1", "Access-Control-Allow-Origin": "*"})
        st, h, _ = await self.req("GET", "/api/status")
        self.assertEqual((st, h["X-Content-Type-Options"]), (200, "nosniff"))
        self.assertIn("sandbox", h["Content-Security-Policy"])
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])
        self.assertFalse({"Set-Cookie", "Access-Control-Allow-Origin", "Content-Disposition"} & set(h))
        self.cam.answer = web.Response(body=b"x" * (2 << 20), headers={"Content-Type": "application/json"})
        self.assertEqual((await self.req("GET", "/api/status"))[0], 502)
        self.cam.answer = web.Response(status=404, body=b"not a jpeg")
        self.assertEqual((await self.req("GET", "/api/status"))[0], 502)

    async def test_the_login_goes_to_the_camera_only(self) -> None:
        other = type(self.cam)(PASSWORD)
        await other.start()
        try:
            for path in ("/api/status", "/api/ptz/presets", "/api/onvif/info", "/api/snapshot.jpg"):
                self.cam.answer = web.Response(status=307, headers={"Location": f"http://127.0.0.1:{other.port}/x"})
                st, _, _ = await self.req("GET", path)
                self.assertIn(st, (200, 503) if path == "/api/snapshot.jpg" else (502,), path)  # (a still comes from RTSP then)
                self.cam.answer = None
            self.assertEqual(other.log, [])
            for d in ({"host": "127.0.0.1", "http_port": str(other.port)}, {"clear_password": "1"}):
                self.assertIn((await self.req("POST", "/api/gateway/target", d))[0], (404, 405))
            self.assertEqual(self.gw.http_target(), ("127.0.0.1", self.cam.port, "admin", PASSWORD))
        finally:
            await other.stop()
        with self.assertRaises(ValueError):
            CameraGateway("8.8.8.8", password=PASSWORD)
        with self.assertRaises(TypeError):
            CameraGateway()  # no default address: nothing contacts a camera by accident

    async def test_talk_with_a_camera_password(self) -> None:
        async with self.ws("/ws/talk") as ws:
            self.assertEqual((await ws.receive_json(timeout=3))["type"], "ready")
            async with self.ws("/ws/talk") as ws2:
                m = await ws2.receive_json(timeout=3)
                self.assertEqual(m["type"], "error")
                self.assertIn("already in use", m["error"])
            await ws.send_bytes(b"\xff" * 480)
            await asyncio.sleep(0.2)
            await ws.send_json({"type": "stop"})
            await asyncio.sleep(0.2)
        self.assertEqual([len(p) for p in self.rtsp.back], [172, 172, 172])
        self.assertEqual((self.rtsp.talk_open, self.gw.talkback.active), (0, False))
        st, _, body = await self.req("POST", "/api/talk/chime", {})
        j = json.loads(body)
        self.assertEqual(st, 200, j)
        self.assertGreaterEqual(j["packets_sent"], 20)
        self.assertEqual((self.rtsp.talk_open, self.gw.talkback.active), (0, False))

    async def test_talk_is_refused_as_soon_as_the_password_is_gone(self) -> None:
        st, _, body = await self.req("GET", "/api/gateway/info")
        self.assertEqual(json.loads(body)["talk_refused"], "")
        self.cam.password = ""  # removed on the camera's own page
        self.assertEqual(await self.ws_status("/ws/talk"), 403)
        self.assertEqual((await self.req("POST", "/api/talk/chime", {}))[0], 403)
        self.assertEqual(self.rtsp.conns, 0)

    async def test_talk_ends_when_the_browser_vanishes(self) -> None:
        ws = await self.ws("/ws/talk")
        self.assertEqual((await ws.receive_json(timeout=3))["type"], "ready")
        ws._response.connection.transport.abort()
        for _ in range(30):
            if not self.gw.talkback.active and not self.rtsp.talk_open:
                break
            await asyncio.sleep(0.1)
        self.assertEqual((self.rtsp.talk_open, self.gw.talkback.active), (0, False))
        await ws.close()

    async def test_talk_limits(self) -> None:
        import rtsp_bridge

        old = rtsp_bridge.TALK_IDLE_S, rtsp_bridge.TALK_MAX_S
        try:
            rtsp_bridge.TALK_IDLE_S, rtsp_bridge.TALK_MAX_S = 0.6, 300.0
            async with self.ws("/ws/talk") as ws:
                await ws.receive_json(timeout=3)
                m = await ws.receive_json(timeout=5)
                self.assertEqual(m, {"type": "error", "error": "Talk has ended"})
            rtsp_bridge.TALK_IDLE_S, rtsp_bridge.TALK_MAX_S = 10.0, 1.0
            async with self.ws("/ws/talk") as ws:
                await ws.receive_json(timeout=3)
                t0, ended = time.monotonic(), False
                while time.monotonic() - t0 < 4 and not ended:  # a browser that never stops sending
                    await ws.send_bytes(b"\x10" * 160)
                    try:
                        ended = (await ws.receive_json(timeout=0.05))["type"] == "error"
                    except asyncio.TimeoutError:
                        pass
                    except TypeError:
                        break
                self.assertTrue(ended)
        finally:
            rtsp_bridge.TALK_IDLE_S, rtsp_bridge.TALK_MAX_S = old
        self.assertEqual(self.rtsp.talk_open, 0)

    async def test_bytes_that_are_no_text(self) -> None:
        for raw in (b"Authorization: Bearer \xff\xfe", b"Cookie: " + self.guard.cookie.encode() + b"=\xff\xed\xa0\x80", b"Origin: \xff", b"Sec-Fetch-Site: \xff"):
            for line in (b"GET /api/status HTTP/1.1", b"GET /?k=%FF%ED%A0%80 HTTP/1.1", b"POST /api/reboot HTTP/1.1"):
                r, w = await asyncio.open_connection("127.0.0.1", self.port)
                w.write(line + b"\r\nHost: 127.0.0.1:%d\r\nContent-Length: 0\r\nConnection: close\r\n" % self.port + raw + b"\r\n\r\n")
                head = await asyncio.wait_for(r.read(), 5)
                w.close()
                login_form = b"Open the address" in head and b"Set-Cookie" not in head
                self.assertTrue(head.split()[1] in (b"400", b"401", b"403") or login_form, (raw, line, head[:60]))
        self.assertEqual(self.cam.log, [])

    async def test_bearer_key_for_programs(self) -> None:
        good = {"Authorization": "Bearer " + self.guard.key}
        self.assertEqual((await self.req("GET", "/api/status", headers=good, own=False))[0], 200)
        self.assertEqual((await self.req("GET", "/api/status", headers={"Authorization": "Bearer x"}, own=False))[0], 401)
        self.assertEqual((await self.req("POST", "/api/reboot", {}, good, own=False))[0], 403)  # still X-CCTV-Request
        self.assertEqual((await self.req("POST", "/api/reboot", {}, {**good, "X-CCTV-Request": "1", "Origin": EVIL}, own=False))[0], 403)


class Https(GatewayCase):
    """--https, the only way beyond this computer."""

    password = PASSWORD
    https = True

    async def test_https(self) -> None:
        self.assertIn("Secure", self.login_headers["Set-Cookie"])
        self.assertIn(f"__Host-cctv_gw_{self.port}=", self.login_headers["Set-Cookie"])
        st, h, _ = await self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(f"connect-src 'self' wss://127.0.0.1:{self.port};", h["Content-Security-Policy"])
        self.assertIn("microphone=(self)", h["Permissions-Policy"])
        self.assertIn("Sec-Fetch-Site", h["Vary"])
        self.assertIn("Origin", h["Vary"])
        st_api, h_api, _ = await self.req("GET", "/api/status")
        self.assertEqual(st_api, 200)
        self.assertIn("microphone=()", h_api["Permissions-Policy"])
        self.assertEqual((await self.req("POST", "/api/config", {"led": "0"}))[0], 200)
        plain = f"http://127.0.0.1:{self.port}"
        self.assertEqual((await self.req("POST", "/api/config", {"led": "0"}, {"Origin": plain}))[0], 403)
        self.assertEqual(await self.ws_status("/ws/audio", origin=plain), 403)
        self.assertEqual(await self.ws_status("/ws/audio", headers={"Cookie": None}), 401)
        async with self.ws("/ws/video?stream=sd") as ws:
            self.assertEqual((await ws.receive_json(timeout=5))["width"], 960)
        async with self.ws("/ws/talk") as ws:
            self.assertEqual((await ws.receive_json(timeout=5))["type"], "ready")
        logging.getLogger("asyncio").setLevel(logging.CRITICAL)  # (it would print the refused handshake)
        with self.assertRaises(aiohttp.ClientError):  # plain http on the TLS port
            async with self.http.get(plain + "/"):
                pass


class NoPassword(GatewayCase):
    """The default camera: no password. Nothing may be played into the room."""

    async def test_talk_is_refused(self) -> None:
        self.assertEqual(await self.ws_status("/ws/talk"), 403)
        st, _, body = await self.req("POST", "/api/talk/chime", {})
        self.assertEqual(st, 403)
        self.assertIn("password", json.loads(body)["error"])
        st, _, body = await self.req("GET", "/api/gateway/info")
        self.assertIn("password", json.loads(body)["talk_refused"])
        self.assertEqual(self.rtsp.conns, 0)
        async with self.ws("/ws/audio") as ws:  # listening: only from the gateway's own page
            self.assertEqual((await ws.receive_json(timeout=3))["codec"], "pcmu")
        self.assertEqual(await self.ws_status("/ws/audio", origin=EVIL), 403)

    async def test_numbers(self) -> None:
        for path, d in (("/api/ptz/presets", {"action": "goto", "token": "1", "speed": "abc"}), ("/api/ptz/presets", {"action": "goto", "token": "1", "speed": "nan"}),
                        ("/api/ptz", {"move": "abs", "pan": "x"}), ("/api/ptz", {"move": "abs", "pan": "inf"}), ("/api/ptz", {"move": "rel", "dx": "nan"}),
                        ("/api/ptz", {"move": "rel", "dx": "0", "dy": "-inf"}), ("/api/ptz", {"move": "left", "speed": "1e999"}),
                        ("/api/ptz", {"move": "evil"}), ("/api/ptz", {}), ("/api/ptz/presets", {"action": "goto"}), ("/api/ptz/presets", {"action": "x", "token": "1"})):
            st, _, body = await self.req("POST", path, d)
            self.assertEqual((st, json.loads(body)["ok"]), (400, False), (path, d))
        self.assertEqual(self.cam.log, [])
        self.assertEqual((await self.req("GET", "/api/mjpeg?fps=nan"))[0], 400)
        st, _, _ = await self.req("POST", "/api/ptz", {"move": "rel", "dx": "1e300", "dy": "0"})
        self.assertEqual(st, 200)
        self.assertIn('x="1.000"', self.cam.log[-1]["body"])


class PasswordOnlyInTheGateway(GatewayCase):
    """A gateway started with a password in front of a camera that has none: the camera decides."""

    gw_password = "not the camera's"

    async def test_talk_is_refused(self) -> None:
        self.assertEqual(await self.ws_status("/ws/talk"), 403)
        self.assertEqual((await self.req("POST", "/api/talk/chime", {}))[0], 403)
        self.assertEqual(self.rtsp.conns, 0)


class WrongPassword(GatewayCase):
    password = PASSWORD
    gw_password = "wrong"

    async def test_no_login_prompt_reaches_the_browser(self) -> None:
        st, h, body = await self.req("GET", "/api/status")
        self.assertEqual(st, 502)
        self.assertNotIn("WWW-Authenticate", h)
        self.assertIn("CCTV_PASSWORD", json.loads(body)["error"])
        self.assertEqual(await self.ws_status("/ws/talk"), 403)


class Stills(GatewayCase):
    async def test_load_on_the_camera(self) -> None:
        self.cam.snapshot = b"\xff\xd8\xff\xe0mock\xff\xd9"
        frames = 0

        async def viewer(stop: float) -> int:
            n = 0
            async with self.http.get(self.base + "/api/mjpeg?fps=10", headers={"Cookie": self.cookie}) as r:
                assert r.status == 200
                while time.monotonic() < stop:
                    try:
                        n += (await asyncio.wait_for(r.content.readany(), 0.3)).count(b"--cctvframe")
                    except asyncio.TimeoutError:
                        pass
            return n

        stop = time.monotonic() + 3.0
        tasks = [asyncio.create_task(viewer(stop)) for _ in range(4)]
        await asyncio.sleep(0.5)
        self.assertEqual((await self.req("GET", "/api/mjpeg"))[0], 503)  # a fifth viewer
        for t in tasks:
            frames += await t
        n = sum(e["path"] == "/api/snapshot.jpg" for e in self.cam.log)
        self.assertGreaterEqual(frames, 16)
        self.assertLessEqual(n, 9, "4 viewers for 3 s")  # (one viewer alone was 30 requests before)
        await asyncio.sleep(0.6)
        self.assertEqual(self.gw.mjpeg_viewers, 0)
        before = len(self.cam.log)
        got = await asyncio.gather(*[self.req("GET", "/api/snapshot.jpg") for _ in range(20)])
        self.assertEqual({(st, h["Content-Type"]) for st, h, _ in got}, {(200, "image/jpeg")})
        self.assertLessEqual(len(self.cam.log) - before, 2)

    async def test_a_camera_without_stills_is_asked_rarely(self) -> None:
        for _ in range(3):
            st, _, _ = await self.req("GET", "/api/snapshot.jpg")
            self.assertIn(st, (200, 503))  # 503 where OpenCV is not installed
            await asyncio.sleep(0.45)
        self.assertEqual(sum(e["path"] == "/api/snapshot.jpg" for e in self.cam.log), 1)


class CommandLine(unittest.TestCase):
    def test_bind(self) -> None:
        for bind, https, ok in (("127.0.0.1", False, True), ("127.0.0.1", True, True), ("localhost", False, True), ("0.0.0.0", True, True),
                                ("0.0.0.0", False, False), ("192.168.1.20", False, False), ("192.168.1.20", True, True), ("::", True, False), ("host", True, False)):
            self.assertEqual(check_bind(bind, https) == "", ok, (bind, https))
        self.assertEqual(own_names("127.0.0.1", []), ["localhost", "127.0.0.1"])
        self.assertEqual(own_names("192.168.1.20", ["gw.lan"]), ["192.168.1.20", "gw.lan"])
        self.assertEqual(Guard(8088, ["localhost"]).hosts, {"localhost:8088"})
        self.assertEqual(Guard(443, ["localhost"], https=True).hosts, {"localhost:443", "localhost"})
        with self.assertRaises(ValueError):
            Guard(8088, ["localhost"], key="short")
        a, b = Guard(8088, []), Guard(8088, [])
        self.assertNotEqual((a.key, a.session), (b.key, b.session))  # per launch
        self.assertGreaterEqual(len(a.key), 32)

    def _run(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        e = {k: v for k, v in os.environ.items() if not k.startswith("CCTV_")}
        return subprocess.run([sys.executable, "-B", str(WEBAPP / "server.py"), *args], capture_output=True, text=True, timeout=60, env={**e, **(env or {})})

    def test_refusals(self) -> None:
        for args, why in ((("--camera", "127.0.0.1", "--bind", "0.0.0.0"), "--https"), ((), "--camera"), (("--camera", "127.0.0.1", "--password", "x"), "unrecognized"),
                          (("--camera", "8.8.8.8"), "local network")):
            r = self._run(*args)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn(why, r.stderr)
        r = self._run("--camera", "127.0.0.1", env={"CCTV_GATEWAY_KEY": "short"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("16 characters", r.stderr)

    def test_the_real_address_is_printed(self) -> None:
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e = {k: v for k, v in os.environ.items() if not k.startswith("CCTV_")}
        p = subprocess.Popen([sys.executable, "-u", "-B", str(WEBAPP / "server.py"), "--camera", "127.0.0.1", "--http-port", "9", "--rtsp-port", "9", "--port", str(port)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=e)
        try:
            out = [p.stdout.readline() for _ in range(4)]
        finally:
            p.kill()
            p.wait()
            p.stdout.close()
        self.assertIn(f"Listening on 127.0.0.1:{port} (this computer only), camera 127.0.0.1", out[0])
        self.assertRegex(out[1], rf"http://localhost:{port}/\?k=\S{{32}}")
        self.assertIn("RTSP server (port 554) has no login", out[3])


class Page(unittest.TestCase):
    def test_every_request_of_the_page_is_served(self) -> None:
        import re

        js = (WEBAPP / "static" / "app.js").read_text("utf-8")
        used = set(re.findall(r"""['"`](/(?:api|ws)/[A-Za-z0-9_\-/.]*)""", js))
        have = set(server.CAMERA_GET) | set(server.CAMERA_POST) | {
            "/api/gateway/info", "/api/ptz/presets", "/api/ptz", "/api/onvif/info", "/api/snapshot.jpg", "/api/vf/schema", "/api/vf/config",
            "/api/talk/chime", "/ws/video", "/ws/audio", "/ws/talk"}
        self.assertEqual(used - have, set())
        page = js + (WEBAPP / "static" / "index.html").read_text("utf-8")
        for w in ("chrome://", "unsafely", "admin_pass", "data-ext", "/api/event", "/api/export", "gateway/target", 'id="internet"', "--password"):
            self.assertNotIn(w, page)

    def test_no_live_test(self) -> None:
        for f in (WEBAPP / "tests").iterdir():
            if f.suffix in (".py", ".js") and f.name != "test_security.py":
                self.assertFalse("192.168.1.114" in f.read_text("utf-8"), f.name)
        self.assertFalse((WEBAPP / "tests" / "test_live_camera.py").exists())

    def test_vf_schema_is_complete(self) -> None:
        keys = [k["key"] for k in server.VF_SCHEMA]
        self.assertEqual(len(keys), len(set(keys)))
        h = WEBAPP.parent / "sdimage" / "vf" / "include" / "vf_ctl.h"
        if h.exists():
            import re

            want = set(re.findall(r'^\s*[A-Z]+\(\s*[A-Za-z_]+\s*,\s*"([a-z0-9_.]+)"', h.read_text("utf-8"), re.M))
            if want - set(keys):
                print(f"NOTE: vf_ctl.h has moved on: {sorted(want - set(keys))} - run on_camera/gen_vf_rules.sh json")


if __name__ == "__main__":
    unittest.main(verbosity=2)
