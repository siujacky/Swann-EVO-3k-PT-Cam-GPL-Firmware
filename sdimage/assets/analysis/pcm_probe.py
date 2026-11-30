"""Probe the raw audio files of the stock data partition (format, rate, content summary).
usage: python -E -P pcm_probe.py <unpacked stock data dir>          (needs numpy)
Prints per file: size, header bytes, s16le stats, dominant frequency over time (8 and 16 kHz
interpretations), and a pitch estimate for speech. Analysis only; prints no audio content."""
import os, sys
import numpy as np


def zc_freq(x, rate, win):
    """zero-crossing frequency per window"""
    out = []
    for i in range(0, len(x) - win, win):
        s = np.signbit(x[i:i + win].astype(np.int32))
        out.append(np.count_nonzero(s[1:] != s[:-1]) * rate / (2 * win))
    return np.array(out)


def peak_freq(x, rate, win=2048):
    out = []
    w = np.hanning(win)
    for i in range(0, len(x) - win, win):
        seg = x[i:i + win].astype(np.float64) * w
        sp = np.abs(np.fft.rfft(seg))
        sp[:3] = 0
        out.append(np.argmax(sp) * rate / win)
    return np.array(out)


def f0(x, rate):
    """median autocorrelation pitch over voiced frames (50..500 Hz)"""
    win = int(0.04 * rate); res = []
    for i in range(0, len(x) - win, win // 2):
        seg = x[i:i + win].astype(np.float64)
        if np.sqrt(np.mean(seg ** 2)) < 800:
            continue
        seg = seg - seg.mean()
        ac = np.correlate(seg, seg, "full")[win - 1:]
        lo, hi = int(rate / 500), int(rate / 50)
        k = lo + np.argmax(ac[lo:hi])
        if ac[k] > 0.3 * ac[0]:
            res.append(rate / k)
    return (np.median(res), len(res)) if res else (0, 0)


def main():
    d = sys.argv[1]
    for n in sorted(os.listdir(d)):
        if not n.endswith(".pcm"):
            continue
        raw = open(os.path.join(d, n), "rb").read()
        x = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2")
        hb = raw[:12]
        print(f"== {n}: {len(raw)} bytes ({len(raw) % 2} odd), head {hb[:4]!r}")
        print(f"   s16le: {len(x)} samples = {len(x)/8000:.3f} s @8k / {len(x)/16000:.3f} s @16k; "
              f"peak {np.abs(x.astype(np.int32)).max()}, rms {np.sqrt(np.mean(x.astype(np.float64)**2)):.0f}, "
              f"mean {x.mean():.1f}")
        # mu-law plausibility: byte histogram spread
        bh = np.bincount(np.frombuffer(raw, np.uint8), minlength=256)
        print(f"   bytes: distinct {np.count_nonzero(bh)}, top {np.argsort(bh)[-4:][::-1].tolist()}")
        # first/last non-silent sample
        nz = np.nonzero(np.abs(x) > 200)[0]
        if len(nz):
            print(f"   sound from sample {nz[0]} to {nz[-1]}")
        if n.startswith("siren"):
            pf = peak_freq(x, 8000, 1024)
            print("   peak freq @8k per 128 ms:", np.round(pf[:48]).astype(int).tolist())
            zc = zc_freq(x, 8000, 400)
            print("   zero-cross freq @8k per 50 ms (first 80):", np.round(zc[:80]).astype(int).tolist())
            # periodicity of the sweep: autocorrelation of the zc track
            z = zc - zc.mean()
            ac = np.correlate(z, z, "full")[len(z) - 1:]
            k = 4 + np.argmax(ac[4:len(ac) // 2])
            print(f"   sweep period ~ {k * 0.05:.2f} s @8k ({k * 0.025:.2f} s @16k)")
        else:
            for rate in (8000, 16000):
                p, nv = f0(x, rate)
                sp = np.abs(np.fft.rfft(x.astype(np.float64)))
                fr = np.fft.rfftfreq(len(x), 1 / rate)
                e = sp ** 2
                cum = np.cumsum(e) / e.sum()
                f95 = fr[np.searchsorted(cum, 0.95)]
                f99 = fr[np.searchsorted(cum, 0.99)]
                print(f"   @{rate}: median F0 {p:.0f} Hz over {nv} voiced frames; 95% energy below {f95:.0f} Hz, 99% below {f99:.0f} Hz")


if __name__ == "__main__":
    main()
