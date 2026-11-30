"""The gateway end to end against a mock camera (web API, ONVIF, RTSP with a real recording) on 127.0.0.1."""

from __future__ import annotations

import asyncio
import json
import struct
import time
import unittest
from typing import List, Tuple

from gwtest import PASSWORD, PPS, SPS, SPS_HD, GatewayCase, access_units

import rtsp_bridge


def frames(seg: bytes) -> Tuple[int, int, bytes]:
    """(decode time, duration, sample) of one moof+mdat."""
    i = seg.index(b"tfdt")
    t = struct.unpack(">Q", seg[i + 8 : i + 16])[0]
    i = seg.index(b"trun")
    dur, size = struct.unpack(">II", seg[i + 16 : i + 24])
    return t, dur, seg[seg.index(b"mdat") + 4 :][:size]


def sample_of(nals: List[bytes]) -> bytes:
    return b"".join(struct.pack(">I", len(n)) + n for n in nals if n[0] & 0x1F not in (7, 8, 9))


class EndToEnd(GatewayCase):
    password = PASSWORD

    async def test_rest_and_onvif(self) -> None:
        st, _, body = await self.req("GET", "/api/status")
        self.assertEqual((st, json.loads(body)["name"]), (200, "cctv-test"))
        st, _, body = await self.req("GET", "/api/ptz/presets")
        j = json.loads(body)
        self.assertEqual((j["ok"], j["presets"][0]["token"], j["status"]["pan"]), (True, "1", 0.1))
        for d, action in (({"action": "set", "token": "2"}, "SetPreset"), ({"action": "goto", "token": "1"}, "GotoPreset"), ({"action": "remove", "token": "2"}, "RemovePreset")):
            st, _, body = await self.req("POST", "/api/ptz/presets", d)
            self.assertEqual((st, json.loads(body)["ok"]), (200, True))
            self.assertIn(action, self.cam.soap_actions())
        for d, action in (({"move": "set_home"}, "SetHomePosition"), ({"move": "abs", "pan": "0.5", "tilt": "-0.3"}, "AbsoluteMove"), ({"move": "rel", "dx": "0.1", "dy": "0"}, "RelativeMove")):
            st, _, body = await self.req("POST", "/api/ptz", d)
            self.assertEqual((st, json.loads(body)["ok"]), (200, True))
            self.assertEqual(self.cam.soap_actions()[-1], action)
        for move in ("left", "right", "up", "down", "stop", "home"):
            self.assertEqual((await self.req("POST", "/api/ptz", {"move": move, "speed": "0.4"}))[0], 200)
        self.assertEqual([e["body"] for e in self.cam.posts("/api/ptz")][0], "move=left&speed=0.4")
        self.assertEqual(len(self.cam.posts("/api/ptz")), 6)
        for path, d in (("/api/config", {"name": "cam", "led": "0", "tracking": "1"}), ("/api/time", {"epoch": "1"}), ("/api/ptz/calibrate", {"action": "start"}),
                        ("/api/reboot", {}), ("/api/vf/config", {"isp.daynight": "night"})):
            self.assertEqual((await self.req("POST", path, d))[0], 200, path)
            self.assertEqual(len(self.cam.posts(path)), 1, path)
        st, _, body = await self.req("GET", "/api/onvif/info")
        j = json.loads(body)
        self.assertEqual((j["ok"], j["device"]["manufacturer"], j["profiles"][0]["width"]), (True, "cctv-sd", 960))
        st, _, body = await self.req("GET", "/api/vf/schema")
        j = json.loads(body)
        self.assertEqual((j["available"], j["values"]["isp.daynight"], len(j["schema"]) >= 47), (True, "auto", True))
        for e in self.cam.log:
            if e["path"].startswith("/onvif/"):
                self.assertIn("PasswordDigest", e["body"])

    async def test_video_every_picture_of_a_recording_with_fua(self) -> None:
        for rec in ("p1_6s.h264", "qp_6s.h264"):
            self.rtsp.aus = access_units_of(rec)
            n = len(self.rtsp.aus)
            big = sum(1 for a in self.rtsp.aus for x in a if len(x) > 1392)
            async with self.ws("/ws/video?stream=sd") as ws:
                info = await ws.receive_json(timeout=5)
                self.assertEqual((info["type"], info["codec"], info["width"], info["height"]), ("info", "avc1.64001f", 960, 720))
                init = await ws.receive_bytes(timeout=3)
                self.assertEqual(init[4:8], b"ftyp")
                want, t = [], 0
                got: List[bytes] = []
                for k in range(n):
                    seg = await ws.receive_bytes(timeout=3)
                    t1, dur, s = frames(seg)
                    self.assertEqual((seg[4:8], t1, dur), (b"moof", t, 4500), k)
                    t += dur
                    got.append(s)
            want = [sample_of(a) for a in self.rtsp.aus]
            at = want.index(got[0])
            lost = [k for k in range(n) if got[k] != want[(at + k) % n]]
            self.assertEqual(lost, [], f"{rec}: {n} pictures, {big} NALs in fragments")
            await self.gw.feeds["sd"].stop()

    async def test_sound_without_padding(self) -> None:
        async with self.ws("/ws/audio?stream=sd") as ws:
            self.assertEqual((await ws.receive_json(timeout=3))["codec"], "pcmu")
            sizes = []
            while len(sizes) < 25:
                m = await ws.receive(timeout=3)
                if isinstance(m.data, bytes):
                    sizes.append(len(m.data))
        self.assertEqual(set(sizes), {160})

    async def test_a_stream_without_sound_says_so(self) -> None:
        self.rtsp.with_audio = False
        async with self.ws("/ws/audio") as ws:
            await ws.receive_json(timeout=3)
            self.assertEqual((await ws.receive_json(timeout=8))["type"], "error")

    async def test_a_stall_is_said_and_replaced(self) -> None:
        old = rtsp_bridge.VIDEO_STALL_S
        rtsp_bridge.VIDEO_STALL_S = 4.0
        try:
            self.rtsp.stall_after = 30  # then no picture, but sound goes on
            async with self.ws("/ws/video") as ws:
                t0, status, n = time.monotonic(), None, 0
                while time.monotonic() - t0 < 12 and self.rtsp.conns < 2:
                    m = await ws.receive(timeout=6)
                    if isinstance(m.data, bytes):
                        n += 1
                    elif isinstance(m.data, str) and json.loads(m.data)["type"] == "status":
                        status = json.loads(m.data)
                self.assertGreater(n, 5)
                self.assertEqual(status["live"], False)
                self.assertEqual(self.rtsp.conns, 2)  # the silent session was replaced
        finally:
            rtsp_bridge.VIDEO_STALL_S = old

    async def test_a_still_is_never_an_old_picture(self) -> None:
        feed = self.gw.feeds["sd"]
        self.assertTrue(await feed.grab_idr_annexb(timeout=5.0))
        self.rtsp.stall_after = 0  # from now on the camera sends no picture
        await asyncio.sleep(3.0)  # (a keyframe up to 2.5 s old is taken)
        t0 = time.monotonic()
        self.assertIsNone(await feed.grab_idr_annexb(timeout=1.0))
        self.assertLess(time.monotonic() - t0, 2.0)
        st, _, body = await self.req("GET", "/api/snapshot.jpg")
        self.assertEqual((st, json.loads(body)["ok"]), (503, False))

    async def test_a_dead_rtsp_server_is_retried_with_growing_pauses(self) -> None:
        await self.rtsp.stop()
        feed = self.gw.feeds["sd"]
        tries = 0
        orig = rtsp_bridge.RtspTcpConnection.connect

        async def count(self_: rtsp_bridge.RtspTcpConnection) -> None:
            nonlocal tries
            tries += 1
            raise ConnectionRefusedError("mock")

        rtsp_bridge.RtspTcpConnection.connect = count
        try:
            q = feed.subscribe_video()
            await asyncio.sleep(6.0)
            feed.unsubscribe_video(q)
        finally:
            rtsp_bridge.RtspTcpConnection.connect = orig
        self.assertLessEqual(tries, 4)  # 0, 1, 2.7, 5.6 s


def access_units_of(rec: str) -> List[List[bytes]]:
    from gwtest import RECORDINGS, split_annexb

    return access_units(split_annexb((RECORDINGS / rec).read_bytes()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
