#!/usr/bin/env python3
"""run_tests.py - end-to-end tests of the sdflash tools against the REAL stock U-Boot lsupdate code
(run in Unicorn by lsemu.py). Needs unicorn (run_tests.sh sets up a venv); no hardware is touched.

  python -I run_tests.py [--work DIR] [--only T03a,T05,...] [-v]

Inputs (copied to WORK/inputs first, because sdimage/out is rebuilt by other work):
  sdimage/release/v0.7/rootfs.sq                  rootfs v0.7 (on our camera since 2026-11-28)
  sdimage/out/v0.6-parts/{app,data}.sq            app/data as on our camera (sha256 0b4eabef / 6badf2ec)
  sdimage/out/{app,data}.sq                       current build output (v0.8 work in progress)
  dump/sd/kernel.bin                              the stock kernel
"""
import argparse
import hashlib
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib

sys.dont_write_bytecode = True        # keep __pycache__ out of the repository
HERE = os.path.dirname(os.path.abspath(__file__))
SDFLASH = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(1, SDFLASH)
import fakeflash  # noqa: E402
import lsemu  # noqa: E402
import lsrun  # noqa: E402
from ubimg import ROOT, Img  # noqa: E402
import check_sd_update as chk  # noqa: E402  (only model_devini is used directly)

PY = sys.executable
MAKE = os.path.join(SDFLASH, "make_sd_update.py")
CHECK = os.path.join(SDFLASH, "check_sd_update.py")
PART = {n: (o, s) for n, o, s in lsemu.PARTS}
PROTECTED = [(0x000000, 0x040000), (0xFA0000, 0x1000000)]
DEV0 = b"updateEnable=0\n"
md5 = lambda b: hashlib.md5(b).digest()
sha = lambda b: hashlib.sha256(b).hexdigest()

RESULTS = []
VERBOSE = False


