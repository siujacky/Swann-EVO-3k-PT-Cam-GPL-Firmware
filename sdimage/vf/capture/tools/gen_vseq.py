#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""gen_vseq.py - turn the xmtrace recordings (sdimage/vf/spec/bringup.json) into
   1. src/vseq_gen.c / src/vseq_gen.h  VENDOR DATA: the argument images the stock app passed to the
                                       bring-up ioctls (run1), byte for byte. vf-capture sends these
                                       images, patching only the fields listed in DEVIATIONS.md.
   2. data/mis4001_2304x1728_20fps.regs VENDOR DATA: the recorded MIS4001 I2C init table (run1).
   3. tests/rec_run2.c                 the TEST REFERENCE, from the OTHER run (run2): every media-thread
                                       call vf-capture must make, in order, with the recorded input
                                       bytes (masked where the spec's patch class says the bytes are
                                       per-run: garbage, user pointers, kernel pointers, timestamps,
                                       pids) and the recorded kernel replies the mock hands back.
   4. (in rec_run2.c) rec_i2c_run2[]   run2s sensor I2C writes (the mock compares them one by one).

   Generating vf-capture's images from run1 and the reference from run2 is deliberate: the two runs
   differ exactly in the per-run bytes, so a patch class that is wrong shows up as a test failure.

