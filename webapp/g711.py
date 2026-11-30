"""ITU-T G.711 u-law (PCMU) codec, RMS dBFS meter, and test-signal helpers."""

from __future__ import annotations

import math
import struct
from typing import Sequence

ULAW_BIAS = 0x84
ULAW_CLIP = 32635
ULAW_SILENCE = 0xFF


def _decode_ulaw_byte(u: int) -> int:
    u = (~u) & 0xFF
    sign = u & 0x80
    exp = (u >> 4) & 0x07
    mant = u & 0x0F
    sample = ((mant << 3) + ULAW_BIAS) << exp
    sample -= ULAW_BIAS
    return -sample if sign else sample


def _encode_ulaw_sample(pcm: int) -> int:
    sign = 0x80 if pcm < 0 else 0
    mag = -pcm if pcm < 0 else pcm
    if mag > ULAW_CLIP:
        mag = ULAW_CLIP
    mag += ULAW_BIAS
    exp = 7
    mask = 0x4000
    while exp > 0 and (mag & mask) == 0:
        exp -= 1
        mask >>= 1
    mant = (mag >> (exp + 3)) & 0x0F
    return (~(sign | (exp << 4) | mant)) & 0xFF


ULAW_DECODE_TABLE = tuple(_decode_ulaw_byte(i) for i in range(256))


def ulaw_to_pcm16(ulaw: bytes) -> bytes:
    """Decode G.711 u-law bytes into little-endian signed 16-bit PCM."""
    tbl = ULAW_DECODE_TABLE
    return struct.pack(f"<{len(ulaw)}h", *(tbl[b] for b in ulaw))


def pcm16_to_ulaw(pcm: bytes) -> bytes:
    """Encode little-endian signed 16-bit PCM bytes into G.711 u-law."""
    n = len(pcm) // 2
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    return bytes(_encode_ulaw_sample(s) for s in samples)


def samples_to_ulaw(samples: Sequence[int]) -> bytes:
    return bytes(_encode_ulaw_sample(int(s)) for s in samples)


def ulaw_rms_dbfs(ulaw: bytes) -> float:
    """Compute exact RMS level in dBFS (-96.0 for silence) from G.711 u-law bytes."""
    if not ulaw:
        return -96.0
    tbl = ULAW_DECODE_TABLE
    acc = 0.0
    for b in ulaw:
        s = tbl[b]
        acc += s * s
    rms = math.sqrt(acc / len(ulaw))
    if rms < 1.0:
        return -96.0
    return round(20.0 * math.log10(rms / 32768.0), 1)


def generate_silence_ulaw(duration_ms: int = 20, sample_rate: int = 8000) -> bytes:
    n = max(1, (sample_rate * duration_ms) // 1000)
    return bytes([ULAW_SILENCE]) * n


def generate_chime_ulaw(sample_rate: int = 8000) -> bytes:
    """Generate a gentle two-note 0.45 s chime (C5 -> G5, -14 dBFS) in G.711 u-law."""
    notes = [(523.25, 0.20), (783.99, 0.25)]
    amp = 6500.0  # ~ -14 dBFS, pleasant & non-startling
    samples = []
    for freq, dur in notes:
        n = int(sample_rate * dur)
        for i in range(n):
            t = i / sample_rate
            env = min(1.0, i / (sample_rate * 0.015)) * math.exp(-4.5 * t)
            val = int(amp * env * math.sin(2.0 * math.pi * freq * t))
            samples.append(max(-32767, min(32767, val)))
    return samples_to_ulaw(samples)
