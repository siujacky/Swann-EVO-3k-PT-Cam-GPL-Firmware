#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""xm_compare.py - vf-capture's device calls (a traced run under the kernel model, tests/trace_shim.c)
against the stock app's calls straight from the xmtrace recordings (run1 + run2 decoded.json of
sdimage/xmtrace/captures, written by xmtrace_decode.py). Independent of spec/bringup.json and
tools/gen_vseq.py, which make vf-capture's argument images (src/vseq_gen.c) and the kernel model's
reference (tests/rec_run2.c): an error there cannot hide here.

  A  bring-up (media thread): vf-capture's calls aligned in order with the recorded media thread
     (run2, from its first /dev/i2c-0 open to its first VENC_QUERY_STATUS). For every matched call:
     the open flags, the _IO value, the input bytes of _IOW/_IOWR requests word by word. A word
     may differ only where run1 and run2 differ (per-run bytes: pointers, stack garbage, time) or
     where DEVIATIONS.md documents the change (PATCHES below, with vf-capture's value checked).
     Every recorded call that vf-capture does not make must be one of the documented skips (SKIPS).
  B  run time (all threads): every (device, request) vf-capture uses exists in the recording, or is
     documented (RUNTIME_NEW); _IO values equal the recorded ones; device opens use the recorded
     flags; the MJPEG channel (VENC 2) is not used at run time unless --snap 1 (D15).
  C  sensor writes: vf-capture's = the first 186 recorded ones, in order; the rest of the recorded
     writes = the two mirror/flip passes of D16.
  D  teardown: VPSS_EXIT, VI_EXIT, SYS_EXIT, VB_EXIT in the recorded order with the recorded values.

usage: xm_compare.py --run1 <decoded.json> --run2 <decoded.json> --trace <trace> [--be regs|zero|none|vendor]
                     [--snap 0|1] [--verbose]
Exit 0 = no unexplained difference.
"""
import argparse
import collections
import json
import sys

VENC_QUERY_STATUS = 0x80584508
I2C_SLAVE_FORCE = 0x0706
I2C_RDWR = 0x0707

VB_GET_BUFFER_CONFIG, VB_SET_CONFIG, VPSS_SET_OCHN_CFG = 0xc040420f, 0x40c84209, 0x4034500a
VENC_CREATE_CHN, VENC_SET_CHN_ATTR, VENC_SET_RC_PARAM = 0x40684500, 0x40684530, 0x41104502
VENC_GET_CHN_ATTR, VENC_GET_RC_PARAM, SYS_MOD_CTRL, MMB_FLUSH = 0xc0684531, 0xc1104503, 0xc00c5915, 0x400c6432
# DEVIATIONS.md, the documented argument changes (main stream at the sensor's native size and the
# owner's rate control): (request, occurrence in the bring-up, byte offset) -> value
PATCHES = {
    (VB_GET_BUFFER_CONFIG, 0, 16): (2304, "D2"), (VB_GET_BUFFER_CONFIG, 0, 20): (1728, "D2"),
    (VB_SET_CONFIG, 0, 8): (5971968, "D3"),
    (VPSS_SET_OCHN_CFG, 0, 8): (2304, "D5"), (VPSS_SET_OCHN_CFG, 0, 12): (1728, "D5"),
    (VENC_CREATE_CHN, 0, 4): (2304, "D6"), (VENC_CREATE_CHN, 0, 8): (1728, "D6"),
    (VENC_CREATE_CHN, 0, 12): (2985984, "D6"), (VENC_CREATE_CHN, 0, 24): (2304, "D6"),
    (VENC_CREATE_CHN, 0, 28): (1728, "D6"), (VENC_CREATE_CHN, 0, 64): (40, "D6"),
    (VENC_CREATE_CHN, 0, 80): (3072, "D6"), (VENC_CREATE_CHN, 1, 64): (40, "D6"),
    (VENC_CREATE_CHN, 1, 80): (1536, "D6"),
    (VENC_SET_CHN_ATTR, 0, 4): (2304, "D7"), (VENC_SET_CHN_ATTR, 0, 8): (1728, "D7"),
    (VENC_SET_CHN_ATTR, 0, 12): (2985984, "D7"), (VENC_SET_CHN_ATTR, 0, 24): (2304, "D7"),
    (VENC_SET_CHN_ATTR, 0, 28): (1728, "D7"), (VENC_SET_CHN_ATTR, 0, 64): (40, "D7"),
    (VENC_SET_CHN_ATTR, 0, 80): (3072, "D7"), (VENC_SET_CHN_ATTR, 1, 64): (40, "D7"),
    (VENC_SET_CHN_ATTR, 1, 80): (1536, "D7"),
    (VENC_SET_RC_PARAM, 2, 232): (40, "D8"), (VENC_SET_RC_PARAM, 2, 236): (26, "D8"),
    (VENC_SET_RC_PARAM, 2, 240): (40, "D8"), (VENC_SET_RC_PARAM, 2, 244): (26, "D8"),
    (VENC_SET_RC_PARAM, 3, 232): (40, "D8"), (VENC_SET_RC_PARAM, 3, 236): (26, "D8"),
    (VENC_SET_RC_PARAM, 3, 240): (40, "D8"), (VENC_SET_RC_PARAM, 3, 244): (26, "D8"),
}
# D6: the main stream ring follows its buffer size (2304x1728x3/4, page aligned, mapped twice)
VENC0_MAP_LEN = 2 * ((2985984 + 4095) // 4096 * 4096)
# pointer words of the bring-up requests whose recorded value is the same in run1 and run2 (no
# address randomisation on the camera) but is an address in vf-capture's own memory
POINTERS = {(MMB_FLUSH, 4)}
# GET requests whose input the app leaves as stale stack (the kernel answers them; vf-capture passes
# zeros - DEVIATIONS.md "not deviations"); SYS_MOD_CTRL op 0x3e (clock get): the value word
GET_STALE = {VENC_GET_CHN_ATTR, VENC_GET_RC_PARAM}
# uninitialised struct padding in an argument the app builds: the bytes differ between recordings (run1
# and run2 0xfc, run3 0xd8) and nothing writes them (RUN3_TRACE 3.2 #5): (request, byte offset, length)
ISP_OPEN_PIPE = 0x40b44d01
PADDING = {(ISP_OPEN_PIPE, 173, 3)}

# devices whose use vf-capture leaves out (D10), and requests it does not make (D4, D9)
D10_DEVS = {"/dev/vgs", "/dev/rgn", "/dev/ai", "/dev/ao", "/dev/adec", "/dev/aenc", "/dev/acomm", "/dev/gpio",
            "/dev/npu.0"}
SKIP_REQ = {("/dev/sys", 0x80085904): "D4",          # the ISP library's PTS reads
            ("/dev/sys", 0xc040591e): "D9",          # user proc entry "xmcl.<pid>" (NPU / xmcl code)
            ("/dev/sys", 0x40185920): "D9"}          # its text
D12_REQ = {("/dev/isp", 0x80204d05), ("/dev/isp", 0x40204d06), ("/dev/mmz_userdev", MMB_FLUSH)}
# MMZ requests the vendor makes for the NPU model, the OSD (logo, font) and audio buffers
MMZ_D10 = {0xc0506d0a, 0x40506d0c, 0xc0506d14, 0xc0506d15, 0xc0506d16, 0xc0506d17}

failures = []
notes = collections.Counter()


def bad(msg):
    failures.append(msg)


def short(name):
    return (name or "").replace("XM_IOCTL_", "").split(" ")[0]


def load_rec(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["records"]


def media_window(recs):
    """the recorded media thread from its first /dev/i2c-0 open to its first VENC_QUERY_STATUS"""
    tid = next(r["tid"] for r in recs if r["type"] == "OPEN" and r.get("path") == "/dev/vb")
    t0 = next(r["t"] for r in recs if r["tid"] == tid and r["type"] == "OPEN" and r.get("path") == "/dev/i2c-0")
    tq = next(r["t"] for r in recs if r["tid"] == tid and r["type"] == "IOCTL" and r.get("req") == VENC_QUERY_STATUS)
    out = []
    for r in recs:
        if r["tid"] != tid or r["t"] < t0 or r["t"] >= tq:
            continue
        if r["type"] in ("OPEN", "CLOSE", "RW") and not r.get("path", "").startswith("/dev/"):
            continue                              # data files (vf-capture's are not device calls)
        if r["type"] in ("OPEN", "CLOSE", "IOCTL", "I2C", "RW", "MMAP", "MUNMAP"):
            out.append(r)
    return tid, out


def rkey(r):
    """alignment key of a recorded call"""
    ty = r["type"]
    if ty == "IOCTL" and r["req"] == I2C_SLAVE_FORCE:
        return ("IOCTL", r["path"], r["req"], r.get("arg"))
    if ty == "IOCTL":
        return ("IOCTL", r["path"], r["req"])
    if ty == "I2C":
        return ("I2CRD", r["path"], r["msgs"][0]["data"] if r.get("msgs") else "")
    if ty == "RW":
        return ("WRITE" if r.get("op") == "write" else "READ", r["path"], r.get("data", "") if r["path"] == "/dev/i2c-0" else "")
    return (ty, r.get("path", "-") if ty != "MUNMAP" else "-", None)


def vkey(x):
    op = x["op"]
    if op == "IOCTLV" and int(x["a"], 16) == I2C_SLAVE_FORCE:
        return ("IOCTL", x["path"], I2C_SLAVE_FORCE, int(x["inp"], 16))
    if op in ("IOCTL", "IOCTLV"):
        return ("IOCTL", x["path"], int(x["a"], 16))
    if op == "I2CRDWR":
        return ("I2CRD", x["path"], x["inp"].split(":", 1)[1] if ":" in x["inp"] else "")
    if op == "WRITE":
        return ("WRITE", x["path"], x["inp"] if x["path"] == "/dev/i2c-0" else "")
    if op == "MUNMAP":
        return ("MUNMAP", "-", None)
    return (op, x["path"], None)


def load_trace(path):
    out = []
    with open(path, errors="replace") as f:
        for ln in f:
            if ln.startswith("#"):
                continue
            p = ln.rstrip("\n").split("|")
            if len(p) < 10:
                continue
            out.append(dict(seq=int(p[0]), t=float(p[1]), role=p[2], op=p[3], path=p[4], ch=int(p[5]), a=p[6],
                            inp=p[7], out=p[8], ret=p[9]))
    return out


def occurrences(seq_, name_of):
    """occurrence index of every entry by its name"""
    cnt = collections.Counter()
    occ = []
    for e in seq_:
        n = name_of(e)
        occ.append(cnt[n])
        cnt[n] += 1
    return occ


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run1", required=True)
    ap.add_argument("--run2", required=True)
    ap.add_argument("--trace", required=True)
    ap.add_argument("--be", default="regs", choices=("regs", "zero", "none", "vendor"))
    ap.add_argument("--snap", default="0", choices=("0", "1"))
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    rec1, rec2 = load_rec(a.run1), load_rec(a.run2)
    tid2, win2 = media_window(rec2)
    tid1, win1 = media_window(rec1)
    tr = load_trace(a.trace)
    first_rt = next((x["seq"] for x in tr if x["role"] in ("stream", "feeder")), 1 << 60)
    vm = [x for x in tr if x["role"] == "media" and x["seq"] < first_rt]

    # ------------------------------------------------------------------ A: bring-up
    # run1 <-> run2 by (name, occurrence) for the per-run words
    def rname(r):                         # occurrences are counted per request number
        return r["req"] if r["type"] == "IOCTL" else r["type"]
    occ1 = occurrences(win1, rname)
    by1 = {(rname(r), o): r for r, o in zip(win1, occ1)}
    occ2 = occurrences(win2, rname)
    ri = 0
    matched = []                      # (vf entry, recorded record, occurrence)
    skipped = []
    for x in vm:
        k = vkey(x)
        j = ri
        while j < len(win2) and rkey(win2[j]) != k:
            j += 1
        if j >= len(win2):
            bad("A: vf-capture's bring-up call %s %s %s is not in the recorded media thread (in order)" % (x["op"], x["path"], x["a"]))
            continue
        skipped.extend(win2[ri:j])
        matched.append((x, win2[j], occ2[j]))
        ri = j + 1
    skipped.extend(win2[ri:])
    nwords = nper = npatch = 0
    for x, r, o in matched:
        nm = short(r.get("name")) if r["type"] == "IOCTL" else r["type"]
        rq = r.get("req")
        if r["type"] == "IOCTL" and r.get("ret", 0) not in (0, None) and r["req"] != I2C_SLAVE_FORCE:
            notes["A: recorded call returned %s: %s" % (r.get("ret"), nm)] += 1
        if x["op"] == "OPEN":
            if int(x["a"], 16) != r.get("flags", 0):
                bad("A: open %s flags 0x%x, recorded 0x%x" % (x["path"], int(x["a"], 16), r.get("flags", 0)))
        elif x["op"] == "IOCTLV":
            v = int(x["inp"], 16)
            if r.get("size", 0) != 0:
                bad("A: %s made as an _IO value call, recorded with a %d-byte argument" % (nm, r.get("size", 0)))
            elif v != r.get("arg"):
                bad("A: %s #%d value 0x%x, recorded 0x%x" % (nm, o, v, r.get("arg")))
        elif x["op"] == "IOCTL":
            req = r["req"]
            vin, rin = bytes.fromhex(x["inp"]), bytes.fromhex(r.get("before", ""))
            if len(vin) != len(rin):
                bad("A: %s #%d argument %d bytes, recorded %d" % (nm, o, len(vin), len(rin)))
                continue
            if not (req >> 30) & 1:               # _IOR: the input is stale memory
                continue
            if req in GET_STALE:
                notes["A: GET input left zero (the app: stale stack) %s" % nm] += 1
                continue
            r1 = by1.get((rq, o))
            in1 = bytes.fromhex(r1.get("before", "")) if r1 else b""
            for off in range(0, len(vin) - len(vin) % 4, 4):
                nwords += 1
                vw, rw = vin[off:off + 4], rin[off:off + 4]
                if vw == rw:
                    continue
                pad = [i for i in range(4) if any(rq == p and po <= off + i < po + pn for p, po, pn in PADDING)]
                if pad and all(i in pad or vw[i] == rw[i] for i in range(4)):
                    nper += 1                     # only the padding bytes differ
                    notes["A: padding bytes of %s differ (masked, R19)" % nm] += 1
                    continue
                if len(in1) == len(rin) and in1[off:off + 4] != rw:
                    nper += 1                     # per-run bytes (run1 and run2 differ here)
                    continue
                if (rq, off) in POINTERS or (rq == SYS_MOD_CTRL and off == 8 and rin[4] == 0x3e):
                    nper += 1
                    continue
                p = PATCHES.get((rq, o, off))
                vv = int.from_bytes(vw, "little")
                if p and vv == p[0]:
                    npatch += 1
                    notes["A: %s %s" % (p[1], nm)] += 1
                    continue
                bad("A: %s #%d +%d: vf-capture 0x%08x, recorded 0x%08x%s" % (nm, o, off, vv, int.from_bytes(rw, "little"),
                    " (documented %s value %d)" % (p[1], p[0]) if p else " (not per-run, not documented)"))
        elif x["op"] == "MMAP":
            ln, off = (int(v, 16) for v in x["a"].split()[:2])
            if ln == VENC0_MAP_LEN and r.get("len") == 0x708000 and off == r.get("off"):
                notes["A: D6 main stream ring mapping 0x%x (vendor 0x708000)" % ln] += 1
            elif ln != r.get("len") or off != r.get("off"):
                bad("A: mmap %s len 0x%x off 0x%x, recorded len 0x%x off 0x%x" % (x["path"], ln, off, r.get("len"), r.get("off")))
        elif x["op"] == "I2CRDWR":
            rd = r["msgs"][1].get("data", "") if len(r.get("msgs", [])) > 1 else ""
            if x["out"] != rd:
                notes["A: i2c read %s: model %s, recorded %s" % (x["inp"], x["out"], rd)] += 1
    # the recorded calls vf-capture does not make: each one must be a documented skip
    t_d10 = min([r["t"] for r in win2 if r["type"] == "OPEN" and r.get("path") in D10_DEVS] or [1e9])
    t_alg = min([r["t"] for r in win2 if r["type"] == "IOCTL" and (r["path"], r["req"]) in D12_REQ] or [1e9])
    t_d12_end = min([r["t"] for r in win2 if r["type"] == "IOCTL" and r["req"] == 0x00004d0c and r["t"] > t_alg] or [1e9])
    t_seed = max([r["t"] for r, in ((m[1],) for m in matched) if r["type"] == "RW"] or [1e9])
    probe_done = False
    for r in skipped:
        nm = short(r.get("name")) if r["type"] == "IOCTL" else r["type"]
        why = None
        pth = r.get("path", "")
        msg0 = r.get("msgs", [{}])[0] if r["type"] == "I2C" else {}
        if pth in D10_DEVS:
            why = "D10"
        elif r["type"] == "IOCTL" and (pth, r["req"]) in SKIP_REQ:
            why = SKIP_REQ[(pth, r["req"])]
        elif r["type"] == "IOCTL" and r["req"] == I2C_SLAVE_FORCE and r.get("arg") == 0x3f:
            why = "D1"
        elif r["type"] == "I2C" and msg0.get("addr") == 0x3f:
            why = "D1"
        elif r["type"] in ("OPEN", "CLOSE") and pth == "/dev/i2c-0" and not probe_done:
            why = "D1"                            # the GC3003 probe's own open / close
        elif r["type"] == "IOCTL" and pth == "/dev/mmz_userdev" and r["req"] in MMZ_D10 and r["t"] >= t_d10:
            why = "D10"
        elif r["type"] == "I2C" and msg0.get("data") == "3007" and r["t"] > t_seed:
            why = "D16"                           # mirror/flip passes 2 and 3: read 0x3007 ...
        elif r["type"] == "RW" and pth == "/dev/i2c-0" and r["t"] > t_seed:
            why = "D16"                           # ... and their 10 writes (checked one by one in C)
        if r["type"] == "IOCTL" and r["req"] == I2C_SLAVE_FORCE and r.get("arg") == 0x30:
            probe_done = True
        if why is None:
            bad("A: the recorded media-thread call %s %s (0x%08x) at %.4f s is not made by vf-capture and not documented" % (
                r["type"], nm if r["type"] == "IOCTL" else pth, r.get("req", 0) or 0, r["t"]))
        else:
            notes["A: skipped (%s) %s %s" % (why, r["type"], nm if r["type"] == "IOCTL" else pth)] += 1
    nfiles = sum(1 for r in rec2 if r["tid"] == tid2 and r["type"] == "OPEN" and not r.get("path", "").startswith("/dev/")
                 and win2 and win2[0]["t"] <= r["t"] < win2[-1]["t"])
    if nfiles:
        notes["A: data files the vendor's media thread opens in the window (model, logo, font): not device calls"] += nfiles
    print("A bring-up: %d vf-capture calls matched in order against %d recorded media-thread calls (run2 tid %d); "
          "%d skipped; %d input words compared (%d per-run, %d documented changes)" % (
              len(matched), len(win2), tid2, len(skipped), nwords, nper, npatch))

    # ------------------------------------------------------------------ B: run time
    recset = collections.defaultdict(set)
    recval = collections.defaultdict(set)
    recopen = collections.defaultdict(set)
    recwrite = collections.defaultdict(set)
    for r in rec2 + rec1:
        if r["type"] == "IOCTL":
            recset[(r["path"], r["req"])].add(r["tid"])
            if r.get("size", 0) == 0:
                recval[(r["path"], r["req"])].add(r.get("arg"))
        elif r["type"] == "I2C":
            recset[(r["path"], I2C_RDWR)].add(r["tid"])
        elif r["type"] == "OPEN" and r.get("path", "").startswith("/dev/"):
            recopen[r["path"]].add(r.get("flags", 0))
        elif r["type"] == "RW" and r.get("op") == "write":
            recwrite[r["path"]].add(r.get("data", ""))
    used = collections.defaultdict(collections.Counter)
    for x in tr:
        if x["op"] in ("IOCTL", "IOCTLV", "I2CRDWR"):
            key = (x["path"], int(x["a"], 16))
            used[key][x["role"]] += 1
            if key not in recset:
                bad("B: %s 0x%08x (%s) is not in the recording" % (x["path"], key[1], x["role"]))
            if x["op"] == "IOCTLV" and recval.get(key) and int(x["inp"], 16) not in recval[key]:
                bad("B: %s 0x%08x value %s (%s), recorded %s" % (x["path"], key[1], x["inp"], x["role"], sorted(recval[key])))
            if x["op"] == "I2CRDWR" and x["role"] != "media":
                notes["B: run-time sensor read %s (isp.sensor_readback)" % x["inp"]] += 1
        elif x["op"] == "OPEN":
            fl = int(x["a"], 16)
            if x["path"] == "/dev/mem":
                if a.be != "regs" or fl != 0x101000:
                    bad("B: open /dev/mem flags 0x%x with isp.be=%s (D11: regs only, O_RDONLY|O_SYNC)" % (fl, a.be))
                else:
                    notes["B: D11 /dev/mem read-only (isp.be=regs)"] += 1
            elif x["path"] in recopen and fl not in recopen[x["path"]]:
                bad("B: open %s flags 0x%x (%s), recorded %s" % (x["path"], fl, x["role"], sorted(recopen[x["path"]])))
            elif x["path"] not in recopen:
                bad("B: open %s (%s): the stock app never opens it" % (x["path"], x["role"]))
        elif x["op"] == "WRITE" and x["path"] != "/dev/i2c-0":
            if x["inp"] not in recwrite.get(x["path"], set()):
                bad("B: write %s to %s (%s): not a recorded write" % (x["inp"], x["path"], x["role"]))
        elif x["op"] == "WRITE" and x["role"] != "media":
            if a.be != "none":
                bad("B: sensor write %s from the %s thread with isp.be=%s (only isp.be=none writes AE over I2C)" % (x["inp"], x["role"], a.be))
            elif x["inp"][:4] not in ("3101", "3100", "4007", "3102", "401d", "4003"):
                bad("B: sensor write %s at run time: not one of the six AE registers" % x["inp"])
            else:
                notes["B: D11 AE over I2C (isp.be=none)"] += 1
        elif x["op"] == "MMAP" and x["path"] == "/dev/mem":
            notes["B: D11 /dev/mem mmap"] += 1
    rt2 = [x for x in tr if x["seq"] >= first_rt and x["ch"] == 2 and x["role"] != "media"]
    if a.snap == "0" and rt2:
        bad("B: VENC 2 (MJPEG) used at run time with snapshots off: %d calls (first %s %s)" % (len(rt2), rt2[0]["op"], rt2[0]["a"]))
    if a.snap == "1":
        ops = collections.Counter(x["a"] for x in rt2 if x["op"] in ("IOCTL", "IOCTLV"))
        if not ops.get("0x40044504") or not ops.get("0x40d04527"):
            bad("B: snapshots on, but VENC 2 got START_RECV %d / SEND_FRAME %d" % (ops.get("0x40044504", 0), ops.get("0x40d04527", 0)))
        notes["B: D15 VENC 2 at run time: %s" % ", ".join("%s x%d" % kv for kv in sorted(ops.items()))] += 1
    print("B run time: %d distinct (device, request) pairs used, all checked against both recordings" % len(used))

    # ------------------------------------------------------------------ C: sensor writes
    rw = [r for r in rec2 if r["type"] == "RW" and r.get("path") == "/dev/i2c-0" and r.get("op") == "write"]
    vw = [x for x in tr if x["op"] == "WRITE" and x["path"] == "/dev/i2c-0" and x["role"] == "media"]
    for k, x in enumerate(vw):
        if k >= len(rw) or rw[k].get("data") != x["inp"]:
            bad("C: sensor write #%d %s, recorded %s" % (k, x["inp"], rw[k].get("data") if k < len(rw) else "-"))
            break
    rest = [r.get("data") for r in rw[len(vw):]]
    d16 = ["300602", "300b00", "300700", "300b01", "300600", "300602", "300b00", "300700", "300b01", "300600"]
    if len(vw) != 186 or rest != d16:
        bad("C: %d sensor writes; the recorded ones vf-capture leaves out are %s, not the D16 mirror passes" % (len(vw), rest))
    print("C sensor writes: %d identical to the first recorded ones; left out: %d = the D16 mirror/flip passes" % (len(vw), len(rest)))

    # ------------------------------------------------------------------ D: teardown
    names = {0x5001: "VPSS_EXIT", 0x4902: "VI_EXIT", 0x5901: "SYS_EXIT", 0x420a: "VB_EXIT"}
    tdv = [(names[int(x["a"], 16)], int(x["inp"], 16)) for x in tr if x["role"] == "media" and x["seq"] > first_rt and
           x["op"] == "IOCTLV" and int(x["a"], 16) in names]
    last_t = max(r["t"] for r in rec2)
    tdr = [(names[r["req"]], r.get("arg")) for r in rec2 if r["type"] == "IOCTL" and r["req"] in names and r["t"] > last_t - 5]
    if tdv != tdr:
        bad("D: teardown %s, recorded %s" % (tdv, tdr))
    print("D teardown: %s (recorded: %s)" % (" ".join("%s(%d)" % t for t in tdv), " ".join("%s(%d)" % t for t in tdr)))

    print("documented differences seen:")
    for k, v in sorted(notes.items()):
        print("   %4d x %s" % (v, k))
    if failures:
        print("UNEXPLAINED (%d):" % len(failures))
        for f in failures[:60]:
            print("   " + f)
    print("== xm_compare: %s" % ("PASS" if not failures else "FAIL (%d)" % len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