class Fail(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise Fail(msg)


def test(tid, desc):
    def deco(fn):
        fn.tid, fn.desc = tid, desc
        return fn
    return deco


# ---------------------------------------------------------------------------------------------
def make(args, out=None):
    cmd = [PY, "-I", MAKE] + (["--out", out] if out else []) + args
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def check(card, *extra):
    j = os.path.join(W, "chk_%d.json" % random.randrange(1 << 30))
    p = subprocess.run([PY, "-I", CHECK, card, "--json", j] + list(extra), capture_output=True, text=True)
    res = json.load(open(j)) if os.path.exists(j) else {}
    return p.returncode, res, p.stdout


def result(card, *extra):
    """check_sd_update.py --result on a card as the PC sees it after the camera ran it."""
    return check(card, "--result", *extra)


class StuckFlash(lsemu.FakeFlash):
    """write-protected chip: erase and program are accepted but change nothing."""
    def erase(self, off, ln, ctx):
        self._tick()
        self.ops.append(dict(op="erase", off=off, len=ln, parts=lsemu.ranges_part(off, ln), ctx=ctx))

    def write(self, off, buf, ctx):
        self._tick()
        self.ops.append(dict(op="write", off=off, len=len(buf), parts=lsemu.ranges_part(off, len(buf)),
                             md5="", not_erased_bytes=0, ctx=ctx))


class EraseOnlyFlash(lsemu.FakeFlash):
    """program fails (worn chip / driver fault) but erase works."""
    def write(self, off, buf, ctx):
        self._tick()
        self.ops.append(dict(op="write", off=off, len=len(buf), parts=lsemu.ranges_part(off, len(buf)),
                             md5="", not_erased_bytes=0, ctx=ctx))


def card_with(name, files):
    d = os.path.join(W, "cards", name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for n, b in files.items():
        with open(os.path.join(d, n), "wb") as f:
            f.write(b)
    return d


def raw_pkg(entries, type_=1, board=b"SWANN_2505AC_V2", secondary=b"", bad_prim_md5=False, count=None):
    """Hand-made packages for negative tests (independent of make_sd_update.py)."""
    body = b""
    for e in entries:
        n = e["name"].encode() + (b"\0" if e.get("name_nul", True) else b"")
        p = e.get("path", "t").encode() + b"\0"
        m = md5(e["data"])
        if e.get("bad_md5"):
            m = bytes([m[0] ^ 1]) + m[1:]
        body += (bytes([e.get("ftype", 4)]) + struct.pack("<I", len(n)) + n + struct.pack("<I", len(p)) + p
                 + m + struct.pack("<I", len(e["data"])) + e["data"])
    prim = bytes([len(entries) if count is None else count]) + body
    hdr = bytearray(0x80)
    struct.pack_into("<I", hdr, 0, len(prim))
    hdr[4:0x14] = bytes(16) if bad_prim_md5 else md5(prim)
    hdr[0x14:0x24] = board.ljust(16, b"\0")[:16]
    struct.pack_into("<I", hdr, 0x24, len(secondary))
    if secondary:
        hdr[0x28:0x38] = md5(secondary)
    struct.pack_into("<I", hdr, 0x38, type_)
    return bytes(hdr) + prim + secondary


def raw_agent(image):
    """TYPE 2 ("Agent") package: the primary image is written raw to swann."""
    hdr = bytearray(0x80)
    struct.pack_into("<I", hdr, 0, len(image))
    hdr[4:0x14] = md5(image)
    hdr[0x14:0x24] = b"SWANN_2505AC_V2\0"
    struct.pack_into("<I", hdr, 0x38, 2)
    return bytes(hdr) + image


def fake_squashfs(n, tag=b"x"):
    b = bytearray((tag * (n // len(tag) + 1))[:n])
    b[0:4] = b"hsqs"
    struct.pack_into("<Q", b, 40, n)
    return bytes(b)


def emulate(card, flash, boots=3, **kw):
    t = time.time()
    s = lsrun.run(card, flash, boots=boots, **kw)
    s["wall"] = time.time() - t
    if VERBOSE:
        for b in s["boots"]:
            print("      boot %d stop=%s ops=%s" % (b["boot"], b["stop"],
                  ["%s %#x+%#x" % (o["op"], o["off"], o["len"]) for o in b["flash_modifying_ops"]]))
    return s


def mod_ops(s, boots=None):
    return [(o["op"], o["off"], o["len"]) for b in s["boots"] if boots is None or b["boot"] in boots
            for o in b["flash_modifying_ops"]]


def protected_untouched(s, initial):
    final = s["flash"]
    for a, z in PROTECTED:
        need(final[a:z] == initial[a:z], "flash %#x-%#x changed" % (a, z))
    for op, off, ln in mod_ops(s):
        for a, z in PROTECTED:
            need(not (off < z and a < off + ln), "%s %#x+%#x touches %#x-%#x" % (op, off, ln, a, z))


def part_is(final, part, image):
    off, size = PART[part]
    return final[off:off + size] == image + b"\xff" * (size - len(image))


def no_unexpected(s):
    for b in s["boots"]:
        need(not b["unexpected"], "boot %d: unexpected commands %r" % (b["boot"], b["unexpected"]))
        need(b["stop"] in ("reset", "bootdelay_process", "POWER-CUT"), "boot %d stopped: %s" % (b["boot"], b["stop"]))


def env_saves(s):
    return [e for b in s["boots"] for e in b["events"] if e["ev"] == "ENV_SAVE"]


def predicted_cover(res, s):
    """every emulated erase/write must appear in the validator's worst-case list"""
    pred = {(o["op"].lower(), o["off"], o["len"]) for o in res.get("ops", []) if o["op"] in ("ERASE", "WRITE")}
    env = [o for o in res.get("ops", []) if o["op"] == "ENV-SAVE"]
    for op, off, ln in mod_ops(s):
        if (off, ln) == (0x30000, 0x10000) and env:
            continue
        need((op, off, ln) in pred, "emulated %s %#x+%#x not predicted by check_sd_update" % (op, off, ln))


# ---------------------------------------------------------------------------------------------
@test("T00", "harness self-checks: boot.bin, vendor MD5 == MD5, dump/sd == flash_full.bin (non-private ranges)")
def t00():
    img = Img()
    emu = lsemu.LsEmu(lsemu.FakeFlash(fakeflash.stock_camera()), lsemu.FakeSD(None), img=img)
    rnd = random.Random(7)
    lens = [0, 1, 55, 56, 63, 64, 65, 1000, 4096, 65543, 1 << 20] + [rnd.randrange(1, 300000) for _ in range(6)]
    for n in lens:
        data = bytes(rnd.getrandbits(8) for _ in range(n))
        emu.uc.mem_write(0x39001000, data)
        emu.call(lsemu.VENDOR_MD5, 0x39001000, n, 0x3A000000)
        need(bytes(emu.uc.mem_read(0x3A000000, 16)) == md5(data), "vendor MD5 differs at length %d" % n)
    m = fakeflash.sd_matches_full()
    need(all(m.values()), "dump/sd images differ from flash_full.bin: %r" % m)
    need(fakeflash.stock_camera("full") == fakeflash.stock_camera("sd"), "flash built from flash_full.bin != from dump/sd")
    return "vendor MD5 == hashlib on %d lengths; %d non-private ranges of flash_full.bin identical to dump/sd" % (len(lens), len(m))


@test("T01", "make_sd_update.py refuses boot/env/config targets, oversize images, a non-stock kernel")
def t01():
    out = os.path.join(W, "t01")
    boot = os.path.join(ROOT, "dump", "sd", "boot.bin")
    big_r = os.path.join(W, "inputs", "big_rootfs.sq")
    big_d = os.path.join(W, "inputs", "big_data.sq")
    big_a = os.path.join(W, "inputs", "big_app.sq")
    for p, n in ((big_r, 0x201000), (big_d, 0x510000), (big_a, 0x3E1000)):
        open(p, "wb").write(fake_squashfs(n))
    k = bytearray(KERNEL)
    k[0x1000] ^= 1
    kmod = os.path.join(W, "inputs", "kernel_modified.bin")
    open(kmod, "wb").write(k)
    junk = os.path.join(W, "inputs", "junk.bin")
    open(junk, "wb").write(b"\x00" * 0x1000)
    # rootfs 2 MiB + data 0x4C0000, no kernel: primary length ~0x6C0000, inside the type-2 window
    win_r = os.path.join(W, "inputs", "win_rootfs.sq")
    win_d = os.path.join(W, "inputs", "win_data.sq")
    open(win_r, "wb").write(fake_squashfs(0x200000))
    open(win_d, "wb").write(fake_squashfs(0x4C0000))
    missing = os.path.join(W, "inputs", "no-such-file.sq")
    cases = [
        (["--rootfs", ROOTFS, "--image", "uboot=" + boot], "boot partition"),
        (["--rootfs", ROOTFS, "--image", "u-boot-ratelvxx.bin=" + boot], "boot partition"),
        (["--rootfs", ROOTFS, "--image", "boot=" + boot], "boot partition"),
        (["--rootfs", ROOTFS, "--image", "env=" + junk], "environment"),
        (["--rootfs", ROOTFS, "--image", "bootargs=" + junk], "environment"),
        (["--rootfs", ROOTFS, "--image", "config=" + junk], "config"),
        (["--rootfs", boot], "not a squashfs"),
        (["--rootfs", big_r], "larger than"),
        (["--rootfs", ROOTFS, "--data", big_d], "larger than"),
        (["--rootfs", ROOTFS, "--app", big_a], "larger than"),
        (["--rootfs", ROOTFS, "--kernel", kmod], "not byte-identical"),
        (["--rootfs", ROOTFS, "--kernel", junk, "--allow-kernel"], "zImage"),
        (["--rootfs", ROOTFS, "--image", "swann=" + junk], "only be blanked"),
        ([], "--rootfs is required"),
        (["--rootfs", missing], "cannot read"),
        (["--rootfs", os.path.join(W, "inputs")], "cannot read"),
        (["--rootfs", ROOTFS, "--kernel", missing], "not found"),
        (["--no-kernel", "--rootfs", win_r, "--data", win_d], "type byte"),
        (["--canary", "--rootfs", ROOTFS], "--canary takes no images"),
        (["--canary", "--no-otalog"], "needs OTALOG"),
    ]
    for args, why in cases:
        shutil.rmtree(out, ignore_errors=True)
        rc, so, se = make(args, out)
        need(rc == 1 and "REFUSED" in se and why in se and "Traceback" not in se,
             "not refused (%s): rc=%d %s" % (args, rc, se.strip()[-200:]))
        need(not os.path.exists(os.path.join(out, "UPDATE.bin")), "UPDATE.bin written despite refusal (%s)" % args)
    # explicit --allow-kernel works, and the validator then insists on --allow-kernel too
    shutil.rmtree(out, ignore_errors=True)
    rc, so, se = make(["--rootfs", ROOTFS, "--kernel", kmod, "--allow-kernel"], out)
    need(rc == 0, "--allow-kernel build failed: %s" % se)
    rc1, r1, _ = check(out)
    rc2, r2, _ = check(out, "--allow-kernel")
    need(rc1 == 1 and rc2 == 0, "validator kernel policy: rc %d / %d" % (rc1, rc2))
    rc, so, se = make(["--rootfs", ROOTFS], out)
    need(rc == 1 and "--force" in se, "existing package overwritten without --force")
    # in-process: the serializer itself refuses the U-Boot name and out-of-window ranges
    sys.path.insert(0, SDFLASH)
    import make_sd_update as m
    for bad in ([("u-boot-ratelvxx.bin", b"x" * 16, 4), ("data.squashfs", b"", 0)],
                [("bootargs", b"x", 4), ("data.squashfs", b"", 0)],
                [("data.squashfs", b"x" * 0x500001, 4)],
                [("rootfs.squashfs", b"x", 4)],
                [("rootfs.squashfs", fake_squashfs(0x200000), 4), ("data.squashfs", fake_squashfs(0x4C0000), 4)]):
        try:
            m.build_package(bad)
            raise Fail("build_package accepted %r" % [(e[0], len(e[1])) for e in bad])
        except m.Refused:
            pass
    # the guard covers exactly (0x680000, 0x6E0000]: both edges, in the serializer and in the re-parser
    for plen, bad in ((0x680000, False), (0x680001, True), (0x6E0000, True), (0x6E0001, False)):
        try:
            m.check_type2_window(plen)
            need(not bad, "type-2 window guard let %#x through" % plen)
        except m.Refused:
            need(bad, "type-2 window guard refused %#x" % plen)
    prim = (bytes([2]) + m.entry_bytes("rootfs.squashfs", fake_squashfs(0x200000), 4)
            + m.entry_bytes("data.squashfs", fake_squashfs(0x4C0000), 4))
    hdr = bytearray(0x80)
    struct.pack_into("<I", hdr, 0, len(prim))
    hdr[4:0x14] = md5(prim)
    hdr[0x14:0x24] = b"SWANN_2505AC_V2\0"
    struct.pack_into("<I", hdr, 0x38, 1)
    try:
        m.reparse(bytes(hdr) + prim)
        raise Fail("reparse accepted a primary length of %#x (type-2 window)" % len(prim))
    except m.Refused as e:
        need("type byte" in str(e), "reparse refused for another reason: %s" % e)
    return ("%d refusals by the CLI (no tracebacks) + 5 by the serializer; type-2 window edges exact; "
            "--allow-kernel needs the validator's --allow-kernel too" % len(cases))


@test("T02", "check_sd_update.py fails hand-made dangerous/broken packages; the emulator confirms the danger")
def t02():
    k, r, d = KERNEL, ROOTFS_B, DATA6
    E = lambda n, b, **kw: dict(name=n, data=b, **kw)
    base = [E("rootfs.squashfs", r), E("data.squashfs", d)]
    cases = {
        "uboot":    ({"dev.ini": DEV0, "OTALOG": b"", "UPDATE.bin": raw_pkg([E("u-boot-ratelvxx.bin", b"X" * 0x100)] + base)}, "boot"),
        "spill_cfg": ({"dev.ini": DEV0, "OTALOG": b"", "UPDATE.bin": raw_pkg([E("rootfs.squashfs", r), E("data.squashfs", fake_squashfs(0x500100))])}, "config"),
        "spill_app": ({"dev.ini": DEV0, "OTALOG": b"", "UPDATE.bin": raw_pkg([E("rootfs.squashfs", fake_squashfs(0x210000)), E("data.squashfs", d)])}, "past the erased"),
        "no_data":  ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg([E("rootfs.squashfs", r)])}, "REJECT"),
        "board":    ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg(base, board=b"SWANN_2505AC_V3")}, "REJECT"),
        "prim_md5": ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg(base, bad_prim_md5=True)}, "REJECT"),
        "type2":    ({"dev.ini": DEV0, "UPDATE.bin": raw_agent(b"hsqs" + b"\x11" * 0x1000)}, "type"),
        "secondary": ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg(base, secondary=b"hsqs" + b"\x22" * 0x1000)}, "secondary"),
        "no_nul":   ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg([E("rootfs.squashfs", r, name_nul=False), E("data.squashfs", d)])}, ""),
        "no_devini": ({"UPDATE.bin": raw_pkg(base)}, "undefined"),
        "custom":   ({"dev.ini": b"updateEnable=1\nupdateFwVer=1\nupdateFwBin=cctv.bin\n", "cctv.bin": raw_pkg(base)}, "never deletes"),
        "overflow": ({"dev.ini": b"updateEnable=1\nupdateFwVer=1\nupdateFwBin=" + b"A" * 100 + b"\n", "UPDATE.bin": raw_pkg(base)}, "overflows"),
        "truncated": ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg(base)[:-1024]}, "stale RAM"),
        # all five allowed partitions together are 0xF60000 bytes: only an extra (ignored) entry
        # can push a package past 16 MiB
        "too_big":  ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg([E("filler", b"\0" * 0x100000, ftype=0),
                                                                E("app.squashfs", fake_squashfs(0x3E0000)), E("rootfs.squashfs", fake_squashfs(0x200000)),
                                                                E("data.squashfs", fake_squashfs(0x500000)), E("zImage-dtb", k),
                                                                E("swann.squashfs", b"\xff" * 0x180000)])}, "16 MiB"),
        "entry_md5": ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg([E("rootfs.squashfs", r, bad_md5=True), E("data.squashfs", d)])}, "nothing"),
        "count0":   ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg(base, count=0)}, "nothing"),
        "swann64k": ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg(base + [E("swann.squashfs", b"\xff" * 0x10000)])}, "0xFF"),
        "kernel":   ({"dev.ini": DEV0, "UPDATE.bin": raw_pkg([E("zImage-dtb", k[:-1] + b"\0")] + base)}, "stock kernel"),
        # a valid type-1 package, but a corrupted type byte (1 -> 2) would write it raw into config
        "type2win": ({"dev.ini": DEV0, "OTALOG": b"", "UPDATE.bin": raw_pkg([E("rootfs.squashfs", fake_squashfs(0x200000)),
                                                                             E("data.squashfs", fake_squashfs(0x4C0000))])}, "type byte"),
        "stale":    ({"dev.ini": DEV0, "OTALOG": b"", "ota_uboot_fail": b"x", "UPDATE.bin": raw_pkg(base)}, "earlier run"),
    }
    stock = fakeflash.stock_camera()
    notes = []
    for name, (files, why) in cases.items():
        card = card_with("t02_" + name, files)
        rc, res, so = check(card)
        need(rc == 1, "%s: validator passed it" % name)
        need(why.lower() in " ".join(res.get("fail", [])).lower(), "%s: reason %r missing in %r" % (name, why, res.get("fail")))
        if name in ("uboot", "spill_cfg", "no_data", "board", "entry_md5"):
            s = emulate(card, stock, boots=2)
            no_unexpected(s)
            final = s["flash"]
            if name == "uboot":
                need(final[0:0x30000] != stock[0:0x30000], "emulator: U-Boot entry did not change boot")
                need(("erase", 0, 0x30000) in mod_ops(s), "emulator: no erase of the boot partition")
                predicted_cover(res, s)
                notes.append("u-boot entry: emulator erased+wrote 0x0-0x30000")
            elif name == "spill_cfg":
                need(final[0xFA0000:0xFA0100] != stock[0xFA0000:0xFA0100], "emulator: config not hit")
                predicted_cover(res, s)
                notes.append("data 0x500100 B: emulator wrote 256 B into config")
            else:
                need(not mod_ops(s), "emulator: %s wrote flash" % name)
                sdw = [(o["op"], o["name"]) for o in s["boots"][0]["sd_ops"] if o["op"] in ("write", "remove")]
                marker = "/ota_uboot_ok" if name == "entry_md5" else "/ota_uboot_fail"
                need(("write", marker) in sdw and ("remove", "UPDATE.bin") in sdw, "%s: card ops %r" % (name, sdw))
    return "%d broken/dangerous packages all FAIL; %s; rejected ones write nothing" % (len(cases), "; ".join(notes))


