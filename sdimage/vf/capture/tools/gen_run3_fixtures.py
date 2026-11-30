#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""gen_run3_fixtures.py - the run3-lit statistics test fixtures of capture/tests/test_algo.c.

Reads the run3-lit recording READ-ONLY (sdimage/xmtrace/captures/run3-lit: the six isp_*.mmz
mmzdump files, record format of sdimage/mmzdump/mmzdump.c) and the vendor's own [DN] log as decoded
in sdimage/vf/spec/run3/trace/dn_ticks_run3.csv, and writes into capture/tests/data/:

  run3_stat_halves.bin  every BE statistics half of the recording (6 files x 3 samples x 2 halves =
                        36 x 0x17c8 bytes, the newest buffer as the kernel left it), in the order of
                        the CSV
  run3_stat_halves.csv  per half: the sample, its dump time (trace s), the ISP library's status text
                        of the same sample (AE ori_avg, ae_target, error = target - the measure AE
                        regulates, iso; up to 1.5 s old) and - where one exists - the [DN] line that
                        this half reproduces (the vendor's avg_luma, RG, BG, diff, R/G/B means as
                        printed), found the way RUN3_DELTA SC4 did: the R/G/B means of group A / the
                        first non-zero count of C, B, A equal the printed ones to 2 decimals, logged
                        within 2 s before the dump
  run3_slots.csv        the AE state of each of the 90 recorded BE slots (6 x 3 samples x 5, by frame
                        number): exposure lines, analog gain code and gain x1024, ISP digital gain
                        (Q12), ISO - what the vendor's AE decided, frame by frame

The expectations are the vendor's values (log, status text, slots), not this script's: test_algo
checks vf-capture's C code (stats_measure, ae_luma, ae_step, dn_tick) against them.

usage: python -I gen_run3_fixtures.py --capture <captures/run3-lit> --ticks <dn_ticks_run3.csv>
                                      --out <capture/tests/data> [--check]
"""
import argparse
import csv
import hashlib
import io
import os
import re
import struct
import sys

HDR = struct.Struct("<4sIIIQQQ")
ST_PHYS, ST_HALF, PROC_PHYS = 0x3DECD000, 0x17C8, 0x3DED1000
BE_PHYS, BE_SLOT = 0x3DEBE000, 0x2400
T0_MONO = 84.982437436          # trace t = 0 in CLOCK_MONOTONIC s (RUN3_TRACE 2.2, run3_trace_facts.json)
FILES = ["isp_A1_litday.mmz", "isp_A2_litday.mmz", "isp_B1_night_lit.mmz", "isp_B2_night_lit.mmz",
         "isp_C1_auto_after_night.mmz", "isp_C2_auto_after_night.mmz"]


def records(path):
    with open(path, "rb") as f:
        data = f.read()
    p = 0
    while p + HDR.size <= len(data):
        magic, ver, sample, idx, phys, ln, t_ns = HDR.unpack_from(data, p)
        if magic != b"MMZ1" or ver != 1 or ln > (8 << 20) or p + HDR.size + ln > len(data):
            raise ValueError("%s: bad record at %d" % (path, p))
        p += HDR.size
        yield sample, phys, t_ns, data[p:p + ln]
        p += ln
    if p != len(data):
        raise ValueError("%s: trailing bytes" % path)


def means(h):
    """group-A sums / the first non-zero count of C, B, A (masked 22 bits, as vf-capture)"""
    r, g, b = struct.unpack_from("<QQQ", h, 0x1650)
    for off in (0x16B4, 0x169C, 0x1680):
        c = struct.unpack_from("<I", h, off)[0] & 0x3FFFFF
        if c:
            return ["%.2f" % (r / c), "%.2f" % (g / c), "%.2f" % (b / c)]
    return None


def ae_text(proc):
    """ori_avg, ae_target, error and iso of the ISP library's status text (the tables of the AE INFO section)"""
    ae = proc[proc.find("AE INFO"):] if "AE INFO" in proc else ""
    out = {}
    for first, want in (("sys_gain", ("ori_avg", "error")), ("ae_target", ("ae_target",)), ("again", ("iso",))):
        m = re.search(r"\n *(%s\|[^\n]*)\n *([^\n]*)\n" % first, ae)
        if not m:
            sys.exit("the status text has no AE table that starts with " + first)
        row = dict(zip([c.strip() for c in m.group(1).split("|")], [c.strip() for c in m.group(2).split("|")]))
        for k in want:
            out[k] = row[k]
    return out


