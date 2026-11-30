#!/usr/bin/env python3
"""Every [DN] tick of run3-lit (main-current), placed on the trace clock, split into phases, checked
against the vendor rule (ISP_NIGHT_SPEC 9.1 / disassembly 0x19c80) and against the BE statistics
buffers captured by mmzdump.

usage: python -I dn_ticks.py [OUTDIR]
writes OUTDIR/dn_ticks_run3.csv, OUTDIR/dn_summary.txt, OUTDIR/dn_stat_crosscheck.csv
"""
import sys, os, csv, glob, struct, statistics, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3lib as L

OUT = sys.argv[1] if len(sys.argv) > 1 else L.TRACE

# vendor constants (dn_decision.json, checked against the binary by isp_analyze.py)
GREY_BG_MIN, GREY_DIFF_MAX = 0.65, 0.14
RED_RG, RED_BG, RED_DIFF = 1.3, 0.48, 0.55
EXIT_BG_MAX, EXIT_BG2, EXIT_DIFF = 0.8, 0.9, 0.1
NIGHT_N, DAY_N = 30, 40

def flags(luma):
    return int(luma <= 3), int(luma <= 20), int(luma > 49)

def night_cond(rg, bg, diff, luma):
    vd, dk, br = flags(luma)
    return bool(dk and (vd or (bg > GREY_BG_MIN and diff < GREY_DIFF_MAX) or (rg > RED_RG and bg > RED_BG and diff > RED_DIFF)))

def day_cond(rg, bg, diff, luma):
    vd, dk, br = flags(luma)
    return bool(br or bg < EXIT_BG_MAX or (bg < EXIT_BG2 and diff > EXIT_DIFF))

def which_day_terms(rg, bg, diff, luma):
    vd, dk, br = flags(luma)
    t = []
    if br: t.append("bright")
    if bg < EXIT_BG_MAX: t.append("BG<0.8")
    if bg < EXIT_BG2 and diff > EXIT_DIFF: t.append("BG<0.9&diff>0.1")
    return "+".join(t)

def which_night_terms(rg, bg, diff, luma):
    vd, dk, br = flags(luma)
    if not dk: return ""
    t = []
    if vd: t.append("very_dark")
    if bg > GREY_BG_MIN and diff < GREY_DIFF_MAX: t.append("grey")
    if rg > RED_RG and bg > RED_BG and diff > RED_DIFF: t.append("red")
    return "+".join(t)