@test("T03a", "MAIN: stock kernel + v0.7 rootfs + app/data as on our camera + erase swann, on a stock camera")
def t03a():
    return main_flow("t03a", ["--rootfs", ROOTFS, "--app", APP6, "--data", DATA6P, "--erase-swann"],
                     dict(rootfs=ROOTFS_B, app=APP6_B, data=DATA6, swann=b""), keep="T03a", known=True)


@test("T03b", "MAIN (task inputs): stock kernel + v0.7 rootfs + sdimage/out app/data + erase swann")
def t03b():
    return main_flow("t03b", ["--rootfs", ROOTFS, "--app", APPO, "--data", DATAOP, "--erase-swann"],
                     dict(rootfs=ROOTFS_B, app=APPO_B, data=DATAO, swann=b""), known=False)


def main_flow(tag, args, expect, keep=None, known=None):
    out = os.path.join(W, tag)
    shutil.rmtree(out, ignore_errors=True)
    rc, so, se = make(args, out)
    need(rc == 0, "make_sd_update failed: %s" % se)
    rc, res, txt = check(out)
    need(rc == 0, "check_sd_update: %s" % res.get("fail"))
    if known is True:
        need(any("known-good set" in m for m in res["info"]) and "WARNING" not in se, "known-good set not recognised")
    elif known is False:
        need(any("not a set known" in m for m in res["warn"]) and "WARNING" in se, "mismatched set not flagged")
    stock = fakeflash.stock_camera()
    s = emulate(out, stock, boots=4, stop_when_idle=False)
    no_unexpected(s)
    b1, b2 = s["boots"][0], s["boots"][1]
    need(b1["stop"] == "reset" and b1["reset"], "boot 1 did not end with lsupdate's reset")
    con = b1["console"]
    need("OTA DONE!" in con and "ERROR" not in con, "boot 1 console: no OTA DONE / has ERROR")
    need(not env_saves(s), "environment saved")
    protected_untouched(s, stock)
    final = s["flash"]
    need(final[0x40000:0x340000] == KERNEL, "kernel partition is not the stock kernel")
    need(not [o for o in b1["flash_modifying_ops"] if o["off"] < 0x340000], "kernel was erased/written although identical")
    for part, image in expect.items():
        need(part_is(final, part, image), "%s partition != image + 0xFF" % part)
    for part in ("rootfs", "app", "data", "swann"):
        if part not in expect:
            off, size = PART[part]
            need(final[off:off + size] == stock[off:off + size], "%s changed although not in the package" % part)
    # each written image: exactly one erase + one write, 2 compares (differs, then same)
    ops1 = mod_ops(s, boots=[1])
    for part in expect:
        off, size = PART[part]
        need(ops1.count(("erase", off, size)) == 1, "%s: %d erases" % (part, ops1.count(("erase", off, size))))
    predicted_cover(res, s)
    sdw = [(o["op"], o["name"]) for o in b1["sd_ops"] if o["op"] in ("write", "remove")]
    need(sdw == [("remove", "UPDATE.bin"), ("write", "/ota_uboot_ok"), ("write", "/ota_log.txt")], "card ops %r" % sdw)
    files = s["card_files"]
    need("UPDATE.bin" not in files and files.get("ota_uboot_ok") == b"updateEnable=0\0\0", "card after: %r" % sorted(files))
    need("MD5 sum is not the same" in files.get("ota_log.txt", b"").decode("latin1"), "ota_log.txt content")
    # 2nd and later power-ons with the card still inserted: no flash access at all
    for b in s["boots"][1:]:
        need(b["stop"] == "bootdelay_process" and not b["flash_ops"], "boot %d touched flash: %r" % (b["boot"], b["flash_ops"][:3]))
        need("OTA file 'UPDATE.bin' not found!" in b["console"], "boot %d console" % b["boot"])
    rd = sum(o["len"] for o in b1["flash_ops"] if o["op"] == "read")
    er = sum(o["len"] for o in b1["flash_ops"] if o["op"] == "erase")
    wr = sum(o["len"] for o in b1["flash_ops"] if o["op"] == "write")
    if keep:
        KEEP[keep] = dict(card=out, flash=final, res=res, work=(rd, er, wr), console=b1["console_marked"],
                          otalog=files.get("ota_log.txt", b"").decode("latin1"), boots=len(s["boots"]))
    return ("package %d B, PASS; boot 1: erase %d KiB, write %d KiB, read-back %d KiB; kernel skipped; "
            "boot/env/config byte-identical; %d more power-ons with the card: no flash access"
            % (os.path.getsize(os.path.join(out, "UPDATE.bin")), er >> 10, wr >> 10, rd >> 10, len(s["boots"]) - 1))


