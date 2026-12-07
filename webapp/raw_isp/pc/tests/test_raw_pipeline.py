"""Comprehensive offline unit & E2E tests for the MIS4001 RAW Bypass & PC Open-ISP stack.

Tests:
  1. RAW10 MIPI CSI-2 bit-exact roundtrip & MIPI vs LE auto-detector
  2. Mode B 4-plane companding + real JPEG Q=95 roundtrip PSNR & ColorChecker accuracy
  3. Closed-loop MIS4001 Auto-Exposure convergence under 4x dark & 3x bright steps
  4. Full local decode server HTTP/MJPEG/16-bit PNG/RAW1/WS/File-mode E2E
  5. Live TCP E2E between Windows Python raw_server and WSL C cam-rawcap-mock
     (both native ASan/UBSan and ARMv7 qemu-arm-static, switching Mode A -> Mode B live!)
"""

from __future__ import annotations

import asyncio
import json
import math
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import aiohttp
import cv2
import numpy as np

PC_DIR = Path(__file__).resolve().parents[1]
if str(PC_DIR) not in sys.path:
    sys.path.insert(0, str(PC_DIR))

from bayer_codec import (  # noqa: E402
    MODE_4PLANE_MJPEG,
    MODE_RAW10_MIPI,
    WIRE_HDR_SIZE,
    RawFrameHeader,
    decode_mode_b_mjpeg,
    detect_raw10_packing,
    pack_4plane_companded,
    pack_raw10_mipi,
    unpack_4plane_companded,
    unpack_raw10_mipi,
)
from isp_pipeline import ClosedLoopAE, IspParams, OpenIspProcessor  # noqa: E402
from raw_server import RawDecodeEngine, SyntheticSensorSource, build_app  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestBayerCodecAndIsp(unittest.TestCase):
    def test_raw10_mipi_bit_exact_and_autodetect(self) -> None:
        src = SyntheticSensorSource(320, 240)
        hdr, payload = src.next_frame()
        self.assertEqual(hdr.mode, MODE_RAW10_MIPI)
        bayer = unpack_raw10_mipi(payload, hdr.width, hdr.height, hdr.stride)
        self.assertEqual(bayer.shape, (240, 320))
        self.assertEqual(bayer.dtype, np.uint16)
        repacked = pack_raw10_mipi(bayer, hdr.stride)
        self.assertEqual(repacked, payload)

        det = detect_raw10_packing(payload, hdr.width, hdr.height, hdr.stride)
        self.assertEqual(det["recommended"], "mipi")
        self.assertLess(det["grad_mipi"] * 2.0, det["grad_le"])

    def test_mode_b_4plane_jpeg_psnr_and_colorchecker(self) -> None:
        src = SyntheticSensorSource(640, 480)
        hdr, payload = src.next_frame()
        bayer_orig = unpack_raw10_mipi(payload, hdr.width, hdr.height, hdr.stride)

        # Uncompressed 4-plane companding PSNR
        y4 = pack_4plane_companded(bayer_orig)
        bayer_uncomp = unpack_4plane_companded(y4)
        mse_u = float(np.mean((bayer_orig.astype(np.float64) - bayer_uncomp.astype(np.float64)) ** 2))
        psnr_u = 10.0 * math.log10((1023.0 ** 2) / max(mse_u, 1e-9))
        self.assertGreater(psnr_u, 52.0)

        # Real JPEG Q=95 Mode B compression & decode
        ok, enc = cv2.imencode(".jpg", y4, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        self.assertTrue(ok)
        jpg_bytes = enc.tobytes()
        ratio = len(payload) / len(jpg_bytes)
        self.assertGreater(ratio, 8.0)

        bayer_rec, _ = decode_mode_b_mjpeg(jpg_bytes, 640, 480)
        mse_j = float(np.mean((bayer_orig.astype(np.float64) - bayer_rec.astype(np.float64)) ** 2))
        psnr_j = 10.0 * math.log10((1023.0 ** 2) / max(mse_j, 1e-9))
        self.assertGreater(psnr_j, 42.0)

        # Verify Open-ISP recovers accurate ColorChecker hues + neutral gray under tungsten cast
        isp = OpenIspProcessor(IspParams(bayer_pattern="RGGB", awb_mode="gray_world", ccm_preset="neutral"))
        # Run 4 frames so AWB smooths onto neutral
        for _ in range(4):
            bgr, tel, rgb16 = isp.process(bayer_rec, y4plane_u8=y4, return_rgb16=True)
        assert rgb16 is not None
        self.assertEqual(bgr.shape, (480, 640, 3))
        self.assertEqual(rgb16.dtype, np.uint16)

        # Sample ColorChecker patches (y ~ 0.68*H, x across 0.10..0.90*W in 6 patches)
        py = int(480 * 0.68)
        x0, x1 = int(640 * 0.10), int(640 * 0.90)
        pw = (x1 - x0) // 6
        patch_bgr = [bgr[py - 10 : py + 10, x0 + i * pw + 12 : x0 + (i + 1) * pw - 12].mean(axis=(0, 1)) for i in range(6)]
        # Patch 0 = Red (R > G and R > B)
        self.assertGreater(patch_bgr[0][2], patch_bgr[0][1] + 35)
        self.assertGreater(patch_bgr[0][2], patch_bgr[0][0] + 35)
        # Patch 1 = Green (G > R and G > B)
        self.assertGreater(patch_bgr[1][1], patch_bgr[1][2] + 30)
        self.assertGreater(patch_bgr[1][1], patch_bgr[1][0] + 30)
        # Patch 2 = Blue (B > R and B > G)
        self.assertGreater(patch_bgr[2][0], patch_bgr[2][2] + 35)
        self.assertGreater(patch_bgr[2][0], patch_bgr[2][1] + 25)
        # Patch 4 = Neutral Mid-Gray (R, G, B closely balanced after AWB!)
        gray = patch_bgr[4]
        self.assertLess(max(gray) - min(gray), 25.0)

    def test_closed_loop_ae_convergence(self) -> None:
        src = SyntheticSensorSource(320, 240)
        ae = ClosedLoopAE(enabled=True, target_luma=0.24)
        # Step 1: Drop room light to 25% (4x darker)
        src.apply_control({"mock_lux_pct": 25})
        for _ in range(18):
            hdr, payload = src.next_frame()
            bayer = unpack_raw10_mipi(payload, hdr.width, hdr.height, hdr.stride)
            lin = np.clip((bayer.astype(np.float32) - 64.0) / 959.0, 0.0, 1.0)
            res = ae.step(lin, hdr.exp_lines, hdr.gain_code, hdr.vts)
            if res:
                src.apply_control({"exp_lines": res[0], "gain_code": res[1]})
        luma_dark = float(np.mean(lin))
        self.assertGreater(luma_dark, 0.17)
        self.assertLess(luma_dark, 0.34)

        # Step 2: Brighten room light to 350%
        src.apply_control({"mock_lux_pct": 350})
        for _ in range(18):
            hdr, payload = src.next_frame()
            bayer = unpack_raw10_mipi(payload, hdr.width, hdr.height, hdr.stride)
            lin = np.clip((bayer.astype(np.float32) - 64.0) / 959.0, 0.0, 1.0)
            res = ae.step(lin, hdr.exp_lines, hdr.gain_code, hdr.vts)
            if res:
                src.apply_control({"exp_lines": res[0], "gain_code": res[1]})
        luma_bright = float(np.mean(lin))
        self.assertGreater(luma_bright, 0.17)
        self.assertLess(luma_bright, 0.34)
        self.assertLess(src.exp_lines, 900)


class TestLocalServerAndMockTcpE2E(unittest.IsolatedAsyncioTestCase):
    async def test_local_server_demo_and_file_mode(self) -> None:
        engine = RawDecodeEngine(source_mode="demo", demo_fps=25.0, file_root=Path(tempfile.gettempdir()))
        app = build_app(engine)
        runner = aiohttp.web.AppRunner(app)
        await runner.setup()
        port = _free_port()
        site = aiohttp.web.TCPSite(runner, "127.0.0.1", port)
        await site.start()
        base = f"http://127.0.0.1:{port}"
        post_hdrs = {"X-CCTV-Request": "1"}
        try:
            async with aiohttp.ClientSession() as sess:
                # Wait for first decoded frame
                for _ in range(40):
                    async with sess.get(f"{base}/api/status") as r:
                        st = await r.json()
                        if st["frame_seq"] >= 2:
                            break
                    await asyncio.sleep(0.05)
                self.assertTrue(st["connected"])
                self.assertEqual(st["frame"]["mode"], "raw10")

                # Verify UI HTML & JS served cleanly
                async with sess.get(f"{base}/") as r:
                    self.assertEqual(r.status, 200)
                    html = await r.text()
                    self.assertIn("MIS4001 PC Open-ISP", html)

                # Verify 8-bit JPEG & 16-bit PNG exports
                async with sess.get(f"{base}/api/frame.jpg") as r:
                    self.assertEqual(r.status, 200)
                    jpg = await r.read()
                    im = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                    self.assertEqual(im.shape, (720, 960, 3))

                async with sess.get(f"{base}/api/frame16.png") as r:
                    self.assertEqual(r.status, 200)
                    png = await r.read()
                    im16 = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
                    self.assertEqual(im16.dtype, np.uint16)
                    self.assertEqual(im16.shape, (720, 960, 3))

                # Download unmodified RAW1 dump and verify header
                async with sess.get(f"{base}/api/raw.bin") as r:
                    self.assertEqual(r.status, 200)
                    raw_blob = await r.read()
                    hdr = RawFrameHeader.unpack(raw_blob[:WIRE_HDR_SIZE])
                    self.assertEqual(len(raw_blob), WIRE_HDR_SIZE + hdr.payload_len)

                # Live ISP update + switch demo to Mode B 4plane_mjpeg and check compression ratio > 10x
                async with sess.post(
                    f"{base}/api/isp",
                    json={"view_stage": "split_compare", "temporal_alpha": 0.4, "ccm_preset": "daylight"},
                    headers=post_hdrs,
                ) as r:
                    j = await r.json()
                    self.assertTrue(j["ok"])
                    self.assertEqual(j["isp"]["view_stage"], "split_compare")

                async with sess.post(f"{base}/api/sensor", json={"mode": "4plane_mjpeg"}, headers=post_hdrs) as r:
                    self.assertEqual(r.status, 200)
                for _ in range(30):
                    async with sess.get(f"{base}/api/status") as r:
                        st2 = await r.json()
                        if st2["frame"] and st2["frame"]["mode"] == "4plane_mjpeg":
                            break
                    await asyncio.sleep(0.05)
                self.assertEqual(st2["frame"]["mode"], "4plane_mjpeg")
                self.assertGreater(st2["frame"]["comp_ratio"], 8.0)

                # Verify MJPEG stream delivers 2 multipart frames
                async with sess.get(f"{base}/api/stream.mjpeg") as r:
                    self.assertEqual(r.status, 200)
                    buf = b""
                    async for chunk in r.content.iter_chunked(8192):
                        buf += chunk
                        if buf.count(b"--frame\r\n") >= 2:
                            break
                    self.assertGreaterEqual(buf.count(b"--frame\r\n"), 2)

                # Verify WS telemetry streams RGB histogram
                async with sess.ws_connect(f"{base}/ws/telemetry") as ws:
                    msg = await ws.receive_json(timeout=3.0)
                    self.assertIn("hist", msg["telemetry"])
                    self.assertEqual(len(msg["telemetry"]["hist"]["r"]), 64)

                # Save raw_blob to temp file and test File Inspector source switch
                with tempfile.NamedTemporaryFile(suffix=".raw", delete=False) as tf:
                    tf.write(raw_blob)
                    raw_path = tf.name
                try:
                    async with sess.post(
                        f"{base}/api/source",
                        json={"source_mode": "file", "raw_file": raw_path},
                        headers=post_hdrs,
                    ) as r:
                        self.assertEqual(r.status, 200)
                    for _ in range(30):
                        async with sess.get(f"{base}/api/status") as r:
                            stf = await r.json()
                            if stf["source_mode"] == "file" and stf["packing_probe"]:
                                break
                        await asyncio.sleep(0.05)
                    self.assertEqual(stf["packing_probe"]["recommended"], "mipi")
                finally:
                    Path(raw_path).unlink(missing_ok=True)
        finally:
            await runner.cleanup()

    async def _run_wsl_cam_tcp_e2e(self, wsl_cmd: str, label: str) -> None:
        # 0. Verify non-loopback bind without auth token is refused (exit 2)
        ref = subprocess.run(
            ["wsl", "-d", "Ubuntu-24.04", "--", "bash", "-c", f"{wsl_cmd} --bind 0.0.0.0 --listen 19999"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(ref.returncode, 2, f"{label}: expected exit 2 for unauth non-loopback bind")
        self.assertIn("refusing non-loopback", ref.stderr)

        tok = "test-rawcap-secret-99"
        tcp_port = _free_port()
        proc = subprocess.Popen(
            [
                "wsl",
                "-d",
                "Ubuntu-24.04",
                "--",
                "bash",
                "-c",
                f"{wsl_cmd} --width 320 --height 240 --mode raw10 --bind 127.0.0.1 --listen {tcp_port} --auth-token {tok}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # Wait briefly for listener then verify wrong-token client gets 0 bytes and is closed
        for _ in range(30):
            try:
                r_bad, w_bad = await asyncio.open_connection("127.0.0.1", tcp_port)
                w_bad.write(b"AUTH wrongtoken\n")
                await w_bad.drain()
                got = await asyncio.wait_for(r_bad.read(64), timeout=2.0)
                w_bad.close()
                await w_bad.wait_closed()
                self.assertEqual(got, b"", f"{label}: wrong token received data!")
                break
            except (ConnectionRefusedError, OSError):
                await asyncio.sleep(0.1)

        engine = RawDecodeEngine(source_mode="tcp", tcp_host="127.0.0.1", tcp_port=tcp_port, auth_token=tok)
        app = build_app(engine)
        runner = aiohttp.web.AppRunner(app)
        await runner.setup()
        http_port = _free_port()
        site = aiohttp.web.TCPSite(runner, "127.0.0.1", http_port)
        await site.start()
        base = f"http://127.0.0.1:{http_port}"
        try:
            async with aiohttp.ClientSession() as sess:
                # 1. Wait for Mode A RAW10 frames from WSL C cam_rawcap over TCP
                st = None
                for _ in range(80):
                    async with sess.get(f"{base}/api/status") as r:
                        st = await r.json()
                        if st["connected"] and st["frame_seq"] >= 3:
                            break
                    await asyncio.sleep(0.1)
                self.assertIsNotNone(st, f"{label}: no status")
                self.assertTrue(st["connected"], f"{label}: TCP connect failed: {st['error']}")
                self.assertEqual(st["frame"]["mode"], "raw10", label)
                self.assertEqual(st["frame"]["width"], 320, label)
                self.assertEqual(st["packing_probe"]["recommended"], "mipi", label)

                # 2. Send live Mode B + manual exposure/gain command back to C cam_rawcap over TCP!
                async with sess.post(
                    f"{base}/api/sensor",
                    json={"ae_enabled": False, "mode": "4plane_mjpeg", "exp_lines": 620, "gain_code": 14},
                    headers={"X-CCTV-Request": "1"},
                ) as r:
                    self.assertEqual(r.status, 200)

                st2 = None
                for _ in range(80):
                    async with sess.get(f"{base}/api/status") as r:
                        st2 = await r.json()
                        if (
                            st2["frame"]
                            and st2["frame"]["mode"] == "4plane_mjpeg"
                            and st2["frame"]["exp_lines"] == 620
                            and st2["frame"]["gain_code"] == 14
                        ):
                            break
                    await asyncio.sleep(0.1)
                self.assertEqual(st2["frame"]["mode"], "4plane_mjpeg", f"{label}: failed switching to Mode B")
                self.assertEqual(st2["frame"]["exp_lines"], 620, f"{label}: exp_lines not updated over TCP")
                self.assertEqual(st2["frame"]["gain_code"], 14, f"{label}: gain_code not updated over TCP")
                self.assertGreater(st2["frame"]["comp_ratio"], 8.0, label)

                # 3. Verify decoded Mode B JPEG frame produces crisp RGB output via PC Open-ISP
                async with sess.get(f"{base}/api/frame.jpg") as r:
                    self.assertEqual(r.status, 200)
                    im = cv2.imdecode(np.frombuffer(await r.read(), np.uint8), cv2.IMREAD_COLOR)
                    self.assertEqual(im.shape, (240, 320, 3))
        finally:
            await runner.cleanup()
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

    async def test_tcp_e2e_native_asan_and_armv7_qemu(self) -> None:
        await self._run_wsl_cam_tcp_e2e(
            "/mnt/c/cctv-1/webapp/raw_isp/cam/out/cam-rawcap-mock-native", "native-ASan"
        )
        await self._run_wsl_cam_tcp_e2e(
            "qemu-arm-static /mnt/c/cctv-1/webapp/raw_isp/cam/out/cam-rawcap-mock-arm", "ARMv7-QEMU"
        )


class TestRawServerSecurity(unittest.IsolatedAsyncioTestCase):
    async def test_guard_csrf_ssrf_traversal_and_headers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "allowed"
            outside = Path(td) / "outside"
            root.mkdir()
            outside.mkdir()
            secret = outside / "secret.raw"
            secret.write_bytes(b"SECRET_DATA")
            good = root / "ok.raw"
            good.write_bytes(b"OK_RAW")

            engine = RawDecodeEngine(source_mode="demo", demo_fps=15.0, file_root=root)
            app = build_app(engine)
            runner = aiohttp.web.AppRunner(app)
            await runner.setup()
            port = _free_port()
            site = aiohttp.web.TCPSite(runner, "127.0.0.1", port)
            await site.start()
            base = f"http://127.0.0.1:{port}"
            ok_hdrs = {"X-CCTV-Request": "1"}
            try:
                async with aiohttp.ClientSession() as sess:
                    # 1. Full security headers on HTML / and JSON /api/status
                    async with sess.get(f"{base}/") as r:
                        self.assertEqual(r.status, 200)
                        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
                        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
                        self.assertEqual(r.headers.get("Cross-Origin-Resource-Policy"), "same-origin")
                        self.assertEqual(r.headers.get("Cross-Origin-Opener-Policy"), "same-origin")
                        self.assertIn("script-src 'self'", r.headers.get("Content-Security-Policy", ""))
                        self.assertIn("camera=()", r.headers.get("Permissions-Policy", ""))
                    async with sess.get(f"{base}/api/status") as r:
                        self.assertEqual(r.status, 200)
                        self.assertIn("sandbox", r.headers.get("Content-Security-Policy", ""))
                        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")

                    # 2. Missing X-CCTV-Request: 1 on POST -> 403
                    for ep, payload in (
                        ("/api/isp", {"gamma": 2.0}),
                        ("/api/sensor", {"ir_night": 1}),
                        ("/api/source", {"source_mode": "demo"}),
                    ):
                        async with sess.post(f"{base}{ep}", json=payload) as r:
                            self.assertEqual(r.status, 403, ep)

                    # 3. Foreign Origin & Sec-Fetch-Site: cross-site -> 403
                    async with sess.post(
                        f"{base}/api/isp",
                        json={"gamma": 2.0},
                        headers={"X-CCTV-Request": "1", "Origin": "http://evil.example"},
                    ) as r:
                        self.assertEqual(r.status, 403)
                    async with sess.get(f"{base}/api/status", headers={"Sec-Fetch-Site": "cross-site"}) as r:
                        self.assertEqual(r.status, 403)

                    # 4. DNS-rebinding foreign Host -> 403
                    async with sess.get(f"{base}/api/status", headers={"Host": f"evil.example:{port}"}) as r:
                        self.assertEqual(r.status, 403)

                    # 5. Foreign WS Origin on /ws/telemetry -> 403
                    with self.assertRaises(aiohttp.WSServerHandshakeError) as cm:
                        async with sess.ws_connect(f"{base}/ws/telemetry", origin="http://evil.example"):
                            pass
                    self.assertEqual(cm.exception.status, 403)

                    # 6. Invalid / malformed JSON -> 400 (never 500)
                    async with sess.post(
                        f"{base}/api/isp",
                        data=b"{not-valid-json",
                        headers={"X-CCTV-Request": "1", "Content-Type": "application/json"},
                    ) as r:
                        self.assertEqual(r.status, 400)
                    async with sess.post(f"{base}/api/sensor", json=["not", "a", "dict"], headers=ok_hdrs) as r:
                        self.assertEqual(r.status, 400)

                    # 7. Path traversal & absolute escape outside file_root -> 403
                    for bad_path in (str(secret), "../outside/secret.raw", str(root / ".." / "outside" / "secret.raw")):
                        async with sess.post(
                            f"{base}/api/source",
                            json={"source_mode": "file", "raw_file": bad_path},
                            headers=ok_hdrs,
                        ) as r:
                            self.assertEqual(r.status, 403, bad_path)

                    # Symlink escape outside file_root (when OS permits creating symlinks)
                    link = root / "escape.raw"
                    try:
                        link.symlink_to(secret)
                    except OSError:
                        link = None
                    if link is not None:
                        async with sess.post(
                            f"{base}/api/source",
                            json={"source_mode": "file", "raw_file": "escape.raw"},
                            headers=ok_hdrs,
                        ) as r:
                            self.assertEqual(r.status, 403)

                    # 8. SSRF protection on tcp_host & tcp_port validation
                    for bad_tcp in (
                        {"source_mode": "tcp", "tcp_host": "8.8.8.8", "tcp_port": 9000},
                        {"source_mode": "tcp", "tcp_host": "169.254.169.254", "tcp_port": 80},
                        {"source_mode": "tcp", "tcp_host": "0.0.0.0", "tcp_port": 9000},
                        {"source_mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": 0},
                        {"source_mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": 70000},
                        {"source_mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": "bad"},
                    ):
                        async with sess.post(f"{base}/api/source", json=bad_tcp, headers=ok_hdrs) as r:
                            self.assertEqual(r.status, 400, bad_tcp)
            finally:
                await runner.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