def main():
    d = L.load("run3")
    ir = [x for x in d["records"] if x["type"] == "IRCTL"]
    t_force_night = [x["t"] for x in ir if x["action"] == "set" and x["new"] == 2][0]
    t_auto = [x["t"] for x in ir if x["action"] == "set" and x["new"] == 0][0]
    motor = [(x["t"], bytes.fromhex(x["data"]).decode()) for x in d["records"]
             if x["type"] == "RW" and x.get("path") == "/dev/stepper0" and x["op"] == "write"
             and bytes.fromhex(x["data"]).startswith(b"6 ")]
    ticks = L.parse_dn(os.path.join(L.cap_dir("run3"), "main-current"))
    rows = []
    for e in ticks:
        t = L.trace_t(d, e["utc"])
        if t < t_force_night:
            ph = "A"
        elif t < t_auto:
            ph = "B"
        else:
            ph = "C"
        e["t"] = t
        e["phase"] = ph + "-" + e["state"]
        rows.append(e)
    # ---- rule simulation: per continuous auto segment, counters printed = before this tick's update.
    # At the start of a segment (first tick, or after a gap > 1 s = a forced mode) the simulation takes
    # the logged state and counters; afterwards it runs on its own and is compared tick by tick.
    state = None
    nc = dc = 0
    prev_t = None
    mism = collections.Counter()
    switches_pred = []
    for e in rows:
        if prev_t is None or e["t"] - prev_t > 1.0:          # a gap: forced mode or no ticks
            state, nc, dc = e["state"], int(e["night_cnt"]), int(e["day_cnt"])
        rg = e["R_mean"] / e["G_mean"]
        bg = e["B_mean"] / e["G_mean"]
        diff = abs(rg - bg)
        luma = int(e["avg_luma"])
        vd, dk, br = flags(luma)
        e["RG_calc"], e["BG_calc"], e["diff_calc"] = rg, bg, diff
        e["flags_ok"] = (vd, dk, br) == (int(e["is_very_dark"]), int(e["is_dark_env"]), int(e["is_bright_env"]))
        e["ratios_ok"] = (abs(round(rg, 2) - e["RG"]) < 0.0051 and abs(round(bg, 2) - e["BG"]) < 0.0051
                          and abs(round(diff, 2) - e["diff"]) < 0.0101)
        e["pred_state"], e["pred_night_cnt"], e["pred_day_cnt"] = state, nc, dc
        e["counters_ok"] = (state == e["state"] and nc == int(e["night_cnt"]) and dc == int(e["day_cnt"]))
        if not e["counters_ok"]:
            mism["counters"] += 1
        if not e["flags_ok"]:
            mism["flags"] += 1
        if not e["ratios_ok"]:
            mism["ratios"] += 1
        if state == "DAY":
            c = night_cond(rg, bg, diff, luma)
            e["cond"] = "night" if c else ""
            e["terms"] = which_night_terms(rg, bg, diff, luma)
            if c:
                nc += 1
                dc = 0
                if nc >= NIGHT_N:
                    switches_pred.append((e["t"], "NIGHT"))
                    state, nc, dc = "NIGHT", 0, 0
            else:
                nc = 0
        else:
            c = day_cond(rg, bg, diff, luma)
            e["cond"] = "day" if c else ""
            e["terms"] = which_day_terms(rg, bg, diff, luma)
            if c:
                dc += 1
                nc = 0
                if dc >= DAY_N:
                    switches_pred.append((e["t"], "DAY"))
                    state, nc, dc = "DAY", 0, 0
            else:
                dc = 0
        prev_t = e["t"]
    # ---- CSV of every tick
    cols = ["t_trace_s", "utc", "phase", "state", "avg_luma", "is_very_dark", "is_dark_env", "is_bright_env",
            "RG", "BG", "diff", "night_cnt", "day_cnt", "R_mean", "G_mean", "B_mean", "Y_mean",
            "RG_calc", "BG_calc", "diff_calc", "cond", "terms", "pred_night_cnt", "pred_day_cnt", "counters_ok", "flags_ok", "ratios_ok"]
    with open(os.path.join(OUT, "dn_ticks_run3.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for e in rows:
            w.writerow([("%.4f" % e["t"]) if c == "t_trace_s" else (e["utc"].isoformat() if c == "utc" else
                       (("%.4f" % e[c]) if c in ("RG_calc", "BG_calc", "diff_calc") else e.get(c, ""))) for c in cols])
    # ---- summary tables
    out = []
    out.append("[DN] ticks: %d (first %.3f s, last %.3f s); forced night set %.4f s, auto set %.4f s" % (len(rows), rows[0]["t"], rows[-1]["t"], t_force_night, t_auto))
    out.append("rule simulation mismatches: %s (counters printed = values before the tick's own update)" % (dict(mism) or "none"))
    out.append("predicted switches: %s" % ", ".join("%.4f %s" % s for s in switches_pred))
    out.append("motor IR writes: %s" % ", ".join("%.4f '%s'" % m for m in motor))
    out.append("")
    groups = collections.OrderedDict()
    for e in rows:
        groups.setdefault(e["phase"], []).append(e)
    def rng(v):
        v = sorted(v)
        return "%s..%s (med %s)" % (fmt(v[0]), fmt(v[-1]), fmt(statistics.median(v)))
    def fmt(x):
        return ("%.2f" % x) if isinstance(x, float) and abs(x) < 100 else ("%.0f" % x if isinstance(x, float) else str(x))
    out.append("%-8s %5s %-17s %-22s %-22s %-22s %-22s %-30s %s" % ("phase", "ticks", "t (s)", "avg_luma", "RG", "BG", "diff", "R/G/B mean (med)", "flags vd/dk/br, cond ticks, max counters"))
    for ph, g in groups.items():
        lum = [int(e["avg_luma"]) for e in g]
        out.append("%-8s %5d %-17s %-22s %-22s %-22s %-22s %-30s vd %d dk %d br %d; cond %d; max night_cnt %d day_cnt %d" % (
            ph, len(g), "%.2f-%.2f" % (g[0]["t"], g[-1]["t"]), rng(lum), rng([e["RG"] for e in g]), rng([e["BG"] for e in g]),
            rng([e["diff"] for e in g]), "%.0f/%.0f/%.0f" % tuple(statistics.median([e[k] for e in g]) for k in ("R_mean", "G_mean", "B_mean")),
            sum(int(e["is_very_dark"]) for e in g), sum(int(e["is_dark_env"]) for e in g), sum(int(e["is_bright_env"]) for e in g),
            sum(1 for e in g if e["cond"]), max(int(e["night_cnt"]) for e in g), max(int(e["day_cnt"]) for e in g)))
    # luma histogram per phase and threshold boundary evidence
    out.append("")
    out.append("flag thresholds seen in the data (luma -> flags):")
    seen = {}
    for e in rows:
        seen.setdefault(int(e["avg_luma"]), set()).add((int(e["is_very_dark"]), int(e["is_dark_env"]), int(e["is_bright_env"])))
    out.append("  " + ", ".join("%d:%s" % (k, "/".join("%d%d%d" % f for f in sorted(v))) for k, v in sorted(seen.items())))
    # segments of interest
    out.append("")
    out.append("phase A start (first 25 ticks after the start-up DAY set):")
    for e in rows[:25]:
        out.append("  %9.4f %-5s luma %3d RG %.2f BG %.2f diff %.2f  n/d %d/%d  cond %-5s %s" % (e["t"], e["state"], e["avg_luma"], e["RG"], e["BG"], e["diff"], e["night_cnt"], e["day_cnt"], e["cond"], e["terms"]))
    a_end = [e for e in rows if e["phase"].startswith("A")][-30:]
    out.append("phase A, last 30 ticks before the forced night (the luma dip 46-49 = bright flag off):")
    for e in a_end:
        out.append("  %9.4f %-5s luma %3d RG %.2f BG %.2f diff %.2f  n/d %d/%d  cond %-5s %s" % (e["t"], e["state"], e["avg_luma"], e["RG"], e["BG"], e["diff"], e["night_cnt"], e["day_cnt"], e["cond"], e["terms"]))
    c_all = [e for e in rows if e["phase"].startswith("C")]
    out.append("phase C, first 70 ticks (auto from forced night; NIGHT -> DAY):")
    for e in c_all[:70]:
        out.append("  %9.4f %-5s luma %3d RG %.2f BG %.2f diff %.2f  n/d %d/%d  cond %-5s %s" % (e["t"], e["state"], e["avg_luma"], e["RG"], e["BG"], e["diff"], e["night_cnt"], e["day_cnt"], e["cond"], e["terms"]))
    # tick spacing
    dts = [b["t"] - a["t"] for a, b in zip(rows, rows[1:]) if b["t"] - a["t"] < 1.0]
    out.append("")
    out.append("tick spacing (gaps < 1 s): median %.4f s, min %.4f, max %.4f, n %d" % (statistics.median(dts), min(dts), max(dts), len(dts)))
    gaps = [(a["t"], b["t"]) for a, b in zip(rows, rows[1:]) if b["t"] - a["t"] >= 0.15]
    out.append("gaps >= 0.15 s between ticks: %s" % ", ".join("%.3f-%.3f" % g for g in gaps[:20]))
    # ---- cross-check with the BE statistics buffers (mmzdump): means = group-A sums / first non-zero count C,B,A
    t0 = L.trace_mono0_ns()
    xrows = []
    for f in sorted(glob.glob(os.path.join(L.cap_dir("run3"), "isp_*.mmz"))):
        for s, i, p, b, tn in L.mmz_records(f):
            if p != 0x3DECD000:
                continue
            t = (tn - t0) / 1e9
            for h in (0, 1):
                st = b[h * 0x17C8:(h + 1) * 0x17C8]
                R, G, B = struct.unpack_from("<3Q", st, 0x1650)
                ca = struct.unpack_from("<I", st, 0x1680)[0]
                cb = struct.unpack_from("<I", st, 0x169C)[0]
                cc = struct.unpack_from("<I", st, 0x16B4)[0]
                div = cc or cb or ca
                near = min(rows, key=lambda e: abs(e["t"] - t))
                xrows.append({"file": os.path.basename(f), "sample": s, "half": h, "t_trace_s": "%.3f" % t,
                              "sumR": R, "sumG": G, "sumB": B, "cntA": ca, "cntB": cb, "cntC": cc,
                              "R_mean": "%.2f" % (R / div), "G_mean": "%.2f" % (G / div), "B_mean": "%.2f" % (B / div),
                              "RG": "%.3f" % (R / G), "BG": "%.3f" % (B / G), "diff": "%.3f" % abs(R / G - B / G),
                              "nearest_tick_t": "%.3f" % near["t"] if abs(near["t"] - t) < 0.2 else "",
                              "tick_R/G/B": ("%.2f/%.2f/%.2f" % (near["R_mean"], near["G_mean"], near["B_mean"])) if abs(near["t"] - t) < 0.2 else "",
                              "tick_RG/BG": ("%.2f/%.2f" % (near["RG"], near["BG"])) if abs(near["t"] - t) < 0.2 else ""})
    with open(os.path.join(OUT, "dn_stat_crosscheck.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(xrows[0].keys()))
        w.writeheader()
        for r in xrows:
            w.writerow(r)
    out.append("")
    out.append("BE statistics (mmzdump) -> the [DN] inputs (means = group-A sums / first non-zero count of C, B, A):")
    for r in xrows:
        out.append("  %-28s s%d h%d t %8s cntA %7d cntB %7d cntC %7d  R/G/B mean %9s %9s %9s  RG %s BG %s diff %s  nearest tick %s %s %s" % (
            r["file"], r["sample"], r["half"], r["t_trace_s"], r["cntA"], r["cntB"], r["cntC"], r["R_mean"], r["G_mean"], r["B_mean"],
            r["RG"], r["BG"], r["diff"], r["nearest_tick_t"], r["tick_R/G/B"], r["tick_RG/BG"]))
    with open(os.path.join(OUT, "dn_summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print("\n".join(out[:16]))

if __name__ == "__main__":
    main()
