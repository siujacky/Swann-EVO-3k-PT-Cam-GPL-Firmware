#!/usr/bin/env python3
"""The real onvifd and the real cctv-mediad together (run by test_together.sh inside private namespaces): what one
hands out the other understands, and the owner's switches act on both. RTSP is the mock server of test_cctv_mediad.py."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cctv_mediad import RESULTS, MockRtsp, Ws, check, group_aus, split_annexb, RECORDINGS  # noqa: E402

import base64  # noqa: E402

T, ONVIFD, MEDIAD = sys.argv[1:4]
HOST, WEB, MEDIA = "192.168.4.1", 8080, 8081
CONF = Path("/mnt/persist/cctv/camera.conf")
PW = "SecretPass99"


async def http(method: str, path: str, body: str = "", headers: dict | None = None, login: bool = False, host: str = HOST) -> tuple[int, dict]:
    async def once(extra: dict) -> tuple[int, str, str]:
        r, w = await asyncio.open_connection(HOST, WEB)
        h = {"Host": f"{host}:{WEB}", "Content-Length": str(len(body)), **(headers or {}), **extra}
        if method == "POST":
            h.setdefault("X-CCTV-Request", "1")
            h.setdefault("Content-Type", "application/x-www-form-urlencoded")
        w.write((f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n" + body).encode())
        raw = (await asyncio.wait_for(r.read(), 15)).decode("latin1")
        w.close()
        head, _, b = raw.partition("\r\n\r\n")
        return int(head.split()[1]), head, b

    st, head, b = await once({})
    if st == 401 and login:
        f = dict(re.findall(r'(\w+)="([^"]*)"', re.search(r"WWW-Authenticate: Digest (.*)", head).group(1)))
        md5 = lambda s: hashlib.md5(s.encode()).hexdigest()
        ha1, ha2 = md5(f"admin:{f['realm']}:{PW}"), md5(f"{method}:{path}")
        resp = md5(f"{ha1}:{f['nonce']}:00000001:abcd:auth:{ha2}")
        st, head, b = await once({"Authorization": f'Digest username="admin", realm="{f["realm"]}", nonce="{f["nonce"]}", uri="{path}", response="{resp}", '
                                                   'qop=auth, nc=00000001, cnonce="abcd"'})
    try:
        return st, json.loads(b)
    except ValueError:
        return st, {}


async def upgrade(path: str, token: str, origin: str | None = None, host: str = HOST) -> tuple[int, Ws | None]:
    r, w = await asyncio.open_connection(HOST, MEDIA)
    key = base64.b64encode(os.urandom(16)).decode()
    w.write((f"GET {path} HTTP/1.1\r\nHost: {host}:{MEDIA}\r\nOrigin: {origin or f'http://{host}:{WEB}'}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Protocol: cctv1, {token}\r\n\r\n").encode())
    hdr = (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 8)).decode("latin1")
    return int(hdr.split()[1]), Ws(r, w)


async def tokens(**kw) -> dict:
    st, j = await http("GET", "/api/media/token", **kw)
    return j.get("tokens", {}) if st == 200 else {"error": st}


def start(name: str) -> subprocess.Popen:
    if name == "onvifd":
        return subprocess.Popen(["qemu-arm-static", ONVIFD, str(WEB)], stderr=open(f"{T}/onvifd.log", "ab"), env={**os.environ, "ONVIF_IFACE": "wlan0"})
    return subprocess.Popen(["qemu-arm-static", MEDIAD, "-p", str(MEDIA)], stderr=open(f"{T}/mediad.log", "ab"))


async def up(port: int, seconds: float = 20.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            _, w = await asyncio.open_connection(HOST, port)
            w.close()
            return True
        except OSError:
            await asyncio.sleep(0.1)
    return False


def dead(p: subprocess.Popen, seconds: float) -> bool:
    try:
        p.wait(seconds)
        return True
    except subprocess.TimeoutExpired:
        return False


async def main() -> None:
    p1 = RECORDINGS / "p1_6s.h264"
    if p1.exists():
        aus = group_aus(split_annexb(p1.read_bytes()))
    else:
        from test_cctv_mediad import REAL_SD_SPS, REAL_PPS
        aus = [[REAL_SD_SPS, REAL_PPS, b"\x65" + bytes((i * 19) & 0xFF for i in range(3200))]]
        for k in range(1, 20):
            aus.append([b"\x41" + bytes(((k * 23 + i) & 0xFF) for i in range(1800))])
    rtsp = MockRtsp(aus=aus, maxp=1392, pace=0.05)
    await rtsp.start()
    port = rtsp.port

    async def pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:  # the daemon's default upstream: 127.0.0.1:554
        r2, w2 = await asyncio.open_connection("127.0.0.1", port)

        async def copy(a: asyncio.StreamReader, b: asyncio.StreamWriter) -> None:
            try:
                while d := await a.read(65536):
                    b.write(d)
                    await b.drain()
            except (OSError, asyncio.CancelledError):
                pass
            b.close()

        await asyncio.gather(copy(r, w2), copy(r2, w))

    srv = await asyncio.start_server(pipe, "127.0.0.1", 554)
    o, m = start("onvifd"), start("mediad")
    check("both run", await up(WEB) and await up(MEDIA), open(f"{T}/mediad.log").read())
    await asyncio.sleep(1.5)  # (the daemon looks for a new secret once a second)

    # ---- no password (the default)
    t = await tokens()
    check("GET /api/media/token without a password: video and sound only, no talk", bool(t.get("video")) and bool(t.get("audio")) and not t.get("talk"), t)
    st, v = await upgrade("/ws/video?stream=sd", t["video"])
    got = await v.collect(6, lambda x: x[0] == 2 and x[1][4:8] == b"moof") if st == 101 else []
    check("its token opens the video: info, init, picture", st == 101 and any(x[0] == 2 and x[1][4:8] == b"ftyp" for x in got), (st, got[:2]))
    check("the same token again: refused", (await upgrade("/ws/video?stream=sd", t["video"]))[0] == 401)
    check("a token for sound does not open the video", (await upgrade("/ws/video?stream=sd", t["audio"]))[0] == 401)
    check("talk: refused with 403 without a camera password", (await upgrade("/ws/talk", t["audio"]))[0] == 403)
    check("another site: refused even with a good token", (await upgrade("/ws/audio", (await tokens())["audio"], origin="http://evil.example"))[0] == 403)
    check("...and a rebound name", (await upgrade("/ws/audio", (await tokens())["audio"], host="rebind.evil.example"))[0] == 403)
    check("a rebound name gets no token and no page either", [(await http("GET", p, host="rebind.evil.example"))[0] for p in ("/api/media/token", "/", "/api/export")] == [403] * 3)
    st, _ = await http("GET", "/api/media/token", headers={"Origin": "http://evil.example"})
    st2, a = await upgrade("/ws/audio", (await tokens())["audio"])
    n = sum(1 for op, pl in await a.collect(3) if op == 2 and len(pl) == 160)
    check("sound arrives", st2 == 101 and n > 50, (st2, n))

    # ---- a restart of onvifd interrupts nobody (robustness F12)
    o.terminate()
    o.wait()
    await asyncio.sleep(0.5)
    o = start("onvifd")
    await up(WEB)
    await asyncio.sleep(2.5)
    got = await v.collect(1.5)
    check("onvifd restarted: the viewers stay connected", len([1 for op, _ in got if op == 2]) > 10 and not any(op == 8 for op, _ in got) and "ending sessions" not in open(f"{T}/mediad.log").read().lower(),
          [op for op, _ in got][-5:])
    t = await tokens()
    check("...and its new tokens are good", (await upgrade("/ws/audio", t["audio"]))[0] == 101)

    # ---- the owner's switch (security F5, robustness F9)
    st, j = await http("POST", "/api/config", "media=0")
    check("POST /api/config media=0: refused, nothing is stored", st == 400 and "media" not in CONF.read_text(), (st, j))
    st, j = await http("POST", "/api/config", "mediad=0", headers={"X-CCTV-Request": "0"})
    check("mediad=0 without the CSRF header: refused", st == 403 and "mediad" not in CONF.read_text(), (st, j))
    t0 = time.monotonic()
    st, j = await http("POST", "/api/config", "mediad=0")
    ended = dead(m, 4)
    check(f"mediad=0: stored, and the daemon is gone after {time.monotonic() - t0:.1f} s", st == 200 and "mediad=0" in CONF.read_text() and ended, (st, j, CONF.read_text()))
    check("...the viewers are gone, the port is closed", await v.closed(2) and not await up(MEDIA, 0.5))
    m = start("mediad")
    check("...a daemon started anyway ends at once", dead(m, 4))
    st, j = await http("GET", "/api/media/token")
    check("...no tokens, and the page is told why", st == 200 and j["enabled"] is False and not any(j["tokens"].values()), j)
    st, j = await http("GET", "/api/config")
    check("...and the settings show it", j.get("mediad") == 0, j)
    st, j = await http("POST", "/api/config", "mediad=2")
    check("mediad=2: refused", st == 400 and "mediad=0" in CONF.read_text(), (st, j))
    st, j = await http("POST", "/api/config", "mediad=1")
    m = start("mediad")
    check("mediad=1: it runs again", st == 200 and await up(MEDIA))

    # ---- a password
    st, v = await upgrade("/ws/video?stream=sd", (await tokens())["video"])
    old = await tokens()
    st, j = await http("POST", "/api/config", f"admin_user=admin&admin_pass={PW}")
    check("a password is set: every open session ends", st == 200 and await v.closed(4), (st, j))
    check("...earlier tokens are void", (await upgrade("/ws/audio", old["audio"]))[0] == 401)
    check("...tokens need the login", (await tokens()).get("error") == 401)
    t = await tokens(login=True)
    check("...and now there is one for talk", bool(t.get("talk")), t)
    check("...audio token still refused (401) for /ws/talk when password set", (await upgrade("/ws/talk", t["audio"]))[0] == 401)
    st, w = await upgrade("/ws/talk", t["talk"])
    ready = await w.collect(5, lambda x: x[0] == 1 and b"ready" in x[1]) if st == 101 else []
    for _ in range(25):
        await w.send(2, b"\x55" * 160)
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.3)
    check("talk with the password: the sound reaches the camera's back-channel", st == 101 and bool(ready) and sum(len(p) == 172 for p in rtsp.talk_rtp) >= 20,
          (st, ready, len(rtsp.talk_rtp)))
    td = rtsp.teardowns
    await w.close()
    await asyncio.sleep(1.0)
    check("...and it is torn down when the browser goes", rtsp.teardowns == td + 1, (td, rtsp.teardowns))
    st, v = await upgrade("/ws/audio", (await tokens(login=True))["audio"])
    st, j = await http("POST", "/api/config", "clear_auth=1", login=True)
    check("the password is removed: sessions end, talk token revoked", st == 200 and await v.closed(4) and not (await tokens()).get("talk"), (st, j))

    # ---- a restore must not open the room (security F14)
    st, j = await http("POST", "/api/config", "mediad=0")
    dead(m, 4)
    st, j = await http("POST", "/api/import", "data=" + "%5Bcamera.conf%5D%0Aname%3Dcam1%0Amediad%3D1%0Amedia%3Dvf%0Aweb_origin%3Dhttp%3A%2F%2Fevil.example%0A")
    c = CONF.read_text()
    check("restoring a backup turns live media not on, keeps the media stack and adds no origin", "mediad=1" not in c and "media=" not in c.replace("mediad=", "") and "web_origin" not in c, (st, j, c))
    for p in (o, m):
        p.terminate()
    srv.close()
    await rtsp.stop()
    print(f"together: {sum(RESULTS)}/{len(RESULTS)} passed", flush=True)
    if not all(RESULTS):
        print(open(f"{T}/onvifd.log").read()[-1500:], open(f"{T}/mediad.log").read()[-1500:], flush=True)
    os._exit(0 if all(RESULTS) else 1)


asyncio.run(main())