@test("T04", "minimal: stock kernel + v0.7 rootfs only (data placeholder) on a stock camera")
def t04():
    out = os.path.join(W, "t04")
    shutil.rmtree(out, ignore_errors=True)
    rc, so, se = make(["--rootfs", ROOTFS], out)
    need(rc == 0, se)
    rc, res, _ = check(out)
    need(rc == 0, "validator: %s" % res.get("fail"))
    stock = fakeflash.stock_camera()
    s = emulate(out, stock, boots=3)
    no_unexpected(s)
    protected_untouched(s, stock)
    need(mod_ops(s) == [("erase", 0x340000, 0x200000), ("write", 0x340000, len(ROOTFS_B))], "ops %r" % mod_ops(s))
    need(part_is(s["flash"], "rootfs", ROOTFS_B), "rootfs content")
    for part in ("kernel", "app", "swann", "data"):
        off, size = PART[part]
        need(s["flash"][off:off + size] == stock[off:off + size], "%s changed" % part)
    predicted_cover(res, s)
    return "only rootfs erased+written; the type-0 data.squashfs placeholder satisfied lsupdate and was not written"


@test("T05", "our camera (v0.7 + v0.6 app/data, swann blank) with the same set: no flash write at all")
def t05():
    out = KEEP["T03a"]["card"] if "T03a" in KEEP else None
    need(out, "needs T03a")
    ours = fakeflash.our_camera(ROOTFS_B, APP6_B, DATA6)
    card = card_with("t05", {"dev.ini": DEV0, "OTALOG": b"", "UPDATE.bin": open(os.path.join(out, "UPDATE.bin"), "rb").read()})
    s = emulate(card, ours, boots=3)
    no_unexpected(s)
    need(not mod_ops(s), "flash modified: %r" % mod_ops(s))
    need(s["flash"] == ours, "flash changed")
    b1 = s["boots"][0]
    need(b1["reset"] and "OTA DONE!" in b1["console"], "no OTA DONE/reset")
    cmp = [e for e in b1["events"] if e["ev"] == "flash_md5_compare_ret"]
    need(len(cmp) == 5 and all(e["same"] == 1 for e in cmp), "compares %r" % cmp)
    KEEP["T05"] = dict(console=b1["console_marked"], otalog=s["card_files"].get("ota_log.txt", b"").decode("latin1"))
    return "5 compares 'same', 0 erase/write, UPDATE.bin deleted, ota_uboot_ok, reset; then normal boot"


