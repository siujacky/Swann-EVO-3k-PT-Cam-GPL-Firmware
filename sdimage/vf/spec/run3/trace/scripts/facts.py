#!/usr/bin/env python3
"""Machine-readable key facts of RUN3_TRACE.md, computed from the decoded trace, the app log and the
outputs of the other scripts (run them first: cmp_bringup, keys_compare, dn_ticks, switches, proc_text).

usage: python -I facts.py [OUTDIR]  ->  OUTDIR/run3_trace_facts.json
"""
import sys, os, json, csv, hashlib, statistics
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r3lib as L

OUT = sys.argv[1] if len(sys.argv) > 1 else L.TRACE

def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

def main():
    d = L.load("run3")
    R = d["records"]
    cap = L.cap_dir("run3")
    ir = [x for x in R if x["type"] == "IRCTL"]
    motor = [x for x in R if x["type"] == "RW" and x.get("path") == "/dev/stepper0" and x["op"] == "write"
             and bytes.fromhex(x["data"]).startswith(b"6 ")]
    pq = [x for x in R if x["type"] == "OPEN" and "PQBin" in (x.get("path") or "")]
    sy = [x for x in R if x["type"] == "IOCTL" and (x["req"] & 0xFFFFFFFF) == 0x8004590E]
    rows = list(csv.DictReader(open(os.path.join(OUT, "dn_ticks_run3.csv"), encoding="utf-8")))
    def phase_stats(ph):
        g = [r for r in rows if r["phase"] == ph]
        f = lambda k: [float(r[k]) for r in g]
        return {"ticks": len(g), "t_first": float(g[0]["t_trace_s"]), "t_last": float(g[-1]["t_trace_s"]),
                "avg_luma": [min(f("avg_luma")), statistics.median(f("avg_luma")), max(f("avg_luma"))],
                "RG": [min(f("RG")), statistics.median(f("RG")), max(f("RG"))],
                "BG": [min(f("BG")), statistics.median(f("BG")), max(f("BG"))],
                "diff": [min(f("diff")), statistics.median(f("diff")), max(f("diff"))],
                "dark_ticks": sum(int(r["is_dark_env"]) for r in g), "bright_ticks": sum(int(r["is_bright_env"]) for r in g),
                "very_dark_ticks": sum(int(r["is_very_dark"]) for r in g),
                "condition_ticks": sum(1 for r in g if r["cond"]),
                "max_night_cnt": max(int(r["night_cnt"]) for r in g), "max_day_cnt": max(int(r["day_cnt"]) for r in g)}
    facts = {
        "inputs": {"xmtrace.bin": sha(os.path.join(cap, "xmtrace.bin")), "main-current": sha(os.path.join(cap, "main-current")),
                   "decoder_snapshot_sha256": sha(os.path.join(L.TRACE, "decoder", "xmtrace_decode_snapshot.py")),
                   "decoded_run3.json": sha(os.path.join(L.TRACE, "decoded_run3.json"))},
        "trace": {"tracer": R[0]["tracer"], "pid": R[0]["pid"], "records": len(R),
                  "t0_realtime_utc": L.realtime0(d).isoformat(), "t0_monotonic_ns": L.trace_mono0_ns(),
                  "span_s": R[-1]["t"], "problems": d["problems"]},
        "irctl": [{"t": x["t"], "action": x["action"], "old": x["old"], "new": x["new"], "state": x["state"], "algo_state": x.get("dn")} for x in ir],
        "motor_ir_writes": [{"t": x["t"], "cmd": bytes.fromhex(x["data"]).decode(), "write_dur_ms": x["dur_ns"] / 1e6} for x in motor],
        "pqbin_fopen": [{"t": x["t"], "path": x["path"]} for x in pq],
        "sys_8004590e": [{"t": x["t"], "dur_ms": x["dur_ns"] / 1e6, "out": x["after"]} for x in sy],
        "dn_phases": {ph: phase_stats(ph) for ph in ("A-DAY", "C-NIGHT", "C-DAY")},
        "dn_rule_simulation": {"ticks": len(rows), "counter_mismatches": sum(1 for r in rows if r["counters_ok"] != "True"),
                               "flag_mismatches": sum(1 for r in rows if r["flags_ok"] != "True"),
                               "ratio_mismatches": sum(1 for r in rows if r["ratios_ok"] != "True")},
        "buffered_stdout_lines": {"[DN] >>> switch to DAY (close IR + IR-cut)": {"placed_t_trace_s": [motor[2]["t"] - 0.0004, motor[2]["t"]],
                                  "evidence": "stdout order (after import 2, before import 3) + code order 0x19ed0..0x19f10 (puts, then the switch callback)"},
                                  "import bin data success! x3 (one per import; PQBin fopen t of the 3 imports)": [x["t"] for x in pq]},
        "bringup_differences_vs_run1": [
            "no PT end-stop calibration thread (/tmp/booted exists: app logs 'Device is warm booted.'); no popen ps|grep start_led; everything 14.09 s earlier",
            "main thread opens /dev/stepper0/1 after the GPIO set-up (0.925 s) instead of before the calibration (1.026 s); no post-calibration position reads",
            "ISP_OPEN_PIPE +173 (uninitialised padding byte) 0xfc -> 0xd8",
            "VENC chn 0 SET_CHN_ATTR +80 max bit rate 4096 -> 3072",
            "VENC chn 0/1 final SET_RC_PARAM +236 min QP 22 -> 26, +240 max I QP 36 -> 40, +244 min I QP 20 -> 26; kernel-returned +252 0xbf9256c3 -> 0xbf9156c3, +268 0xbf98dea1 -> 0xbf97dea1",
            "swann_config.dat first opened by the media thread during VENC set-up (31.115 s) instead of by the calibration thread (14.042 s)",
            "/proc entry names xmcl.774 / svp_774",
            "OSD font rendering ~50 ms faster (RGN_CREATE handles 0 and 3), so the stream loop starts 47.5 ms earlier relative to the sensor probe",
            "start-up prompt /mnt/data/ready4pairing.pcm missing (ENOENT): no ACOMM user ring, speaker amp GPIO 17 on 2.50 s instead of 3.39 s",
            "the vendor Wi-Fi SSID scan took 0.25 s instead of 1.15 s, so the start-up DAY set came 0.91 s earlier relative to the probe",
        ],
    }
    with open(os.path.join(OUT, "run3_trace_facts.json"), "w", encoding="utf-8") as f:
        json.dump(facts, f, indent=1)
    print(json.dumps(facts["dn_phases"], indent=1))

if __name__ == "__main__":
    main()
