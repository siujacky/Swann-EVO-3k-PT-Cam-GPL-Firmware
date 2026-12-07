#!/usr/bin/env python3
"""Generate 8 kHz mono ITU-T G.711 mu-law (.ulaw) voice prompts for cctv-speak.

Uses built-in Windows SAPI (System.Speech.Synthesis) to synthesize crisp spoken
English prompts, resamples to 8 kHz mono, trims leading/trailing silence,
normalizes loudness to match stock Swann prompts (peak ~20000), and encodes
to compact 8 kHz G.711 mu-law (8 KB/sec).
"""

from __future__ import annotations

import math
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "voice"

PROMPTS = [
    ("setup_mode.ulaw", "Setup mode."),
    ("looking_qr.ulaw", "Looking for Q R code."),
    ("connected.ulaw", "Connected. Setup success."),
    ("ip_is.ulaw", "I P address is."),
    ("dot.ulaw", "dot."),
    ("d0.ulaw", "zero."),
    ("d1.ulaw", "one."),
    ("d2.ulaw", "two."),
    ("d3.ulaw", "three."),
    ("d4.ulaw", "four."),
    ("d5.ulaw", "five."),
    ("d6.ulaw", "six."),
    ("d7.ulaw", "seven."),
    ("d8.ulaw", "eight."),
    ("d9.ulaw", "nine."),
]


def ulaw_encode(sample: int) -> int:
    bias = 0x84
    clip = 32635
    sign = 0x80 if sample < 0 else 0
    s = -sample if sample < 0 else sample
    if s > clip:
        s = clip
    s += bias
    exp = 7
    mask = 0x4000
    while (s & mask) == 0 and exp > 0:
        exp -= 1
        mask >>= 1
    mant = (s >> (exp + 3)) & 0x0F
    return (~(sign | (exp << 4) | mant)) & 0xFF


def synth_wav_windows(text: str, wav_path: Path) -> None:
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 0; $s.Volume = 100; "
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo("
        "8000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
        "[System.Speech.AudioFormat.AudioChannel]::Mono); "
        f"$s.SetOutputToWaveFile('{wav_path}', $fmt); "
        f"$s.Speak('{text}'); "
        "$s.Dispose();"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def wav_to_ulaw(wav_path: Path, out_path: Path) -> None:
    with wave.open(str(wav_path), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getframerate() == 8000, (
            f"Unexpected WAV format: ch={w.getnchannels()} sw={w.getsampwidth()} sr={w.getframerate()}"
        )
        raw = w.readframes(w.getnframes())
    samples = list(struct.unpack(f"<{len(raw) // 2}h", raw))

    # Trim silence while leaving 60 ms lead-in and 120 ms tail for clean speaker playback
    thresh = 250
    first = next((i for i, v in enumerate(samples) if abs(v) > thresh), 0)
    last = len(samples) - 1 - next((i for i, v in enumerate(reversed(samples)) if abs(v) > thresh), 0)
    first = max(0, first - 480)
    last = min(len(samples), last + 960)
    samples = samples[first:last]

    # Normalize peak to 22000 (loud & crisp like stock ready4pairing.pcm without clipping)
    peak = max((abs(v) for v in samples), default=1)
    gain = 22000.0 / max(peak, 1)
    norm = [max(-32000, min(32000, int(round(v * gain)))) for v in samples]

    # Pad to multiple of 160 samples (20 ms AO frame size)
    rem = len(norm) % 160
    if rem:
        norm.extend([0] * (160 - rem))

    ulaw = bytes(ulaw_encode(v) for v in norm)
    out_path.write_bytes(ulaw)
    rms = math.sqrt(sum(v * v for v in norm) / max(len(norm), 1))
    print(f"  {out_path.name:18s} {len(ulaw):6d} B  ({len(norm) / 8000:.2f} s @ 8 kHz, peak={max(abs(v) for v in norm)}, rms={rms:.0f})")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        for fname, text in PROMPTS:
            wp = Path(td) / (fname + ".wav")
            synth_wav_windows(text, wp)
            wav_to_ulaw(wp, OUT_DIR / fname)


if __name__ == "__main__":
    main()