@test("T06", "same card again (fresh copy) on the camera flashed in T03a: no flash write")
def t06():
    need("T03a" in KEEP, "needs T03a")
    s = emulate(KEEP["T03a"]["card"], KEEP["T03a"]["flash"], boots=3)
    no_unexpected(s)
    need(not mod_ops(s), "flash modified: %r" % mod_ops(s))
    need(s["boots"][0]["reset"], "no reset")
    return "all images compare 'same': nothing erased; package deleted, ok marker, reset"


@test("T07", "camera env without migrate_done=1: U-Boot rewrites the env once (content kept); images right")
def t07():
    need("T03a" in KEEP, "needs T03a")
    card = KEEP["T03a"]["card"]
    notes = []
    for label, md in (("migrate_done=0", "0"), ("no migrate_done", None)):
        stock = fakeflash.stock_camera(migrate_done=md)
        env0, ok0 = lsemu.env_from_flash(stock, Img())
        need(ok0, "synthetic env CRC")
        s = emulate(card, stock, boots=3)
        no_unexpected(s)
        ops = mod_ops(s)
        need(ops[:2] == [("erase", 0x30000, 0x10000), ("write", 0x30000, 0x10000)], "%s: env ops first? %r" % (label, ops[:3]))
        need(sum(1 for o in ops if o[1] == 0x30000) == 2, "%s: env written more than once" % label)
        final = s["flash"]
        env1, ok1 = lsemu.env_from_flash(final, Img())
        need(ok1, "%s: env CRC bad after the save" % label)
        changed = sorted(k for k in set(env0) | set(env1) if env0.get(k) != env1.get(k))
        need(set(changed) <= {"migrate_done", "bootarg_mtdparts", "fileaddr", "filesize"}, "%s: changed %r" % (label, changed))
        need(env1.get("migrate_done") == "1" and env1.get("wlan_mac") == fakeflash.FAKE_MAC, "%s: env content" % label)
        need(env1.get("fileaddr") == "39001000" and env1.get("filesize") == "%x" % os.path.getsize(os.path.join(card, "UPDATE.bin")),
             "%s: fileaddr/filesize of the package load expected in the saved env, got %r/%r"
             % (label, env1.get("fileaddr"), env1.get("filesize")))
        for a, z in ((0, 0x30000), (0xFA0000, 0x1000000)):
            need(final[a:z] == stock[a:z], "%s: %#x-%#x changed" % (label, a, z))
        for part, image in dict(rootfs=ROOTFS_B, app=APP6_B, data=DATA6, swann=b"").items():
            need(part_is(final, part, image), "%s: %s content" % (label, part))
        notes.append("%s: env saved once, changed %s" % (label, ",".join(changed)))
    # our own camera with migrate_done=0 would lose its 'ro' mtdparts
    ours = fakeflash.our_camera(ROOTFS_B, APP6_B, DATA6, migrate_done="0")
    s = emulate(card, ours, boots=2)
    env1, _ = lsemu.env_from_flash(s["flash"], Img())
    need(")ro" not in env1["bootarg_mtdparts"] and ")ro" in fakeflash.OUR_MTDPARTS,
         "expected the stock mtdparts (no 'ro' flags) after migration, got %r" % env1["bootarg_mtdparts"])
    notes.append("on our camera it would replace the 'ro' bootarg_mtdparts with the stock one")
    rc, _, _ = check(card, "--strict-env")
    need(rc == 1, "--strict-env did not fail")
    return "; ".join(notes) + "; check_sd_update --strict-env fails"


@test("T08", "power cut during flashing (after erase/write op 2, and op 5), then power on again")
def t08():
    need("T03a" in KEEP, "needs T03a")
    notes = []
    for cut in (2, 5):
        stock = fakeflash.stock_camera()
        s = emulate(KEEP["T03a"]["card"], stock, boots=4, power_cut_after=cut)
        no_unexpected(s)
        need(s["boots"][0]["stop"] == "POWER-CUT", "no power cut")
        need(s["boots"][1]["reset"] and s["boots"][-1]["stop"] == "bootdelay_process", "did not resume")
        protected_untouched(s, stock)
        for part, image in dict(rootfs=ROOTFS_B, app=APP6_B, data=DATA6, swann=b"").items():
            need(part_is(s["flash"], part, image), "cut %d: %s content" % (cut, part))
        notes.append("cut after op %d: resumed on the next power-on" % cut)
    return "; ".join(notes)


@test("T09", "write-protected/failing card: flashes once, then resets at every power-on without writing")
def t09():
    need("T03a" in KEEP, "needs T03a")
    stock = fakeflash.stock_camera()
    s = emulate(KEEP["T03a"]["card"], stock, boots=4, card_readonly=True, stop_when_idle=False)
    no_unexpected(s)
    need(all(b["reset"] for b in s["boots"]), "expected a reset loop")
    need(not mod_ops(s, boots=[2, 3, 4]), "later boots wrote flash")
    protected_untouched(s, stock)
    return "boot 1 flashes; boots 2-4: compare 'same', nothing written, reset again (loop until the card is removed)"


