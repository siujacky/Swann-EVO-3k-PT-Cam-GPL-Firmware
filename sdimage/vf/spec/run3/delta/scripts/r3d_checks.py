"""r3d_checks.py - independent spot checks of the five run3 claims RUN3_DELTA.md builds on.

usage: python -I r3d_checks.py OUT.json

Reads the recording read-only, renders no image, standard library only. The five checks:
  SC1  WB gains at BE 0x374/0x378 and ISP digital gain at 0x38c/0x390 + 0x20ac.., Q12 (4096 = 1.0)
  SC2  night grey = BE 0x8c0 byte pair 0 + CCM enable (0x1474 bit 31) 0; CSC 0x1492.. unchanged;
       night NV12 chroma = 128 everywhere
  SC3  gamma: BE 0x2124 = 1, 0x2128 = PQBin curve at every 4th node (day / night)
  SC4  AE luma = 64 * sum(j*h[j]) / sum(h) over the 1024 histogram words (status text ori_avg);
       [DN] means = group-A sums / count C (then B, A); avg_luma = floor(ori_avg / 256)
  SC5  sensor sync block: header {1 | 0, 0, 3, 6}, 6 records of 8 x u32 {upd, 2, 0, 0x60, reg, 2,
       data, 1}; lines -> 0x20cc us; code -> 0x20f4 (MIS4001 table); update flags vs data changes
plus two cheap ones: SC6 CCM element order (0x1480), SC7 the xmcl output-0 row and the score caps.
"""
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3d_lib as L  # noqa: E402

SETTLED = ("A1", "A2", "B2", "C2")
TAGS = ("A1", "A2", "B1", "B2", "C1", "C2")


def again_x1024(code):
    e = code >> 5
    return (1024 << e) + ((code & 31) << (5 + e))


def text_int(secs, sec, col, row=0):
    v = L.proc_get(secs, sec, col, row)
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def sm16(v):            # sign-magnitude u16 (day text)
    return -(v & 0x7FFF) if v & 0x8000 else v


def tc16(v):            # two's complement u16 (night text)
    return v - 0x10000 if v & 0x8000 else v


