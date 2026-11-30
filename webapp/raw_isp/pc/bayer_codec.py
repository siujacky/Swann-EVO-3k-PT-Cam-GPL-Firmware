"""Vectorized RAW Bayer wire protocol codec (Mode A bit-exact & Mode B 4-plane).

Bit-exact counterpart to webapp/raw_isp/cam/cam_rawcap.c and bayer_pack.c.
"""

from __future__ import annotations

import os
import struct
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

WIRE_MAGIC = b"RAW1"
WIRE_HDR_SIZE = 48
WIRE_HDR_FMT = "<4sIQIIIIIIHHI"

MODE_RAW10_MIPI = 0
MODE_RAW10_LE = 1
MODE_RAW8 = 2
MODE_4PLANE_MJPEG = 3
MODE_4PLANE_H264 = 4
MODE_4PLANE_RAW8 = 5

MODE_NAMES: Dict[int, str] = {
    MODE_RAW10_MIPI: "raw10",
    MODE_RAW10_LE: "raw10_le",
    MODE_RAW8: "raw8",
    MODE_4PLANE_MJPEG: "4plane_mjpeg",
    MODE_4PLANE_H264: "4plane_h264",
    MODE_4PLANE_RAW8: "4plane_raw8",
}


@dataclass
class RawFrameHeader:
    seq: int
    pts_us: int
    width: int
    height: int
    stride: int
    bit_width: int  # 0=8b, 1=10b, 2=12b
    mode: int
    exp_lines: int
    gain_code: int
    vts: int
    payload_len: int

    @classmethod
    def unpack(cls, data: bytes) -> "RawFrameHeader":
        if len(data) < WIRE_HDR_SIZE:
            raise ValueError(f"Short RAW1 header: {len(data)} < {WIRE_HDR_SIZE}")
        magic, seq, pts, w, h, stride, bw, mode, exp, gain, vts, plen = struct.unpack(
            WIRE_HDR_FMT, data[:WIRE_HDR_SIZE]
        )
        if magic != WIRE_MAGIC:
            raise ValueError(f"Bad RAW1 magic: {magic!r}")
        return cls(
            seq=seq,
            pts_us=pts,
            width=w,
            height=h,
            stride=stride,
            bit_width=bw,
            mode=mode,
            exp_lines=exp,
            gain_code=gain,
            vts=vts,
            payload_len=plen,
        )

    def pack(self) -> bytes:
        return struct.pack(
            WIRE_HDR_FMT,
            WIRE_MAGIC,
            self.seq & 0xFFFFFFFF,
            self.pts_us & 0xFFFFFFFFFFFFFFFF,
            self.width,
            self.height,
            self.stride,
            self.bit_width,
            self.mode,
            self.exp_lines,
            self.gain_code & 0xFFFF,
            self.vts & 0xFFFF,
            self.payload_len,
        )


def build_compand_luts() -> Tuple[np.ndarray, np.ndarray]:
    """Build exact 10->8 and 8->10 sqrt companding LUTs matching bayer_pack.c."""
    x = np.arange(1024, dtype=np.float64)
    lut10to8 = np.clip(np.floor(np.sqrt(x / 1023.0) * 255.0 + 0.5), 0, 255).astype(np.uint8)
    y = np.arange(256, dtype=np.float64) / 255.0
    lut8to10 = np.clip(np.floor(y * y * 1023.0 + 0.5), 0, 1023).astype(np.uint16)
    return lut10to8, lut8to10


LUT_10TO8, LUT_8TO10 = build_compand_luts()