@test("T10", "card removed after the update: the next power-on boots normally")
def t10():
    need("T03a" in KEEP, "needs T03a")
    stock = fakeflash.stock_camera()
    s = emulate(KEEP["T03a"]["card"], stock, boots=2, remove_card_after_boot=1)
    no_unexpected(s)
    b2 = s["boots"][1]
    need(b2["stop"] == "bootdelay_process" and not b2["flash_ops"], "boot 2: %s %r" % (b2["stop"], b2["flash_ops"][:2]))
    return "boot 2 without card: no flash access, normal boot"


@test("T11", "dev.ini: check_sd_update's model == the native parser (file name lsupdate opens)")
def t11():
    variants = [DEV0, b"", b"\n\nupdateEnable=0\n\n", b"; cctv-sd\n",
                b"# updateEnable=0\nupdateFwVer=1\nupdateFwBin=x.bin\n",
                b"updateEnable=1\r\nupdateFwVer=1\r\nupdateFwBin=x.bin\r\n",
                b"updateEnable = 1\nupdateFwVer = 1\nupdateFwBin = x.bin\n",
                b"updateEnable=1\nupdateFwVer=1.0\nupdateFwBin=UPDATE.bin\n",
                b"updateEnable=1\nupdateFwBin=x.bin\n",
                b"updateEnable\nupdateFwVer=1\nupdateFwBin=x.bin\n",
                b"updateEnable=1\nupdateFwVer=1\nupdateFwBin=x.bin",
                b"updateEnable=0\nupdateFwVer=1\nupdateFwBin=x.bin\n"]
    stock = fakeflash.stock_camera()
    for v in variants:
        card = card_with("t11", {"dev.ini": v})
        emu = lsemu.LsEmu(lsemu.FakeFlash(stock), lsemu.FakeSD(card), img=IMG)
        emu.run_boot()
        fe = [e["file"] for e in emu.events if e["ev"] == "file_exists"]
        need(len(fe) == 2 and fe[0] == "dev.ini", "native file_exists calls %r" % fe)
        model, _ = chk.model_devini(v)
        need(model.decode("latin1") == fe[1], "dev.ini %r: native opens %r, model says %r" % (v, fe[1], model))
    return "%d dev.ini variants (CRLF, comment pitfall, spaces, no value...): identical file names" % len(variants)


def after_card(name, s, drop=()):
    """The card of an emulator run as the PC sees it afterwards, minus files the Swann firmware deletes."""
    return card_with(name, {k: v for k, v in s["card_files"].items() if k not in drop})


def eval_result(label, card, want, status=None, warn=None, fail=None, extra=()):
    rc, rr, _ = result(card, *extra)
    need(rr.get("result") == want and (rc == 0) == (want in ("SUCCESS", "CANARY OK")),
         "%s: RESULT %s (want %s) rc %d %s" % (label, rr.get("result"), want, rc, rr.get("fail")))
    st = {i["name"]: i["status"] for i in rr.get("images", [])}
    for name, prefix in (status or {}).items():
        need(st.get(name, "").startswith(prefix), "%s: %s is %r, want %r..." % (label, name, st.get(name), prefix))
    if warn:
        need(any(warn in m for m in rr.get("warn", [])), "%s: no warning %r in %r" % (label, warn, rr.get("warn")))
    if fail:
        need(any(fail in m for m in rr.get("fail", [])), "%s: no failure %r in %r" % (label, fail, rr.get("fail")))
    return rr


@test("T12", "canary probe card: accepted, then rejected before the env migration and any sf command; --result: CANARY OK")
def t12():
    out = os.path.join(W, "t12")
    shutil.rmtree(out, ignore_errors=True)
    rc, so, se = make(["--canary"], out)
    need(rc == 0, "make --canary: %s" % se)
    rc, res, _ = check(out, "--canary")
    need(rc == 0 and res.get("verdict") == "PASS" and res.get("ops") == [],
         "validator --canary: %s ops %r" % (res.get("fail"), res.get("ops")))
    rc, res, _ = check(out)
    need(rc == 1 and any("CANARY" in m for m in res.get("fail", [])), "the canary passed as a firmware card")
    if "T03a" in KEEP:
        rc, res, _ = check(KEEP["T03a"]["card"], "--canary")
        need(rc == 1, "a firmware card passed --canary")
    last = None
    for label, flash in (("stock camera", fakeflash.stock_camera()),
                         ("stock camera without migrate_done", fakeflash.stock_camera(migrate_done=None)),
                         ("our camera, migrate_done=0", fakeflash.our_camera(ROOTFS_B, APP6_B, DATA6, migrate_done="0"))):
        s = emulate(out, flash, boots=2)
        no_unexpected(s)
        b1, b2 = s["boots"][0], s["boots"][1]
        need(b1["reset"] and "Need new OTA file for new partition!" in b1["console"], "%s: boot 1 %s" % (label, b1["stop"]))
        need(not b1["flash_ops"] and not env_saves(s) and s["flash"] == flash,
             "%s: the canary touched the flash: %r" % (label, b1["flash_ops"][:3]))
        sdw = [(o["op"], o["name"]) for o in b1["sd_ops"] if o["op"] in ("write", "remove")]
        need(sdw == [("remove", "UPDATE.bin"), ("write", "/ota_uboot_fail"), ("write", "/ota_log.txt")],
             "%s: card ops %r" % (label, sdw))
        need(b2["stop"] == "bootdelay_process" and not b2["flash_ops"], "%s: boot 2 %s" % (label, b2["stop"]))
        eval_result(label, after_card("t12_after", s), "CANARY OK")
        last = s
    # the Swann firmware deletes /ota_uboot_fail when it starts: the log alone decides
    eval_result("marker deleted", after_card("t12_nomarker", last, drop=("ota_uboot_fail",)), "CANARY OK")
    # a U-Boot without the data.squashfs check (older layout) would go on to its write loop: must not pass
    log = last["card_files"]["ota_log.txt"].decode("latin1")
    i_, n_, w_, e_ = ("[\x1b[34mINFO\x1b[0m] ", "[\x1b[36mNOTICE\x1b[0m] ", "[\x1b[33mWARNING\x1b[0m] ", "[\x1b[31mERROR\x1b[0m] ")
    older = (log.split("Upgrading FW!")[0] + "Upgrading FW!\n" + w_ + "Using new partition!\n\n\n" + "=" * 40 + "\n"
             + i_ + "File Type     : 0\n" + i_ + "File Name     : cctv-sd-canary\n" + i_ + "File Path     : cctv-sd\n"
             + i_ + "MD5           : d41d8cd98f00b204e9800998ecf8427e\n" + i_ + "OTA File Size : 0\n\n"
             + e_ + "File 'cctv-sd-canary' not found in the flash memory!\n" + "=" * 40 + "\n\n" + n_ + "OTA DONE!\n")
    files = dict(last["card_files"], **{"ota_log.txt": older.encode("latin1")})
    eval_result("older lsupdate", card_with("t12_older", files), "FAILED", fail="data.squashfs")
    KEEP["T12"] = dict(otalog=log)
    return ("probe of %d B: validator --canary PASS (no flash op); real code on 3 flashes: no flash read/erase/write, "
            "no env save, fail marker + log + reset; --result CANARY OK (also without the marker); a log without "
            "the data.squashfs refusal FAILS" % os.path.getsize(os.path.join(out, "UPDATE.bin")))


