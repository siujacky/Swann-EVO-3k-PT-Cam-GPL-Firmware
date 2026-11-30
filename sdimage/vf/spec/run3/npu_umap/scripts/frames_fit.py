"""frames_fit.py - run3-lit frames: RGBX byte order, NV12 vs NV21, and the VGS YUV->RGB matrix.

usage: python -I frames_fit.py CAPTURE_DIR OUT_JSON

For each frames_<phase>.mmz (VB pool 2 = 5 x 640x360 YUV420SP blocks, then svp_rgb_mem = the VGS RGBX
image), it finds the pool block the VGS image was made from (per row, since the uncached dump of
1.7 MB takes ~130 ms and buffers are rewritten every 50 ms), then fits
    [R,G,B] = M @ [Y, U, V, 1]      (least squares, on rows whose source block is unambiguous)
for both chroma orders and both byte-order hypotheses, and compares the fit with the standard
BT.601 / BT.709 limited / full range matrices. Standard library + numpy only; reads, never writes,
the capture files.
"""
import json
import struct
import sys

import numpy as np

HDR = struct.Struct("<4sIIIQQQ")
W, H = 640, 360
BLK = 0x54600                     # 345600 = 640*360*3/2


def records(path):
    d = open(path, "rb").read()
    p = 0
    out = {}
    while p < len(d):
        magic, ver, sample, idx, phys, ln, t = HDR.unpack_from(d, p)
        if magic != b"MMZ1" or ver != 1 or p + 40 + ln > len(d):
            raise ValueError(f"{path}: bad record at {p}")
        p += 40
        out[phys] = (t / 1e9, d[p:p + ln])
        p += ln
    return out


