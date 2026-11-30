"""extra_checks.py - the remaining run3-lit numbers of RUN3_NPU_UMAP.md (sections 1.4-1.6, 2.1-2.3, 4).

usage: python -I extra_checks.py CAPTURE_DIR

Prints:
  [npu]   segment fingerprints of npu_A_litday.mmz (row periods, 0x55 tail), the layer-0 input copy rows,
          the zero pad row/column, the stride-8 box tensor and its gradient test
  [frame] skin-region chroma/RGB check, exact night rows (full-range proof)
  [fov]   ISP AE-zone grid vs AI image block means (Spearman) for full field and alternatives
  [be]    BE +0x374 WB gains and +0x1480 CCM against the ISP status text, every sample
Read-only on the capture files; numpy only.
"""
import os
import re
import struct
import sys

import numpy as np

HDR = struct.Struct("<4sIIIQQQ")


def records(path):
    d = open(path, "rb").read()
    p, out = 0, []
    while p < len(d):
        magic, ver, s, i, phys, ln, t = HDR.unpack_from(d, p)
        if magic != b"MMZ1" or ver != 1:
            raise ValueError(path)
        p += 40
        out.append((s, phys, t / 1e9, d[p:p + ln]))
        p += ln
    return out


def corr(region, lag):
    x = region.astype(float)
    x -= x.mean()
    a, b = x[:-lag], x[lag:]
    den = np.sqrt(np.dot(a, a) * np.dot(b, b))
    return float(np.dot(a, b) / den) if den else float("nan")


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def npu(cap):
    wm = np.frombuffer(records(os.path.join(cap, "npu_A_litday.mmz"))[0][3], np.uint8)
    print("[npu] row-period peaks (lag: corr), a real HWC tensor peaks at its row length")
    for name, a, b, row in (("layer110 80x32 @0x0", 0x0, 0x1B800, 2560), ("layer108 80x4 @0x20000", 0x20000, 0x23700, 320),
                            ("layer106 80x16 @0x23700", 0x23700, 0x29F0C, 1280), ("copy 641x4 @0x29F0C", 0x29F0C, 0x34950, 2564)):
        r = wm[a:b]
        print("   %-24s" % name, " ".join("%d:%.3f" % (l, corr(r, l)) for l in (row - 32, row - 4, row, row + 4, row + 32)))
    tail = wm[0x150000:]
    h = [np.bincount(wm[s * 65536:(s + 1) * 65536], minlength=256) for s in range(21, 32)]
    print("[npu] segments 21-31: 0x55 share %.3f, histogram of every segment equal to seg 21 within %.1f %%" % (
        (tail == 0x55).mean(), 100 * max(np.abs(x - h[0]).sum() / h[0].sum() for x in h)))
    print("[npu] copy row 352 non-zero bytes: %d; pad column 640 of rows 67/205/340: %s" % (
        int(np.count_nonzero(wm[352 * 2564:353 * 2564])),
        [wm[r * 2564 + 2560:r * 2564 + 2564].tolist() for r in (67, 205, 340)]))
    rows = np.stack([wm[r * 2564:(r + 1) * 2564].reshape(641, 4)[:640, :3] for r in range(340, 352)]).astype(float)
    print("[npu] copy rows 340-351, R-B by column band:", [(x0, round(float((rows[:, x0:x1, 0] - rows[:, x0:x1, 2]).mean()), 1))
                                                       for x0, x1 in ((0, 100), (200, 300), (380, 460), (470, 560), (560, 640))])
    dist = (wm[0x20000:0x20000 + 14080].reshape(44, 80, 4).astype(float) - 2) * 0.0708858
    print("[npu] box s8 distances (grid units): min %s max %s" % (dist.min(axis=(0, 1)).round(2), dist.max(axis=(0, 1)).round(2)))
    for name, (y0, y1, x0, x1) in (("head gx62-74 gy36-43", (36, 44, 62, 75)), ("wall gx66-72 gy20-28", (20, 29, 66, 73)),
                                   ("ceiling gx10-40 gy10-30", (10, 31, 10, 41))):
        s = dist[y0:y1, x0:x1]
        print("   %-24s dl/dx %+.2f dr/dx %+.2f dt/dy %+.2f db/dy %+.2f (object: +1 -1 +1 -1)" % (
            name, np.diff(s[:, :, 0], axis=1).mean(), np.diff(s[:, :, 2], axis=1).mean(),
            np.diff(s[:, :, 1], axis=0).mean(), np.diff(s[:, :, 3], axis=0).mean()))