def pack_raw10_mipi(bayer_u16: np.ndarray, stride: Optional[int] = None) -> bytes:
    """Pack uint16[H, W] (0..1023) into MIPI CSI-2 RAW10 (5 bytes per 4 pixels)."""
    h, w = bayer_u16.shape
    if w % 4 != 0:
        raise ValueError("Width must be multiple of 4 for MIPI RAW10")
    min_stride = (w * 5) // 4
    if stride is None:
        stride = (min_stride + 15) & ~15
    v = np.clip(bayer_u16, 0, 1023).astype(np.uint16).reshape(h, w // 4, 4)
    out = np.zeros((h, stride), dtype=np.uint8)
    packed = np.empty((h, w // 4, 5), dtype=np.uint8)
    packed[:, :, 0] = (v[:, :, 0] >> 2) & 0xFF
    packed[:, :, 1] = (v[:, :, 1] >> 2) & 0xFF
    packed[:, :, 2] = (v[:, :, 2] >> 2) & 0xFF
    packed[:, :, 3] = (v[:, :, 3] >> 2) & 0xFF
    packed[:, :, 4] = (
        (v[:, :, 0] & 3)
        | ((v[:, :, 1] & 3) << 2)
        | ((v[:, :, 2] & 3) << 4)
        | ((v[:, :, 3] & 3) << 6)
    ).astype(np.uint8)
    out[:, :min_stride] = packed.reshape(h, min_stride)
    return out.tobytes()


def unpack_raw10_mipi(payload: bytes, width: int, height: int, stride: int) -> np.ndarray:
    """Unpack MIPI CSI-2 packed RAW10 into uint16[height, width] (0..1023)."""
    min_bytes = (width * 5) // 4
    buf = np.frombuffer(payload, dtype=np.uint8, count=stride * height).reshape(height, stride)
    g = buf[:, :min_bytes].reshape(height, width // 4, 5).astype(np.uint16)
    lsbs = g[:, :, 4]
    out = np.empty((height, width // 4, 4), dtype=np.uint16)
    out[:, :, 0] = (g[:, :, 0] << 2) | (lsbs & 3)
    out[:, :, 1] = (g[:, :, 1] << 2) | ((lsbs >> 2) & 3)
    out[:, :, 2] = (g[:, :, 2] << 2) | ((lsbs >> 4) & 3)
    out[:, :, 3] = (g[:, :, 3] << 2) | ((lsbs >> 6) & 3)
    return out.reshape(height, width)


def unpack_raw10_le(payload: bytes, width: int, height: int, stride: int) -> np.ndarray:
    """Unpack little-endian bit-packed RAW10 (40 bits -> 4 x 10-bit) into uint16[H, W]."""
    min_bytes = (width * 5) // 4
    buf = np.frombuffer(payload, dtype=np.uint8, count=stride * height).reshape(height, stride)
    g = buf[:, :min_bytes].reshape(height, width // 4, 5).astype(np.uint64)
    w40 = g[:, :, 0] | (g[:, :, 1] << 8) | (g[:, :, 2] << 16) | (g[:, :, 3] << 24) | (g[:, :, 4] << 32)
    out = np.empty((height, width // 4, 4), dtype=np.uint16)
    out[:, :, 0] = (w40 & 0x3FF).astype(np.uint16)
    out[:, :, 1] = ((w40 >> 10) & 0x3FF).astype(np.uint16)
    out[:, :, 2] = ((w40 >> 20) & 0x3FF).astype(np.uint16)
    out[:, :, 3] = ((w40 >> 30) & 0x3FF).astype(np.uint16)
    return out.reshape(height, width)


def unpack_raw10_pack12_le(payload: bytes, width: int, height: int, stride: int) -> np.ndarray:
    """Unpack iPRO8500RV11AL VICAP offline RAW10: 12-bit LE packed (3 B = 2 px), 10-bit left-aligned (>> 2)."""
    min_bytes = (width * 3) // 2
    buf = np.frombuffer(payload, dtype=np.uint8, count=stride * height).reshape(height, stride)
    g = buf[:, :min_bytes].reshape(height, width // 2, 3).astype(np.uint16)
    out = np.empty((height, width), dtype=np.uint16)
    out[:, 0::2] = (g[:, :, 0] | ((g[:, :, 1] & 0x0F) << 8)) >> 2
    out[:, 1::2] = ((g[:, :, 1] >> 4) | (g[:, :, 2] << 4)) >> 2
    return out


def unpack_raw8(payload: bytes, width: int, height: int, stride: int) -> np.ndarray:
    """Unpack RAW8 (1 B/px) into uint16[H, W] scaled to 10-bit (0..1020) for unified ISP."""
    buf = np.frombuffer(payload, dtype=np.uint8, count=stride * height).reshape(height, stride)
    return (buf[:, :width].astype(np.uint16) << 2)


def pack_4plane_companded(bayer_u16: np.ndarray) -> np.ndarray:
    """Pack uint16[H, W] (0..1023) into 4-quadrant companded uint8[H, W] (Mode B)."""
    h, w = bayer_u16.shape
    hw, hh = w // 2, h // 2
    q = LUT_10TO8[np.clip(bayer_u16, 0, 1023)]
    out = np.empty((h, w), dtype=np.uint8)
    out[:hh, :hw] = q[0::2, 0::2]
    out[:hh, hw:] = q[0::2, 1::2]
    out[hh:, :hw] = q[1::2, 0::2]
    out[hh:, hw:] = q[1::2, 1::2]
    return out


def unpack_4plane_companded(y_u8: np.ndarray) -> np.ndarray:
    """Re-interleave 4-quadrant companded uint8[H, W] back into linear 10-bit uint16[H, W]."""
    h, w = y_u8.shape
    hw, hh = w // 2, h // 2
    lin = LUT_8TO10[y_u8]
    out = np.empty((h, w), dtype=np.uint16)
    out[0::2, 0::2] = lin[:hh, :hw]
    out[0::2, 1::2] = lin[:hh, hw:]
    out[1::2, 0::2] = lin[hh:, :hw]
    out[1::2, 1::2] = lin[hh:, hw:]
    return out


def decode_mode_b_mjpeg(payload: bytes, width: int, height: int) -> Tuple[np.ndarray, np.ndarray]:
    """Decode Mode B 4-plane grayscale JPEG -> (bayer_u16, y4plane_u8)."""
    arr = np.frombuffer(payload, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError("cv2.imdecode failed on Mode B MJPEG payload")
    if img.shape[0] != height or img.shape[1] != width:
        img = img[:height, :width]
    return unpack_4plane_companded(img), img


def decode_mode_b_h264_frame(payload: bytes, width: int, height: int) -> Tuple[np.ndarray, np.ndarray]:
    """Decode one Mode B 4-plane H.264 Annex-B IDR/frame via OpenCV FFmpeg -> (bayer_u16, y4plane_u8)."""
    fd, tmp = tempfile.mkstemp(suffix=".h264")
    try:
        os.write(fd, payload)
        os.close(fd)
        cap = cv2.VideoCapture(tmp, cv2.CAP_FFMPEG)
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            raise ValueError("cv2 failed to decode Mode B H.264 frame")
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        gray = gray[:height, :width]
        return unpack_4plane_companded(gray), gray
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def decode_wire_frame(
    hdr: RawFrameHeader,
    payload: bytes,
    unpack_override: str = "auto",
) -> Tuple[np.ndarray, Optional[np.ndarray]]:
    """Decode any RAW1 wire frame (Mode A or Mode B) -> (linear 10-bit uint16[H,W] Bayer, optional 4-plane Y8)."""
    if hdr.mode == MODE_RAW10_MIPI:
        if unpack_override == "le":
            return unpack_raw10_le(payload, hdr.width, hdr.height, hdr.stride), None
        if unpack_override == "pack12_le" or (
            unpack_override == "auto" and hdr.stride >= (hdr.width * 3) // 2
        ):
            return unpack_raw10_pack12_le(payload, hdr.width, hdr.height, hdr.stride), None
        return unpack_raw10_mipi(payload, hdr.width, hdr.height, hdr.stride), None
    if hdr.mode == MODE_RAW10_LE:
        if unpack_override == "mipi":
            return unpack_raw10_mipi(payload, hdr.width, hdr.height, hdr.stride), None
        return unpack_raw10_le(payload, hdr.width, hdr.height, hdr.stride), None
    if hdr.mode == MODE_RAW8:
        return unpack_raw8(payload, hdr.width, hdr.height, hdr.stride), None
    if hdr.mode == MODE_4PLANE_RAW8:
        buf = np.frombuffer(payload, dtype=np.uint8, count=hdr.stride * hdr.height).reshape(
            hdr.height, hdr.stride
        )
        y8 = buf[:, : hdr.width]
        return unpack_4plane_companded(y8), y8
    if hdr.mode == MODE_4PLANE_MJPEG:
        return decode_mode_b_mjpeg(payload, hdr.width, hdr.height)
    if hdr.mode == MODE_4PLANE_H264:
        return decode_mode_b_h264_frame(payload, hdr.width, hdr.height)
    raise ValueError(f"Unsupported RAW1 wire mode: {hdr.mode}")


def detect_raw10_packing(payload: bytes, width: int, height: int, stride: int) -> Dict[str, float]:
    """Compare MIPI CSI-2 vs LE bit-packed smoothness on same-phase horizontal neighbors.

    The correct packing produces dramatically lower horizontal gradient on same-color Bayer
    neighbors (dx=2) than the wrong packing, making first-boot hardware probe identification instant.
    """
    m = unpack_raw10_mipi(payload, width, height, stride).astype(np.float32)
    le = unpack_raw10_le(payload, width, height, stride).astype(np.float32)
    grad_mipi = float(np.mean(np.abs(m[:, 2:] - m[:, :-2])))
    grad_le = float(np.mean(np.abs(le[:, 2:] - le[:, :-2])))
    res: Dict[str, Any] = {
        "grad_mipi": round(grad_mipi, 2),
        "grad_le": round(grad_le, 2),
        "recommended": "mipi" if grad_mipi <= grad_le else "le",
    }
    if stride >= (width * 3) // 2:
        p12 = unpack_raw10_pack12_le(payload, width, height, stride).astype(np.float32)
        grad_p12 = float(np.mean(np.abs(p12[:, 2:] - p12[:, :-2])))
        res["grad_pack12_le"] = round(grad_p12, 2)
        if grad_p12 < min(grad_mipi, grad_le):
            res["recommended"] = "pack12_le"
    return res