usage: python -I gen_vseq.py --spec <sdimage/vf/spec/bringup.json> --out <sdimage/vf/capture>
"""
import argparse
import hashlib
import json
import os
import sys

# ----------------------------------------------------------------------------------------------
# The bring-up window of the media thread: from the MIS4001 probe to the VUI set-up. Calls of
# that thread that vf-capture does NOT make (DEVIATIONS.md D1, D4, D9) are listed here.
SKIP_NAMES = {
    "SYS_GET_CUR_PTS",            # D4: the ISP library's clock reads; vf-capture uses its own clock
    "SYS_CREATE_USER_PROC",       # D9: /proc debug text of the vendor's NPU/xmcl code
    "SYS_WRITE_USER_PROC",
}
SKIP_DEVS = {"/dev/vgs", "/dev/rgn", "/dev/ai", "/dev/ao", "/dev/adec", "/dev/aenc",
             "/dev/acomm", "/dev/gpio", "/dev/npu.0"}
END_NAME = "VENC_SET_H264_VUI"    # the last bring-up call vf-capture replays (2nd occurrence)

# patch classes whose bytes differ per run (masked in the reference)
MASK_CLASSES = {"garbage", "user_ptr", "kernel_ptr", "timestamp", "pid"}


def hx(s):
    return bytes.fromhex(s) if s else b""


def c_bytes(name, data, comment=None):
    out = []
    if comment:
        out.append("/* %s */" % comment)
    out.append("const uint8_t %s[%d] = {" % (name, len(data)))
    for i in range(0, len(data), 16):
        out.append("    " + ", ".join("0x%02x" % b for b in data[i:i + 16]) + ",")
    out.append("};")
    return "\n".join(out)


def load(spec):
    with open(spec, "r", encoding="utf-8") as f:
        return json.load(f)


def media_window(recs):
    """media-thread records from the 0x30 probe (open of i2c-0 that is followed by SLAVE 0x30)
    to the 2nd VENC_SET_H264_VUI"""
    media = [r for r in recs if r.get("thread") == "media"]
    # find the probe: the 2nd open of /dev/i2c-0 (the 1st one is the GC3003 probe at 0x3f)
    opens = [i for i, r in enumerate(media) if r["type"] == "OPEN" and r.get("path") == "/dev/i2c-0"]
    if len(opens) < 2:
        sys.exit("bringup.json: no second /dev/i2c-0 open in the media thread")
    start = opens[1]
    vui = [i for i, r in enumerate(media) if r.get("name") == END_NAME]
    if len(vui) < 2:
        sys.exit("bringup.json: VENC_SET_H264_VUI not found twice")
    return media[start:vui[1] + 1]


def req_masks(requests):
    """(dev, req) -> list of (off, size) masked input byte ranges"""
    m = {}
    for key, e in requests.items():
        dev, _, req = key.rpartition(" ")
        rngs = []
        for f in e.get("fields_in", []):
            if f.get("patch") in MASK_CLASSES:
                rngs.append((f["off"], f["size"]))
        if e.get("dir") == "R":                        # _IOR: the whole input is stale memory
            rngs = [(0, e.get("size") or 0)]
        m[(dev, req)] = rngs
    return m


def gen_vseq(j, out_dir):
    """vendor argument images from run1"""
    win = media_window(j["bringup"]["run1"]["records"])
    need = {}                                     # symbol -> bytes
    count = {}
    for r in win:
        if r["type"] != "IOCTL" or r.get("dev") in SKIP_DEVS:
            continue
        nm = r.get("name", "").split(" ")[0]
        if nm in SKIP_NAMES or not r.get("in"):
            continue
        k = count.get(nm, 0)
        count[nm] = k + 1
        need["%s_%d" % (nm, k)] = hx(r["in"])
        if r.get("out") and nm in ("VENC_GET_H264_VUI",):
            need["%s_OUT_%d" % (nm, k)] = hx(r["out"])
    keep = [
        # (symbol, recorded key) - only the images vf-capture uses
        ("VSEQ_VB_GBC_MAIN", "VB_GET_BUFFER_CONFIG_0"),
        ("VSEQ_VB_GBC_VIEW", "VB_GET_BUFFER_CONFIG_1"),
        ("VSEQ_VB_GBC_AI", "VB_GET_BUFFER_CONFIG_2"),
        ("VSEQ_VB_SET_CONFIG", "VB_SET_CONFIG_0"),
        ("VSEQ_SYS_INIT", "SYS_INIT_0"),
        ("VSEQ_SYS_YUV2RGB_LINK", "SYS_SET_YUV2RGB_LINK_CFG_0"),
        ("VSEQ_SYS_OSD_LINK", "SYS_SET_OSD_LINK_CFG_0"),
        ("VSEQ_SYS_MOD_CLK_OFF", "SYS_MOD_CTRL_0"),
        ("VSEQ_SYS_MOD_CLK_24M", "SYS_MOD_CTRL_1"),
        ("VSEQ_SYS_MOD_CLK_ON", "SYS_MOD_CTRL_2"),
        ("VSEQ_SYS_MOD_RST_ON", "SYS_MOD_CTRL_3"),
        ("VSEQ_SYS_MOD_RST_OFF", "SYS_MOD_CTRL_4"),
        ("VSEQ_ISP_BIND", "ISP_BIND_FD_0"),
        ("VSEQ_ISP_OPEN_PIPE", "ISP_OPEN_PIPE_0"),
        ("VSEQ_ISP_PIPE_ATTR", "ISP_SET_PIPE_ATTR_0"),
        ("VSEQ_VI_BIND_DEV", "VI_BIND_FD_0"),
        ("VSEQ_VI_DEV_CONFIG", "VI_SET_DEV_CONFIG_0"),
        ("VSEQ_VI_MIPI", "VI_SET_MIPI_PHY_CFG_0"),
        ("VSEQ_VI_DEV_PIPE", "VI_BIND_DEV_PIPE_0"),
        ("VSEQ_VI_BIND_PIPE", "VI_BIND_FD_1"),
        ("VSEQ_VI_CREATE_PIPE", "VI_CREATE_PIPE_0"),
        ("VSEQ_VI_BIND_CHN", "VI_BIND_FD_2"),
        ("VSEQ_VI_CHN_CONFIG", "VI_SET_CHN_CONFIG_0"),
        ("VSEQ_VPSS_BIND_GRP", "VPSS_BIND_FD_0"),
        ("VSEQ_VPSS_CREATE_PIPE", "VPSS_CREATE_PIPE_0"),
        ("VSEQ_VPSS_BIND_CHN0", "VPSS_BIND_FD_1"),
        ("VSEQ_VPSS_OCHN0", "VPSS_SET_OCHN_CFG_0"),
        ("VSEQ_VPSS_BIND_CHN1", "VPSS_BIND_FD_2"),
        ("VSEQ_VPSS_OCHN1", "VPSS_SET_OCHN_CFG_1"),
        ("VSEQ_VPSS_BIND_CHN2", "VPSS_BIND_FD_3"),
        ("VSEQ_VPSS_OCHN2", "VPSS_SET_OCHN_CFG_2"),
        ("VSEQ_VENC_CREATE0", "VENC_CREATE_CHN_0"),
        ("VSEQ_VENC_CREATE1", "VENC_CREATE_CHN_1"),
        ("VSEQ_VENC_CREATE2", "VENC_CREATE_CHN_2"),
        ("VSEQ_VENC_SETATTR0", "VENC_SET_CHN_ATTR_0"),
        ("VSEQ_VENC_SETATTR1", "VENC_SET_CHN_ATTR_1"),
        ("VSEQ_VENC_RC_SET0_FIRST", "VENC_SET_RC_PARAM_0"),
        ("VSEQ_VENC_RC_SET1_FIRST", "VENC_SET_RC_PARAM_1"),
        ("VSEQ_VENC_RC_SET0_FINAL", "VENC_SET_RC_PARAM_2"),
        ("VSEQ_VENC_RC_SET1_FINAL", "VENC_SET_RC_PARAM_3"),
        ("VSEQ_VENC_START_RECV", "VENC_START_RECV_0"),
        ("VSEQ_SYS_BIND", "SYS_BIND_0"),
        ("VSEQ_VENC_VUI_SET0", "VENC_SET_H264_VUI_0"),
    ]
    h, c = [], []
    for sym, key in keep:
        if key not in need:
            sys.exit("bringup.json run1: %s missing (for %s)" % (key, sym))
        h.append("extern const uint8_t %s[%d];" % (sym, len(need[key])))
        c.append(c_bytes(sym, need[key], "run1 %s" % key))
    src_sha = hashlib.sha256(json.dumps(j["generated_from"], sort_keys=True).encode()).hexdigest()
    hdr = ("/* GENERATED by tools/gen_vseq.py from sdimage/vf/spec/bringup.json - do not edit.\n"
           " * VENDOR DATA: argument images of the stock app swann_2505ac (xmtrace run1), not\n"
           " * cctv-sd's own work. vf-capture patches only the fields DEVIATIONS.md lists.\n"
           " * source record set: %s */\n" % src_sha[:16])
    with open(os.path.join(out_dir, "src", "vseq_gen.h"), "w", newline="\n") as f:
        f.write(hdr + "#ifndef VSEQ_GEN_H\n#define VSEQ_GEN_H\n#include <stdint.h>\n" +
                "\n".join(h) + "\n#endif\n")
    with open(os.path.join(out_dir, "src", "vseq_gen.c"), "w", newline="\n") as f:
        f.write(hdr + '#include "vseq_gen.h"\n\n' + "\n\n".join(c) + "\n")
    return len(keep)


def gen_regs(j, out_dir):
    """VENDOR DATA: the MIS4001 init table (run1), with the vendor's two waits"""
    ops = j["sensor_i2c"]["run1"]
    writes = [o for o in ops if o["op"] == "write" and o.get("slave") == "0x30"]
    # the table = everything from 0x300a=01 to the write of 0x4501=f0 that follows 0x3006=00
    lines = []
    seen_stream_on = False
    n = 0
    for o in writes:
        reg, val = int(o["reg"], 16), int(o["val"], 16)
        gap = o.get("dt_ms") or 0.0
        if n == 2:
            lines.append("S 35000")                      # vendor: 35.3 ms after soft reset/standby
        if seen_stream_on:
            lines.append("S 3000")                       # vendor: 3.25 ms after stream on
            lines.append("W %04x %02x" % (reg, val))
            n += 1
            break
        lines.append("W %04x %02x" % (reg, val))
        n += 1
        if reg == 0x3006 and val == 0x00:
            seen_stream_on = True
    if n != 177:
        sys.exit("sensor table: %d writes, expected 177 (2 + 174 + 1)" % n)
    body = "\n".join(lines) + "\n"
    digest = hashlib.sha256(body.encode()).hexdigest()
    text = ("# VENDOR DATA - not cctv-sd's own work.\n"
            "# MIS4001 2304x1728 @ 20 fps (VTS 0x08ca) sensor init, as the stock camera app swann_2505ac\n"
            "# v2.3.76 sends it over /dev/i2c-0 (slave 0x30): recorded with xmtrace (run1; run2 is\n"
            "# byte-identical), sdimage/vf/spec/bringup.json \"sensor_i2c.run1\", BRINGUP_SPEC.md section 6.\n"
            "# It is the third-party table xm_mis4001_2304x1728_25fps_regs except 0x310c/0x310d (20 fps).\n"
            "# Format (vf-capture sensor.c):  W <reg hex> <value hex>  = one 3-byte write()\n"
            "#                                S <microseconds>         = sleep (the vendor's waits)\n"
            "# The AE seed (6 registers) and the mirror/flip pass that follow are vf-capture's own\n"
            "# state and live in sensor.c. Do not edit: vf-capture checks the line count and the\n"
            "# body's SHA-256 against the value in the VF-SENSOR-TABLE line.\n"
            "VF-SENSOR-TABLE 1 mis4001 2304 1728 20 writes=%d sha256=%s\n" % (n, digest)) + body + "END\n"
    with open(os.path.join(out_dir, "data", "mis4001_2304x1728_20fps.regs"), "w", newline="\n") as f:
        f.write(text)
    return n, digest


