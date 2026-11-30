#!/usr/bin/env python3
"""Siren test: /mnt/data/siren_sw.pcm (ours) has the stock file's format and level.

usage: python3 -I siren_test.py <ours.pcm> <stock siren_sw.pcm> <make_siren.py>
The stock format (raw s16le mono, 8000 Hz; see INTEGRATION.md for how it was determined): checks
length (= stock), level (RMS within 1 dB of stock, peak not above stock, no clipping, no DC),
structure (tone segments 500..2000 Hz rising in every cycle, exact silence between) and that
make_siren.py regenerates the same bytes. Broken variants (louder, 16 kHz pitch, cut short, 8-bit
u-law-like noise) must fail the same checks. Python standard library only."""
import hashlib
import math
import os
import struct
import subprocess
import sys
import tempfile

RATE = 8000


def samples(raw):
    return struct.unpack("<%dh" % (len(raw) // 2), raw[: len(raw) // 2 * 2])


def rms(x):
    return math.sqrt(sum(v * v for v in x) / len(x))


def zc_freq(x):
    """zero-crossing frequency of a segment (Hz at 8 kHz)"""
    n = sum(1 for a, b in zip(x, x[1:]) if (a < 0) != (b < 0))
    return n * RATE / (2 * len(x))


def segments(x):
    """[(start, end)] of non-silent runs (silence = 400+ zero samples)"""
    out, i, n = [], 0, len(x)
    while i < n:
        if x[i] == 0:
            i += 1
            continue
        j = i
        zeros = 0
        while j < n and zeros < 400:
            zeros = zeros + 1 if x[j] == 0 else 0
            j += 1
        out.append((i, j - zeros))
        i = j
    return out


def checks(raw, stock):
    """-> list of (ok, text)"""
    res = []
    x, s = samples(raw), samples(stock)
    res.append((len(raw) == len(stock) and len(raw) % 2 == 0,
                f"length {len(raw)} bytes = stock {len(stock)} (s16le, {len(x) / RATE:.2f} s at 8 kHz)"))
    if not x:
        return res
    r, rs = rms(x), rms(s)
    db = 20 * math.log10(r / rs) if r else -99
    res.append((abs(db) <= 1.0, f"RMS {r:.0f} vs stock {rs:.0f} ({db:+.2f} dB, limit +-1 dB)"))
    pk, pks = max(abs(v) for v in x), max(abs(v) for v in s)
    res.append((pk <= pks and pk < 32767, f"peak {pk} <= stock peak {pks}, no clipping"))
    mean = sum(x) / len(x)
    res.append((abs(mean) < 50, f"DC offset {mean:.1f}"))
    seg = segments(x)
    long_ = [(a, b) for a, b in seg if b - a >= RATE * 2 // 5]
    res.append((len(long_) >= 8, f"{len(long_)} tone segments of 0.4 s or more"))
    rising, inband = 0, 0
    for a, b in long_:
        q = (b - a) // 4
        f = [zc_freq(x[a + k * q: a + (k + 1) * q]) for k in range(4)]
        if all(500 <= v <= 2000 for v in f):
            inband += 1
        if f[0] < f[1] < f[2] < f[3]:
            rising += 1
    res.append((long_ and inband == len(long_), f"tone frequency 500..2000 Hz in {inband}/{len(long_)} segments"))
    res.append((long_ and rising == len(long_), f"rising sweep in {rising}/{len(long_)} segments"))
    gaps = [(b, c) for (_, b), (c, _) in zip(seg, seg[1:])]
    res.append((gaps and all(c - b >= 0.25 * RATE for b, c in gaps), f"silence between the sweeps ({len(gaps)} gaps >= 0.25 s)"))
    return res


def main(argv):
    ours, stock_path, gen = argv
    raw, stock = open(ours, "rb").read(), open(stock_path, "rb").read()
    fails = 0
    for ok, text in checks(raw, stock):
        print(f"   {'ok  ' if ok else 'FAIL'} {text}")
        fails += not ok
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "siren.pcm")
        subprocess.run([sys.executable, "-I", gen, p], check=True, stdout=subprocess.DEVNULL)
        same = open(p, "rb").read() == raw
        print(f"   {'ok  ' if same else 'FAIL'} make_siren.py regenerates the same bytes "
              f"(sha256 {hashlib.sha256(raw).hexdigest()[:16]}...)")
        fails += not same
    x = samples(raw)
    half = x[::2]
    broken = {
        "6 dB louder": struct.pack("<%dh" % len(x), *[max(-32767, min(32767, 2 * v)) for v in x]),
        "made for 16 kHz (pitch x2 at 8 kHz)": (struct.pack("<%dh" % len(half), *half) * 2)[:len(raw)],
        "cut short": raw[: len(raw) // 2],
        "8-bit samples (wrong format)": bytes((v >> 8) & 0xFF for v in x) * 2,
    }
    for label, b in broken.items():
        bad = [t for ok, t in checks(b, stock) if not ok]
        print(f"   {'ok  ' if bad else 'FAIL'} broken siren '{label}' is rejected" + (f": {bad[0]}" if bad else ""))
        fails += not bad
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