def slot_states(be):
    """the AE state of the 5 BE slots, by frame number"""
    out = []
    for k in range(5):
        b = be[k * BE_SLOT:(k + 1) * BE_SLOT]
        u = lambda o: struct.unpack_from("<I", b, o)[0]
        data = [u(0x18AC + 32 * i + 24) for i in range(6)]       # records 0x3101 0x3100 0x4007 0x3102 0x401d 0x4003
        out.append({"frame": u(0x1858), "lines": data[1] << 8 | data[0], "code": data[3], "again": u(0x20F4),
                    "isp_q12": u(0x20AC), "iso": u(0x20C8)})
    return sorted(out, key=lambda r: r["frame"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capture", required=True)
    ap.add_argument("--ticks", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    with open(a.ticks, encoding="utf-8") as f:
        ticks = list(csv.DictReader(f))
    blob = bytearray()
    rows, slots = [], []
    for fn in FILES:
        tag = fn.split("_")[1]
        samples = {}
        for sample, phys, t_ns, b in records(os.path.join(a.capture, fn)):
            d = samples.setdefault(sample, {"t": t_ns / 1e9 - T0_MONO})
            if phys == ST_PHYS:
                d["st"] = b
            elif phys == BE_PHYS:
                d["be"] = b
            elif phys == PROC_PHYS:
                d["proc"] = b.split(b"\0", 1)[0].decode("latin-1")
        for sample in sorted(samples):
            d = samples[sample]
            ae = ae_text(d.get("proc", ""))
            for r in slot_states(d["be"]):
                slots.append(dict({"sample": "%s s%d" % (tag, sample)}, **r))
            for half in range(2):
                h = d["st"][half * ST_HALF:(half + 1) * ST_HALF]
                if len(h) != ST_HALF:
                    sys.exit("%s s%d: short statistics" % (fn, sample))
                mm = means(h)
                # the CSV writes the printed 2-decimal means as numbers (trailing zeros dropped); the
                # mmzdump clock and the trace clock agree to ~25 ms (RUN3_DELTA section 2)
                hit = [t for t in ticks if mm and
                       all(abs(float(t[k]) - float(v)) < 0.004 for k, v in zip(("R_mean", "G_mean", "B_mean"), mm)) and
                       -2.0 <= float(t["t_trace_s"]) - d["t"] <= 0.1]
                if len(hit) > 1:
                    sys.exit("%s s%d h%d: %d [DN] lines match" % (fn, sample, half, len(hit)))
                t = hit[0] if hit else None
                rows.append({"idx": len(rows), "sample": "%s s%d h%d" % (tag, sample, half), "t_dump": "%.3f" % d["t"],
                             "ori_text": ae["ori_avg"], "target_text": ae["ae_target"], "error_text": ae["error"],
                             "iso_text": ae["iso"],
                             "dn_t": t["t_trace_s"] if t else "", "dn_state": t["state"] if t else "",
                             "dn_luma": t["avg_luma"] if t else "", "dn_rg": t["RG"] if t else "",
                             "dn_bg": t["BG"] if t else "", "dn_diff": t["diff"] if t else "",
                             "dn_r": t["R_mean"] if t else "", "dn_g": t["G_mean"] if t else "",
                             "dn_b": t["B_mean"] if t else ""})
                blob += h
    out = io.StringIO(newline="")
    w = csv.DictWriter(out, fieldnames=list(rows[0].keys()), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    sout = io.StringIO(newline="")
    w = csv.DictWriter(sout, fieldnames=list(slots[0].keys()), lineterminator="\n")
    w.writeheader()
    w.writerows(slots)
    files = {"run3_stat_halves.bin": bytes(blob), "run3_stat_halves.csv": out.getvalue().encode(),
             "run3_slots.csv": sout.getvalue().encode()}
    nmatch = sum(1 for r in rows if r["dn_t"])
    if a.check:
        bad = []
        for n, data in files.items():
            try:
                with open(os.path.join(a.out, n), "rb") as f:
                    if f.read() != data:
                        bad.append(n)
            except OSError:
                bad.append(n)
        if bad:
            print("ERROR: %s differ from gen_run3_fixtures.py's output" % ", ".join(bad))
            return 1
        print("run3 fixtures = gen_run3_fixtures.py output (%d halves, %d [DN] matches, %d slots)" % (len(rows), nmatch, len(slots)))
        return 0
    os.makedirs(a.out, exist_ok=True)
    for n, data in files.items():
        with open(os.path.join(a.out, n), "wb") as f:
            f.write(data)
        print("wrote %s: %d bytes, sha256 %s" % (n, len(data), hashlib.sha256(data).hexdigest()))
    print("%d halves, %d reproduce a [DN] line" % (len(rows), nmatch))
    return 0


if __name__ == "__main__":
    sys.exit(main())