def gen_reference(j, out_dir):
    """the test reference from run2"""
    masks = req_masks(j["requests"])
    win = media_window(j["bringup"]["run2"]["records"])
    rows = []
    for r in win:
        t = r["type"]
        dev = r.get("dev") or r.get("path") or ""
        if dev in SKIP_DEVS:
            continue
        if t == "IOCTL":
            nm = r.get("name", "").split(" ")[0]
            if nm in SKIP_NAMES:
                continue
            if dev == "/dev/i2c-0":
                rows.append(("I2CSLAVE", dev, int(r["req"], 16), b"", b"", r.get("ret", 0),
                             int(r.get("arg_value", "0x0"), 16), nm, []))
                continue
            inb, outb = hx(r.get("in", "")), hx(r.get("out", "")) if "out" in r else hx(r.get("in", ""))
            mk = list(masks.get((dev, r["req"]), []))
            if nm == "SYS_MOD_CTRL" and len(inb) == 12 and inb[4] == 0x3e:
                mk.append((8, 4))                 # clock get: the app passes stack garbage as the value
            if nm == "ISP_OPEN_PIPE":
                mk.append((173, 3))               # struct padding the app never writes: 0xfc in run1/run2,
                                                  # 0xd8 in run3 (RUN3_TRACE 3.2 #5); 0 would do as well
            rows.append(("IOCTL", dev, int(r["req"], 16), inb, outb, r.get("ret", 0),
                         int(r.get("arg_value", "0x0") or "0x0", 16), nm, mk))
        elif t == "OPEN":
            p = r.get("path", "")
            if not p.startswith("/dev/") or p in SKIP_DEVS:
                continue
            rows.append(("OPEN", p, int(r.get("open_flags", "0x0"), 16), b"", b"", 0, 0, "open", []))
        elif t == "CLOSE":
            rows.append(("CLOSE", dev, 0, b"", b"", 0, 0, "close", []))
        elif t == "MMAP":
            rows.append(("MMAP", dev, int(r["len"], 16), b"", b"", 0, int(r["offset_phys"], 16), "mmap", []))
        elif t == "MUNMAP":
            rows.append(("MUNMAP", "", int(r["len"], 16), b"", b"", 0, 0, "munmap", []))
        elif t == "I2C":
            msgs = r.get("msgs", [])
            reg = msgs[0]["data"] if msgs else ""
            rd = bytes.fromhex(msgs[1]["data"]) if len(msgs) > 1 and msgs[1].get("data") else b""
            rows.append(("I2CRD", dev, int(reg or "0", 16), b"", rd, r.get("ret", 0), 0, "i2c_rdwr", []))
        elif t == "RW":
            if r.get("op") == "write" and "i2c_write" in r:
                w = r["i2c_write"]
                rows.append(("I2CWR", dev, int(w["reg"], 16), b"", b"", 3, int(w["val"], 16), "i2c_write", []))
    # drop the I2C writes from the reference rows: the mock checks them against rec_i2c_run2[]
    # (one stream, so the interleaving with the ISP thread does not matter)
    seq = [x for x in rows if x[0] not in ("I2CWR",)]
    lines = ["/* GENERATED by tools/gen_vseq.py from bringup.json run2 - do not edit. TEST REFERENCE. */",
             '#include "rec.h"', ""]
    for k, x in enumerate(seq):
        kind, dev, a, inb, outb, ret, b, nm, mk = x
        if inb:
            lines.append(c_bytes("rin_%d" % k, inb))
        if outb and kind in ("IOCTL", "I2CRD"):
            lines.append(c_bytes("rout_%d" % k, outb))
        if mk:
            lines.append("static const struct rec_mask rmask_%d[] = { %s };" % (
                k, ", ".join("{%d, %d}" % m for m in mk)))
    lines.append("const struct rec_call rec_run2[] = {")
    for k, x in enumerate(seq):
        kind, dev, a, inb, outb, ret, b, nm, mk = x
        lines.append('    { REC_%s, "%s", 0x%08xu, %s, %d, %s, %d, %d, 0x%08xu, "%s", %s, %d },' % (
            kind, dev, a & 0xffffffff,
            ("rin_%d" % k) if inb else "0", len(inb),
            ("rout_%d" % k) if (outb and kind in ("IOCTL", "I2CRD")) else "0",
            len(outb) if kind in ("IOCTL", "I2CRD") else 0,
            ret if isinstance(ret, int) else 0, b & 0xffffffff, nm,
            ("rmask_%d" % k) if mk else "0", len(mk)))
    lines.append("};")
    lines.append("const int rec_run2_n = %d;" % len(seq))
    # run2 I2C writes (all of them; vf-capture makes the first 186: table, AE seed, mirror pass 1)
    ops = j["sensor_i2c"]["run2"]
    w = [o for o in ops if o["op"] == "write" and o.get("slave") == "0x30"]
    lines.append("const struct rec_i2c rec_i2c_run2[] = {")
    for o in w:
        lines.append("    { 0x%04x, 0x%02x }," % (int(o["reg"], 16), int(o["val"], 16)))
    lines.append("};")
    lines.append("const int rec_i2c_run2_n = %d;" % len(w))
    with open(os.path.join(out_dir, "tests", "rec_run2.c"), "w", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return len(seq), len(w)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    j = load(a.spec)
    n = gen_vseq(j, a.out)
    nw, dg = gen_regs(j, a.out)
    ns, ni = gen_reference(j, a.out)
    print("vseq images: %d; sensor table: %d writes (sha256 %s); run2 reference: %d calls, %d i2c writes"
          % (n, nw, dg[:16], ns, ni))


if __name__ == "__main__":
    main()
