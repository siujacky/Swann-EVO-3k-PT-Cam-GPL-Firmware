#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""be_dump_check.py - does the BE slot memory on the camera hold what vf-capture says it handed over?

For CAMERA_TEST.md V4 (isp.be=vendor): copy the ISP register buffers with mmzdump (sdimage/mmzdump, read-only
/dev/mem copy of the MMZ) while vf-capture streams, then run this on the PC. It compares every slot with the
recorded vendor images (capture/data/be_{day,night}_mis4001_2304x1728.bin) and allows only the fields
vf-capture writes per frame to differ:

  frame counters 0x1858 / 0x2120; the sync block 0x1898..0x196b (valid, header {0, 0, 3, 6}, 6 records
  {update 0/1, 2, 0, 0x60, reg, 2, data, 1}); the ISP gain 0x20ac..0x20bb and 0x38c/0x390 (the kernel
  re-patches 0x38c/0x390 of an already queued slot with the gain of a frame 2 earlier, RUN3_ISP 4.2.1);
  the AE copies 0x20c8..0x20fb; the WB words 0x374/0x378 (isp.awb_apply: Q12 with Gr/Gb = 1.0); the
  gamma enable / LUT (PQBin curve = the base's).

Also checked per slot: the 4 ISP gain words are equal and Q12 >= 1.0; the AE copies agree with the records (us =
trunc(lines x 22.222), the MIS4001 gain of the code); 0x2120 = 0x1858 + 1; the 5 slots are 5 consecutive
frames; the FE slot = the recorded FE image with the newest frame number (if the dump has it).

usage: python -I be_dump_check.py --dump vf_be.mmz [--data capture/data] [--verbose]
  a dump made on the camera:  mmzdump -n 3 -i 500 /tmp/vf_be.mmz <BE>:0xb400 <FE>:0x100
  (addresses: capture.json "isp":{"be_phys","fe_phys"} or the log line "ISP buffers: BE ...")
Exit 0: every slot matches one vendor image outside these fields and the checks hold, else 1.
"""
import argparse
import os
import struct
import sys

HDR = struct.Struct("<4sIIIQQQ")
SLOT = 0x2400
DYN = [(0x0374, 8), (0x038C, 8), (0x1858, 4), (0x1898, 4 + 16 + 6 * 32), (0x20AC, 16), (0x20C8, 8), (0x20DC, 4),
       (0x20F4, 8), (0x2120, 4), (0x2124, 4), (0x2128, 2 * 257)]
REGS = [0x3101, 0x3100, 0x4007, 0x3102, 0x401D, 0x4003]


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def again(code):
    e = (code >> 5) & 7
    return (1024 << e) + ((code & 31) << (5 + e))


def records(path):
    with open(path, "rb") as f:
        data = f.read()
    p = 0
    while p + HDR.size <= len(data):
        magic, ver, sample, idx, phys, ln, t_ns = HDR.unpack_from(data, p)
        if magic != b"MMZ1" or ver != 1 or p + HDR.size + ln > len(data):
            raise ValueError("%s: bad record at %d" % (path, p))
        p += HDR.size
        yield sample, phys, t_ns, data[p:p + ln]
        p += ln


def outside_dyn(a, b):
    return [o for o in range(SLOT) if a[o] != b[o] and not any(d <= o < d + n for d, n in DYN)]


def check_slot(s, day, night, errs, tag):
    nd, nn = outside_dyn(s, day), outside_dyn(s, night)
    if not nd:
        kind = "day"
    elif not nn:
        kind = "night"
    else:
        kind = None
        errs.append("%s: matches neither base outside the per-frame fields (%d bytes differ from day, first +0x%x; "
                    "%d from night, first +0x%x)" % (tag, len(nd), nd[0], len(nn), nn[0]))
    f = u32(s, 0x1858)
    if u32(s, 0x2120) != f + 1:
        errs.append("%s: 0x2120 = %d, not frame %d + 1" % (tag, u32(s, 0x2120), f))
    hdr = [u32(s, 0x1898), u32(s, 0x189C), u32(s, 0x18A0), u32(s, 0x18A4), u32(s, 0x18A8)]
    if hdr != [1, 0, 0, 3, 6]:
        errs.append("%s: sync header %s" % (tag, hdr))
    recs = []
    for k, reg in enumerate(REGS):
        w = [u32(s, 0x18AC + 32 * k + 4 * i) for i in range(8)]
        if w[0] not in (0, 1) or w[1:6] != [2, 0, 0x60, reg, 2] or w[7] != 1 or w[6] > 0xFF:
            errs.append("%s: record %d %s" % (tag, k, w))
        recs.append((w[0], w[6]))
    g = [u32(s, 0x20AC + 4 * i) for i in range(4)]
    if len(set(g)) != 1 or not 4096 <= g[0] <= 65535:
        errs.append("%s: ISP gain words %s" % (tag, g))
    lines = recs[1][1] << 8 | recs[0][1]
    code = recs[3][1]
    us = lines * 1000000 // 45000
    if u32(s, 0x20CC) != us or u32(s, 0x20F4) != again(code) or u32(s, 0x20F8) != 1024 or u32(s, 0x20DC) != g[0]:
        errs.append("%s: AE copies us %d again %d dgain %d ISP %d for %d lines, code %d, gain %d" % (
            tag, u32(s, 0x20CC), u32(s, 0x20F4), u32(s, 0x20F8), u32(s, 0x20DC), lines, code, g[0]))
    wb = [u32(s, 0x374), u32(s, 0x378)]
    base_wb = [u32(day if kind != "night" else night, 0x374), u32(day if kind != "night" else night, 0x378)]
    for i in range(2):
        if wb[i] != base_wb[i] and ((wb[i] & 0xFFFF) != 4096 or (wb[i] >> 16) < 4096):
            errs.append("%s: WB word %d = 0x%08x" % (tag, i, wb[i]))
    return kind, f, lines, code, g[0], u32(s, 0x20C8), wb, recs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump", required=True)
    ap.add_argument("--data", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data"))
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    with open(os.path.join(a.data, "be_day_mis4001_2304x1728.bin"), "rb") as f:
        day = f.read()
    with open(os.path.join(a.data, "be_night_mis4001_2304x1728.bin"), "rb") as f:
        night = f.read()
    with open(os.path.join(a.data, "fe_mis4001.bin"), "rb") as f:
        fe_base = f.read()
    errs, samples = [], {}
    for sample, phys, t_ns, b in records(a.dump):
        d = samples.setdefault(sample, {})
        if len(b) == 5 * SLOT:
            d["be"] = b
        elif len(b) == 0x100:
            d["fe"] = b
    if not any("be" in d for d in samples.values()):
        print("ERROR: %s holds no BE record of 5 x 0x2400 bytes" % a.dump)
        return 1
    nslots = 0
    for n in sorted(samples):
        d = samples[n]
        if "be" not in d:
            continue
        rows = []
        for k in range(5):
            s = d["be"][k * SLOT:(k + 1) * SLOT]
            rows.append(check_slot(s, day, night, errs, "sample %d slot %d" % (n, k)))
            nslots += 1
        frames = sorted(r[1] for r in rows)
        if frames != list(range(frames[0], frames[0] + 5)):
            errs.append("sample %d: slots hold frames %s, not 5 consecutive ones" % (n, frames))
        newest = max(rows, key=lambda r: r[1])
        print("sample %d: frames %d..%d, newest %s: %d lines, code %d, ISP gain %d, ISO %d, WB 0x%08x 0x%08x, base%s" % (
            n, frames[0], frames[-1], "day" if newest[0] == "day" else "night" if newest[0] == "night" else "?",
            newest[2], newest[3], newest[4], newest[5], newest[6][0], newest[6][1],
            " = every slot" if len({r[0] for r in rows}) == 1 and rows[0][0] else ""))
        if a.verbose:
            for k, r in enumerate(rows):
                print("   slot %d frame %d %s lines %d code %d gain %d records %s" % (
                    k, r[1], r[0], r[2], r[3], r[4], " ".join("%d:%02x" % x for x in r[7])))
        if "fe" in d:
            want = bytearray(fe_base)
            struct.pack_into("<I", want, 8, newest[1])
            got = d["fe"]
            # the kernel may be writing the next frame's FE slot: accept the newest or the one before
            ok = any(got == bytes(want[:8] + struct.pack("<I", newest[1] + off) + want[12:]) for off in (0, 1, -1))
            if not ok:
                errs.append("sample %d: the FE slot is not the recorded FE image with a frame number near %d (got %d)" % (
                    n, newest[1], u32(got, 8)))
    print("%d slots checked: %s" % (nslots, "all match a vendor image outside the per-frame fields" if not errs else "%d problem(s)" % len(errs)))
    for e in errs[:40]:
        print("  " + e)
    print("== be_dump_check: %s" % ("PASS" if not errs else "FAIL (%d)" % len(errs)))
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
