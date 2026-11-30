#!/usr/bin/env python3
"""Make the camera's siren sound: /mnt/data/siren_sw.pcm (our own work, replaces the vendor file).

usage:  python3 -I make_siren.py <out.pcm> [--wav <preview.wav>]

Format = the stock file's (determined offline, see INTEGRATION.md): raw signed 16-bit little-endian
mono PCM, 8000 Hz, no header, 126,029 samples (252,058 bytes = 15.75 s, the stock length). The
vendor app plays it with media_audio_play_audio_file_thread (160-byte frames to the speaker;
a file name without "ulaw" means 16-bit PCM).

Sound: a "whoop" siren like the stock one: 0.2 s silence, then 11 cycles of 1.4 s (a 1.0 s
rising sweep 650 -> 1650 Hz, 0.4 s silence), then silence to the stock length. The level matches
the stock file's (RMS within 1 dB, lower peak), so it is not louder than the vendor siren.

Everything is integer arithmetic (phase accumulator + a polynomial sine), so the bytes are the
same on every machine and Python version: build_parts.sh checks the SHA-256 of the result.
"""
import struct
import sys

RATE = 8000
TOTAL = 126029                  # samples, = the stock siren_sw.pcm (252,058 bytes)
LEAD = 1600                     # 0.2 s silence before the first cycle
CYCLE = 11200                   # 1.4 s
SWEEP = 8000                    # 1.0 s tone per cycle, then 0.4 s silence
CYCLES = 11
F0, F1 = 650, 1650              # Hz, linear sweep
AMP = 10400                     # peak (stock: 23013); RMS of the tone part ~7350 (stock ~7130)
ATTACK, RELEASE = 64, 160       # samples (8 ms / 20 ms ramps: no clicks)


def sine_q15(phase):
    """sin(2*pi*phase/2^32) in Q15 (-32767..32767), integer only.
    Parabola y = 4x(1-|x|) refined with y' = y + 0.225*(y*|y| - y) (max error ~0.1 %)."""
    # map the 32-bit phase to x in [-1, 1) as Q16: x = phase/2^31 - 1, shifted by half a turn
    p = (phase + (1 << 31)) & 0xFFFFFFFF            # so that phase 0 -> x = 0
    x = (p >> 15) - (1 << 16)                         # Q16, -65536..65535
    ax = -x if x < 0 else x
    y = (4 * x * ((1 << 16) - ax)) >> 16              # Q16, 4x(1-|x|), sign of x
    ay = -y if y < 0 else y
    y = y + ((225 * ((y * ay >> 16) - y)) // 1000)    # Q16 refinement
    return (y * 32767) >> 16                          # Q15 (phase 0..pi: positive half)


def tone_cycle():
    out = []
    phase = 0
    for n in range(SWEEP):
        # instantaneous frequency f(n) = F0 + (F1 - F0) * n / SWEEP; increment = f * 2^32 / RATE
        inc = ((F0 * SWEEP + (F1 - F0) * n) << 32) // (SWEEP * RATE)
        s = sine_q15(phase)
        g = AMP
        if n < ATTACK:
            g = AMP * n // ATTACK
        elif n >= SWEEP - RELEASE:
            g = AMP * (SWEEP - 1 - n) // RELEASE
        out.append((s * g) // 32767)
        phase = (phase + inc) & 0xFFFFFFFF
    out.extend([0] * (CYCLE - SWEEP))
    return out


def make():
    cyc = tone_cycle()
    pcm = [0] * LEAD + cyc * CYCLES
    pcm += [0] * (TOTAL - len(pcm))
    assert len(pcm) == TOTAL
    return struct.pack("<%dh" % TOTAL, *pcm)


def wav(pcm):
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, RATE, RATE * 2, 2, 16) + b"data" + struct.pack("<I", len(pcm)) + pcm)


def main():
    if len(sys.argv) not in (2, 4) or (len(sys.argv) == 4 and sys.argv[2] != "--wav"):
        sys.exit(__doc__)
    pcm = make()
    with open(sys.argv[1], "wb") as f:
        f.write(pcm)
    if len(sys.argv) == 4:
        with open(sys.argv[3], "wb") as f:
            f.write(wav(pcm))
    print(f"{sys.argv[1]}: {len(pcm)} bytes, s16le mono {RATE} Hz, {TOTAL / RATE:.3f} s")


if __name__ == "__main__":
    main()
