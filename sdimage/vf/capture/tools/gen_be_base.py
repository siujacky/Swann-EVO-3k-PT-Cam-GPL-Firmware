#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""gen_be_base.py - the vendor's own BE/FE images for vf-capture's isp.be=vendor (RUN3_DELTA R1).

Copies three recorded slots from sdimage/vf/spec/run3/isp/replay/ (made by run3_isp_analyze.py from
the run3-lit mmzdump, byte for byte) into capture/data/, next to the recorded sensor table, as
VENDOR DATA, and checks each against replay_assets.json and the facts vf-capture relies on:

  be_day_base.bin   -> data/be_day_mis4001_2304x1728.bin    (A2 frame 3097, lit day)
  be_night_base.bin -> data/be_night_mis4001_2304x1728.bin  (B2 frame 6427, forced night, lamp + IR)
  fe_day.bin        -> data/fe_mis4001.bin                  (the FE slot of A2)

Checks: sizes 0x2400 / 0x100; sha256 = replay_assets.json = the value pinned in src/bebase.c; the
sync block header {valid 1, bus 0, dev 0, delay max 3, 6 records}, every record {u32 update 0, 2, 0,
0x60, reg, 2, data, 1} with the registers in vf-capture's order, records 6..63 zero (no update flag
of the recording can reach the kernel); the ISP gain words = 4 equal Q12 values; the frame counters
(0x2120 = 0x1858 + 1, FE+0x08 = 0x1858); day = chroma 100/100 + CCM on, night = chroma 0/0 + CCM
off; no word in the MMZ window outside window 5's byte table (no buffer address).

usage: python -I gen_be_base.py --replay <spec/run3/isp/replay> --out <capture/data> [--check]
  --check: write nothing; exit 1 if the files in --out differ from what this would write
