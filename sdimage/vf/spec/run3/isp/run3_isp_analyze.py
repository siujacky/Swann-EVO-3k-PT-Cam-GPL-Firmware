#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""run3_isp_analyze.py - ISP BE/FE register map and day/night delta from the run3-lit MMZ dumps.

usage: python -I run3_isp_analyze.py [--rec DIR] [--spec DIR] [--out DIR]

  --rec   run3-lit recording, read-only  (default C:/cctv-1/sdimage/xmtrace/captures/run3-lit)
  --spec  vf spec folder, for isp/gamma_day_night.csv (default C:/cctv-1/sdimage/vf/spec)
  --out   output folder (default: the folder of this script)

Standard library only. Treats the recording as untrusted data (bounded parsing), never writes
into --rec and renders no images (the frames may show a person: only numbers are computed).
Every output file is listed in <out>/SHA256SUMS. RUN3_ISP.md (one folder up) explains them.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import struct
import sys

PHASES = ["A1_litday", "A2_litday", "B1_night_lit", "B2_night_lit", "C1_auto_after_night", "C2_auto_after_night"]
FRAME_FILES = ["A_litday", "B_night_lit", "C_auto_after_night"]
STEADY = {"A1_litday", "A2_litday", "B2_night_lit", "C2_auto_after_night"}   # AE/AWB settled (see checks)
HDR = struct.Struct("<4sIIIQQQ")
BE_PHYS, FE_PHYS, FES_PHYS, ST_PHYS, PROC_PHYS = 0x3DEBE000, 0x3DECA000, 0x3DECC000, 0x3DECD000, 0x3DED1000
VB2_PHYS, RGB_PHYS = 0x3DD0F000, 0x3F6D6000
SLOT, NSLOT, STAT_HALF = 0x2400, 5, 0x17C8
# DMA windows of hal_isp_alg_get_be_ctrl_args (ISP_NIGHT_SPEC 3.4): (BE offset, length, register address)
WINDOWS = [(0x0000, 0x00E4, 0x30101110), (0x00E4, 0x0490, 0x30102000), (0x08C0, 0x0BF0, 0x3010334C),
           (0x14B0, 0x0014, 0x30104444), (0x14C4, 0x00F8, 0x30106000), (0x15BC, 0x00B8, 0x30107000),
           (0x1674, 0x00E4, 0x30108000)]
W, H = 2304, 1728
VTS, LINE_US = 2250, 1e6 / (20 * 2250)          # 22.222 us per line at 20 fps


# ----------------------------------------------------------------------------------------- input
def records(path):
    data = open(path, "rb").read()
    out, p = [], 0
    while p + HDR.size <= len(data):
        magic, ver, sample, idx, phys, ln, t_ns = HDR.unpack_from(data, p)
        if magic != b"MMZ1" or ver != 1 or ln > 8 << 20 or p + HDR.size + ln > len(data):
            raise ValueError(f"{path}: bad MMZ1 record at offset {p}")
        p += HDR.size
        out.append({"sample": sample, "idx": idx, "phys": phys, "len": ln, "t": t_ns / 1e9, "buf": data[p:p + ln]})
        p += ln
    if p != len(data):
        raise ValueError(f"{path}: {len(data) - p} trailing bytes")
    return out


def load_isp(rec, phase):
    smp = {}
    for r in records(os.path.join(rec, f"isp_{phase}.mmz")):
        s = smp.setdefault(r["sample"], {"phase": phase, "sample": r["sample"]})
        b, ph = r["buf"], r["phys"]
        if ph == BE_PHYS and r["len"] == SLOT * NSLOT:
            s["t"] = r["t"]
            s["be"] = [b[k * SLOT:(k + 1) * SLOT] for k in range(NSLOT)]
        elif ph == FE_PHYS and r["len"] == 0x100:
            s["fe"] = b
        elif ph == FES_PHYS and r["len"] == 8:
            s["fe_stat"] = b
        elif ph == ST_PHYS and r["len"] == 2 * STAT_HALF:
            s["t_stat"] = r["t"]
            s["stat"] = [b[:STAT_HALF], b[STAT_HALF:]]
        elif ph == PROC_PHYS and r["len"] == 0x4000:
            s["text"] = b.split(b"\0", 1)[0].decode("latin-1")
    out = [smp[k] for k in sorted(smp)]
    for s in out:
        for key in ("be", "fe", "fe_stat", "stat", "text"):
            if key not in s:
                raise ValueError(f"{phase} sample {s['sample']}: range {key} missing")
        s["id"] = f"{phase[:2]}s{s['sample']}"
    return out


def u8(b, o): return b[o]
def u16(b, o): return struct.unpack_from("<H", b, o)[0]
def u32(b, o): return struct.unpack_from("<I", b, o)[0]
def s32(b, o): return struct.unpack_from("<i", b, o)[0]
def u64(b, o): return struct.unpack_from("<Q", b, o)[0]
def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v
def signmag16(v): return -(v & 0x7FFF) if v & 0x8000 else v


def window_of(off):
    for i, (a, ln, hw) in enumerate(WINDOWS):
        if a <= off < a + ln:
            return i, hw + off - a
    return None, None


def slot_order(s):
    """slot indices oldest -> newest by the frame number at BE+0x1858"""
    return sorted(range(NSLOT), key=lambda k: u32(s["be"][k], 0x1858))


def newest(s):
    k = slot_order(s)[-1]
    return k, s["be"][k]


# ------------------------------------------------------------------------- ISP library status text
SEC = re.compile(r"^-{5,}ISP PIPE\[(\d+)\] (.*?)(?: INFO)?-{5,}\s*$")
ALIAS = {("AE", 3): "route", ("AE", 4): "cur", ("AE", 5): "cfg", ("AAC", 1): "hist"}


def parse_text(text):
    secs, cur, blk = {}, None, []

    def flush():
        nonlocal blk
        if blk and cur is not None:
            def cells(line):
                c = [x.strip() for x in line.split("|")]
                return c[:-1] if c and c[-1] == "" else c
            secs[cur]["blocks"].append({"header": cells(blk[0]), "rows": [cells(x) for x in blk[1:]]})
        blk = []

    for line in text.replace("\r\n", "\n").split("\n"):
        m = SEC.match(line)
        if m:
            flush()
            cur = m.group(2).strip()
            secs[cur] = {"blocks": [], "notes": []}
        elif cur is None:
            continue
        elif "|" in line:
            blk.append(line)
        else:
            flush()
            if line.strip():
                secs[cur]["notes"].append(line.strip())
    flush()
    return secs


def num(v):
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def flat(secs):
    out = {}
    for s, d in secs.items():
        seen = set()
        for bi, b in enumerate(d["blocks"]):
            names = []
            for h in b["header"]:
                key = f"{s}.{h}"
                if key in seen:
                    key = f"{s}.{h}@{ALIAS.get((s, bi), 'b%d' % bi)}"
                names.append(key)
            for ri, row in enumerate(b["rows"]):
                for ci, key in enumerate(names):
                    if ci < len(row):
                        out[key if len(b["rows"]) == 1 else f"{key}[{ri}]"] = num(row[ci])
            seen.update(f"{s}.{h}" for h in b["header"])
    return out


def text_ccm(f):
    """status text CCM -> 3x3 signed (day prints sign-magnitude u16, night two's complement u16)"""
    names = ["ccm00", "ccm01", "ccm02", "ccm10", "ccm11", "ccm12", "ccm20", "ccm21", "ccm22"]
    raw = [f["AWB." + n] for n in names]
    if f["AWB.ccm_en"] == 1:
        return [signmag16(v) for v in raw], "sign-magnitude"
    return [sx(v, 16) for v in raw], "two's complement"


def umap_isp_pages(rec):
    out = {}
    for ph in PHASES:
        txt = open(os.path.join(rec, f"umap_{ph}.txt"), encoding="latin-1").read()
        m = re.search(r"=== /proc/umap/isp\n(.*?)\n=== /proc/umap/", txt.replace("\r\n", "\n"), re.S)
        if m:
            out[f"U_{ph[:2]}"] = m.group(1)
    return out


# ------------------------------------------------------------------------------------- app log
DN = re.compile(r"^\d{4}-\d\d-\d\d_(\d\d):(\d\d):(\d\d\.\d+) .*?\[DN\] R_mean=([\d.]+), G_mean=([\d.]+), "
                r"B_mean=([\d.]+), Y_mean=([\d.]+), RG=([\d.]+), BG=([\d.]+), diff=([\d.]+), is_very_dark=(\d), "
                r"is_dark_env=(\d), is_bright_env=(\d), avg_luma=(\d+), state=(\w+), night_cnt=(\d+), day_cnt=(\d+)")


def dn_lines(path):
    out = []
    for line in open(path, encoding="utf-8", errors="replace"):
        m = DN.match(line)
        if m:
            g = m.groups()
            out.append({"utc": int(g[0]) * 3600 + int(g[1]) * 60 + float(g[2]), "R": float(g[3]), "G": float(g[4]),
                        "B": float(g[5]), "Y": float(g[6]), "RG": float(g[7]), "BG": float(g[8]), "diff": float(g[9]),
                        "luma": int(g[13]), "state": g[14], "night_cnt": int(g[15]), "day_cnt": int(g[16])})
    return out


