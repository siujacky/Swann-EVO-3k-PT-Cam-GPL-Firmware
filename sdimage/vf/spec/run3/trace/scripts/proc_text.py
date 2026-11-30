#!/usr/bin/env python3
"""AE / AWB / CSC / DGN values of the ISP library's status text over the recording.

Sources: the isp_user_proc buffer (0x3DED1000) inside every isp_*.mmz sample (exact CLOCK_MONOTONIC
time -> trace seconds) and the /proc/umap/isp page of every umap_*.txt (time from the driver log,
about +-0.3 s: trace = driver time - 8.75 s, fitted on the mmzdump samples).

usage: python -I proc_text.py [OUTDIR]  ->  OUTDIR/isp_proc_timeline.csv (+ stdout table)
"""
import sys, os, glob, re, csv
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3lib as L

OUT = sys.argv[1] if len(sys.argv) > 1 else L.TRACE
UMAP_DRIVER_T = {"A1": 84.35, "A2": 192.95, "B1": 258.4, "B2": 359.45, "C1": 395.05, "C2": 509.45}
DRIVER_TO_TRACE = -8.75

def tables(text):
    """parse the 'name|name|...' header rows followed by 'v|v|...' value rows -> dict section -> {name: [values]}"""
    sec = None
    out = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        m = re.search(r"ISP PIPE\[1\] (.+?) INFO", ln)
        if m:
            sec = m.group(1).strip()
            out.setdefault(sec, {})
            i += 1
            continue
        if sec and "|" in ln and re.search(r"[A-Za-z_]", ln):
            names = [c.strip() for c in ln.split("|")[:-1]]
            j = i + 1
            rows = []
            while j < len(lines) and "|" in lines[j] and not re.search(r"[A-Za-z_]{3}", lines[j].replace("auto", "").replace("linear", "").replace("BT601", "").replace("limited", "").replace("master", "").replace("raw", "").replace("grbg", "").replace("N/A", "")):
                rows.append([c.strip() for c in lines[j].split("|")[:-1]])
                j += 1
            for k, nm in enumerate(names):
                vals = [r[k] for r in rows if k < len(r)]
                key = nm
                n = 2
                while key in out[sec]:
                    key = "%s#%d" % (nm, n)
                    n += 1
                out[sec][key] = vals
            i = j
            continue
        i += 1
    return out

FIELDS = [("AE", "ori_avg"), ("AE", "ae_target"), ("AE", "sys_gain"), ("AE", "int_time"), ("AE", "again#2"),
          ("AE", "isp_dgain#2"), ("AE", "iso"), ("AE", "error"), ("AWB", "co_temp"), ("AWB", "sat"),
          ("AWB", "ccm_en"), ("AWB", "sat_type"), ("AWB", "r_gain"), ("AWB", "b_gain"), ("CSC", "saturation"),
          ("DGN", "wb_gain_r"), ("DGN", "wb_gain_b"), ("DGN", "isp_dgain_r")]

def row_of(src, t, text):
    tb = tables(text)
    r = {"source": src, "t_trace_s": "%.3f" % t}
    for sec, f in FIELDS:
        v = tb.get(sec, {}).get(f)
        r["%s.%s" % (sec, f)] = v[0] if v else ""
    try:
        r["avg_luma_from_ori_avg"] = "%.1f" % (int(r["AE.ori_avg"]) / 256.0)
    except ValueError:
        r["avg_luma_from_ori_avg"] = ""
    return r

def main():
    t0 = L.trace_mono0_ns()
    rows = []
    for f in sorted(glob.glob(os.path.join(L.cap_dir("run3"), "isp_*.mmz"))):
        tag = os.path.basename(f)[4:6]
        for s, i, p, b, t in L.mmz_records(f):
            if p == 0x3DED1000:
                rows.append(row_of("isp_%s s%d" % (tag, s), (t - t0) / 1e9, b.split(b"\0")[0].decode("ascii", "replace")))
    for f in sorted(glob.glob(os.path.join(L.cap_dir("run3"), "umap_*.txt"))):
        tag = os.path.basename(f)[5:7]
        txt = open(f, encoding="ascii", errors="replace").read()
        m = re.search(r"=== /proc/umap/isp\n(.*?)\n=== ", txt, re.S)
        rows.append(row_of("umap_%s" % tag, UMAP_DRIVER_T[tag] + DRIVER_TO_TRACE, m.group(1)))
    rows.sort(key=lambda r: float(r["t_trace_s"]))
    cols = ["source", "t_trace_s", "avg_luma_from_ori_avg"] + ["%s.%s" % sf for sf in FIELDS]
    with open(os.path.join(OUT, "isp_proc_timeline.csv"), "w", newline="", encoding="utf-8") as fo:
        w = csv.DictWriter(fo, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print(" ".join("%-10s" % c.split(".")[-1][:10] for c in cols))
    for r in rows:
        print(" ".join("%-10s" % str(r.get(c, ""))[:10] for c in cols))

if __name__ == "__main__":
    main()
