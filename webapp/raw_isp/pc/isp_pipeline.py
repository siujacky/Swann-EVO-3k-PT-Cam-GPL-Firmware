"""Modular Open-Source PC ISP + Closed-Loop MIS4001 Auto-Exposure Engine.

Replaces the camera's closed-source on-chip ISP with a transparent, tunable,
hardware-independent linear Bayer -> sRGB pipeline in NumPy + OpenCV.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

# OpenCV Bayer -> BGR conversion codes (note OpenCV's inverted naming convention:
# COLOR_BAYER_BG2BGR expects RGGB top-left! Verify carefully on synthetic ColorChecker!)
# In OpenCV:
#   Pattern RGGB -> top-left 2x2 is [R, G; G, B] -> OpenCV names by 2nd row/col [B, G] => COLOR_BAYER_BG2BGR
#   Pattern BGGR -> top-left 2x2 is [B, G; G, R] -> COLOR_BAYER_RG2BGR
#   Pattern GRBG -> top-left 2x2 is [G, R; B, G] -> COLOR_BAYER_GB2BGR
#   Pattern GBRG -> top-left 2x2 is [G, B; R, G] -> COLOR_BAYER_GR2BGR
_DEMOSAIC_CODES = {
    "ea": {
        "RGGB": cv2.COLOR_BAYER_BG2BGR_EA,
        "BGGR": cv2.COLOR_BAYER_RG2BGR_EA,
        "GRBG": cv2.COLOR_BAYER_GB2BGR_EA,
        "GBRG": cv2.COLOR_BAYER_GR2BGR_EA,
    },
    "bilinear": {
        "RGGB": cv2.COLOR_BAYER_BG2BGR,
        "BGGR": cv2.COLOR_BAYER_RG2BGR,
        "GRBG": cv2.COLOR_BAYER_GB2BGR,
        "GBRG": cv2.COLOR_BAYER_GR2BGR,
    },
    "vng": {
        "RGGB": cv2.COLOR_BAYER_BG2BGR_VNG,
        "BGGR": cv2.COLOR_BAYER_RG2BGR_VNG,
        "GRBG": cv2.COLOR_BAYER_GB2BGR_VNG,
        "GBRG": cv2.COLOR_BAYER_GR2BGR_VNG,
    },
}

# Bayer site slices for (R, Gr, Gb, B) given CFA pattern
_CFA_SLICES = {
    "RGGB": ((0, 0), (0, 1), (1, 0), (1, 1)),
    "GRBG": ((0, 1), (0, 0), (1, 1), (1, 0)),
    "GBRG": ((1, 0), (0, 0), (1, 1), (0, 1)),
    "BGGR": ((1, 1), (0, 1), (1, 0), (0, 0)),
}

# 3x3 linear RGB Color Correction Matrices (rows sum to 1.0 so neutral grays stay exact!)
CCM_PRESETS: Dict[str, np.ndarray] = {
    "identity": np.array(
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32
    ),
    "neutral": np.array(
        [[1.28, -0.22, -0.06], [-0.12, 1.24, -0.12], [-0.04, -0.26, 1.30]], dtype=np.float32
    ),
    "daylight": np.array(
        [[1.42, -0.34, -0.08], [-0.14, 1.28, -0.14], [-0.02, -0.32, 1.34]], dtype=np.float32
    ),
    "tungsten": np.array(
        [[1.32, -0.24, -0.08], [-0.10, 1.22, -0.12], [-0.06, -0.28, 1.34]], dtype=np.float32
    ),
    "vivid": np.array(
        [[1.55, -0.45, -0.10], [-0.18, 1.38, -0.20], [-0.05, -0.40, 1.45]], dtype=np.float32
    ),
}


def mis_gain_x1024(code: int) -> int:
    """Exact MIS4001 analog gain curve (1024 = 1.0x), matching sensor_i2c.c."""
    code = max(0, min(127, int(code)))
    e = code >> 5
    return (1024 << e) + ((code & 31) << (5 + e))


def mis_gain_code(gain_x1024: float) -> int:
    if gain_x1024 >= mis_gain_x1024(127):
        return 127
    best = 0
    for c in range(128):
        if mis_gain_x1024(c) <= gain_x1024:
            best = c
    return best


@dataclass
class IspParams:
    bayer_pattern: str = "RGGB"
    unpack_mode: str = "auto"         # auto | mipi | le
    black_level: float = 64.0         # 10-bit pedestal (0..200)
    hot_pixel_fix: bool = False
    awb_mode: str = "gray_world"      # gray_world | percentile | manual | off
    wb_r: float = 1.0
    wb_g: float = 1.0
    wb_b: float = 1.0
    demosaic: str = "ea"              # ea | bilinear | vng
    ccm_preset: str = "neutral"       # identity | neutral | daylight | tungsten | vivid
    denoise_strength: float = 0.0     # 0.0..1.0 spatial bilateral
    temporal_alpha: float = 0.0       # 0.0..0.85 motion-adaptive temporal denoise
    exposure_ev: float = 0.0          # -3.0..+3.0 digital EV trim
    tonemap: str = "filmic"           # filmic | reinhard | linear
    gamma: float = 2.2                # 1.0..3.0
    sharpen: float = 0.2              # 0.0..1.5
    view_stage: str = "final"         # final | raw_bayer | 4plane | pre_awb | split_compare

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def update(self, patch: Dict[str, Any]) -> None:
        if "bayer_pattern" in patch and patch["bayer_pattern"] in _CFA_SLICES:
            self.bayer_pattern = str(patch["bayer_pattern"])
        if "unpack_mode" in patch and patch["unpack_mode"] in ("auto", "mipi", "le"):
            self.unpack_mode = str(patch["unpack_mode"])
        if "black_level" in patch:
            self.black_level = float(max(0.0, min(256.0, float(patch["black_level"]))))
        if "hot_pixel_fix" in patch:
            self.hot_pixel_fix = bool(patch["hot_pixel_fix"])
        if "awb_mode" in patch and patch["awb_mode"] in ("gray_world", "percentile", "manual", "off"):
            self.awb_mode = str(patch["awb_mode"])
        for k in ("wb_r", "wb_g", "wb_b"):
            if k in patch:
                setattr(self, k, float(max(0.2, min(4.0, float(patch[k])))))
        if "demosaic" in patch and patch["demosaic"] in _DEMOSAIC_CODES:
            self.demosaic = str(patch["demosaic"])
        if "ccm_preset" in patch and patch["ccm_preset"] in CCM_PRESETS:
            self.ccm_preset = str(patch["ccm_preset"])
        if "denoise_strength" in patch:
            self.denoise_strength = float(max(0.0, min(1.0, float(patch["denoise_strength"]))))
        if "temporal_alpha" in patch:
            self.temporal_alpha = float(max(0.0, min(0.85, float(patch["temporal_alpha"]))))
        if "exposure_ev" in patch:
            self.exposure_ev = float(max(-3.0, min(3.0, float(patch["exposure_ev"]))))
        if "tonemap" in patch and patch["tonemap"] in ("filmic", "reinhard", "linear"):
            self.tonemap = str(patch["tonemap"])
        if "gamma" in patch:
            self.gamma = float(max(1.0, min(3.2, float(patch["gamma"]))))
        if "sharpen" in patch:
            self.sharpen = float(max(0.0, min(1.5, float(patch["sharpen"]))))
        if "view_stage" in patch and patch["view_stage"] in (
            "final",
            "raw_bayer",
            "4plane",
            "pre_awb",
            "split_compare",
        ):
            self.view_stage = str(patch["view_stage"])


class ClosedLoopAE:
    """Closed-loop Auto-Exposure & Gain controller driving MIS4001 over I2C."""

    def __init__(
        self,
        enabled: bool = True,
        target_luma: float = 0.24,  # linear Bayer target (0.24 linear ~= 0.52 sRGB mid-gray!)
        vts: int = 2250,
        mains_hz: int = 60,
        max_gain_code: int = 96,
    ) -> None:
        self.enabled = enabled
        self.target_luma = target_luma
        self.vts = vts
        self.mains_hz = mains_hz
        self.max_gain_code = max_gain_code
        self.exp_lines = 1000
        self.gain_code = 1
        self.cooldown_frames = 0  # respect 2-frame MIS4001 pipeline latency

    def step(self, lin_bayer: np.ndarray, cur_exp: int, cur_gain: int, cur_vts: int) -> Optional[Tuple[int, int]]:
        """Compute next (exp_lines, gain_code) from normalized linear Bayer [0..1]."""
        if not self.enabled:
            return None
        self.vts = max(1800, cur_vts)
        max_lines = max(10, self.vts - 4)

        if self.cooldown_frames > 0:
            self.cooldown_frames -= 1
            return None

        # Center-weighted luminance directly on linear Bayer (2x weight in middle 50%)
        h, w = lin_bayer.shape
        cy0, cy1 = h // 4, (h * 3) // 4
        cx0, cx1 = w // 4, (w * 3) // 4
        full_mean = float(np.mean(lin_bayer))
        center_mean = float(np.mean(lin_bayer[cy0:cy1, cx0:cx1]))
        meas = max(1e-4, (full_mean + 2.0 * center_mean) / 3.0)
        clip_frac = float(np.mean(lin_bayer >= 0.985))

        # Highlight protection if > 6% of pixels saturate
        eff_target = self.target_luma * (0.72 if clip_frac > 0.06 else 1.0)
        ratio = eff_target / meas
        if 0.90 <= ratio <= 1.11:
            return None  # inside deadband

        # Smooth damped step (0.65 exponent avoids overshoot)
        step_mult = float(np.clip(ratio ** 0.65, 0.35, 2.8))
        cur_ev = max(1.0, float(cur_exp)) * (mis_gain_x1024(cur_gain) / 1024.0)
        new_ev = cur_ev * step_mult

        # Prefer extending exposure lines first (lower noise!), then raise analog gain
        if new_ev <= float(max_lines):
            new_lines = int(round(max(4.0, new_ev)))
            new_gain_code = 0
        else:
            new_lines = max_lines
            want_gain = (new_ev / float(max_lines)) * 1024.0
            new_gain_code = min(self.max_gain_code, mis_gain_code(want_gain))

        if new_lines == cur_exp and new_gain_code == cur_gain:
            return None

        self.exp_lines = new_lines
        self.gain_code = new_gain_code
        self.cooldown_frames = 2  # wait 2 frames for MIS4001 latch to reflect in sensor output
        return new_lines, new_gain_code


class OpenIspProcessor:
    """Runs the complete modular PC-side ISP on 10-bit linear Bayer frames."""

    def __init__(self, params: Optional[IspParams] = None) -> None:
        self.params = params or IspParams()
        self._awb_smooth = np.array([1.0, 1.0, 1.0], dtype=np.float32)
        self._temporal_buf: Optional[np.ndarray] = None

    def reset_temporal(self) -> None:
        self._temporal_buf = None

    def _compute_awb(self, lin: np.ndarray, pat: str) -> Tuple[float, float, float]:
        p = self.params
        if p.awb_mode == "off":
            return 1.0, 1.0, 1.0
        if p.awb_mode == "manual":
            return p.wb_r, p.wb_g, p.wb_b

        (ry, rx), (g1y, g1x), (g2y, g2x), (by, bx) = _CFA_SLICES[pat]
        r_ch = lin[ry::2, rx::2]
        g_ch = 0.5 * (lin[g1y::2, g1x::2] + lin[g2y::2, g2x::2])
        b_ch = lin[by::2, bx::2]

        # Exclude saturated highlights and dead blacks from AWB estimation
        valid = (r_ch > 0.01) & (g_ch > 0.01) & (b_ch > 0.01) & (r_ch < 0.95) & (g_ch < 0.95) & (b_ch < 0.95)
        if np.count_nonzero(valid) < 64:
            return float(self._awb_smooth[0]), float(self._awb_smooth[1]), float(self._awb_smooth[2])

        if p.awb_mode == "percentile":
            rm = float(np.percentile(r_ch[valid], 92))
            gm = float(np.percentile(g_ch[valid], 92))
            bm = float(np.percentile(b_ch[valid], 92))
        else:  # gray_world
            rm = float(np.mean(r_ch[valid]))
            gm = float(np.mean(g_ch[valid]))
            bm = float(np.mean(b_ch[valid]))

        gr = float(np.clip(gm / max(rm, 1e-4), 0.35, 3.5))
        gb = float(np.clip(gm / max(bm, 1e-4), 0.35, 3.5))
        target = np.array([gr, 1.0, gb], dtype=np.float32)
        self._awb_smooth = 0.7 * self._awb_smooth + 0.3 * target
        return float(self._awb_smooth[0]), 1.0, float(self._awb_smooth[2])

    @staticmethod
    def _hot_pixel_fix(lin: np.ndarray) -> np.ndarray:
        """Simple same-channel 3x3 outlier suppression for dead/hot sensor pixels."""
        out = lin.copy()
        for sy in (0, 1):
            for sx in (0, 1):
                sub = out[sy::2, sx::2]
                med = cv2.medianBlur(sub, 3)
                diff = np.abs(sub - med)
                mask = diff > 0.18
                if np.any(mask):
                    sub[mask] = med[mask]
        return out

    @staticmethod
    def _tonemap(rgb: np.ndarray, mode: str) -> np.ndarray:
        if mode == "reinhard":
            return rgb / (1.0 + rgb)
        if mode == "filmic":
            # ACES-inspired filmic curve preserving midtones & smooth highlight roll-off
            a, b, c, d, e = 2.51, 0.03, 2.43, 0.59, 0.14
            return np.clip((rgb * (a * rgb + b)) / (rgb * (c * rgb + d) + e), 0.0, 1.0)
        return np.clip(rgb, 0.0, 1.0)

    def process(
        self,
        bayer_u16: np.ndarray,
        y4plane_u8: Optional[np.ndarray] = None,
        return_rgb16: bool = False,
    ) -> Tuple[np.ndarray, Dict[str, Any], Optional[np.ndarray]]:
        """Process 10-bit linear Bayer -> (bgr_u8, telemetry_dict, optional rgb_u16)."""
        t0 = time.perf_counter()
        p = self.params
        pat = p.bayer_pattern

        # 1. Black-level subtraction & normalize to linear [0..1]
        denom = max(1.0, 1023.0 - p.black_level)
        lin = np.clip((bayer_u16.astype(np.float32) - p.black_level) / denom, 0.0, 1.0)

        # Measure raw linear stats before WB/demosaic (used by closed-loop AE + telemetry)
        (ry, rx), (g1y, g1x), (g2y, g2x), (by, bx) = _CFA_SLICES[pat]
        raw_r = float(np.mean(lin[ry::2, rx::2]))
        raw_g = float(0.5 * (np.mean(lin[g1y::2, g1x::2]) + np.mean(lin[g2y::2, g2x::2])))
        raw_b = float(np.mean(lin[by::2, bx::2]))
        clip_pct = float(np.mean(bayer_u16 >= 1018)) * 100.0

        if p.hot_pixel_fix:
            lin = self._hot_pixel_fix(lin)

        # Quick diagnostic views
        if p.view_stage == "raw_bayer":
            vis = np.clip(np.power(lin, 1.0 / p.gamma) * 255.0, 0, 255).astype(np.uint8)
            bgr = cv2.cvtColor(vis, cv2.COLOR_GRAY2BGR)
            return bgr, self._telemetry(t0, bgr, raw_r, raw_g, raw_b, clip_pct, (1.0, 1.0, 1.0)), None

        if p.view_stage == "4plane" and y4plane_u8 is not None:
            bgr = cv2.cvtColor(y4plane_u8, cv2.COLOR_GRAY2BGR)
            return bgr, self._telemetry(t0, bgr, raw_r, raw_g, raw_b, clip_pct, (1.0, 1.0, 1.0)), None

        # 2. Linear-domain White Balance (BEFORE demosaicing to avoid color fringes!)
        wb_r, wb_g, wb_b = self._compute_awb(lin, pat)
        wb_lin = lin.copy()
        if p.view_stage != "pre_awb":
            wb_lin[ry::2, rx::2] *= wb_r
            wb_lin[g1y::2, g1x::2] *= wb_g
            wb_lin[g2y::2, g2x::2] *= wb_g
            wb_lin[by::2, bx::2] *= wb_b
        if p.exposure_ev != 0.0:
            wb_lin *= float(2.0 ** p.exposure_ev)
        wb_lin = np.clip(wb_lin, 0.0, 1.0)

        # 3. Demosaic (16-bit for EA/bilinear; 8-bit required by OpenCV VNG)
        code = _DEMOSAIC_CODES[p.demosaic][pat]
        if p.demosaic == "vng":
            b8 = np.clip(wb_lin * 255.0 + 0.5, 0, 255).astype(np.uint8)
            bgr_lin = cv2.cvtColor(b8, code).astype(np.float32) / 255.0
        else:
            b16 = np.clip(wb_lin * 65535.0 + 0.5, 0, 65535).astype(np.uint16)
            bgr_lin = cv2.cvtColor(b16, code).astype(np.float32) / 65535.0

        # 4. Color Correction Matrix (in linear RGB)
        rgb_lin = bgr_lin[:, :, ::-1]
        if p.ccm_preset != "identity" and p.view_stage != "pre_awb":
            ccm = CCM_PRESETS[p.ccm_preset]
            rgb_lin = np.clip(rgb_lin @ ccm.T, 0.0, 1.5)

        # 5. Motion-adaptive temporal denoising (linear domain -> clean shadows!)
        if p.temporal_alpha > 0.01:
            if self._temporal_buf is None or self._temporal_buf.shape != rgb_lin.shape:
                self._temporal_buf = rgb_lin.copy()
            else:
                diff = np.mean(np.abs(rgb_lin - self._temporal_buf), axis=2, keepdims=True)
                # Suppress ghosting where pixels moved > 6%
                motion_mask = np.clip(1.0 - diff / 0.06, 0.0, 1.0)
                a = p.temporal_alpha * motion_mask
                self._temporal_buf = (1.0 - a) * rgb_lin + a * self._temporal_buf
                rgb_lin = self._temporal_buf

        # 6. Tone mapping & sRGB Gamma
        rgb_tm = self._tonemap(np.clip(rgb_lin, 0.0, 4.0), p.tonemap)
        rgb_gamma = np.power(np.clip(rgb_tm, 0.0, 1.0), 1.0 / p.gamma)

        rgb16: Optional[np.ndarray] = None
        if return_rgb16:
            rgb16 = np.clip(rgb_gamma * 65535.0 + 0.5, 0, 65535).astype(np.uint16)

        bgr = np.clip(rgb_gamma[:, :, ::-1] * 255.0 + 0.5, 0, 255).astype(np.uint8)

        # 7. Spatial bilateral denoise (optional)
        if p.denoise_strength > 0.02:
            sigma = 12.0 + 60.0 * p.denoise_strength
            bgr = cv2.bilateralFilter(bgr, 5, sigma, sigma * 0.6)

        # 8. Unsharp mask sharpening (optional)
        if p.sharpen > 0.02:
            blur = cv2.GaussianBlur(bgr, (0, 0), 1.2)
            bgr = cv2.addWeighted(bgr, 1.0 + p.sharpen * 0.8, blur, -p.sharpen * 0.8, 0)

        if p.view_stage == "split_compare":
            # Left half: raw sensor Bayer (gamma'd); Right half: full PC ISP output
            raw_vis = np.clip(np.power(lin, 1.0 / p.gamma) * 255.0, 0, 255).astype(np.uint8)
            raw_bgr = cv2.cvtColor(raw_vis, cv2.COLOR_GRAY2BGR)
            mid = bgr.shape[1] // 2
            bgr[:, :mid] = raw_bgr[:, :mid]
            bgr[:, mid - 1 : mid + 1] = (40, 210, 255)

        return bgr, self._telemetry(t0, bgr, raw_r, raw_g, raw_b, clip_pct, (wb_r, wb_g, wb_b)), rgb16

    @staticmethod
    def _telemetry(
        t0: float,
        bgr: np.ndarray,
        raw_r: float,
        raw_g: float,
        raw_b: float,
        clip_pct: float,
        wb: Tuple[float, float, float],
    ) -> Dict[str, Any]:
        ms = (time.perf_counter() - t0) * 1000.0
        # 64-bin RGB histograms for live UI canvas
        bins = 64
        hb = cv2.calcHist([bgr], [0], None, [bins], [0, 256]).flatten()
        hg = cv2.calcHist([bgr], [1], None, [bins], [0, 256]).flatten()
        hr = cv2.calcHist([bgr], [2], None, [bins], [0, 256]).flatten()
        norm = max(1.0, float(bgr.shape[0] * bgr.shape[1]) / 12.0)
        return {
            "isp_ms": round(ms, 2),
            "raw_means": {"r": round(raw_r, 4), "g": round(raw_g, 4), "b": round(raw_b, 4)},
            "raw_luma": round((raw_r + 2.0 * raw_g + raw_b) / 4.0, 4),
            "clip_pct": round(clip_pct, 2),
            "wb_gains": {"r": round(wb[0], 3), "g": round(wb[1], 3), "b": round(wb[2], 3)},
            "hist": {
                "r": [int(min(100, v / norm * 100)) for v in hr],
                "g": [int(min(100, v / norm * 100)) for v in hg],
                "b": [int(min(100, v / norm * 100)) for v in hb],
            },
        }
