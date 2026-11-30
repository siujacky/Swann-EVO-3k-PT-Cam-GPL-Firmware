"""Local PC RAW Sensor Stream Decoder, Open-Source ISP & Web Control Server.

Listens on http://127.0.0.1:8090 (by default) and decodes raw sensor streams from:
  1. Live cam_rawcap TCP stream (--source tcp://127.0.0.1:9000 or tcp://192.168.1.114:9000)
  2. Built-in animated MIS4001 synthetic sensor demo (--demo)
  3. Saved RAW1 probe/burst dump file (--file frame0.raw)

Exposes live MJPEG (/api/stream.mjpeg), 8-bit JPEG (/api/frame.jpg), lossless
16-bit PNG (/api/frame16.png), raw sensor dump (/api/raw.bin), WebSocket
telemetry/histogram (/ws/telemetry), and full ISP + closed-loop sensor controls.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from aiohttp import web

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from bayer_codec import (  # noqa: E402
    MODE_4PLANE_MJPEG,
    MODE_4PLANE_RAW8,
    MODE_NAMES,
    MODE_RAW10_LE,
    MODE_RAW10_MIPI,
    MODE_RAW8,
    WIRE_HDR_SIZE,
    RawFrameHeader,
    decode_wire_frame,
    detect_raw10_packing,
    pack_4plane_companded,
    pack_raw10_mipi,
)
from isp_pipeline import (  # noqa: E402
    ClosedLoopAE,
    IspParams,
    OpenIspProcessor,
    mis_gain_x1024,
)

log = logging.getLogger("raw_isp.server")


class SyntheticSensorSource:
    """Animated physical MIS4001 10-bit RGGB Bayer scene generator for offline demo/testing."""

    def __init__(self, width: int = 960, height: int = 720) -> None:
        self.width = width
        self.height = height
        self.exp_lines = 1000
        self.gain_code = 1
        self.vts = 2250
        self.ir_night = 0
        self.mode = MODE_RAW10_MIPI
        self.lux_scale = 1.0
        self.seq = 0
        self._build_scene_rgb()

    def _build_scene_rgb(self) -> None:
        h, w = self.height, self.width
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        r = 0.16 + 0.18 * (xx / w)
        g = 0.18 + 0.16 * (yy / h)
        b = 0.20 + 0.14 * (1.0 - xx / w)

        # Crisp 6-patch ColorChecker bar across lower half
        patches = [
            (0.62, 0.14, 0.12),  # Red
            (0.14, 0.56, 0.18),  # Green
            (0.12, 0.18, 0.62),  # Blue
            (0.68, 0.60, 0.12),  # Yellow
            (0.42, 0.42, 0.42),  # Neutral Mid-Gray (AWB reference)
            (0.82, 0.82, 0.82),  # Highlight White
        ]
        y0, y1 = int(h * 0.55), int(h * 0.82)
        x0, x1 = int(w * 0.10), int(w * 0.90)
        pw = (x1 - x0) // len(patches)
        for i, (pr, pg, pb) in enumerate(patches):
            px0 = x0 + i * pw
            px1 = px0 + pw - 6
            r[y0:y1, px0:px1] = pr
            g[y0:y1, px0:px1] = pg
            b[y0:y1, px0:px1] = pb

        # Resolution test zone (fine diagonal stripes) in top-right
        sy0, sy1 = int(h * 0.10), int(h * 0.42)
        sx0, sx1 = int(w * 0.56), int(w * 0.90)
        stripes = 0.45 + 0.35 * np.sin((xx[sy0:sy1, sx0:sx1] + yy[sy0:sy1, sx0:sx1]) * 0.35)
        r[sy0:sy1, sx0:sx1] = stripes
        g[sy0:sy1, sx0:sx1] = stripes
        b[sy0:sy1, sx0:sx1] = stripes

        self._base_r = r
        self._base_g = g
        self._base_b = b

    def apply_control(self, cmd: Dict[str, Any]) -> None:
        if "exp_lines" in cmd:
            self.exp_lines = max(1, min(self.vts - 4, int(cmd["exp_lines"])))
        if "gain_code" in cmd:
            self.gain_code = max(0, min(127, int(cmd["gain_code"])))
        if "vts" in cmd:
            self.vts = max(1800, min(60000, int(cmd["vts"])))
            self.exp_lines = min(self.exp_lines, self.vts - 4)
        if "ir_night" in cmd:
            self.ir_night = 1 if int(cmd["ir_night"]) else 0
        if "mock_lux_pct" in cmd:
            self.lux_scale = max(0.05, min(8.0, float(cmd["mock_lux_pct"]) / 100.0))
        if "mode" in cmd:
            m = str(cmd["mode"])
            inv = {v: k for k, v in MODE_NAMES.items()}
            if m in inv:
                self.mode = inv[m]

    def next_frame(self) -> Tuple[RawFrameHeader, bytes]:
        self.seq += 1
        h, w = self.height, self.width
        gain = mis_gain_x1024(self.gain_code) / 1024.0
        ev = self.lux_scale * (self.exp_lines / 1000.0) * gain

        # Warm indoor tungsten cast before PC AWB (or monochrome bright IR when night=1)
        ch_r = 1.85 if self.ir_night else 1.34
        ch_g = 1.85 if self.ir_night else 1.00
        ch_b = 1.85 if self.ir_night else 0.70

        r = self._base_r.copy()
        g = self._base_g.copy()
        b = self._base_b.copy()

        # Animated orbiting color sphere in top-left
        cx = int(w * 0.28 + w * 0.14 * math.cos(self.seq * 0.14))
        cy = int(h * 0.27 + h * 0.10 * math.sin(self.seq * 0.14))
        rad = max(18, w // 22)
        y0, y1 = max(0, cy - rad), min(h, cy + rad)
        x0, x1 = max(0, cx - rad), min(w, cx + rad)
        yy, xx = np.mgrid[y0:y1, x0:x1]
        mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= rad * rad
        r[y0:y1, x0:x1][mask] = 0.85
        g[y0:y1, x0:x1][mask] = 0.50
        b[y0:y1, x0:x1][mask] = 0.15

        # Sample onto RGGB Bayer CFA grid
        bayer = np.empty((h, w), dtype=np.float32)
        bayer[0::2, 0::2] = r[0::2, 0::2] * ch_r
        bayer[0::2, 1::2] = g[0::2, 1::2] * ch_g
        bayer[1::2, 0::2] = g[1::2, 0::2] * ch_g
        bayer[1::2, 1::2] = b[1::2, 1::2] * ch_b

        # Realistic 10-bit sensor read noise (scales with gain!) + black level 64
        rng = np.random.default_rng(self.seq)
        noise = rng.normal(0.0, 1.8 * math.sqrt(max(1.0, gain)), size=(h, w)).astype(np.float32)
        bayer_u16 = np.clip(64.0 + bayer * ev * 680.0 + noise, 0.0, 1023.0).astype(np.uint16)

        pts = int(time.monotonic() * 1_000_000)
        if self.mode == MODE_4PLANE_MJPEG:
            y4 = pack_4plane_companded(bayer_u16)
            ok, enc = cv2.imencode(".jpg", y4, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
            payload = enc.tobytes() if ok else b""
            hdr = RawFrameHeader(
                self.seq, pts, w, h, w, 0, MODE_4PLANE_MJPEG,
                self.exp_lines, self.gain_code, self.vts, len(payload),
            )
            return hdr, payload
        if self.mode == MODE_4PLANE_RAW8:
            y4 = pack_4plane_companded(bayer_u16)
            payload = y4.tobytes()
            hdr = RawFrameHeader(
                self.seq, pts, w, h, w, 0, MODE_4PLANE_RAW8,
                self.exp_lines, self.gain_code, self.vts, len(payload),
            )
            return hdr, payload
        if self.mode == MODE_RAW8:
            payload = (bayer_u16 >> 2).astype(np.uint8).tobytes()
            hdr = RawFrameHeader(
                self.seq, pts, w, h, w, 0, MODE_RAW8,
                self.exp_lines, self.gain_code, self.vts, len(payload),
            )
            return hdr, payload

        # Default Mode A: MIPI CSI-2 packed RAW10
        min_s = (w * 5) // 4
        stride = (min_s + 15) & ~15
        payload = pack_raw10_mipi(bayer_u16, stride)
        hdr = RawFrameHeader(
            self.seq, pts, w, h, stride, 1, MODE_RAW10_MIPI,
            self.exp_lines, self.gain_code, self.vts, len(payload),
        )
        return hdr, payload


class RawDecodeEngine:
    """Manages source ingestion (TCP/demo/file), PC ISP processing, AE feedback, and frame fan-out."""

    def __init__(
        self,
        source_mode: str = "demo",
        tcp_host: str = "127.0.0.1",
        tcp_port: int = 9000,
        raw_file: Optional[str] = None,
        demo_fps: float = 10.0,
        auth_token: str = "",
    ) -> None:
        self.source_mode = source_mode  # demo | tcp | file
        self.tcp_host = tcp_host
        self.tcp_port = tcp_port
        self.raw_file = raw_file
        self.demo_fps = demo_fps
        self.auth_token = auth_token

        self.isp = OpenIspProcessor(IspParams())
        self.ae = ClosedLoopAE(enabled=True)
        self.demo_src = SyntheticSensorSource(960, 720)

        self._task: Optional[asyncio.Task] = None
        self._stop = False
        self._tcp_writer: Optional[asyncio.StreamWriter] = None
        self._pending_cmds: List[Dict[str, Any]] = []
        self._file_frames: List[Tuple[RawFrameHeader, bytes]] = []
        self._file_idx = 0
        self._reprocess_evt = asyncio.Event()

        # Latest decoded artifacts (protected by single asyncio event loop)
        self.connected = False
        self.last_error = ""
        self.latest_hdr: Optional[RawFrameHeader] = None
        self.latest_raw_payload: Optional[bytes] = None
        self.latest_bayer_u16: Optional[np.ndarray] = None
        self.latest_y4_u8: Optional[np.ndarray] = None
        self.latest_jpeg: Optional[bytes] = None
        self.latest_telemetry: Dict[str, Any] = {}
        self.packing_probe: Optional[Dict[str, Any]] = None
        self.frame_seq = 0
        self._frame_cond = asyncio.Condition()

        # Rate tracking
        self._ts_window: List[Tuple[float, int]] = []
        self.rx_fps = 0.0
        self.rx_mbps = 0.0
        self.sensor_state: Dict[str, Any] = {
            "ae_enabled": True,
            "ae_target": 0.24,
            "exp_lines": 1000,
            "gain_code": 1,
            "vts": 2250,
            "ir_night": 0,
            "mode": "raw10",
            "fps_div": 1,
            "mock_lux_pct": 100,
        }

    async def start(self) -> None:
        self._stop = False
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop = True
        self._reprocess_evt.set()
        if self._tcp_writer:
            try:
                self._tcp_writer.close()
            except Exception:
                pass
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def switch_source(
        self,
        source_mode: str,
        tcp_host: Optional[str] = None,
        tcp_port: Optional[int] = None,
        raw_file: Optional[str] = None,
        auth_token: Optional[str] = None,
    ) -> None:
        await self.stop()
        self.source_mode = source_mode
        if tcp_host:
            self.tcp_host = tcp_host
        if tcp_port:
            self.tcp_port = int(tcp_port)
        if raw_file is not None:
            self.raw_file = raw_file
        if auth_token is not None:
            self.auth_token = auth_token
        self.connected = False
        self.last_error = ""
        self.packing_probe = None
        self.isp.reset_temporal()
        await self.start()

    def queue_sensor_cmd(self, cmd: Dict[str, Any]) -> None:
        if "ae_enabled" in cmd:
            self.ae.enabled = bool(cmd["ae_enabled"])
            self.sensor_state["ae_enabled"] = self.ae.enabled
        if "ae_target" in cmd:
            self.ae.target_luma = float(max(0.05, min(0.65, float(cmd["ae_target"]))))
            self.sensor_state["ae_target"] = round(self.ae.target_luma, 3)

        wire_cmd: Dict[str, Any] = {}
        for k in ("exp_lines", "gain_code", "vts", "ir_night", "fps_div", "mock_lux_pct", "mode"):
            if k in cmd:
                wire_cmd[k] = cmd[k]
                self.sensor_state[k] = cmd[k]
        if wire_cmd:
            if self.source_mode == "demo":
                self.demo_src.apply_control(wire_cmd)
            elif self.source_mode == "tcp":
                self._pending_cmds.append(wire_cmd)
                self._flush_tcp_cmds()

    def _flush_tcp_cmds(self) -> None:
        w = self._tcp_writer
        if not w or w.is_closing():
            return
        while self._pending_cmds:
            cmd = self._pending_cmds.pop(0)
            try:
                w.write((json.dumps(cmd, separators=(",", ":")) + "\n").encode("utf-8"))
            except Exception:
                break

    def trigger_reprocess(self) -> None:
        self._reprocess_evt.set()

    async def _process_and_publish(self, hdr: RawFrameHeader, payload: bytes) -> None:
        unpack_ov = self.isp.params.unpack_mode

        def _work() -> Tuple[np.ndarray, Optional[np.ndarray], bytes, Dict[str, Any], Optional[Tuple[int, int]]]:
            bayer, y4 = decode_wire_frame(hdr, payload, unpack_override=unpack_ov)
            bgr, tel, _ = self.isp.process(bayer, y4plane_u8=y4, return_rgb16=False)
            ok, jpg = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            jpg_b = jpg.tobytes() if ok else b""

            # Run closed-loop AE on linear Bayer (only for live demo/tcp sources)
            ae_cmd = None
            if self.source_mode in ("demo", "tcp") and self.ae.enabled:
                denom = max(1.0, 1023.0 - self.isp.params.black_level)
                lin = np.clip((bayer.astype(np.float32) - self.isp.params.black_level) / denom, 0.0, 1.0)
                ae_cmd = self.ae.step(lin, hdr.exp_lines, hdr.gain_code, hdr.vts)
            return bayer, y4, jpg_b, tel, ae_cmd

        bayer, y4, jpg_b, tel, ae_cmd = await asyncio.to_thread(_work)

        now = time.monotonic()
        self._ts_window.append((now, len(payload) + WIRE_HDR_SIZE))
        cutoff = now - 2.0
        self._ts_window = [(t, n) for (t, n) in self._ts_window if t >= cutoff]
        if len(self._ts_window) >= 2:
            span = max(0.05, self._ts_window[-1][0] - self._ts_window[0][0])
            self.rx_fps = round((len(self._ts_window) - 1) / span, 2)
            total_b = sum(n for _, n in self._ts_window[1:])
            self.rx_mbps = round((total_b * 8.0) / (span * 1_000_000.0), 2)

        self.latest_hdr = hdr
        self.latest_raw_payload = payload
        self.latest_bayer_u16 = bayer
        self.latest_y4_u8 = y4
        self.latest_jpeg = jpg_b
        self.latest_telemetry = tel
        self.frame_seq += 1

        self.sensor_state["exp_lines"] = hdr.exp_lines
        self.sensor_state["gain_code"] = hdr.gain_code
        self.sensor_state["vts"] = hdr.vts
        self.sensor_state["mode"] = MODE_NAMES.get(hdr.mode, str(hdr.mode))

        if ae_cmd is not None:
            new_exp, new_gain = ae_cmd
            fb = {"exp_lines": new_exp, "gain_code": new_gain}
            if self.source_mode == "demo":
                self.demo_src.apply_control(fb)
            elif self.source_mode == "tcp":
                self._pending_cmds.append(fb)
                self._flush_tcp_cmds()

        async with self._frame_cond:
            self._frame_cond.notify_all()

    async def _run_loop(self) -> None:
        if self.source_mode == "demo":
            await self._run_demo()
        elif self.source_mode == "file":
            await self._run_file()
        else:
            await self._run_tcp()

    async def _run_demo(self) -> None:
        self.connected = True
        self.last_error = ""
        interval = 1.0 / max(1.0, self.demo_fps)
        while not self._stop:
            t0 = time.monotonic()
            hdr, payload = await asyncio.to_thread(self.demo_src.next_frame)
            await self._process_and_publish(hdr, payload)
            dt = time.monotonic() - t0
            await asyncio.sleep(max(0.005, interval - dt))

    async def _run_file(self) -> None:
        if not self.raw_file or not Path(self.raw_file).is_file():
            self.last_error = f"Raw file not found: {self.raw_file}"
            self.connected = False
            return
        raw = Path(self.raw_file).read_bytes()
        frames: List[Tuple[RawFrameHeader, bytes]] = []
        pos = 0
        while pos + WIRE_HDR_SIZE <= len(raw):
            hdr = RawFrameHeader.unpack(raw[pos : pos + WIRE_HDR_SIZE])
            pos += WIRE_HDR_SIZE
            if pos + hdr.payload_len > len(raw):
                break
            frames.append((hdr, raw[pos : pos + hdr.payload_len]))
            pos += hdr.payload_len
        if not frames:
            self.last_error = "No valid RAW1 frames in file"
            self.connected = False
            return
        self._file_frames = frames
        self.connected = True
        self.last_error = ""
        # Run automatic RAW10 packing smoothness check on frame 0
        h0, p0 = frames[0]
        if h0.mode in (MODE_RAW10_MIPI, MODE_RAW10_LE):
            self.packing_probe = detect_raw10_packing(p0, h0.width, h0.height, h0.stride)
            if self.packing_probe.get("recommended") == "pack12_le" and self.isp.params.bayer_pattern == "RGGB":
                self.isp.params.bayer_pattern = "GRBG"
                self.isp.params.black_level = 32.0

        while not self._stop:
            hdr, payload = self._file_frames[self._file_idx % len(self._file_frames)]
            await self._process_and_publish(hdr, payload)
            if len(self._file_frames) > 1:
                self._file_idx = (self._file_idx + 1) % len(self._file_frames)
                await asyncio.sleep(0.25)
            else:
                self._reprocess_evt.clear()
                try:
                    await asyncio.wait_for(self._reprocess_evt.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass

    async def _run_tcp(self) -> None:
        while not self._stop:
            reader = writer = None
            try:
                log.info("Connecting to cam_rawcap at %s:%d ...", self.tcp_host, self.tcp_port)
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.tcp_host, self.tcp_port), timeout=4.0
                )
                self._tcp_writer = writer
                if self.auth_token:
                    writer.write(f"AUTH {self.auth_token}\n".encode("ascii"))
                    await writer.drain()
                self.connected = True
                self.last_error = ""
                self._flush_tcp_cmds()
                log.info("Connected to cam_rawcap %s:%d", self.tcp_host, self.tcp_port)

                while not self._stop:
                    hdr_bytes = await reader.readexactly(WIRE_HDR_SIZE)
                    hdr = RawFrameHeader.unpack(hdr_bytes)
                    if hdr.payload_len > 32 * 1024 * 1024:
                        raise ValueError(f"Insane payload_len: {hdr.payload_len}")
                    payload = await reader.readexactly(hdr.payload_len)
                    if self.packing_probe is None and hdr.mode in (MODE_RAW10_MIPI, MODE_RAW10_LE):
                        self.packing_probe = detect_raw10_packing(payload, hdr.width, hdr.height, hdr.stride)
                        if (
                            self.packing_probe.get("recommended") == "pack12_le"
                            and self.isp.params.bayer_pattern == "RGGB"
                        ):
                            self.isp.params.bayer_pattern = "GRBG"
                            self.isp.params.black_level = 32.0
                            log.info("Detected iPRO8500RV11AL MIS4001 silicon (pack12_le): set CFA=GRBG, black_level=32")
                    await self._process_and_publish(hdr, payload)
                    self._flush_tcp_cmds()
                    await writer.drain()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.connected = False
                self.last_error = f"{self.tcp_host}:{self.tcp_port}: {exc}"
                log.debug("TCP source disconnected: %s", exc)
            finally:
                self._tcp_writer = None
                if writer:
                    try:
                        writer.close()
                        await writer.wait_closed()
                    except Exception:
                        pass
            if not self._stop:
                await asyncio.sleep(1.0)

    def status_dict(self) -> Dict[str, Any]:
        h = self.latest_hdr
        raw_uncomp = (h.width * h.height * 10) // 8 if h else 0
        comp_ratio = round(raw_uncomp / max(1, h.payload_len), 2) if (h and h.payload_len) else 1.0
        return {
            "ok": True,
            "source_mode": self.source_mode,
            "tcp_host": self.tcp_host,
            "tcp_port": self.tcp_port,
            "raw_file": self.raw_file or "",
            "connected": self.connected,
            "error": self.last_error,
            "frame_seq": self.frame_seq,
            "rx_fps": self.rx_fps,
            "rx_mbps": self.rx_mbps,
            "frame": {
                "seq": h.seq,
                "width": h.width,
                "height": h.height,
                "stride": h.stride,
                "bit_width": h.bit_width,
                "mode": MODE_NAMES.get(h.mode, str(h.mode)),
                "payload_bytes": h.payload_len,
                "comp_ratio": comp_ratio,
                "exp_lines": h.exp_lines,
                "gain_code": h.gain_code,
                "gain_x": round(mis_gain_x1024(h.gain_code) / 1024.0, 2),
                "vts": h.vts,
                "sensor_fps": round(45000.0 / max(1, h.vts), 2),
            }
            if h
            else None,
            "packing_probe": self.packing_probe,
            "telemetry": self.latest_telemetry,
            "isp": self.isp.params.to_dict(),
            "sensor": self.sensor_state,
        }


ENGINE_KEY = web.AppKey("engine", RawDecodeEngine)


def build_app(engine: RawDecodeEngine) -> web.Application:
    app = web.Application(client_max_size=256 * 1024)
    app[ENGINE_KEY] = engine
    static_dir = HERE / "static"

    async def on_startup(_app: web.Application) -> None:
        await engine.start()

    async def on_cleanup(_app: web.Application) -> None:
        await engine.stop()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    async def handle_index(_req: web.Request) -> web.FileResponse:
        return web.FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-store"})

    async def handle_status(_req: web.Request) -> web.Response:
        return web.json_response(engine.status_dict())

    async def handle_isp_post(req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "JSON object required"}, status=400)
        engine.isp.params.update(body)
        if body.get("reset_temporal"):
            engine.isp.reset_temporal()
        engine.trigger_reprocess()
        return web.json_response({"ok": True, "isp": engine.isp.params.to_dict()})

    async def handle_sensor_post(req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "JSON object required"}, status=400)
        engine.queue_sensor_cmd(body)
        return web.json_response({"ok": True, "sensor": engine.sensor_state})

    async def handle_source_post(req: web.Request) -> web.Response:
        body = await req.json()
        mode = str(body.get("source_mode", "demo"))
        if mode not in ("demo", "tcp", "file"):
            return web.json_response({"ok": False, "error": "Invalid source_mode"}, status=400)
        await engine.switch_source(
            source_mode=mode,
            tcp_host=body.get("tcp_host"),
            tcp_port=body.get("tcp_port"),
            raw_file=body.get("raw_file"),
            auth_token=body.get("auth_token"),
        )
        return web.json_response({"ok": True, "source_mode": mode})

    async def handle_frame_jpg(_req: web.Request) -> web.Response:
        if not engine.latest_jpeg:
            return web.Response(status=503, text="No frame yet")
        return web.Response(
            body=engine.latest_jpeg,
            content_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    async def handle_frame16_png(_req: web.Request) -> web.Response:
        if engine.latest_bayer_u16 is None:
            return web.Response(status=503, text="No frame yet")
        bayer = engine.latest_bayer_u16.copy()
        y4 = engine.latest_y4_u8

        def _make_png16() -> bytes:
            _, _, rgb16 = engine.isp.process(bayer, y4plane_u8=y4, return_rgb16=True)
            assert rgb16 is not None
            bgr16 = rgb16[:, :, ::-1]
            ok, enc = cv2.imencode(".png", bgr16)
            return enc.tobytes() if ok else b""

        png_bytes = await asyncio.to_thread(_make_png16)
        return web.Response(
            body=png_bytes,
            content_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="raw_isp_16bit_{engine.frame_seq}.png"',
            },
        )

    async def handle_raw_bin(_req: web.Request) -> web.Response:
        if engine.latest_hdr is None or engine.latest_raw_payload is None:
            return web.Response(status=503, text="No raw frame yet")
        blob = engine.latest_hdr.pack() + engine.latest_raw_payload
        return web.Response(
            body=blob,
            content_type="application/octet-stream",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="sensor_raw_{engine.latest_hdr.seq}.raw"',
            },
        )

    async def handle_mjpeg(req: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "multipart/x-mixed-replace; boundary=frame",
                "Cache-Control": "no-store",
            },
        )
        await resp.prepare(req)
        last_sent = -1
        try:
            while True:
                async with engine._frame_cond:
                    if engine.frame_seq == last_sent:
                        try:
                            await asyncio.wait_for(engine._frame_cond.wait(), timeout=2.0)
                        except asyncio.TimeoutError:
                            continue
                jpg = engine.latest_jpeg
                seq = engine.frame_seq
                if not jpg or seq == last_sent:
                    continue
                last_sent = seq
                part = (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpg)).encode()
                    + b"\r\n\r\n"
                    + jpg
                    + b"\r\n"
                )
                await resp.write(part)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        return resp

    async def handle_ws_telemetry(req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=15.0)
        await ws.prepare(req)
        try:
            while not ws.closed:
                await ws.send_json(engine.status_dict())
                await asyncio.sleep(0.20)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        return ws

    app.router.add_get("/", handle_index)
    app.router.add_static("/static", static_dir, show_index=False)
    app.router.add_get("/api/status", handle_status)
    app.router.add_post("/api/isp", handle_isp_post)
    app.router.add_post("/api/sensor", handle_sensor_post)
    app.router.add_post("/api/source", handle_source_post)
    app.router.add_get("/api/frame.jpg", handle_frame_jpg)
    app.router.add_get("/api/frame16.png", handle_frame16_png)
    app.router.add_get("/api/raw.bin", handle_raw_bin)
    app.router.add_get("/api/stream.mjpeg", handle_mjpeg)
    app.router.add_get("/ws/telemetry", handle_ws_telemetry)
    return app


def main() -> None:
    p = argparse.ArgumentParser(description="Local PC Open-Source ISP Decoder Server for MIS4001 RAW Streams")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--demo", action="store_true", help="Run built-in live synthetic MIS4001 sensor demo (default)")
    src.add_argument("--source", "--cam", dest="source", help="Connect to cam_rawcap TCP stream, e.g. tcp://192.168.1.114:9000 or 192.168.1.114:9000")
    src.add_argument("--file", help="Inspect/decode a saved RAW1 probe/burst dump file")
    p.add_argument("--bind", default="127.0.0.1", help="HTTP bind address (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8090, help="HTTP web server port (default 8090)")
    p.add_argument("--auth-token", default="", help="AUTH token to send to cam_rawcap TCP stream")
    p.add_argument("--demo-fps", type=float, default=10.0, help="Synthetic demo frame rate (default 10)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    source_mode = "demo"
    tcp_host, tcp_port = "127.0.0.1", 9000
    raw_file = None
    if args.source:
        source_mode = "tcp"
        s = args.source.replace("tcp://", "")
        if ":" in s:
            tcp_host, port_s = s.rsplit(":", 1)
            tcp_port = int(port_s)
        else:
            tcp_host = s
    elif args.file:
        source_mode = "file"
        raw_file = args.file

    engine = RawDecodeEngine(
        source_mode=source_mode,
        tcp_host=tcp_host,
        tcp_port=tcp_port,
        raw_file=raw_file,
        demo_fps=args.demo_fps,
        auth_token=args.auth_token,
    )
    app = build_app(engine)
    log.info("PC RAW ISP decode server listening on http://%s:%d (source=%s)", args.bind, args.port, source_mode)
    web.run_app(app, host=args.bind, port=args.port, print=None)


if __name__ == "__main__":
    main()