def planes(block, nv21):
    a = np.frombuffer(block, np.uint8)
    y = a[:W * H].reshape(H, W).astype(np.float64)
    c = a[W * H:].reshape(H // 2, W // 2, 2).astype(np.float64)
    u, v = (c[:, :, 1], c[:, :, 0]) if nv21 else (c[:, :, 0], c[:, :, 1])
    # nearest-neighbour chroma upsampling (the fit only uses it as a regressor)
    u = np.repeat(np.repeat(u, 2, 0), 2, 1)
    v = np.repeat(np.repeat(v, 2, 0), 2, 1)
    return y, u, v


STD = {
    # name: (Kr, Kb, limited)
    "BT601_limited": (0.299, 0.114, True), "BT601_full": (0.299, 0.114, False),
    "BT709_limited": (0.2126, 0.0722, True), "BT709_full": (0.2126, 0.0722, False),
}


def std_matrix(kr, kb, limited):
    kg = 1 - kr - kb
    ys, cs, yo = (255 / 219, 255 / 224, 16) if limited else (1.0, 1.0, 0)
    # R = ys*(Y-yo) + cs*2*(1-kr)*(V-128); B = ys*(Y-yo) + cs*2*(1-kb)*(U-128)
    rv = cs * 2 * (1 - kr)
    bu = cs * 2 * (1 - kb)
    gu = -cs * 2 * (1 - kb) * kb / kg
    gv = -cs * 2 * (1 - kr) * kr / kg
    m = np.array([[ys, 0, rv], [ys, gu, gv], [ys, bu, 0]])
    off = -m @ np.array([yo, 128, 128])
    return np.hstack([m, off[:, None]])


def apply(m, y, u, v):
    x = np.stack([y, u, v, np.ones_like(y)], -1)
    return np.clip(np.rint(x @ m.T), 0, 255)


def main():
    cap, out_json = sys.argv[1], sys.argv[2]
    result = {}
    for ph in ("A_litday", "B_night_lit", "C_auto_after_night"):
        rec = records(f"{cap}/frames_{ph}.mmz")
        t_vb, vb = rec[0x3DD0F000]
        t_rgb, rgbbuf = rec[0x3F6D6000]
        rgbx = np.frombuffer(rgbbuf, np.uint8).reshape(H, W, 4)
        r = {"t_vb_start_s": round(t_vb, 3), "t_rgb_start_s": round(t_rgb, 3),
             "x_byte_values": sorted(set(int(v) for v in np.unique(rgbx[:, :, 3])))}
        # per-block, per-row match quality using BT.601-limited as a probe (order-free metric: luma)
        # luma of the RGB image with either byte order, against the Y plane of each block
        best = {}
        for order in ("RGBX", "BGRX"):
            rgb = rgbx[:, :, :3].astype(np.float64) if order == "RGBX" else rgbx[:, :, 2::-1].astype(np.float64)
            for nv21 in (False, True):
                name = f"{order}/{'NV21' if nv21 else 'NV12'}"
                rowerr = np.zeros((5, H))
                for k in range(5):
                    y, u, v = planes(vb[k * BLK:(k + 1) * BLK], nv21)
                    pred = apply(std_matrix(0.299, 0.114, True), y, u, v)
                    rowerr[k] = np.abs(pred - rgb).mean(axis=(1, 2))
                src = rowerr.argmin(0)
                err = rowerr.min(0)
                best[name] = (float(err.mean()), src, err, rgb)
        r["mean_abs_err_BT601limited_best_block_per_row"] = {k: round(v[0], 2) for k, v in best.items()}
        win = min(best, key=lambda k: best[k][0])
        r["winner"] = win
        _, src, err, rgb = best[win]
        nv21 = win.endswith("NV21")
        r["rows_per_source_block"] = {int(k): int((src == k).sum()) for k in range(5)}
        # rows that match well (< 3 levels) are used for the fit
        good = err < np.percentile(err, 60)
        ys, us, vs, rs = [], [], [], []
        for k in range(5):
            rows = np.nonzero(good & (src == k))[0]
            if len(rows) == 0:
                continue
            y, u, v = planes(vb[k * BLK:(k + 1) * BLK], nv21)
            # only even rows of a chroma pair and pixels away from 0/255 clipping
            ys.append(y[rows]); us.append(u[rows]); vs.append(v[rows]); rs.append(rgb[rows])
        y = np.concatenate(ys).ravel(); u = np.concatenate(us).ravel(); v = np.concatenate(vs).ravel()
        rgbf = np.concatenate(rs).reshape(-1, 3)
        ok = np.all((rgbf > 2) & (rgbf < 253), axis=1)
        x = np.stack([y, u, v, np.ones_like(y)], -1)[ok]
        fit = {}
        for ch, name in enumerate("RGB"):
            coef, *_ = np.linalg.lstsq(x, rgbf[ok, ch], rcond=None)
            fit[name] = [round(float(c), 4) for c in coef]
        r["fit_rows_used"] = int(good.sum())
        r["fit_pixels_used"] = int(ok.sum())
        r["fit_RGB_from_YUV1"] = fit
        m = np.array([fit["R"], fit["G"], fit["B"]])
        # implied Y offset / scale: R = a*(Y - y0) + ...  -> y0 = -off_at_neutral / a
        a = m[:, 0].mean()
        neutral = m @ np.array([0, 128, 128, 1])          # RGB at Y=0, U=V=128
        r["implied_luma_gain"] = round(float(a), 4)
        r["implied_black_level_Y"] = round(float(-neutral.mean() / a), 2)
        # compare with standards: residual of each standard matrix on the fitted pixels
        std_err = {}
        for nm, (kr, kb, lim) in STD.items():
            ms = std_matrix(kr, kb, lim)
            pred = np.clip(np.rint(x @ ms.T), 0, 255)
            std_err[nm] = round(float(np.abs(pred - rgbf[ok]).mean()), 3)
        fitpred = np.clip(np.rint(x @ m.T), 0, 255)
        std_err["own_fit"] = round(float(np.abs(fitpred - rgbf[ok]).mean()), 3)
        r["mean_abs_err_by_matrix"] = std_err
        # exactness: fraction of channels within +-1 under the best standard matrix
        bestname = min(STD, key=lambda k: std_err[k])
        ms = std_matrix(*STD[bestname])
        pred = np.clip(np.rint(x @ ms.T), 0, 255)
        d = np.abs(pred - rgbf[ok])
        r["best_standard"] = bestname
        r["best_standard_within_1"] = round(float((d <= 1).mean()), 4)
        r["best_standard_within_3"] = round(float((d <= 3).mean()), 4)
        r["std_matrix_coeffs"] = {nm: [[round(float(c), 4) for c in row] for row in std_matrix(*p)]
                                  for nm, p in STD.items()}
        result[ph] = r
    json.dump(result, open(out_json, "w"), indent=1)
    for ph, r in result.items():
        print(ph, r["winner"], r["mean_abs_err_BT601limited_best_block_per_row"], r["rows_per_source_block"])
        print("   fit", r["fit_RGB_from_YUV1"], "gain", r["implied_luma_gain"], "black", r["implied_black_level_Y"])
        print("   err", r["mean_abs_err_by_matrix"], r["best_standard"], r["best_standard_within_1"], r["best_standard_within_3"])
        print("   X bytes", r["x_byte_values"])


if __name__ == "__main__":
    main()
