#!/usr/bin/env python3
"""The three IR switches of run3-lit, step by step: tracer IRCTL record, the deciding [DN] tick, the app
log lines, motor write, PQBin fopen/close, the SYS 0x8004590e read, other main-thread records, and what
the other threads did around the switch (records kept by the 20 s switch windows).

usage: python -I switches.py [OUTDIR]  ->  OUTDIR/switch_sequences.txt, OUTDIR/switch_timeline.csv
"""
import sys, os, csv, collections, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3lib as L

OUT = sys.argv[1] if len(sys.argv) > 1 else L.TRACE

LOG_KEYS = ("IrLedOp", "Set to", "Load 60", "Import PQ", "length=", "isp_vreg_import", "Import ISP total")

def main():
    d = L.load("run3")
    roles = L.role_map(d)
    R = d["records"]
    motor = [x for x in R if x["type"] == "RW" and x.get("path") == "/dev/stepper0" and x["op"] == "write"
             and bytes.fromhex(x["data"]).startswith(b"6 ")]
    irctl = [x for x in R if x["type"] == "IRCTL"]
    # app log lines (non-[DN]) with trace time
    log = []
    with open(os.path.join(L.cap_dir("run3"), "main-current"), encoding="utf-8", errors="replace") as f:
        for ln in f:
            u = L.svlog_utc(ln)
            if u is None:
                continue
            t = L.trace_t(d, u)
            txt = re.sub(r"\x1b\[[0-9;]*m", "", ln.rstrip("\n"))
            log.append((t, txt))
    dn = L.parse_dn(os.path.join(L.cap_dir("run3"), "main-current"))
    for e in dn:
        e["t"] = L.trace_t(d, e["utc"])
    out = []
    rows = []
    names = {0: "start-up DAY (auto, DN init callback)", 1: "forced NIGHT (IRCTL mode 2)", 2: "auto -> DAY (algorithm, 40 ticks)"}
    for k, m in enumerate(motor):
        tm = m["t"]
        cmd = bytes.fromhex(m["data"]).decode()
        out.append("=" * 110)
        out.append("switch %d: %s   motor '%s' at %.4f s" % (k, names.get(k, "?"), cmd, tm))
        prev_ir = [x for x in irctl if x["t"] < tm and x["action"] in ("set",)]
        if prev_ir and tm - prev_ir[-1]["t"] < 10:
            x = prev_ir[-1]
            out.append("  IRCTL %-8s %.4f s  mode %d -> %d  (motor %+.1f ms later)  %s" % (x["action"], x["t"], x["old"], x["new"], (tm - x["t"]) * 1000, x.get("text", "")))
            rows.append({"switch": k, "event": "tracer IRCTL set", "t_trace_s": "%.4f" % x["t"], "detail": "mode %d->%d" % (x["old"], x["new"])})
        before = [e for e in dn if e["t"] <= tm + 0.0005]
        if before and tm - before[-1]["t"] < 0.2:
            e = before[-1]
            out.append("  last [DN] tick %.4f s (%+.1f ms): state %s luma %d RG %.2f BG %.2f diff %.2f night_cnt %d day_cnt %d" % (
                e["t"], (e["t"] - tm) * 1000, e["state"], e["avg_luma"], e["RG"], e["BG"], e["diff"], e["night_cnt"], e["day_cnt"]))
            rows.append({"switch": k, "event": "deciding [DN] tick (printed)", "t_trace_s": "%.4f" % e["t"], "detail": "state %s day_cnt %d night_cnt %d" % (e["state"], e["day_cnt"], e["night_cnt"])})
        elif before:
            e = before[-1]
            out.append("  last [DN] tick before: %.4f s (%.3f s earlier), state %s luma %d" % (e["t"], tm - e["t"], e["state"], e["avg_luma"]))
        out.append("  app log (trace s, offset to the motor write):")
        for t, txt in log:
            if tm - 0.06 <= t <= tm + 0.08 and any(s in txt for s in LOG_KEYS):
                out.append("    %9.4f %+7.1f ms  %s" % (t, (t - tm) * 1000, txt[27:].strip()[:150]))
                rows.append({"switch": k, "event": "log: " + txt[27:].strip()[:80], "t_trace_s": "%.4f" % t, "detail": ""})
        out.append("  trace, main thread %.3f .. %.3f s:" % (tm - 0.3, tm + 0.6))
        for x in R:
            if tm - 0.3 <= x["t"] <= tm + 0.6 and roles.get(x["tid"]) == "main":
                out.append("    %9.4f %+7.1f ms  %-5s %s%s" % (x["t"], (x["t"] - tm) * 1000, x["type"], L.short(x)[:150],
                           ("  [dur %.2f ms]" % (x["dur_ns"] / 1e6)) if x.get("dur_ns") else ""))
                if x["type"] in ("RW", "OPEN", "CLOSE") or (x["type"] == "IOCTL" and (x["req"] & 0xFFFFFFFF) == 0x8004590E):
                    rows.append({"switch": k, "event": "trace main: " + L.short(x)[:80], "t_trace_s": "%.4f" % x["t"], "detail": ("dur %.2f ms" % (x["dur_ns"] / 1e6)) if x.get("dur_ns") else ""})
        after = [e for e in dn if e["t"] > tm + 0.0005]
        if after and after[0]["t"] - tm < 1.0:
            e = after[0]
            out.append("  first [DN] tick after: %.4f s (%+.1f ms): state %s luma %d RG %.2f BG %.2f" % (e["t"], (e["t"] - tm) * 1000, e["state"], e["avg_luma"], e["RG"], e["BG"]))
            rows.append({"switch": k, "event": "first [DN] tick after", "t_trace_s": "%.4f" % e["t"], "detail": "state %s luma %d" % (e["state"], e["avg_luma"])})
        else:
            out.append("  no [DN] tick within 1 s after the switch (forced mode: the tick reads no statistics)")
        # other threads: device calls per role/key in [tm-1, tm+3] (window records), any non-loop call
        out.append("  other threads %.2f .. %.2f s, every record that is not a per-frame loop call:" % (tm - 1, tm + 3))
        loopish = {0x00004D07, 0x80204D09, 0x40204D0A, 0x80204D05, 0x40204D06, 0x400C6432, 0x80085904, 0xC0506D17,
                   0x40185920, 0x40046E1E, 0xC0086E29, 0xC0046E1F, 0xC0046E21, 0x80046E20, 0xC0046E2A, 0xC0046E2B,
                   0xC0044A00, 0x41504A04, 0x40044A02, 0x40084A03, 0xC0085015, 0x40A05016, 0x40D04527, 0x80584508,
                   0x80204509, 0xC1884506, 0x41804507, 0xC0506D15, 0xC0506D16, 0x00004D0C, 0x00004D0D, 0xC0305208,
                   0x4004520A, 0x00000006}
        cnt = collections.Counter()
        for x in R:
            if tm - 1 <= x["t"] <= tm + 3 and roles.get(x["tid"]) != "main":
                if x["type"] == "IOCTL" and (x["req"] & 0xFFFFFFFF) in loopish:
                    cnt[(roles[x["tid"]], x.get("name"))] += 1
                    continue
                if x["type"] in ("NOTE", "STATS", "SNAP", "IRCTL"):
                    continue
                out.append("    %9.4f %+8.1f ms %-12s %s" % (x["t"], (x["t"] - tm) * 1000, roles.get(x["tid"]), L.short(x)[:140]))
        out.append("  per-frame loop records kept in [-1 s, +3 s] (window/sampled, not complete): " +
                   ", ".join("%s %s x%d" % (r, n, c) for (r, n), c in sorted(cnt.items())))
        # ISP thread continuity: WAIT_FRAME_START gaps in the window
        wf = [x["t"] for x in R if x["type"] == "IOCTL" and (x["req"] & 0xFFFFFFFF) == 0x00004D07 and tm - 1 <= x["t"] <= tm + 3]
        gaps = [b - a for a, b in zip(wf, wf[1:])]
        if gaps:
            out.append("  ISP WAIT_FRAME_START records kept: %d, largest gap %.1f ms (records are sampled: a gap is only an upper bound)" % (len(wf), max(gaps) * 1000))
    with open(os.path.join(OUT, "switch_sequences.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    with open(os.path.join(OUT, "switch_timeline.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["switch", "event", "t_trace_s", "detail"])
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["switch"], float(r["t_trace_s"]))):
            w.writerow(r)
    print("\n".join(out))

if __name__ == "__main__":
    main()