@test("T13", "damaged copies: header corruptions FAIL the card check; the real code shows why (crash, swann, config)")
def t13():
    need("T03a" in KEEP, "needs T03a")
    src = KEEP["T03a"]["card"]
    files0 = {n: open(os.path.join(src, n), "rb").read() for n in os.listdir(src)}
    base = files0["UPDATE.bin"]
    stock = fakeflash.stock_camera()

    def corrupt(off, val):
        b = bytearray(base)
        b[off] = val
        return bytes(b)
    cases = (("secondary length, byte 0x27", 0x27, 0x80, "secondary"),
             ("secondary length, byte 0x24", 0x24, 0x01, "secondary"),
             ("type byte 0x38 = 2", 0x38, 0x02, "type must be 1"),
             ("primary length, byte 0x02", 0x02, base[2] ^ 1, "stale RAM"),
             ("primary MD5, byte 0x04", 0x04, base[4] ^ 1, "REJECT"),
             ("reserved byte 0x50 (ignored by U-Boot)", 0x50, 0x01, "does NOT match"),
             ("last image byte", len(base) - 1, base[-1] ^ 0x55, "REJECT"))
    for label, off, val, why in cases:
        files = dict(files0, **{"UPDATE.bin": corrupt(off, val)})
        rc, res, _ = check(card_with("t13", files))
        fails = " ".join(res.get("fail", []))
        need(rc == 1 and "does NOT match MANIFEST" in fails and why in fails,
             "%s: want MANIFEST mismatch + %r: %s" % (label, why, res.get("fail")))
        files.pop("MANIFEST.txt")                  # the structural checks alone
        rc2, res2, _ = check(card_with("t13_noman", files))
        need((rc2 == 0) == (off == 0x50), "%s without MANIFEST.txt: rc %d %s" % (label, rc2, res2.get("fail")))
    notes = ["%d corruptions: MANIFEST mismatch always; without it all but the ignored reserved byte still FAIL" % len(cases)]
    # what the real code does with them
    s = emulate(card_with("t13_s", dict(files0, **{"UPDATE.bin": corrupt(0x27, 0x80)})), stock, boots=1)
    b1 = s["boots"][0]
    need(b1["stop"].startswith("CRASH") and "UPDATE.bin" in s["card_files"], "S corruption: %s" % b1["stop"])
    protected_untouched(s, stock)
    notes.append("S=0x80000000: flashes, then crashes in the secondary MD5 with UPDATE.bin left (reset loop/hang)")
    s = emulate(card_with("t13_t", dict(files0, **{"UPDATE.bin": corrupt(0x38, 2)})), stock, boots=1)
    need(mod_ops(s) == [("erase", 0x920000, 0x180000)], "type 2: ops %r" % mod_ops(s))
    need(any(e["ev"] == "sf_error" for e in s["boots"][0]["events"]), "type 2: sf did not refuse the write")
    protected_untouched(s, stock)
    notes.append("type 2 on the 13.5 MB package: swann erased, sf refuses the write past the flash end")
    s = emulate(card_with("t13_w", {"dev.ini": DEV0, "UPDATE.bin": raw_agent(fake_squashfs(0x6C0000))}), stock, boots=1)
    need(any(op == "write" and off + ln > 0xFA0000 for op, off, ln in mod_ops(s)) and s["flash"][0xFA0000:] != stock[0xFA0000:],
         "type 2 with P=0x6C0000 did not reach config: %r" % mod_ops(s))
    notes.append("type 2 with P=0x6C0000 writes into config: why both tools refuse that length")
    return "; ".join(notes)


