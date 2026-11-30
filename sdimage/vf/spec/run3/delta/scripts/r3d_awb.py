"""r3d_awb.py - what vf-capture's AWB (capture/src/algo.c awb_step, re-implemented 1:1 here)
would converge to on the run3 statistics, next to the vendor's gains of the same sample.

usage: python -I r3d_awb.py OUT.json

Calibration points: the PQBin day file's light table (ISP_NIGHT_SPEC 8.1, awb_vreg.json), sorted by
CT as awb_cal_from_pq() does. Zone layout: stat +0x0c, rows 8 x cols 12, {c0,c1,c2,c3} u32 (x256).
DERIVED only: the C code is not run; this mirrors its arithmetic (fixed point of the 0.15 smoothing).
"""
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3d_lib as L  # noqa: E402

CAL = sorted([(2300, 1.188, 3.355), (2856, 1.434, 2.723), (4000, 1.660, 2.168), (4150, 1.891, 2.270),
              (5000, 2.137, 1.707), (6500, 2.328, 1.465), (7500, 2.492, 1.371)])


def project(r, b):
    best = (1e9, None, None, None)
    for i in range(len(CAL) - 1):
        x0, y0 = 1 / CAL[i][1], 1 / CAL[i][2]
        x1, y1 = 1 / CAL[i + 1][1], 1 / CAL[i + 1][2]
        dx, dy = x1 - x0, y1 - y0
        l2 = dx * dx + dy * dy
        t = ((r - x0) * dx + (b - y0) * dy) / l2 if l2 > 0 else 0
        t = min(1.0, max(0.0, t))
        px, py = x0 + t * dx, y0 + t * dy
        d = math.hypot(r - px, b - py)
        if d < best[0]:
            best = (d, px, py, CAL[i][0] + t * (CAL[i + 1][0] - CAL[i][0]))
    return best


def main():
    out = []
    for tag in ("A1", "A2", "C1", "C2"):
        for si, d in enumerate(L.isp_samples(tag)):
            secs = L.proc_sections(d["proc"])
            wr = int(L.proc_get(secs, "DGN", "wb_gain_r")) / 4096.0
            wb = int(L.proc_get(secs, "DGN", "wb_gain_b")) / 4096.0
            ct_v = int(L.proc_get(secs, "AWB", "co_temp"))
            st = d["st"][0:L.ST_HALF]
            sr = sb = 0.0
            used = total = 0
            for r in range(8):
                for c in range(12):
                    o = 0x0C + r * 0xC0 + c * 16
                    c0, c1, c2, c3 = (L.u32(st, o + 4 * k) for k in range(4))
                    total += 1
                    g = (c1 + c3) / 2.0
                    y = (c0 + c1 + c2 + c3) / 4.0 / 256.0
                    if g <= 0 or y < 8 or y > 230:
                        continue
                    rr, bb = c0 / g, c2 / g
                    if project(rr, bb)[0] > 0.08:
                        continue
                    sr += rr
                    sb += bb
                    used += 1
            row = {"sample": "%s s%d" % (tag, si), "vendor_R": round(wr, 3), "vendor_B": round(wb, 3),
                   "vendor_ct": ct_v, "zones_used": used, "zones_total": total}
            if used and used * 25 >= total:
                dist, pr, pb, ct = project(sr / used, sb / used)
                R, B = 1 / pr, 1 / pb
                row.update({"vf_R": round(min(2.6, max(1.1, R)), 3), "vf_B": round(min(3.5, max(1.3, B)), 3),
                            "vf_ct": round(ct), "mean_raw_r": round(sr / used, 4), "mean_raw_b": round(sb / used, 4),
                            "dist_to_locus": round(dist, 4)})
            else:
                row["vf"] = "hold (fewer than 4 % grey zones)"
            # the plain grey-world answer from the [DN] group-A sums
            R_, G_, B_ = L.u64(st, 0x1650), L.u64(st, 0x1658), L.u64(st, 0x1660)
            row["greyworld_R_B"] = [round(G_ / R_, 3), round(G_ / B_, 3)]
            out.append(row)
    with open(sys.argv[1], "w") as f:
        json.dump(out, f, indent=1)
    for r in out:
        print(r)


if __name__ == "__main__":
    main()