def main():
    out_path = sys.argv[1]
    S = {t: L.isp_samples(t) for t in TAGS}
    res = {}

    # ---------------------------------------------------------------- SC1
    sc1 = {"rows": [], "settled_pass": 0, "settled_total": 0}
    for t in TAGS:
        for si, d in enumerate(S[t]):
            secs = L.proc_sections(d["proc"])
            wb = [text_int(secs, "DGN", c) for c in ("wb_gain_r", "wb_gain_gr", "wb_gain_gb", "wb_gain_b")]
            dg = [text_int(secs, "DGN", c) for c in ("isp_dgain_r", "isp_dgain_gr", "isp_dgain_gb", "isp_dgain_b")]
            ae_dg = text_int(secs, "AE", "isp_dgain", 0)
            # the AE table with 'isp_dgain' appears twice (route nodes, then current): take the row after the route
            rows = [r for r in secs.get("AE", []) if "isp_dgain" in r and "iso" in r]
            if rows:
                ae_dg = int(rows[0]["isp_dgain"])
            nb = L.newest_slot(d["be"])
            w374, w378, w384, w38c, w390 = (L.u32(nb, o) for o in (0x374, 0x378, 0x384, 0x38C, 0x390))
            sync_g = [L.u32(nb, 0x20AC + 4 * i) for i in range(4)]
            all5_same = len({(L.u32(s, 0x374), L.u32(s, 0x378), L.u32(s, 0x38C)) for s in L.slots(d["be"])}) == 1
            ok = (w374 == (wb[0] << 16 | wb[1]) and w378 == (wb[3] << 16 | wb[2]) and
                  w38c == (dg[0] << 16 | dg[1]) and w390 == (dg[3] << 16 | dg[2]) and
                  all(g == dg[0] for g in sync_g) and dg[0] == 16 * ae_dg)
            row = {"sample": "%s s%d" % (t, si), "be_374": hex(w374), "be_378": hex(w378), "be_384": w384,
                   "be_38c": hex(w38c), "be_390": hex(w390), "sync_20ac": sync_g, "text_wb": wb,
                   "text_isp_dgain": dg, "text_ae_isp_dgain_x256": ae_dg, "slots_equal": all5_same, "match": ok}
            sc1["rows"].append(row)
            if t in SETTLED:
                sc1["settled_total"] += 1
                sc1["settled_pass"] += ok
    res["SC1_wb_and_isp_dgain"] = sc1

    # ---------------------------------------------------------------- SC2
    sc2 = {"rows": [], "csc_distinct": None, "frames": {}}
    csc = set()
    for t in TAGS:
        for si, d in enumerate(S[t]):
            secs = L.proc_sections(d["proc"])
            sat_type = text_int(secs, "AWB", "sat_type")
            ccm_en = text_int(secs, "AWB", "ccm_en")
            csat = text_int(secs, "CSC", "saturation")
            for k, s in enumerate(L.slots(d["be"])):
                csc.add(s[0x1492:0x14B0])
            nb = L.newest_slot(d["be"])
            sc2["rows"].append({"sample": "%s s%d" % (t, si), "be_8c0": hex(L.u32(nb, 0x8C0)),
                                "be_1474_bit31": L.u32(nb, 0x1474) >> 31, "text_sat_type": sat_type,
                                "text_ccm_en": ccm_en, "text_csc_saturation": csat,
                                "consistent": ((L.u32(nb, 0x8C0) == 0x64640000) == (sat_type == 0)) and
                                              ((L.u32(nb, 0x1474) >> 31) == ccm_en)})
    sc2["csc_distinct"] = len(csc)
    c0 = next(iter(csc))
    sc2["csc_s12"] = [L.s12(L.u16(c0, 2 * i)) for i in range(9)]
    sc2["csc_offsets_14a6_14aa_14ae"] = [L.u16(c0, 0x14A6 - 0x1492), L.u16(c0, 0x14AA - 0x1492),
                                         L.u16(c0, 0x14AE - 0x1492)]
    for name, fn in (("A", "frames_A_litday.mmz"), ("B", "frames_B_night_lit.mmz"),
                     ("C", "frames_C_auto_after_night.mmz")):
        for sample, idx, phys, ln, t_ns, b in L.records(os.path.join(L.CAP, fn)):
            if phys != 0x3DD0F000:
                continue
            blocks = []
            for k in range(5):
                base = k * 0x54600
                uv = b[base + 640 * 360: base + 640 * 360 * 3 // 2]
                y = b[base: base + 640 * 360]
                not128 = sum(1 for v in uv if v != 128)
                blocks.append({"y_mean": round(sum(y) / len(y), 2), "y_min": min(y), "y_max": max(y),
                               "uv_not_128": not128, "uv_min": min(uv), "uv_max": max(uv)})
            sc2["frames"][name] = blocks
    res["SC2_night_grey"] = sc2

    # ---------------------------------------------------------------- SC3
    gday, gnight = [], []
    with open(os.path.join(L.SPEC, "isp", "gamma_day_night.csv"), "r") as f:
        for line in f:
            p = line.strip().split(",")
            if len(p) == 3 and p[0].isdigit():
                gday.append(int(p[1]))
                gnight.append(int(p[2]))
    sc3 = {"nodes_in_csv": len(gday), "per_phase": {}}
    for t in TAGS:
        day_ok = night_ok = en_ok = n = 0
        for d in S[t]:
            for s in L.slots(d["be"]):
                lut = [L.u16(s, 0x2128 + 2 * i) for i in range(257)]
                n += 1
                en_ok += L.u32(s, 0x2124) == 1
                day_ok += lut == [gday[4 * i] for i in range(257)]
                night_ok += lut == [gnight[4 * i] for i in range(257)]
        sc3["per_phase"][t] = {"slots": n, "enable_1": en_ok, "equals_day_curve": day_ok,
                               "equals_night_curve": night_ok}
    res["SC3_gamma"] = sc3

    # ---------------------------------------------------------------- SC4
    dn = []
    with open(os.path.join(L.CAP, "main-current"), "rb") as f:
        for raw in f:
            line = re.sub(rb"\x1b\[[0-9;]*m", b"", raw).decode("latin-1")
            m = re.search(r"\[DN\] R_mean=([\d.]+), G_mean=([\d.]+), B_mean=([\d.]+), Y_mean=([\d.]+), RG=([\d.]+), "
                          r"BG=([\d.]+), diff=([\d.]+), .*avg_luma=(\d+), state=(\w+), night_cnt=(\d+), day_cnt=(\d+)",
                          line)
            if m:
                dn.append({"utc": line[11:26], "R": m.group(1), "G": m.group(2), "B": m.group(3),
                           "Y": m.group(4), "luma": int(m.group(8)), "state": m.group(9),
                           "night_cnt": int(m.group(10)), "day_cnt": int(m.group(11))})
    keyset = {(x["R"], x["G"], x["B"]): x for x in dn}
    sc4 = {"dn_lines": len(dn), "halves": [], "dn_matches": 0, "auto_samples_with_match": 0,
           "ori_within_1pct": 0, "ori_total": 0, "zone_vs_hist": []}
    for t in TAGS:
        for si, d in enumerate(S[t]):
            secs = L.proc_sections(d["proc"])
            rows = [r for r in secs.get("AE", []) if "ori_avg" in r]
            ori_txt = int(rows[0]["ori_avg"]) if rows else None
            matched_here = False
            for h in range(2):
                st = d["st"][h * L.ST_HALF:(h + 1) * L.ST_HALF]
                hist = [L.u32(st, 0x61C + 4 * j) for j in range(1024)]
                hs = sum(hist)
                ori = 64.0 * sum(j * v for j, v in enumerate(hist)) / hs if hs else 0.0
                ori_256only = 64.0 * sum(4 * i * hist[4 * i] for i in range(256)) / hs if hs else 0.0
                R, G, B = L.u64(st, 0x1650), L.u64(st, 0x1658), L.u64(st, 0x1660)
                ca, cb, cc = L.u32(st, 0x1680), L.u32(st, 0x169C), L.u32(st, 0x16B4)
                cnt = cc or cb or ca
                key = None
                if cnt:
                    key = ("%.2f" % (R / cnt), "%.2f" % (G / cnt), "%.2f" % (B / cnt))
                hit = keyset.get(key) if key else None
                zone = []
                for r in range(8):
                    for c in range(12):
                        o = 0x0C + r * 0xC0 + c * 16
                        zone.append((L.u32(st, o), L.u32(st, o + 4), L.u32(st, o + 8), L.u32(st, o + 12)))
                zmean = sum((a + b + c2 + e) / 4.0 for a, b, c2, e in zone) / 96.0
                rec = {"sample": "%s s%d h%d" % (t, si, h), "hist_sum": hs, "ori_from_hist": round(ori, 1),
                       "ori_without_word_1023": round(ori_256only, 1), "hist_1023": hist[1023],
                       "ori_text": ori_txt, "zone_mean_x256": round(zmean, 1), "cnt_A_B_C": [ca, cb, cc],
                       "means": key, "dn_match": None}
                if hit:
                    rec["dn_match"] = {"utc": hit["utc"], "luma": hit["luma"], "floor_ori_256": math.floor(ori / 256),
                                       "state": hit["state"]}
                    sc4["dn_matches"] += 1
                    matched_here = True
                if ori_txt and t in SETTLED:
                    sc4["ori_total"] += 1
                    sc4["ori_within_1pct"] += abs(ori - ori_txt) <= 0.01 * ori_txt
                sc4["halves"].append(rec)
            if t in ("A1", "A2", "C1", "C2"):
                sc4["auto_samples_with_match"] += matched_here
    res["SC4_ae_luma_and_dn_inputs"] = sc4
    # the auto -> DAY switch in the log: ticks in state NIGHT before the switch
    night_ticks = [x for x in dn if x["state"] == "NIGHT"]
    res["SC4_ae_luma_and_dn_inputs"]["night_ticks"] = {
        "count": len(night_ticks), "first": night_ticks[0]["utc"] if night_ticks else None,
        "last": night_ticks[-1]["utc"] if night_ticks else None,
        "day_cnt_first_last": [night_ticks[0]["day_cnt"], night_ticks[-1]["day_cnt"]] if night_ticks else None,
        "luma_set": sorted({x["luma"] for x in night_ticks})}

    # ---------------------------------------------------------------- SC5
    regs = [0x3101, 0x3100, 0x4007, 0x3102, 0x401D, 0x4003]
    sc5 = {"slots": 0, "header_ok": 0, "records_ok": 0, "us_ok": 0, "again_ok": 0, "rules_ok": 0,
           "update_vs_change": [0, 0], "steady_all_update_0": [0, 0], "examples": {}}
    for t in TAGS:
        for si, d in enumerate(S[t]):
            ss = sorted(L.slots(d["be"]), key=lambda x: L.u32(x, 0x1858))
            prev = None
            for s in ss:
                sc5["slots"] += 1
                hdr = [L.u32(s, 0x1898)] + [L.u32(s, 0x189C + 4 * i) for i in range(4)]
                sc5["header_ok"] += hdr == [1, 0, 0, 3, 6]
                recs = [[L.u32(s, 0x18AC + 32 * k + 4 * i) for i in range(8)] for k in range(6)]
                sc5["records_ok"] += all(r[1:6] == [2, 0, 0x60, regs[k], 2] and r[7] == 1 and r[0] in (0, 1)
                                         for k, r in enumerate(recs))
                data = [r[6] for r in recs]
                lines = data[1] << 8 | data[0]
                code = data[3]
                us = L.u32(s, 0x20CC)
                sc5["us_ok"] += abs(us - int(lines * 1e6 / (20 * 2250))) <= 1
                sc5["again_ok"] += L.u32(s, 0x20F4) == again_x1024(code)
                r4007 = 0x78 if (200 < lines and lines + 200 < 2250) else 0xC4
                sc5["rules_ok"] += (data[2] == r4007 and data[4] == (0xA7 if code > 31 else 0xA0) and
                                    data[5] == (0x0A if code > 31 else 0x0B))
                if prev is not None and L.u32(s, 0x1858) == L.u32(prev, 0x1858) + 1:
                    pdata = [L.u32(prev, 0x18AC + 32 * k + 24) for k in range(6)]
                    upd = [r[0] for r in recs]
                    sc5["update_vs_change"][1] += 1
                    sc5["update_vs_change"][0] += upd == [int(a != b) for a, b in zip(data, pdata)]
                if t in SETTLED:
                    sc5["steady_all_update_0"][1] += 1
                    sc5["steady_all_update_0"][0] += all(r[0] == 0 for r in recs)
                prev = s
            nb = ss[-1]
            sc5["examples"]["%s s%d" % (t, si)] = {
                "frame": L.u32(nb, 0x1858), "lines": (L.u32(nb, 0x18AC + 32 + 24) << 8) | L.u32(nb, 0x18AC + 24),
                "code": L.u32(nb, 0x18AC + 96 + 24), "us_20cc": L.u32(nb, 0x20CC), "again_20f4": L.u32(nb, 0x20F4),
                "iso_20c8": L.u32(nb, 0x20C8), "frame_plus1_2120": L.u32(nb, 0x2120) == L.u32(nb, 0x1858) + 1,
                "fe_08_is_frame": L.u32(d["fe"], 8) == L.u32(nb, 0x1858)}
    res["SC5_sync_block"] = sc5

    # ---------------------------------------------------------------- SC6 (CCM order)
    sc6 = {"day_rows": [], "row_sum_512_slots": [0, 0]}
    for t in TAGS:
        for si, d in enumerate(S[t]):
            secs = L.proc_sections(d["proc"])
            for s in L.slots(d["be"]):
                v = [L.s12(L.u16(s, 0x1480 + 2 * i)) for i in range(9)]
                m = [[v[0], v[1], v[3]], [v[2], v[4], v[5]], [v[6], v[7], v[8]]]  # c00 c01 c10 c02 ...
                sc6["row_sum_512_slots"][1] += 1
                sc6["row_sum_512_slots"][0] += all(sum(r) == 512 for r in m)
            if t in ("A2", "C2", "B2"):
                txt = [text_int(secs, "AWB", "ccm%d%d" % (i // 3, i % 3)) for i in range(9)]
                dec = [sm16(x) for x in txt] if t != "B2" else [tc16(x) for x in txt]
                nb = L.newest_slot(d["be"])
                v = [L.s12(L.u16(nb, 0x1480 + 2 * i)) for i in range(9)]
                swapped = [v[0], v[1], v[3], v[2], v[4], v[5], v[6], v[7], v[8]]
                sc6["day_rows"].append({"sample": "%s s%d" % (t, si), "text": dec, "be_text_order_x0.5":
                                        [x / 2 for x in swapped], "be_raw_order": v,
                                        "equal_2x_text_swapped": swapped == [2 * x for x in dec],
                                        "equal_2x_text_straight": v == [2 * x for x in dec]})
    res["SC6_ccm"] = sc6

    # ---------------------------------------------------------------- SC7 (xmcl page, score caps)
    with open(os.path.join(L.CAP, "umap_A1_litday.txt"), "rb") as f:
        um = f.read().decode("latin-1")
    i = um.find("=== /proc/umap/xmcl")
    seg = um[i:i + 4000].splitlines() if i >= 0 else []
    sc7 = {}
    for n, line in enumerate(seg):                 # header row, then a value row (printed twice)
        cols = line.split()
        if ("Outputaddr" in cols or "QAT-zp" in cols or "Inputaddr" in cols or "InputType" in cols) and n + 1 < len(seg):
            vals = seg[n + 1].split()
            if len(vals) == len(cols):
                for c, v in zip(cols, vals):
                    if c != "HDL":
                        sc7[c] = v
    j = um.find("=== /proc/umap/svp_")
    msvp = re.search(r"DetThr:([\d.]+)\s+IotThr:([\d.]+)\s+ClsThr:([\d.]+)\s+MaxNum:(\d+)", um[j:j + 2000]) if j >= 0 else None
    sc7["svp_DetThr_IotThr_ClsThr_MaxNum"] = list(msvp.groups()) if msvp else None
    caps = {}
    for name, zp, sc in (("s8", 255, 0.229784), ("s16", 253, 0.555299), ("s32", 251, 0.491041)):
        caps[name] = {str(q): round(1 / (1 + math.exp(-(q - zp) * sc)), 3) for q in range(max(0, zp - 4), 256)}
    sc7["score_levels"] = caps
    res["SC7_npu"] = sc7

    with open(out_path, "w") as f:
        json.dump(res, f, indent=1)
    # short summary
    print("SC1 settled samples matching WB/ISP-dgain layout: %d/%d" % (sc1["settled_pass"], sc1["settled_total"]))
    print("SC2 CSC distinct over 90 slots: %d; consistent day/night flags: %d/%d" % (
        sc2["csc_distinct"], sum(r["consistent"] for r in sc2["rows"]), len(sc2["rows"])))
    for k, v in sc2["frames"].items():
        print("   frames %s: uv_not_128 per block %s, Y mean %s" % (k, [b["uv_not_128"] for b in v],
                                                                    [b["y_mean"] for b in v]))
    print("SC3", json.dumps(sc3["per_phase"]))
    print("SC4 [DN] matches %d (auto samples with a match %d/12), ori within 1%% %d/%d" % (
        sc4["dn_matches"], sc4["auto_samples_with_match"], sc4["ori_within_1pct"], sc4["ori_total"]))
    print("    night ticks", json.dumps(res["SC4_ae_luma_and_dn_inputs"]["night_ticks"]))
    print("SC5 slots %d header %d records %d us %d again %d rules %d update==change %s steady upd0 %s" % (
        sc5["slots"], sc5["header_ok"], sc5["records_ok"], sc5["us_ok"], sc5["again_ok"], sc5["rules_ok"],
        sc5["update_vs_change"], sc5["steady_all_update_0"]))
    print("SC6 rows sum 512: %s; day/night rows: %s" % (sc6["row_sum_512_slots"], [
        (r["sample"], r["equal_2x_text_swapped"], r["equal_2x_text_straight"]) for r in sc6["day_rows"]]))
    print("SC7", {k: v for k, v in sc7.items() if k != "score_levels"})
    print("    max scores", {k: max(v.values()) for k, v in caps.items()})


if __name__ == "__main__":
    main()