@test("T14", "--result: what U-Boot did, read from ota_log.txt + MANIFEST.txt (success, faults, rejections, card states)")
def t14():
    need("T03a" in KEEP, "needs T03a")
    src = KEEP["T03a"]["card"]
    files0 = {n: open(os.path.join(src, n), "rb").read() for n in os.listdir(src)}
    stock = fakeflash.stock_camera()
    ours = fakeflash.our_camera(ROOTFS_B, APP6_B, DATA6)
    rows = []
    written = {"zImage-dtb": "already identical", "rootfs.squashfs": "written and verified (1 write)",
               "app.squashfs": "written and verified (1 write)", "data.squashfs": "written and verified (1 write)",
               "swann.squashfs": "written and verified (1 write)"}
    s = emulate(src, stock, boots=1)
    eval_result("stock camera", after_card("t14", s), "SUCCESS", status=written)
    eval_result("marker deleted", after_card("t14", s, drop=("ota_uboot_ok",)), "SUCCESS")
    noman = after_card("t14_noman", s, drop=("MANIFEST.txt",))
    eval_result("no MANIFEST.txt", noman, "FAILED", fail="MANIFEST")
    eval_result("--manifest", noman, "SUCCESS", extra=("--manifest", os.path.join(src, "MANIFEST.txt")))
    rows.append("stock camera: SUCCESS (also without the marker; MANIFEST required)")
    s = emulate(src, ours, boots=1)
    eval_result("our camera", after_card("t14", s), "SUCCESS", status={n: "already identical" for n in written})
    s = emulate(src, fakeflash.stock_camera(migrate_done="0"), boots=1)
    eval_result("migrate_done=0", after_card("t14", s), "SUCCESS", status=written, warn="Migrating")
    s = emulate(src, stock, boots=3, power_cut_after=3)
    need(s["boots"][0]["stop"] == "POWER-CUT", "no power cut")
    eval_result("power cut, resumed", after_card("t14", s), "SUCCESS")
    rows.append("identical / env migration / resumed after a power cut: SUCCESS")
    s = emulate(src, stock, boots=1, flash_cls=StuckFlash)
    need("ota_uboot_ok" in s["card_files"], "write-protected chip: no ok marker")
    eval_result("write-protected chip", after_card("t14", s), "FAILED", fail="not verified",
                status={n: "NOT VERIFIED" for n in written if n != "zImage-dtb"})
    s = emulate(src, stock, boots=1, flash_cls=EraseOnlyFlash)
    eval_result("program fails", after_card("t14", s), "FAILED",
                status={"rootfs.squashfs": "NOT VERIFIED", "app.squashfs": "NOT VERIFIED", "data.squashfs": "NOT VERIFIED",
                        "swann.squashfs": "written and verified (1 write)"})
    rows.append("write-protected chip / program failure (ok marker from U-Boot): FAILED, NOT VERIFIED per image")
    b = bytearray(files0["UPDATE.bin"])
    b[0x14 + 14] = ord("3")
    s = emulate(card_with("t14_board", dict(files0, **{"UPDATE.bin": bytes(b)})), stock, boots=1)
    eval_result("board mismatch", after_card("t14", s), "FAILED", fail="Board ID does not match")
    b = bytearray(files0["UPDATE.bin"])
    b[-1] ^= 0x55                                  # inside the last image: only that entry's MD5 is wrong ...
    b[4:0x14] = md5(bytes(b[0x80:]))               # ... once the header MD5 is fixed up
    s = emulate(card_with("t14_unpack", dict(files0, **{"UPDATE.bin": bytes(b)})), stock, boots=1)
    need("ota_uboot_ok" in s["card_files"] and not mod_ops(s), "unpack failure: %r %r" % (sorted(s["card_files"]), mod_ops(s)))
    eval_result("entry MD5", after_card("t14", s), "FAILED", fail="NOTHING was written")
    rows.append("rejected / unpack failure with the ok marker: FAILED")
    eval_result("empty card", card_with("t14_empty", {}), "NO RESULT", fail="reformats")
    eval_result("unprocessed card", card_with("t14_unprocessed", files0), "NOT PROCESSED")
    s = emulate(card_with("t14_nolog", {k: v for k, v in files0.items() if k != "OTALOG"}), ours, boots=1)
    eval_result("no OTALOG", after_card("t14", s), "NO RESULT", fail="OTALOG")
    t04 = os.path.join(W, "t04")
    if os.path.isfile(os.path.join(t04, "UPDATE.bin")):
        other = {n: open(os.path.join(t04, n), "rb").read() for n in os.listdir(t04)}
        other["MANIFEST.txt"] = files0["MANIFEST.txt"]
        s = emulate(card_with("t14_other", other), stock, boots=1)
        eval_result("another package's log", after_card("t14", s), "FAILED", fail="does not belong")
    rows.append("empty (reformatted) card: NO RESULT; unprocessed: NOT PROCESSED; no OTALOG: NO RESULT; another package: FAILED")
    return "; ".join(rows)


TESTS = [t00, t01, t02, t03a, t03b, t04, t05, t06, t07, t08, t09, t10, t11, t12, t13, t14]
KEEP = {}


def main():
    global W, VERBOSE, IMG, KERNEL, ROOTFS, ROOTFS_B, APP6, APP6_B, DATA6P, DATA6, APPO, APPO_B, DATAOP, DATAO
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", default=os.environ.get("SDFLASH_WORK") or os.path.join(tempfile.gettempdir(), "sdflash_tests"))
    ap.add_argument("--only")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    W, VERBOSE = a.work, a.verbose
    os.makedirs(os.path.join(W, "inputs"), exist_ok=True)
    src = {"rootfs-v0.7.sq": "sdimage/release/v0.7/rootfs.sq", "app-v0.6.sq": "sdimage/out/v0.6-parts/app.sq",
           "data-v0.6.sq": "sdimage/out/v0.6-parts/data.sq", "app-out.sq": "sdimage/out/app.sq",
           "data-out.sq": "sdimage/out/data.sq", "kernel-stock.bin": "dump/sd/kernel.bin"}
    print("sdflash tests - work dir %s" % W)
    for dst, s in src.items():
        shutil.copyfile(os.path.join(ROOT, s), os.path.join(W, "inputs", dst))
        print("  input %-16s %s  sha256 %s" % (dst, s, sha(open(os.path.join(W, "inputs", dst), "rb").read())))
    I = lambda n: os.path.join(W, "inputs", n)
    IMG = Img()
    KERNEL = open(I("kernel-stock.bin"), "rb").read()
    ROOTFS, APP6, DATA6P, APPO, DATAOP = I("rootfs-v0.7.sq"), I("app-v0.6.sq"), I("data-v0.6.sq"), I("app-out.sq"), I("data-out.sq")
    ROOTFS_B, APP6_B, DATA6 = [open(p, "rb").read() for p in (ROOTFS, APP6, DATA6P)]
    APPO_B, DATAO = [open(p, "rb").read() for p in (APPO, DATAOP)]
    only = set(a.only.split(",")) if a.only else None
    t_all = time.time()
    for t in TESTS:
        if only and t.tid not in only:
            continue
        t0 = time.time()
        try:
            msg = t()
            ok = True
        except Fail as e:
            ok, msg = False, str(e)
        except Exception as e:            # a harness error counts as a failure
            ok, msg = False, "%s: %s" % (type(e).__name__, e)
        RESULTS.append(dict(id=t.tid, desc=t.desc, ok=ok, msg=msg, seconds=round(time.time() - t0, 1)))
        print("%s %-5s %s (%.0f s)\n        %s" % ("PASS" if ok else "FAIL", t.tid, t.desc, time.time() - t0, msg), flush=True)
    if "T03a" in KEEP:
        with open(os.path.join(W, "expected_console_T03a.txt"), "w") as f:
            f.write(KEEP["T03a"]["console"])
        with open(os.path.join(W, "expected_otalog_T03a.txt"), "w") as f:
            f.write(KEEP["T03a"]["otalog"])
    if "T05" in KEEP:
        with open(os.path.join(W, "expected_console_T05_our_camera.txt"), "w") as f:
            f.write(KEEP["T05"]["console"])
    if "T12" in KEEP:
        with open(os.path.join(W, "expected_otalog_T12_canary.txt"), "w") as f:
            f.write(KEEP["T12"]["otalog"])
    with open(os.path.join(W, "results.json"), "w") as f:
        json.dump(RESULTS, f, indent=1)
    bad = [r for r in RESULTS if not r["ok"]]
    print("%d tests, %d failed, %.0f s" % (len(RESULTS), len(bad), time.time() - t_all))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