"""
import argparse
import hashlib
import json
import os
import struct
import sys

PAIRS = [("be_day_base.bin", "be_day_mis4001_2304x1728.bin", 0x2400, "day"),
         ("be_night_base.bin", "be_night_mis4001_2304x1728.bin", 0x2400, "night"),
         ("fe_day.bin", "fe_mis4001.bin", 0x100, "fe")]
REGS = [0x3101, 0x3100, 0x4007, 0x3102, 0x401D, 0x4003]
NOTICE = "VENDOR_DATA.txt"


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def check_be(name, b, kind):
    bad = []
    if u32(b, 0x1898) != 1 or [u32(b, 0x189C + 4 * i) for i in range(4)] != [0, 0, 3, 6]:
        bad.append("sync header")
    for k, reg in enumerate(REGS):
        o = 0x18AC + 32 * k
        w = [u32(b, o + 4 * i) for i in range(8)]
        if w[0] != 0:
            bad.append("record %d (0x%04x): update flag %d" % (k, reg, w[0]))
        if w[1:6] != [2, 0, 0x60, reg, 2] or w[7] != 1 or w[6] > 0xFF:
            bad.append("record %d shape %s" % (k, w))
    if any(b[0x196C:0x20AC]):
        bad.append("records 6..63 not zero")
    g = [u32(b, 0x20AC + 4 * i) for i in range(4)]
    if len(set(g)) != 1 or not 4096 <= g[0] <= 65535:
        bad.append("ISP gain words %s" % g)
    if u32(b, 0x2120) != u32(b, 0x1858) + 1:
        bad.append("frame counters")
    chroma, ccm_en = b[0x8C2:0x8C4], u32(b, 0x1474) >> 31
    if kind == "day" and (chroma != b"\x64\x64" or ccm_en != 1):
        bad.append("day: chroma %s ccm_en %d" % (chroma.hex(), ccm_en))
    if kind == "night" and (chroma != b"\x00\x00" or ccm_en != 0):
        bad.append("night: chroma %s ccm_en %d" % (chroma.hex(), ccm_en))
    if u32(b, 0x2124) != 1:
        bad.append("gamma enable")
    # no buffer addresses: no u32 word in the MMZ window (0x3c300000 + 61 MiB, where every buffer the
    # app and the kernel exchange lies) outside window 5, whose byte ramp at 0x1600 (0x3c3a3836) is
    # table data (RUN3_DELTA section 1). Words >= 0xbf000000 cannot be told from the negative ELSC
    # terms (0x4e4..) and the static byte tables of windows 4/6, so they are not tested here.
    for o in range(0, len(b), 4):
        v = u32(b, o)
        if 0x3C300000 <= v < 0x3C300000 + (61 << 20) and not 0x15BC <= o < 0x1674:
            bad.append("word 0x%04x = 0x%08x is an MMZ address" % (o, v))
    return ["%s: %s" % (name, x) for x in bad]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    with open(os.path.join(a.replay, "replay_assets.json"), encoding="utf-8") as f:
        assets = json.load(f)["assets"]
    errs, out = [], {}
    frames = {}
    for src, dst, size, kind in PAIRS:
        with open(os.path.join(a.replay, src), "rb") as f:
            b = f.read()
        sha = hashlib.sha256(b).hexdigest()
        if len(b) != size:
            errs.append("%s: %d bytes, not %d" % (src, len(b), size))
        if sha != assets[src]["sha256"]:
            errs.append("%s: sha256 %s, replay_assets.json %s" % (src, sha, assets[src]["sha256"]))
        if kind == "fe":
            if u32(b, 0x08) != frames.get("day") or len(b) != 0x100:
                errs.append("%s: frame number 0x08 = %d, not the day slot's %s" % (src, u32(b, 8), frames.get("day")))
        else:
            frames[kind] = u32(b, 0x1858)
            if frames[kind] != assets[src]["frame"]:
                errs.append("%s: frame %d, replay_assets.json %d" % (src, frames[kind], assets[src]["frame"]))
            errs += check_be(src, b, kind)
        out[dst] = (b, sha, src, assets[src].get("sample"))
    # day vs night: the words that differ (RUN3_DELTA section 1: 221, all in named fields)
    d, n = out[PAIRS[0][1]][0], out[PAIRS[1][1]][0]
    ndiff = sum(1 for o in range(0, 0x2400, 4) if d[o:o + 4] != n[o:o + 4])
    notice = (
        "VENDOR DATA - not cctv-sd's own work.\n"
        "The three .bin files here are ISP images the stock camera app swann_2505ac wrote for the xmedia\n"
        "kernel (xm_isp.ko) on this camera (MIS4001 2304x1728 @ 20 fps), recorded byte for byte with\n"
        "sdimage/mmzdump in the run3-lit session (2026-11-29, sdimage/xmtrace/captures/run3-lit), taken\n"
        "from sdimage/vf/spec/run3/isp/replay/ by capture/tools/gen_be_base.py. Like\n"
        "mis4001_2304x1728_20fps.regs (the recorded sensor table) they are vendor-derived data, shipped\n"
        "for the vendor-free stack's isp.be=vendor mode; vf-capture refuses them unless size and sha256\n"
        "are exactly these. Do not edit.\n\n")
    for dst in sorted(out):
        b, sha, src, sample = out[dst]
        notice += "%s  %6d bytes  sha256 %s  (replay/%s, run3 sample %s)\n" % (dst, len(b), sha, src, sample)
    notice += ("\nbe_day:   lit day, 2245 lines, again 2.5625x, ISP gain 1.0, ISO 256, WB 7472/8528 (4277 K), CCM on,\n"
               "          chroma 100/100, day gamma, DRC identity\n"
               "be_night: forced night with lamp + IR, 749 lines, again 1.0, ISP gain 4160, ISO 101, WB 4864/9168,\n"
               "          CCM off, chroma 0/0 (the vendor's grey night), night gamma, DRC shadow lift\n"
               "fe:       the FE slot (frame number at +0x08, 20 / HTS 3013 / VTS 2250)\n"
               "All sync update flags are 0; day and night differ in %d words (RUN3_ISP.md 4.3).\n" % ndiff)
    if errs:
        for e in errs:
            print("ERROR: " + e)
        return 1
    files = {dst: v[0] for dst, v in out.items()}
    files[NOTICE] = notice.encode()
    if a.check:
        diff = []
        for name, data in files.items():
            p = os.path.join(a.out, name)
            try:
                with open(p, "rb") as f:
                    if f.read() != data:
                        diff.append(name)
            except OSError:
                diff.append(name)
        if diff:
            print("ERROR: %s differ from gen_be_base.py's output" % ", ".join(diff))
            return 1
        print("BE/FE base images = gen_be_base.py output (%s)" % ", ".join(sorted(files)))
        return 0
    os.makedirs(a.out, exist_ok=True)
    for name, data in files.items():
        with open(os.path.join(a.out, name), "wb") as f:
            f.write(data)
    print("wrote %s; day/night differ in %d words" % (", ".join(sorted(files)), ndiff))
    for dst in sorted(out):
        print("  %s sha256 %s" % (dst, out[dst][1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