def frames(cap):
    for ph, (y0, y1, x0, x1) in (("A_litday", (320, 360, 520, 600)), ("C_auto_after_night", (280, 350, 560, 630))):
        r = {phys: b for s, phys, t, b in records(os.path.join(cap, "frames_%s.mmz" % ph))}
        rgb = np.frombuffer(r[0x3F6D6000], np.uint8).reshape(360, 640, 4)
        uv = np.frombuffer(r[0x3DD0F000][3 * 0x54600 + 230400:4 * 0x54600], np.uint8).reshape(180, 320, 2)
        sub = uv[y0 // 2:y1 // 2, x0 // 2:x1 // 2]
        print("[frame] %s skin: even chroma byte %.1f odd %.1f; RGBX bytes 0..2 %s" % (
            ph, sub[:, :, 0].mean(), sub[:, :, 1].mean(), rgb[y0:y1, x0:x1, :3].reshape(-1, 3).mean(0).round(1)))
    r = {phys: b for s, phys, t, b in records(os.path.join(cap, "frames_B_night_lit.mmz"))}
    g = np.frombuffer(r[0x3F6D6000], np.uint8).reshape(360, 640, 4)[:, :, 0].astype(int)
    best = np.full(360, 1e9)
    src = np.zeros(360, int)
    for k in range(5):
        y = np.frombuffer(r[0x3DD0F000][k * 0x54600:k * 0x54600 + 230400], np.uint8).reshape(360, 640).astype(int)
        e = np.abs(y - g).mean(axis=1)
        m = e < best
        best[m], src[m] = e[m], k
    ex = np.nonzero(best == 0)[0]
    print("[frame] night: %d rows bit-exact R=G=B=Y (rows %d-%d, block %s)" % (len(ex), ex.min(), ex.max(), sorted(set(src[ex]))))


def fov(cap):
    for ph, isp in (("A_litday", "A1_litday"), ("B_night_lit", "B1_night_lit"), ("C_auto_after_night", "C1_auto_after_night")):
        fr = {phys: b for s, phys, t, b in records(os.path.join(cap, "frames_%s.mmz" % ph))}
        img = np.frombuffer(fr[0x3F6D6000], np.uint8).reshape(360, 640, 4)[:, :, 1].astype(float)
        st = [b for s, phys, t, b in records(os.path.join(cap, "isp_%s.mmz" % isp)) if phys == 0x3DECD000][0][:0x17C8]
        z = np.frombuffer(st[0x0C:0x0C + 8 * 0xC0], np.uint32).reshape(8, 12, 4)[:, :, 1].astype(float)
        xe = np.linspace(0, 640, 13).round().astype(int)
        ye = np.linspace(0, 360, 9).round().astype(int)
        blk = np.array([[img[ye[i]:ye[i + 1], xe[j]:xe[j + 1]].mean() for j in range(12)] for i in range(8)])
        yc = np.linspace(0, 360, 7).round().astype(int)
        crop = np.array([[img[yc[i]:yc[i + 1], xe[j]:xe[j + 1]].mean() for j in range(12)] for i in range(6)])
        print("[fov] %s full %.3f centre-16:9-crop %.3f vflip %.3f hmirror %.3f" % (
            ph, spearman(z.ravel(), blk.ravel()), spearman(z[1:7].ravel(), crop.ravel()),
            spearman(z[::-1].ravel(), blk.ravel()), spearman(z[:, ::-1].ravel(), blk.ravel())))


def s12(v):
    v &= 0xFFF
    return v - 4096 if v & 0x800 else v


def be(cap):
    for f in sorted(x for x in os.listdir(cap) if x.startswith("isp_") and x.endswith(".mmz")):
        rec = records(os.path.join(cap, f))
        for smp in range(3):
            slots = [b for s, phys, t, b in rec if s == smp and phys == 0x3DEBE000][0]
            txt = [b for s, phys, t, b in rec if s == smp and phys == 0x3DED1000][0].split(b"\0", 1)[0].decode("latin-1")
            m = re.search(r"ccm00\|.*?\n\s*([\d|\s]+)\n", txt)
            raw = [int(x) for x in re.findall(r"\d+", m.group(1))][:9]
            # day text uses sign-magnitude (0x8000 | n), night text two's complement u16
            sm = [-(v & 0x7FFF) if v & 0x8000 and v < 0xC000 else (v - 65536 if v >= 0xC000 else v) for v in raw]
            m2 = re.search(r"wb_gain_b\|\s*\n\s*([\d|\s]+)\n", txt)
            wbt = [int(x) for x in re.findall(r"\d+", m2.group(1))][1:5]
            per = [(struct.unpack_from("<4H", slots, k * 0x2400 + 0x374),
                    [s12(v) // 2 for v in struct.unpack_from("<9H", slots, k * 0x2400 + 0x1480)]) for k in range(5)]
            wb, ccm = per[0]
            swapped = [ccm[0], ccm[1], ccm[3], ccm[2], ccm[4], ccm[5], ccm[6], ccm[7], ccm[8]]
            print("[be] %-31s s%d WB text r,gr,gb,b %s BE %s | CCM text %s BE(2/3 swapped back) %s %s" % (
                f, smp, wbt, list(wb), sm, swapped, "slots equal" if all(p == per[0] for p in per) else "slots differ"))


def main():
    cap = sys.argv[1]
    npu(cap)
    frames(cap)
    fov(cap)
    be(cap)


if __name__ == "__main__":
    main()