def hms(sec_of_day):
    sec_of_day %= 86400
    h = int(sec_of_day // 3600)
    m = int(sec_of_day % 3600 // 60)
    return "%02d:%02d:%06.3f" % (h, m, sec_of_day % 60)


# ------------------------------------------------------------------------------- MIS4001 rules
def again_x1024(code):        # ISP_NIGHT_SPEC 6.3
    return (1024 << (code >> 5)) + ((code & 31) << (5 + (code >> 5)))


AGAIN_TABLE = [again_x1024(c) for c in range(128)]


def again_floor_code(gain_x1024):
    best = 0
    for c, g in enumerate(AGAIN_TABLE):
        if g <= gain_x1024:
            best = c
    return best


# ----------------------------------------------------------------------------- BE decoding
def be_wb(b):
    return {"gr": u16(b, 0x374), "r": u16(b, 0x376), "gb": u16(b, 0x378), "b": u16(b, 0x37A)}


def be_ccm(b, order="swapped"):
    e = [sx(u16(b, 0x1480 + 2 * i), 12) for i in range(9)]
    if order == "swapped":       # memory c00,c01,c10,c02,c11,c12,c20,c21,c22
        return [e[0], e[1], e[3], e[2], e[4], e[5], e[6], e[7], e[8]]
    return e


def be_csc(b):
    return [sx(u16(b, 0x1492 + 2 * i), 12) for i in range(9)]


def be_elsc(b):
    rows = []
    for c in range(3):
        o = 0x30C + 0x10 * c
        rows.append([sx(u32(b, o), 23), u16(b, o + 4), u8(b, o + 11), sx(u32(b, o + 8), 23), u16(b, o + 6), u32(b, o + 12)])
    return rows, (u16(b, 0x33C), u16(b, 0x33E), u16(b, 0x340))


def be_sync(b):
    recs = []
    for i in range(6):
        o = 0x18AC + 32 * i
        recs.append({k: u32(b, o + 4 * j) for j, k in enumerate(
            ["update", "delay_frame_num", "cfg_pos", "dev_addr", "reg_addr", "addr_bytes", "data", "data_bytes"])})
    return recs


def sync_values(b):
    r = {x["reg_addr"]: x for x in be_sync(b)}
    lines = (r[0x3100]["data"] << 8) | r[0x3101]["data"]
    code = r[0x3102]["data"]
    return lines, code, r


def be_gamma(b):
    return [u16(b, 0x2128 + 2 * i) for i in range(257)]


def be_drc(b):
    return [u16(b, 0x1174 + 2 * i) for i in range(64)]


# --------------------------------------------------------------------------- stats decoding
def stat_decode(st):
    z = [[[u32(st, 0xC + r * 0xC0 + c * 16 + 4 * i) for i in range(4)] for c in range(12)] for r in range(8)]
    hist = [u32(st, 0x61C + 4 * i) for i in range(1024)]
    tot = sum(hist)
    d = {"frame_u64": u64(st, 0), "rows": u16(st, 8), "cols": u16(st, 10), "zones": z,
         "avg": [u32(st, 0x60C + 4 * i) for i in range(4)], "hist": hist, "hist_total": tot,
         "hist_mean16": 64.0 * sum(j * v for j, v in enumerate(hist)) / tot if tot else 0.0,
         "hist_1023": hist[1023], "hist_nonzero_idx_mod4": sorted({j % 4 for j, v in enumerate(hist) if v}),
         "grid": [u16(st, 0x1620 + 2 * i) for i in range(22)], "grid_status": st[0x1620 + 44],
         "grpA": [u64(st, 0x1650 + 8 * i) for i in range(6)], "cntA": u32(st, 0x1680),
         "grpB": [u64(st, 0x1688), u64(st, 0x1690), u32(st, 0x1698)], "cntB": u32(st, 0x169C),
         "grpC": [u64(st, 0x16A0), u64(st, 0x16A8), u32(st, 0x16B0)], "cntC": u32(st, 0x16B4),
         "w16b8": [u16(st, 0x16B8 + 2 * i) for i in range(4)],
         "hist64": [u32(st, 0x16C0 + 4 * i) for i in range(64)], "over17c0": u32(st, 0x17C0),
         "w17c4": u32(st, 0x17C4)}
    div = next((c for c in (d["cntC"], d["cntB"], d["cntA"]) if c), 0)
    d["dn_div"] = div
    if div:
        d["dn_R"], d["dn_G"], d["dn_B"] = (x / div for x in d["grpA"][:3])
    return d


# ------------------------------------------------------------------------------- field map
def F(off, size, name, enc, status, rewrite, notes, dec=None):
    return {"off": off, "size": size, "name": name, "enc": enc, "status": status, "rewrite": rewrite,
            "notes": notes, "dec": dec}


def hexw(b, off, size):
    return " ".join("%08x" % u32(b, off + i) for i in range(0, size, 4)) if size % 4 == 0 and off % 4 == 0 \
        else b[off:off + size].hex()


SYNC_REG_NAMES = {0x3101: "exposure lines low", 0x3100: "exposure lines high", 0x4007: "0x78 if 200<lines<VTS-200 else 0xC4",
                  0x3102: "analog gain code", 0x401D: "0xA7 if code>31 else 0xA0", 0x4003: "0x0A if code>31 else 0x0B"}


def field_map():
    L = []
    a = L.append
    a(F(0x0000, 4, "w0_0000", "u32", "UNKNOWN", "keep base", "0x00000500 in all 90 slots"))
    a(F(0x0004, 8, "blc_r_gr_gb_b", "4 x u16, 12-bit black level", "INFERRED", "keep base",
        "128,128,128,128 = text BLC blc_r/gr/gb/b 128; static", lambda b: [u16(b, 4 + 2 * i) for i in range(4)]))
    a(F(0x0040, 8, "w0_0040", "3 x u16 (+pad)", "UNKNOWN", "keep base", "128,128,128: a second black level?",
        lambda b: [u16(b, 0x40 + 2 * i) for i in range(3)]))
    a(F(0x00C0, 8, "w0_00c0", "2 x u32 of 5-bit fields", "UNKNOWN", "keep base", "0x90841084 0x10841084 (fields = 4)"))
    a(F(0x00E4, 8, "stat_window", "u32 bit31 enable | width-1; u32 height-1", "INFERRED", "keep base",
        "0x800008ff 0x6bf = 2304 x 1728 (= text AAC awb window); first registers of the 0x30102000 statistics block"))
    a(F(0x00EC, 0x60, "w1_00ec_awb_cfg", "static block", "UNKNOWN", "keep base",
        "statistics configuration (white-point regions of groups A/B/C?); identical in all phases"))
    a(F(0x014C, 12, "stat_luma_weights", "3 x u32", "INFERRED", "keep base", "77,150,29 = BT.601 luma x256",
        lambda b: [u32(b, 0x14C + 4 * i) for i in range(3)]))
    a(F(0x0158, 0x58, "w1_0158_table", "byte pattern 00 20 80 c0 c0 c0 cb e0 ff repeated", "UNKNOWN", "keep base", "static"))
    a(F(0x01B4, 4, "w1_01b4", "u32 = 1", "UNKNOWN", "keep base", "register 0x301020d0, just before the group-A result registers"))
    a(F(0x01B8, 0x64, "awb_result_regs", "zero", "DERIVED", "keep 0",
        "registers 0x301020d4..0x30102134 = statistics group A/B/C sums and counts (read back into stat+0x1650..0x16b7)"))
    a(F(0x0308, 4, "w1_0308", "u32 = 0x130 (304)", "UNKNOWN", "keep base", "static; the word before the ELSC coefficients"))
    for c, ch in enumerate("RGB"):
        a(F(0x030C + 0x10 * c, 16, f"elsc_coef_{ch}",
            "+0 s23 coef0 | +4 u16 coef1, +6 u16 coef4 | +8 s23 coef3, +0xB u8 coef2 | +0xC u32 coef5",
            "VERIFIED", "AWB: when CT changes",
            f"= text ELSC coef0..5 row {c} (row {c} = {ch} by the r/g/b_max order)",
            (lambda c: (lambda b: be_elsc(b)[0][c]))(c)))
    a(F(0x033C, 6, "elsc_max_rgb", "u16 r_max, u16 g_max (0x33c), u16 b_max (0x340)", "VERIFIED", "AWB: when CT changes",
        "= text ELSC r_max/g_max/b_max", lambda b: list(be_elsc(b)[1])))
    a(F(0x0344, 12, "w1_0344", "u32 x3", "UNKNOWN", "keep base", "0x703, 0, 0x3232028c; static"))
    a(F(0x0350, 8, "w1_0350", "u32 x2", "UNKNOWN", "keep base", "20, 12; static"))
    a(F(0x0374, 8, "wb_gain", "u32 R<<16|Gr, u32 B<<16|Gb; u16, 4096 = 1.0", "VERIFIED", "AWB: every AWB run",
        "= text DGN wb_gain_r/gr/gb/b (and AWB r/b_gain x16)", lambda b: be_wb(b)))
    a(F(0x0384, 4, "dgn_enable", "u32 = 1", "INFERRED", "keep base", "text wb_gain_en = isp_dgain_en = 1"))
    a(F(0x038C, 8, "isp_dgain", "u32 R<<16|Gr, u32 B<<16|Gb (channel order by analogy with wb_gain); 4096 = 1.0",
        "VERIFIED", "AE: every frame (= sync gains)",
        "app writes the current value (= 0x20ac); the kernel overwrites it at DMA time with the value of the frame 2 earlier",
        lambda b: [u16(b, 0x38E), u16(b, 0x38C), u16(b, 0x390), u16(b, 0x392)]))
    a(F(0x03A0, 0x1C, "w1_03a0_geometry", "u32 x7", "UNKNOWN", "keep base",
        "0x09000000 0x06c00000 0x06c00900 0x0fc8d8c0 0x001d964d 0x8ff 0x6bf: 2304/1728, W-1/H-1 + two scale factors"))
    a(F(0x04E4, 0x90, "elsc_derived", "per channel c: 0x4e4+8c=16*coef0, +4=127; 0x4fc+4c=-4*coef0; 0x508+4c=-4*coef1 (s21); "
        "0x514+8c=16*coef3, +4=127; 0x52c+4c=-4*coef3; 0x538+4c=-4*coef4 (s21); 0x544+8c=16*coef5, +4=0; "
        "0x55c..0x570 = 0x7ffffffc if coef5 else 0", "VERIFIED", "AWB: with elsc_coef",
        "formulas hold in all 90 slots (BE-internal check)"))
    a(F(0x08C0, 4, "chroma_gain_pair", "u8 at +2 and +3", "INFERRED", "day/night switch",
        "100/100 in day, 0/0 in forced night; the only changed word that can explain the exactly grey night output "
        "(U=V=128 in every night NV12 pixel); first word of window 2 (0x3010334c)",
        lambda b: [u8(b, 0x8C2), u8(b, 0x8C3)]))
    a(F(0x08C4, 12, "w2_08c4", "u32 x3", "UNKNOWN", "keep base", "0x80897300 0x56078800 0x200; static"))
    a(F(0x0928, 8, "w2_0928", "u32 x2", "UNKNOWN", "keep base", "0x01070a13 0x00ffff01; static"))
    a(F(0x0E74, 4, "w2_0e74", "u32 = 1", "UNKNOWN", "keep base", "static"))
    a(F(0x0E7C, 4, "kernel_0e7c", "u32 0x101", "VERIFIED", "kernel writes it",
        "bit0 + bit8: the bits hal_isp_alg_get_be_ctrl_args sets (ISP_NIGHT_SPEC 3.4)"))
    a(F(0x0E8C, 8, "kernel_wh", "u32 width-1, u32 height-1", "VERIFIED", "kernel writes it", "0x8ff, 0x6bf"))
    a(F(0x1174, 0x80, "drc_curve", "64 x u16, 10-bit output (identity = 16*i)", "VERIFIED", "AE/DRC: per frame (histogram driven)",
        "identity in every lit-day sample; shadow-lifting curve at night; changes frame to frame while AE moves (B1). "
        "Name DRC: INFERRED (matches the 64-bin histogram at stat+0x16c0)", lambda b: be_drc(b)))
    a(F(0x11F4, 12, "drc_params", "6 x u16", "UNKNOWN", "keep base", "3073, 0, 0, 754, 4505, 5633; static",
        lambda b: [u16(b, 0x11F4 + 2 * i) for i in range(6)]))
    a(F(0x1474, 4, "ccm_enable", "bit31", "VERIFIED", "day/night switch", "= text AWB ccm_en in all 18 samples",
        lambda b: u32(b, 0x1474) >> 31))
    a(F(0x1480, 18, "ccm", "9 x s12 (512 = 1.0), memory order c00,c01,c10,c02,c11,c12,c20,c21,c22", "VERIFIED",
        "AWB: every AWB run", "= 2 x text CCM (rows of the text sum to 256); rows sum to 512 in all 90 slots only in this order",
        lambda b: be_ccm(b)))
    a(F(0x1492, 18, "csc_rgb2yuv", "9 x s12 (512 = 1.0), memory order Y_B,Y_R,Y_G,U_R,U_G,U_B,V_R,V_G,V_B", "VERIFIED",
        "keep base", "BT.601 full range (0.299/0.587/0.114 ...); static in all phases (night grey is not done here); "
        "order of the first triple DERIVED from a luma model fit (checks.json csc_model)", lambda b: be_csc(b)))
    a(F(0x14A4, 12, "csc_offsets", "u16 at 0x14a6 (Y), 0x14aa (U), 0x14ae (V)", "INFERRED", "keep base",
        "0, 0x800, 0x800 = 0/128/128 in 12 bit: full-range output (NV12 Y reaches 3..255)",
        lambda b: [u16(b, 0x14A6), u16(b, 0x14AA), u16(b, 0x14AE)]))
    a(F(0x14B4, 8, "w3_daynight", "u32, u32 (u16 lo + 0x18ff hi)", "UNKNOWN", "day/night switch",
        "0x3648/0x18ff3648 in day (A and C), 0x283f/0x18ff283f in night; window 3 = registers 0x30104444..0x30104457",
        lambda b: ["0x%08x" % u32(b, 0x14B4), "0x%08x" % u32(b, 0x14B8)]))
    a(F(0x14BC, 8, "w3_result_regs", "zero", "DERIVED", "keep 0", "registers 0x30104450/54 = the source of stat+0x16b8"))
    a(F(0x14C4, 0x74, "w4_static", "static block", "UNKNOWN", "keep base", "window 4 (0x30106000); NR/sharpen?"))
    a(F(0x1538, 4, "w4_gain_1538", "u16 lo (300), u16 hi", "INFERRED", "AE: with ISO (or hold)",
        "hi = 672 (A, ISO 256), 678 (C, ISO 245), 700 (B, ISO 100): gain-interpolated strength",
        lambda b: [u16(b, 0x1538), u16(b, 0x153A)]))
    a(F(0x153C, 4, "w4_153c", "u32 0x012c0000 (hi u16 = 300)", "UNKNOWN", "keep base", "static"))
    a(F(0x1540, 4, "w4_gain_1540", "u16 lo 0x8040, u16 hi bit15 | same value as 0x153a", "INFERRED", "AE: with ISO (or hold)",
        "hi & 0xfff = 0x153a", lambda b: [u16(b, 0x1540), u16(b, 0x1542) & 0x0FFF, u16(b, 0x1542) >> 15]))
    a(F(0x1544, 0x1C, "w4_static2", "static block", "UNKNOWN", "keep base", ""))
    a(F(0x15B8, 4, "w4_15b8", "u32 = 1", "UNKNOWN", "keep base", ""))
    a(F(0x15C0, 4, "w5_15c0", "u32 = 1", "UNKNOWN", "keep base", ""))
    a(F(0x15DC, 4, "w5_15dc", "u32 = 0x4040", "UNKNOWN", "keep base", ""))
    for bank, base in ((0, 0x15FC), (1, 0x163C)):
        a(F(base, 0x38, f"w5_bank{bank}", "56 B record (bank 0 at 0x15fc, bank 1 at 0x163c)", "VERIFIED", "see the fields below",
            "the two banks are identical in every slot except the u8 at +0x33; byte ramp 48,50,..,64 at +1..+9"))
        a(F(base + 0x0E, 2, f"w5_bank{bank}_iso_u16", "u16", "INFERRED", "AE: with ISO (or hold)",
            "92 at ISO 245/256 (day), 96 at ISO 100 (night) = PQBin per-ISO table isp+0x1ad64 (or +0x1ad84) linear in ISO",
            (lambda o: (lambda b: u16(b, o)))(base + 0x0E)))
        a(F(base + 0x1F, 1, f"w5_bank{bank}_iso_u8", "u8", "INFERRED", "AE: with ISO (or hold)", "same value as the u16 above",
            (lambda o: (lambda b: u8(b, o)))(base + 0x1F)))
        a(F(base + 0x20, 4, f"w5_bank{bank}_bit16", "u32 0x4001c820 / 0x4000c820", "UNKNOWN", "AE?",
            "bit16 = 1 only in phase A (ISO 256), 0 in B and C", (lambda o: (lambda b: (u32(b, o) >> 16) & 1))(base + 0x20)))
        a(F(base + 0x33, 1, f"w5_bank{bank}_u8_{base + 0x33:04x}", "u8", "UNKNOWN", "AE?",
            ("2 in phase A, 1 in B and C" if bank == 0 else "5 in phase A, 4 in B and C"),
            (lambda o: (lambda b: u8(b, o)))(base + 0x33)))
    a(F(0x1674, 0xE4, "w6_static", "static block (0x40-byte table of 0x40 at 0x16f4..0x1757)", "UNKNOWN", "keep base",
        "window 6 (0x30108000)"))
    a(F(0x1758, 4, "flag_1758", "u32 = 1", "UNKNOWN", "keep base", "outside every DMA window"))
    a(F(0x1858, 4, "frame_no", "u32", "VERIFIED", "counter: every frame",
        "+1 per slot written; = FE+0x08 of the newest slot; start of the 64-byte statistics attribute",
        lambda b: u32(b, 0x1858)))
    a(F(0x1860, 4, "zone_rows_cols", "u16 rows, u16 cols", "VERIFIED", "keep base", "8, 12 = text AAC row/col_num",
        lambda b: [u16(b, 0x1860), u16(b, 0x1862)]))
    a(F(0x1864, 4, "zone_w_h", "u16 zone width, u16 zone height", "VERIFIED", "keep base", "192, 216 = text AAC zone_width/height",
        lambda b: [u16(b, 0x1864), u16(b, 0x1866)]))
    a(F(0x1868, 0x2E, "zone_grid", "u16 y[9], u16 x[13], u8 status", "VERIFIED", "keep base",
        "y 0..1728 step 216, x 0..2304 step 192; copied by the kernel to stat+0x1620"))
    a(F(0x1898, 4, "sync_valid", "u32 != 0", "VERIFIED", "keep 1", "= 1"))
    a(F(0x189C, 16, "sync_hdr", "u32 bus type, i2c dev, cfg_to_valid_delay_max, reg_num", "VERIFIED", "keep base",
        "0 (I2C), 0, 3, 6", lambda b: [u32(b, 0x189C + 4 * i) for i in range(4)]))
    for i, reg in enumerate([0x3101, 0x3100, 0x4007, 0x3102, 0x401D, 0x4003]):
        o = 0x18AC + 32 * i
        a(F(o, 32, f"sync_rec{i}_{reg:04x}", "8 x u32: update, delay_frame_num 2, cfg_pos 0, dev_addr 0x60, reg_addr, "
            "addr_bytes 2, data (+0x18), data_bytes 1", "VERIFIED", "AE: every frame (data; update=1 only if changed)",
            SYNC_REG_NAMES[reg] + "; value shown = [update, data]",
            (lambda o: (lambda b: [u32(b, o), "0x%02x" % u32(b, o + 24)]))(o)))
    a(F(0x196C, 0x740, "sync_rec_unused", "zero (records 6..63)", "VERIFIED", "keep 0", ""))
    a(F(0x20AC, 16, "sync_isp_dgain", "4 x u32 (u16 value, 4096 = 1.0) = sync block +0x814..+0x820 (R, Gr, Gb, B: INFERRED)",
        "VERIFIED", "AE: every frame", "= text DGN isp_dgain_*; kernel copies them to 0x38c/0x390 of the slot it DMAs",
        lambda b: [u32(b, 0x20AC + 4 * i) for i in range(4)]))
    a(F(0x20C8, 4, "ae_iso", "u32", "VERIFIED", "AE (copy)", "= text AE iso", lambda b: u32(b, 0x20C8)))
    a(F(0x20CC, 4, "ae_int_time_us", "u32", "VERIFIED", "AE (copy)", "= trunc(lines * 22.222 us) = text AE int_time",
        lambda b: u32(b, 0x20CC)))
    a(F(0x20DC, 4, "ae_isp_dgain", "u32, 4096 = 1.0", "VERIFIED", "AE (copy)", "= 0x20ac", lambda b: u32(b, 0x20DC)))
    a(F(0x20F4, 4, "ae_again", "u32, 1024 = 1.0", "VERIFIED", "AE (copy)", "= MIS4001 table(gain code) = text AE again",
        lambda b: u32(b, 0x20F4)))
    a(F(0x20F8, 4, "ae_dgain", "u32, 1024 = 1.0", "VERIFIED", "keep 1024", "sensor digital gain, always 1024",
        lambda b: u32(b, 0x20F8)))
    a(F(0x210C, 4, "flag_210c", "u32 = 1", "UNKNOWN", "keep base", ""))
    a(F(0x2114, 4, "flag_2114", "u32 = 1", "UNKNOWN", "keep base", ""))
    a(F(0x2120, 4, "frame_no_plus1", "u32", "VERIFIED", "counter: every frame", "= BE+0x1858 + 1 in all 90 slots",
        lambda b: u32(b, 0x2120)))
    a(F(0x2124, 4, "gamma_enable", "u32", "VERIFIED", "keep 1", "= 1 (kernel loads the LUT when != 0)", lambda b: u32(b, 0x2124)))
    a(F(0x2128, 514, "gamma_lut", "257 x u16, 12 bit", "VERIFIED", "day/night switch",
        "= PQBin 1025-node gamma at nodes 0,4,..,1024; day curve in A/C, night curve in B",
        lambda b: be_gamma(b)))
    return L


def field_at(fm, o, width=4):
    """most specific (smallest) field overlapping bytes o..o+width-1"""
    hits = [fd for fd in fm if fd["off"] < o + width and o < fd["off"] + fd["size"]]
    return min(hits, key=lambda fd: fd["size"])["name"] if hits else ""


# ---------------------------------------------------------------------------------------- main
def wcsv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def short(v):
    if isinstance(v, (list, tuple)):
        if len(v) > 12:
            return "[" + " ".join(str(x) for x in v[:6]) + " ... " + " ".join(str(x) for x in v[-3:]) + f"] ({len(v)})"
        return "[" + " ".join(str(x) for x in v) + "]"
    if isinstance(v, dict):
        return " ".join(f"{k}={x}" for k, x in v.items())
    return str(v)


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--rec", default="C:/cctv-1/sdimage/xmtrace/captures/run3-lit")
    ap.add_argument("--spec", default="C:/cctv-1/sdimage/vf/spec")
    ap.add_argument("--out", default=here)
    a = ap.parse_args()
    out = a.out
    os.makedirs(os.path.join(out, "replay"), exist_ok=True)
    written = []

    def outp(name):
        written.append(name)
        return os.path.join(out, name)

    S = [s for ph in PHASES for s in load_isp(a.rec, ph)]
    BYID = {s["id"]: s for s in S}
    for s in S:
        s["f"] = flat(parse_text(s["text"]))
        s["kn"], s["bn"] = newest(s)
    checks = {}

    def chk(name, ok, total, detail=""):
        checks[name] = {"pass": ok, "total": total, "detail": detail}

    # ---------------------------------------------------------------- 1. status texts
    umap = umap_isp_pages(a.rec)
    U = {k: flat(parse_text(v)) for k, v in umap.items()}
    cols = [s["id"] for s in S] + list(U)
    keys = list(S[0]["f"])
    for k in U.get("U_A1", {}):
        if k not in keys:
            keys.append(k)
    rows = []
    for k in keys:
        vals = [s["f"].get(k, "") for s in S] + [U[c].get(k, "") for c in U]
        rows.append([k, "varies" if len({str(v) for v in vals[:len(S)]}) > 1 else "static"] + vals)
    wcsv(outp("proc_values.csv"), ["field", "across_18_mmz_samples"] + cols, rows)
    with open(outp("proc_text_parsed.json"), "w", encoding="utf-8") as f:
        json.dump({**{s["id"]: {"uptime_s": round(s["t"], 3), "sections": parse_text(s["text"])} for s in S},
                   **{c: {"source": "umap_" + c[2:], "sections": parse_text(umap[c])} for c in umap}}, f, indent=1)

    # ---------------------------------------------------------------- 2. time base
    L = dn_lines(os.path.join(a.rec, "main-current"))
    offs = []
    dn_match = {}
    for s in S:
        for h in range(2):
            d = stat_decode(s["stat"][h])
            s.setdefault("sd", []).append(d)
            if d["dn_div"]:
                m = [x for x in L if abs(x["R"] - d["dn_R"]) < 0.006 and abs(x["G"] - d["dn_G"]) < 0.006
                     and abs(x["B"] - d["dn_B"]) < 0.006]
                if len(m) == 1:
                    dn_match[(s["id"], h)] = m[0]
                    offs.append(m[0]["utc"] - s["t_stat"])
    # the DN tick read the half before the dump copied it, and the half is rewritten every 100 ms
    off_lo, off_hi = max(offs), min(offs) + 0.100
    utc_off = (off_lo + off_hi) / 2
    for s in S:
        s["utc"] = s["t"] + utc_off
        s["local"] = hms(s["utc"] - 6 * 3600)

    # ---------------------------------------------------------------- 3. BE slot structure checks
    n = sum(1 for s in S for b in s["be"] if u32(b, 0x2120) == u32(b, 0x1858) + 1)
    chk("be_2120_is_frame_plus1", n, 90)
    n = sum(1 for s in S if u32(s["fe"], 8) == u32(s["bn"], 0x1858))
    chk("fe_08_is_newest_frame", n, 18)
    n = sum(1 for s in S if sorted(u32(b, 0x1858) for b in s["be"]) ==
            list(range(min(u32(b, 0x1858) for b in s["be"]), min(u32(b, 0x1858) for b in s["be"]) + 5)))
    chk("be_slots_are_5_consecutive_frames", n, 18)
    slotvar = []
    steady_ok = 0
    for s in S:
        diffs = sorted({o for k in range(1, 5) for o in range(0, SLOT, 4) if u32(s["be"][k], o) != u32(s["be"][0], o)})
        slotvar.append([s["id"], s["local"], len(diffs), " ".join("%04x" % o for o in diffs)])
        if s["phase"] in STEADY and diffs == [0x1858, 0x2120]:
            steady_ok += 1
    wcsv(outp("be_slot_variation.csv"), ["sample", "local_time", "n_words_differing_between_slots", "offsets"], slotvar)
    chk("steady_slots_differ_only_at_1858_2120", steady_ok, 12, "A1, A2, B2, C2 x 3 samples")
    zero_574 = sum(1 for s in S for b in s["be"] if not any(b[0x574:0x8C0]))
    chk("be_0574_08bf_zero", zero_574, 90)
    tail_zero = sum(1 for s in S for b in s["be"] if not any(b[0x232C:SLOT]))
    chk("be_232c_end_zero", tail_zero, 90)

    # ---------------------------------------------------------------- 4. field checks against the text
    st = [s for s in S if s["phase"] in STEADY]
    def all_eq(pairs):
        return sum(1 for x, y in pairs if x == y), len(pairs)
    p = [(be_wb(s["bn"]), {"gr": s["f"]["DGN.wb_gain_gr"], "r": s["f"]["DGN.wb_gain_r"], "gb": s["f"]["DGN.wb_gain_gb"],
                          "b": s["f"]["DGN.wb_gain_b"]}) for s in st]
    chk("wb_gain_eq_text_DGN", *all_eq(p))
    p = [([u32(s["bn"], 0x20AC + 4 * i) for i in range(4)],
          [s["f"]["DGN.isp_dgain_r"], s["f"]["DGN.isp_dgain_gr"], s["f"]["DGN.isp_dgain_gb"], s["f"]["DGN.isp_dgain_b"]]) for s in st]
    chk("sync_isp_dgain_eq_text_DGN", *all_eq(p))
    p = [(u32(s["bn"], 0x20AC), 16 * s["f"]["AE.isp_dgain@cur"]) for s in st]
    chk("isp_dgain_eq_16x_AE_isp_dgain", *all_eq(p))
    p = [(u32(s["bn"], 0x1474) >> 31, s["f"]["AWB.ccm_en"]) for s in S]
    chk("ccm_enable_eq_text_ccm_en", *all_eq(p), "newest slot, all 18 samples")
    dayst = [s for s in st if s["f"]["AWB.ccm_en"] == 1]
    p = [([2 * x for x in text_ccm(s["f"])[0]], be_ccm(s["bn"])) for s in dayst]
    chk("ccm_eq_2x_text_swapped_order", *all_eq(p), "steady day samples (night text prints the manual CCM)")
    p = [([2 * x for x in text_ccm(s["f"])[0]], be_ccm(s["bn"], "straight")) for s in dayst]
    chk("ccm_eq_2x_text_straight_order", *all_eq(p), "expected 0: the straight order is wrong")
    rs = sum(1 for s in S for b in s["be"] if [sum(be_ccm(b)[3 * r:3 * r + 3]) for r in range(3)] == [512, 512, 512])
    chk("ccm_rows_sum_512_swapped", rs, 90)
    rs = sum(1 for s in S for b in s["be"] if [sum(be_ccm(b, "straight")[3 * r:3 * r + 3]) for r in range(3)] == [512] * 3)
    chk("ccm_rows_sum_512_straight", rs, 90, "expected 0")
    p = [(text_ccm(s["f"])[0], [385, -108, -21, -126, 333, 49, -39, -402, 697]) for s in S if s["f"]["AWB.ccm_en"] == 0]
    chk("night_text_ccm_is_pqbin_manual_ccm", *all_eq(p), "awb+0x2DC of the PQBin (ISP_NIGHT_SPEC 8.1)")
    csc0 = be_csc(S[0]["be"][0])
    chk("csc_static_all_slots", sum(1 for s in S for b in s["be"] if be_csc(b) == csc0 and b[0x14A4:0x14B0] == S[0]["be"][0][0x14A4:0x14B0]), 90,
        "csc " + short(csc0))
    p = [(be_elsc(s["bn"])[0], [[s["f"][f"ELSC.coef{j}[{r}]"] for j in range(6)] for r in range(3)]) for s in st]
    chk("elsc_coef_eq_text", *all_eq(p))
    p = [(list(be_elsc(s["bn"])[1]), [s["f"]["ELSC.r_max"], s["f"]["ELSC.g_max"], s["f"]["ELSC.b_max"]]) for s in st]
    chk("elsc_max_eq_text", *all_eq(p))
    ok = 0
    for s in S:
        for b in s["be"]:
            good = True
            co, _ = be_elsc(b)
            for c in range(3):
                c0, c1, c2, c3, c4, c5 = co[c]
                good &= s32(b, 0x4E4 + 8 * c) == 16 * c0 and u32(b, 0x4E8 + 8 * c) == 127
                good &= s32(b, 0x4FC + 4 * c) == -4 * c0 and sx(u32(b, 0x508 + 4 * c), 21) == -4 * c1
                good &= s32(b, 0x514 + 8 * c) == 16 * c3 and u32(b, 0x518 + 8 * c) == 127
                good &= s32(b, 0x52C + 4 * c) == -4 * c3 and sx(u32(b, 0x538 + 4 * c), 21) == -4 * c4
                good &= u32(b, 0x544 + 8 * c) == 16 * c5 and u32(b, 0x548 + 8 * c) == 0
            lim = [u32(b, 0x55C + 4 * i) for i in range(6)]
            c5s = [co[c][5] for c in range(3)]
            good &= (all(c5s) and lim == [0x7FFFFFFC] * 6) or (not any(c5s) and not any(lim))
            ok += good
    chk("elsc_derived_formulas", ok, 90)
    p = [(s["f"]["ELSC.ct"], s["f"]["AWB.co_temp"]) for s in S]
    chk("text_elsc_ct_eq_awb_co_temp", *all_eq(p))
    p = [(u8(s["bn"], 0x8C2), 100 if s["f"]["AWB.sat_type"] == 0 else 0) for s in S]
    chk("chroma_pair_100_day_0_night", *all_eq(p), "newest slot; day = sat_type 0")

    # gamma
    G = list(csv.reader(open(os.path.join(a.spec, "isp", "gamma_day_night.csv"), encoding="utf-8")))[1:]
    gday = [int(r[1]) for r in G]
    gnight = [int(r[2]) for r in G]
    if len(gday) != 1025:
        raise ValueError("gamma_day_night.csv: expected 1025 nodes")
    gd = gn = 0
    for s in S:
        for b in s["be"]:
            lut = be_gamma(b)
            if s["phase"].startswith("B"):
                gn += lut == gnight[::4] and u32(b, 0x2124) == 1
            else:
                gd += lut == gday[::4] and u32(b, 0x2124) == 1
    chk("gamma_lut_eq_pqbin_day_every_4th_node", gd, 60, "A and C slots")
    chk("gamma_lut_eq_pqbin_night_every_4th_node", gn, 30, "B slots")
    drc_id = sum(1 for s in S if not s["phase"].startswith("B") for b in s["be"] if be_drc(b) == [16 * i for i in range(64)])
    chk("drc_curve_identity_in_day", drc_id, 60)

    # ---------------------------------------------------------------- 5. sensor sync block
    ok_hdr = ok_static = ok_us = ok_ag = ok_4007 = ok_g = 0
    srows = []
    for s in S:
        order = slot_order(s)
        prev = None
        for k in order:
            b = s["be"][k]
            ok_hdr += u32(b, 0x1898) == 1 and [u32(b, 0x189C + 4 * i) for i in range(4)] == [0, 0, 3, 6]
            recs = be_sync(b)
            ok_static += all(r["delay_frame_num"] == 2 and r["cfg_pos"] == 0 and r["dev_addr"] == 0x60 and
                             r["addr_bytes"] == 2 and r["data_bytes"] == 1 for r in recs) and \
                [r["reg_addr"] for r in recs] == [0x3101, 0x3100, 0x4007, 0x3102, 0x401D, 0x4003]
            lines, code, r = sync_values(b)
            us = int(lines * LINE_US)
            ok_us += abs(u32(b, 0x20CC) - us) <= 1
            ok_ag += u32(b, 0x20F4) == again_x1024(code)
            ok_4007 += r[0x4007]["data"] == (0x78 if 200 < lines < VTS - 200 else 0xC4)
            ok_g += r[0x401D]["data"] == (0xA7 if code > 31 else 0xA0) and r[0x4003]["data"] == (0x0A if code > 31 else 0x0B)
            upd = "".join("1" if x["update"] else "0" for x in recs)
            changed = ""
            if prev is not None:
                changed = "".join("1" if x["data"] != y["data"] else "0" for x, y in zip(recs, prev))
            patched = u32(b, 0x38C) != ((u32(b, 0x20AC) << 16) | u32(b, 0x20B0))
            srows.append([s["id"], s["local"], k, u32(b, 0x1858)] + ["0x%02x" % x["data"] for x in recs] +
                         [upd, changed, lines, "%.1f" % (lines * LINE_US), u32(b, 0x20CC), code, again_x1024(code),
                          u32(b, 0x20F4), u32(b, 0x20C8), u32(b, 0x20AC), "%08x" % u32(b, 0x38C), int(patched),
                          "%08x %08x" % (u32(b, 0x374), u32(b, 0x378))])
            prev = recs
    chk("sync_hdr_valid1_bus0_dev0_delay3_num6", ok_hdr, 90)
    chk("sync_records_static_fields", ok_static, 90, "delay 2, cfg_pos 0, dev 0x60, 2-byte address, 1-byte data, regs 3101 3100 4007 3102 401d 4003")
    chk("int_time_us_eq_trunc_lines_x_22.222", ok_us, 90, "+-1 us")
    chk("again_eq_mis4001_table_of_code", ok_ag, 90)
    chk("reg4007_rule", ok_4007, 90)
    chk("reg401d_4003_rule", ok_g, 90)
    upd_ok = upd_n = 0
    for r in srows:
        if r[11]:
            upd_n += 1
            upd_ok += r[10] == r[11]
    chk("update_flag_set_exactly_on_changed_records", upd_ok, upd_n, "slot pairs with a known previous frame")
    p = [(u32(s["bn"], 0x20CC), s["f"]["AE.int_time"]) for s in st]
    chk("int_time_eq_text", *all_eq(p))
    p = [(u32(s["bn"], 0x20F4), s["f"]["AE.again@cur"]) for s in st]
    chk("again_eq_text", *all_eq(p))
    p = [(u32(s["bn"], 0x20C8), s["f"]["AE.iso"]) for s in st]
    chk("iso_eq_text", *all_eq(p))
    wcsv(outp("sync_records.csv"),
         ["sample", "local_time", "slot", "frame", "d3101", "d3100", "d4007", "d3102", "d401d", "d4003", "update_flags",
          "data_changed_vs_prev_frame", "lines", "lines_x_22.222us", "be_20cc_int_time_us", "gain_code", "table_again_x1024",
          "be_20f4_again", "be_20c8_iso", "be_20ac_isp_dgain", "be_038c", "038c_differs_from_20ac", "wb_0374_0378"], srows)

    # ---------------------------------------------------------------- 6. AE / gain split (DERIVED)
    ok_split = ok_iso = ok_tgt = 0
    ae_rows = []
    for s in st + [BYID["B1s2"]]:
        f = s["f"]
        sg, ag, idg = f["AE.sys_gain"], f["AE.again@cur"], f["AE.isp_dgain@cur"]
        pred_ag = AGAIN_TABLE[again_floor_code(sg)]
        pred_idg = (256 * sg) // ag
        ok_split += pred_ag == ag and pred_idg == idg
        ok_iso += (100 * sg) // 1024 == f["AE.iso"]
        iso = f["AE.iso"]
        if s["phase"].startswith("B"):
            tgt = 20
        else:   # PQBin day compensation 58 (ISO 100..200), 50 (400): linear in ISO, rounded
            tgt = round(58 + (50 - 58) * (iso - 200) / 200) if iso > 200 else 58
        ok_tgt += tgt * 256 == f["AE.ae_target"]
        ae_rows.append([s["id"], sg, ag, pred_ag, idg, pred_idg, f["AE.iso"], f["AE.ae_target"], tgt * 256])
    chk("gain_split_again_floor_table_ispdgain_floor", ok_split, len(ae_rows), "DERIVED rule, text values")
    chk("iso_eq_floor_100_sysgain_1024", ok_iso, len(ae_rows))
    chk("ae_target_eq_round_interp_pqbin", ok_tgt, len(ae_rows))

    # ---------------------------------------------------------------- 7. statistics
    stat_rows = []
    zone_rows = []
    drc_rows = []
    ok_rc = ok_lb = ok_c3 = ok_avg = ok_tot = ok_h64 = ok_f0 = 0
    for s in S:
        for h in range(2):
            d = s["sd"][h]
            ok_rc += (d["rows"], d["cols"]) == (8, 12)
            zz = [v for r in d["zones"] for c in r for v in c]
            ok_lb += all(v & 0xFF == 0 for v in zz)
            ok_c3 += all(c[3] == c[1] for r in d["zones"] for c in r)
            ok_avg += all(abs(d["avg"][i] - sum(c[i] for r in d["zones"] for c in r) // 96) <= 1 for i in range(4))
            ok_tot += d["hist_total"] == 16 * W * H
            ok_h64 += sum(d["hist64"]) + d["over17c0"] == 16 * W * H
            ok_f0 += d["frame_u64"] == 0
            m = dn_match.get((s["id"], h))
            zm = [sum(c[i] for r in d["zones"] for c in r) / 96 / 256 for i in range(3)]
            stat_rows.append([s["id"], h, s["local"], d["rows"], d["cols"], "%.2f %.2f %.2f" % tuple(zm),
                              d["avg"][0], d["avg"][1], d["avg"][2], d["avg"][3], d["hist_total"], "%.1f" % d["hist_mean16"],
                              d["hist_1023"], s["f"]["AE.ori_avg"], s["f"]["AE.ae_target"]] +
                             d["grpA"] + [d["cntA"]] + d["grpB"] + [d["cntB"]] + d["grpC"] + [d["cntC"]] +
                             [" ".join(map(str, d["w16b8"])), sum(d["hist64"]), d["over17c0"],
                              "%.2f" % d["dn_R"] if d["dn_div"] else "", "%.2f" % d["dn_G"] if d["dn_div"] else "",
                              "%.2f" % d["dn_B"] if d["dn_div"] else "",
                              hms(m["utc"]) if m else "", m["luma"] if m else "", m["RG"] if m else "",
                              m["BG"] if m else "", m["diff"] if m else "", m["state"] if m else ""])
            if h == 0 or True:
                for r in range(8):
                    for c in range(12):
                        z = d["zones"][r][c]
                        zone_rows.append([s["id"], h, r, c, z[0] >> 8, z[1] >> 8, z[2] >> 8, z[3] >> 8])
            drc_rows.append([s["id"], h] + d["hist64"] + [d["over17c0"]] + be_drc(s["bn"]))
    chk("stat_rows8_cols12", ok_rc, 36)
    chk("stat_zone_low_byte_zero", ok_lb, 36)
    chk("stat_zone_c3_eq_c1", ok_c3, 36)
    chk("stat_avg_eq_zone_mean", ok_avg, 36)
    chk("stat_hist_total_eq_16xWxH", ok_tot, 36, "misses: C2s0/C2s1 half 0 (-21228/+484) while their 64-bin totals are exact: "
        "most likely copies torn by the kernel rewriting that half")
    chk("stat_hist64_plus_17c0_eq_16xWxH", ok_h64, 36, "misses: the 5 B1 halves with a bin stuck at 16777215 (24-bit counter saturation)")
    chk("stat_u64_at_0_is_zero", ok_f0, 36, "the spec's 'frame counter' is 0 in every half")
    auto = [s for s in S if not s["phase"].startswith("B")]
    chk("dn_line_matches_one_stat_half", sum(1 for s in auto if (s["id"], 0) in dn_match or (s["id"], 1) in dn_match),
        len(auto), "R/G/B_mean = groupA sums / first non-zero count of C, B, A (2 decimals)")
    okl = okr = 0
    for (sid, h), m in dn_match.items():
        d = BYID[sid]["sd"][h]
        okl += m["luma"] == int(d["hist_mean16"] // 256)
        okr += (abs(m["RG"] - round(d["dn_R"] / d["dn_G"], 2)) < 0.006 and abs(m["BG"] - round(d["dn_B"] / d["dn_G"], 2)) < 0.006
                and abs(m["Y"] - round((d["dn_R"] + d["dn_G"] + d["dn_B"]) / 3, 2)) < 0.011)
    chk("dn_avg_luma_eq_floor_histmean16_div256", okl, len(dn_match))
    chk("dn_RG_BG_Ymean_from_groupA", okr, len(dn_match), "Y_mean = (R+G+B)/3")
    oko = sum(1 for s in st for h in range(2) if abs(s["sd"][h]["hist_mean16"] - s["f"]["AE.ori_avg"]) <= 0.005 * s["f"]["AE.ori_avg"])
    chk("ae_ori_avg_within_0.5pct_of_histmean16", oko, 2 * len(st), "text is up to 1.5 s older than the stats")
    wcsv(outp("stat_summary.csv"),
         ["sample", "half", "local_time", "rows", "cols", "zone_mean_R_G_B_8bit", "avg0", "avg1", "avg2", "avg3", "hist_total",
          "hist_mean16 (64*sum(j*h[j])/sum h)", "hist[1023]", "text_ori_avg", "text_ae_target",
          "grpA0_R", "grpA1_G", "grpA2_B", "grpA3", "grpA4", "grpA5", "cntA", "grpB0", "grpB1", "grpB2", "cntB",
          "grpC0", "grpC1", "grpC2", "cntC", "w16b8", "hist64_sum", "over_17c0", "dn_R", "dn_G", "dn_B",
          "dn_line_utc", "dn_avg_luma", "dn_RG", "dn_BG", "dn_diff", "dn_state"], stat_rows)
    wcsv(outp("stat_zones.csv"), ["sample", "half", "row", "col", "c0_R", "c1_G", "c2_B", "c3_G_again"], zone_rows)
    wcsv(outp("drc_hist_and_curve.csv"), ["sample", "half"] + [f"hist64_{i}" for i in range(64)] + ["overflow_17c0"] +
         [f"be_drc_node{i}" for i in range(64)], drc_rows)

    # ---------------------------------------------------------------- 8. frames (numbers only)
    fr_rows = []
    grey = full = 0
    frame_y = {}
    for ph in FRAME_FILES:
        for r in records(os.path.join(a.rec, f"frames_{ph}.mmz")):
            if r["phys"] == VB2_PHYS and r["len"] == 5 * 0x54600:
                for k in range(5):
                    fb = r["buf"][k * 0x54600:(k + 1) * 0x54600]
                    y = fb[:640 * 360]
                    uv = fb[640 * 360:640 * 360 * 3 // 2]
                    us, vs = uv[0::2], uv[1::2]
                    g = sum(1 for i in range(len(us)) if us[i] == 128 and vs[i] == 128) / len(us)
                    fr_rows.append([ph, "vb2_buf%d" % k, "%.3f" % r["t"], "%.1f" % (sum(y) / len(y)), min(y), max(y),
                                    "%.2f" % (sum(us) / len(us)), min(us), max(us), "%.2f" % (sum(vs) / len(vs)), min(vs),
                                    max(vs), "%.4f" % g])
                    if k == 0:
                        frame_y[ph] = (y, uv)
                    if ph.startswith("B"):
                        grey += g == 1.0
                    else:
                        full += min(y) < 16 and max(y) == 255
            elif r["phys"] == RGB_PHYS and r["len"] == 640 * 360 * 4:
                px = r["buf"]
                fr_rows.append([ph, "svp_rgb_RGBX", "%.3f" % r["t"], "", "", "", "", "", "", "", "", "",
                                "R %.1f G %.1f B %.1f X=%s" % (sum(px[0::4]) / (len(px) // 4), sum(px[1::4]) / (len(px) // 4),
                                                              sum(px[2::4]) / (len(px) // 4), sorted(set(px[3::4])))])
    wcsv(outp("frames_summary.csv"), ["phase", "buffer", "uptime_s", "Y_mean", "Y_min", "Y_max", "U_mean", "U_min", "U_max",
                                       "V_mean", "V_min", "V_max", "frac_U128_V128 / RGBX means"], fr_rows)
    chk("night_nv12_all_chroma_128", grey, 5, "frames_B: every U and V byte = 128")
    chk("day_nv12_full_range", full, 10, "Y min < 16 and Y max = 255")
    # VPSS layout / VGS byte order: BT.601 full-range inverse of each VB buffer against the RGBX image
    # (every 4th pixel of every 4th row; the best of the 5 buffers is the one the VGS converted)
    fmt_res = {}
    for ph in ("A_litday", "C_auto_after_night"):
        recs = records(os.path.join(a.rec, f"frames_{ph}.mmz"))
        vb = next(r for r in recs if r["phys"] == VB2_PHYS)["buf"]
        rg = next(r for r in recs if r["phys"] == RGB_PHYS)["buf"]
        res = {}
        for k in range(5):
            fb = vb[k * 0x54600:(k + 1) * 0x54600]
            for fmt in ("NV12", "NV21"):
                for order in ("RGBX", "BGRX"):
                    err = n_px = 0
                    for yy in range(0, 360, 4):
                        for xx in range(0, 640, 4):
                            yv = fb[yy * 640 + xx]
                            o = 640 * 360 + (yy // 2) * 640 + (xx // 2) * 2
                            cb, cr = (fb[o], fb[o + 1]) if fmt == "NV12" else (fb[o + 1], fb[o])
                            cb -= 128
                            cr -= 128
                            pr = (yv + 1.402 * cr, yv - 0.344136 * cb - 0.714136 * cr, yv + 1.772 * cb)
                            q = rg[(yy * 640 + xx) * 4:(yy * 640 + xx) * 4 + 3]
                            q = q if order == "RGBX" else q[::-1]
                            err += sum(abs(min(max(pv, 0), 255) - qv) for pv, qv in zip(pr, q)) / 3
                            n_px += 1
                    key = f"{fmt}+{order}"
                    res[key] = min(res.get(key, 1e9), err / n_px)
        fmt_res[ph] = {k: round(v, 2) for k, v in sorted(res.items(), key=lambda kv: kv[1])}
    chk("frames_nv12_and_rgbx_order", sum(1 for ph in fmt_res if next(iter(fmt_res[ph])) == "NV12+RGBX"), 2,
        "mean abs error per channel (8 bit), best buffer: " + json.dumps(fmt_res))

    # CSC element-order model: zone stats -> WB -> CCM -> gamma -> Y, against the NV12 zone means
    def gam(x):
        x = min(max(x, 0.0), 4095.0)
        i = x / 4.0
        i0 = min(int(i), 1023)
        fr = i - i0
        return gday[i0] * (1 - fr) + gday[i0 + 1] * fr
    model = {}
    for ph, sid in (("A_litday", "A1s2"), ("C_auto_after_night", "C1s2")):
        s = BYID[sid]
        b = s["bn"]
        wb = be_wb(b)
        cc = [x / 512 for x in be_ccm(b)]
        d = s["sd"][0]
        y = frame_y[ph][0]
        res = {"a_first_triple_is_Y_R_G_B": [], "b_first_triple_is_Y_B_R_G": []}
        for r in range(8):
            for c in range(12):
                z = [v / 16.0 for v in d["zones"][r][c][:3]]
                x = [max(v - 128, 0) * 4095 / 3967 for v in z]
                x = [x[0] * wb["r"] / 4096, x[1] * wb["gr"] / 4096, x[2] * wb["b"] / 4096]
                lin = [cc[3 * i] * x[0] + cc[3 * i + 1] * x[1] + cc[3 * i + 2] * x[2] for i in range(3)]
                if max(lin) >= 3500 or min(lin) <= 50:
                    continue
                gm = [gam(v) for v in lin]
                ya = (58 * gm[0] + 153 * gm[1] + 301 * gm[2]) / 512 / 16
                yb = (153 * gm[0] + 301 * gm[1] + 58 * gm[2]) / 512 / 16
                x0, x1 = int(c * 640 / 12), int((c + 1) * 640 / 12)
                tot = cnt = 0
                for yy in range(r * 45, (r + 1) * 45):
                    row = y[yy * 640 + x0: yy * 640 + x1]
                    tot += sum(row)
                    cnt += len(row)
                act = tot / cnt
                res["a_first_triple_is_Y_R_G_B"].append(act / ya)
                res["b_first_triple_is_Y_B_R_G"].append(act / yb)
        mm = {}
        for k, v in res.items():
            mu = sum(v) / len(v)
            mm[k] = {"zones": len(v), "ratio_mean": round(mu, 4), "ratio_std": round((sum((x - mu) ** 2 for x in v) / len(v)) ** 0.5, 4)}
        model[ph] = mm
    chk("csc_model", sum(1 for ph in model if model[ph]["b_first_triple_is_Y_B_R_G"]["ratio_std"] * 3 <
                         model[ph]["a_first_triple_is_Y_R_G_B"]["ratio_std"]), 2,
        json.dumps(model))

    # ---------------------------------------------------------------- 9. field map + diff
    FM = field_map()
    base_ids = {"day_A": "A2s1", "day_C": "C2s1", "night_B": "B2s1"}
    bases = {k: BYID[v]["bn"] for k, v in base_ids.items()}
    fm_rows = []
    covered = set()
    for fd in FM:
        o, sz = fd["off"], fd["size"]
        wi, hw = window_of(o)
        covered.update(range(o, o + sz))
        vals = {}
        for k, b in bases.items():
            vals[k] = short(fd["dec"](b)) if fd["dec"] else hexw(b, o, sz) if sz <= 16 else \
                ("zero" if not any(b[o:o + sz]) else "sha1:" + hashlib.sha1(b[o:o + sz]).hexdigest()[:10])
        fm_rows.append(["0x%04x" % o, sz, "" if wi is None else wi, "" if hw is None else "0x%08x" % hw, fd["name"],
                        fd["enc"], vals["day_A"], vals["day_C"], vals["night_B"],
                        "yes" if len({vals["day_A"], vals["night_B"]}) > 1 else "no", fd["status"], fd["rewrite"], fd["notes"]])
    wcsv(outp("be_field_map.csv"), ["be_offset", "size", "dma_window", "register", "name", "encoding", "day_A2",
                                    "day_C2_auto_after_night", "night_B2", "day_vs_night_differs", "status",
                                    "vendor_free_rewrite", "evidence_notes"], fm_rows)
    # every u32 that differs between any two of the 18 newest slots (counters excluded)
    diff_rows = []
    for o in range(0, SLOT, 4):
        vals = [u32(s["bn"], o) for s in S]
        if len(set(vals)) == 1 or o in (0x1858, 0x2120):
            continue
        wi, hw = window_of(o)
        name = field_at(FM, o)
        per = {}
        for ph in PHASES:
            pv = sorted({u32(b, o) for s in S if s["phase"] == ph for b in s["be"]})
            per[ph] = pv
        diff_rows.append(["0x%04x" % o, "" if wi is None else wi, "" if hw is None else "0x%08x" % hw, name,
                          "%08x" % u32(bases["day_A"], o), "%08x" % u32(bases["night_B"], o), "%08x" % u32(bases["day_C"], o),
                          "A!=B" if u32(bases["day_A"], o) != u32(bases["night_B"], o) else "",
                          "A!=C" if u32(bases["day_A"], o) != u32(bases["day_C"], o) else ""] +
                         [" ".join("%x" % x for x in per[ph][:6]) + (" ..(%d)" % len(per[ph]) if len(per[ph]) > 6 else "")
                          for ph in PHASES])
    wcsv(outp("be_diff_ABC.csv"), ["be_offset", "dma_window", "register", "field", "A2_day", "B2_night", "C2_day_after_night",
                                   "A_vs_B", "A_vs_C"] + [f"values_in_{ph}_all_slots" for ph in PHASES], diff_rows)
    nz_rows = []
    for o in range(0, SLOT, 4):
        v = [u32(bases[k], o) for k in ("day_A", "day_C", "night_B")]
        if any(v):
            wi, hw = window_of(o)
            name = field_at(FM, o)
            nz_rows.append(["0x%04x" % o, "" if wi is None else wi, "" if hw is None else "0x%08x" % hw, name] +
                           ["%08x" % x for x in v])
    wcsv(outp("be_words_nonzero.csv"), ["be_offset", "dma_window", "register", "field", "day_A2", "day_C2", "night_B2"], nz_rows)
    nonzero_unmapped = sorted({o for s in S for b in s["be"] for o in range(SLOT) if b[o] and o not in covered})
    chk("every_nonzero_byte_inside_a_mapped_field", 1 if not nonzero_unmapped else 0, 1,
        " ".join("%04x" % o for o in nonzero_unmapped[:40]))

    # AWB / ELSC per sample (text vs BE)
    awb_rows = []
    for s in S:
        f = s["f"]
        tc, enc = text_ccm(f)
        awb_rows.append([s["id"], s["local"], f["AWB.co_temp"], f["AWB.sat"], f["AWB.ccm_en"], f["AWB.sat_type"],
                         f["AWB.r_gain"], f["AWB.b_gain"], f["DGN.wb_gain_r"], f["DGN.wb_gain_b"],
                         be_wb(s["bn"])["r"], be_wb(s["bn"])["b"], short(tc), enc, short([x / 2 for x in be_ccm(s["bn"])]),
                         u32(s["bn"], 0x1474) >> 31, f["CSC.saturation"], u8(s["bn"], 0x8C2),
                         short([[f[f"ELSC.coef{j}[{r}]"] for j in range(6)] for r in range(3)]),
                         short(be_elsc(s["bn"])[0]), "%d %d %d" % (f["ELSC.r_max"], f["ELSC.g_max"], f["ELSC.b_max"]),
                         "%d %d %d" % be_elsc(s["bn"])[1]])
    wcsv(outp("awb_ccm_elsc.csv"), ["sample", "local_time", "co_temp", "awb_sat", "ccm_en", "sat_type", "text_r_gain_x256",
                                    "text_b_gain_x256", "text_wb_gain_r", "text_wb_gain_b", "be_wb_r", "be_wb_b", "text_ccm",
                                    "text_ccm_encoding", "be_ccm_div2", "be_ccm_enable", "csc_saturation", "be_08c2",
                                    "text_elsc_coef", "be_elsc_coef", "text_elsc_max", "be_elsc_max"], awb_rows)

    # ---------------------------------------------------------------- 10. replay assets
    rep = {"note": "BE slot images (0x2400 B) and FE images (0x100 B) copied unchanged from the newest slot of a steady "
                   "sample. A replayer writes its own frame number (BE 0x1858, 0x2120 = frame+1, FE 0x08), the sync "
                   "records (data + update flags), the gains and (optionally) WB/CCM every frame; see be_field_map.csv.",
           "assets": {}}
    for name, sid in (("be_day_base.bin", "A2s1"), ("be_dayC_base.bin", "C2s1"), ("be_night_base.bin", "B2s1")):
        s = BYID[sid]
        open(outp(os.path.join("replay", name)), "wb").write(s["bn"])
        lines, code, _ = sync_values(s["bn"])
        rep["assets"][name] = {"sample": sid, "uptime_s": round(s["t"], 3), "local_time": s["local"], "slot": s["kn"],
                               "frame": u32(s["bn"], 0x1858), "sha256": hashlib.sha256(s["bn"]).hexdigest(),
                               "ae": {"lines": lines, "int_time_us": u32(s["bn"], 0x20CC), "gain_code": code,
                                      "again_x1024": u32(s["bn"], 0x20F4), "isp_dgain_x4096": u32(s["bn"], 0x20AC),
                                      "iso": u32(s["bn"], 0x20C8)},
                               "awb": {"wb": be_wb(s["bn"]), "ccm_x512_row_major_c00_to_c22": be_ccm(s["bn"]), "ccm_enable": u32(s["bn"], 0x1474) >> 31,
                                       "co_temp_text": s["f"]["AWB.co_temp"]},
                               "identical_to_other_slots_of_sample_except_counters":
                                   all(all(u32(b, o) == u32(s["bn"], o) for o in range(0, SLOT, 4) if o not in (0x1858, 0x2120))
                                       for b in s["be"])}
    for name, sid in (("fe_day.bin", "A2s1"), ("fe_night.bin", "B2s1")):
        s = BYID[sid]
        open(outp(os.path.join("replay", name)), "wb").write(s["fe"])
        rep["assets"][name] = {"sample": sid, "frame": u32(s["fe"], 8), "sha256": hashlib.sha256(s["fe"]).hexdigest(),
                               "words": {"0x08 frame": u32(s["fe"], 8), "0x12 u16": u16(s["fe"], 0x12),
                                         "0x14 hts": u32(s["fe"], 0x14), "0x18 vts": u32(s["fe"], 0x18)}}
    fe_same = all(s["fe"][:8] + s["fe"][12:] == S[0]["fe"][:8] + S[0]["fe"][12:] for s in S)
    chk("fe_identical_except_frame_number", 1 if fe_same else 0, 1)
    chk("fe_stat_all_ff", sum(1 for s in S if s["fe_stat"] == b"\xff" * 8), 18)
    rep["per_frame_fields"] = [r[0] + " " + r[4] for r in fm_rows if r[11].startswith(("AE", "AWB", "counter"))]
    with open(outp(os.path.join("replay", "replay_assets.json")), "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)

    # ---------------------------------------------------------------- 11. checks + timebase
    meta = {"utc_offset_s (UTC seconds of day = uptime + offset)": [round(off_lo, 3), round(off_hi, 3)],
            "samples": {s["id"]: {"uptime_s": round(s["t"], 3), "local_time_CST": s["local"], "newest_slot": s["kn"],
                                  "frame": u32(s["bn"], 0x1858)} for s in S},
            "ae_gain_split_rows [id, sys_gain, again, pred, isp_dgain, pred, iso, ae_target, pred]": ae_rows,
            "dn_matches": {f"{k[0]} half {k[1]}": {"utc": hms(v["utc"]), "avg_luma": v["luma"], "RG": v["RG"], "BG": v["BG"],
                                                     "state": v["state"]} for k, v in dn_match.items()}}
    with open(outp("checks.json"), "w", encoding="utf-8") as f:
        json.dump({"checks": checks, "meta": meta}, f, indent=1)
    with open(os.path.join(out, "SHA256SUMS"), "w", encoding="utf-8", newline="\n") as f:
        for name in written + ["run3_isp_analyze.py"]:
            pth = os.path.join(out, name)
            if os.path.exists(pth):
                f.write("%s  %s\n" % (hashlib.sha256(open(pth, "rb").read()).hexdigest(), name.replace(os.sep, "/")))
    bad = {k: v for k, v in checks.items() if v["pass"] != v["total"]}
    for k, v in checks.items():
        print("%-48s %4d / %-4d %s" % (k, v["pass"], v["total"], "" if v["pass"] == v["total"] else "<-- " + v["detail"][:150]))
    print(f"{len(written)} files -> {out}; utc offset {off_lo:.3f}..{off_hi:.3f}; {len(bad)} checks not at 100 %")


if __name__ == "__main__":
    sys.exit(main())
