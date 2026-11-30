#!/usr/bin/env python3
"""check_sd_update.py - independent validator for an lsupdate SD card (the root of FAT
partition 1, or a directory that will be copied there) for the Swann SWIFI-SE3KPT stock U-Boot
2020.01 "ratelvxx" of Apr 22 2026 (boot.bin sha256 19fb74d0...; no other build is modelled).

  python -I check_sd_update.py CARD_DIR [--strict-env] [--allow-kernel] [--json OUT.json]
                                        [--uboot BOOT.BIN] [--root CCTV_ROOT] [-q]
  python -I check_sd_update.py CARD_DIR --canary       a probe card (make_sd_update.py --canary)
  python -I check_sd_update.py CARD_DIR --result [--manifest MANIFEST.txt]
                                                       after use: what did U-Boot do?

It shares no code with make_sd_update.py. It reads dev.ini and the package the way
do_lsupdate (0x3880844C) and ota_settle (0x38807DA0) do: strtok/strstr/strcpy on the dev.ini
buffer, byte-wise little-endian fields, 32-bit cursor walk over the file table, C-string
names, the hard-coded name -> flash table (0x3881E7D4). It lists every flash range lsupdate can
read, erase or write for this card (worst case: the camera's flash differs everywhere), and FAILS if

  * any package-driven erase/write touches 0x000000-0x040000 (boot + U-Boot environment)
    or 0xFA0000-0x1000000 (config), or writes past the range it erased;
  * the primary length lies in 0x680001..0x6E0000: no MD5 covers the header, and if its type
    byte were ever corrupted from 1 to 2, U-Boot would write the image raw from 0x920000 into
    config (upgrade_agent 0x38807D10; longer writes are refused by sf as past the flash end);
  * lsupdate's behaviour depends on bytes outside the files (missing dev.ini, truncated or
    over-long fields: stale RAM / stack), or a dev.ini value overflows its stack buffer;
  * the package would be rejected or would do nothing (wrong board ID, MD5, type, count 0,
    missing data.squashfs) or breaks the cctv-sd policy (only zImage-dtb = the stock kernel,
    rootfs/app/data squashfs <= partition size, swann.squashfs = full blank, type-4 entries,
    an empty type-0 data.squashfs placeholder, no secondary/agent image, <= 16 MiB,
    file name UPDATE.bin so that U-Boot deletes it and resets);
  * UPDATE.bin differs from the [check_sd_update] block of MANIFEST.txt on the card (a damaged
    copy), or results of an earlier run (ota_uboot_ok/_fail, ota_log.txt) are still on the card.

U-Boot's own environment migration (erase + write of 0x030000-0x040000 when the camera's env
does not hold migrate_done=1) is listed as CONDITIONAL: it does not depend on the package and
cannot be prevented by it. --strict-env turns it into a failure.

--canary accepts only the probe package: lsupdate rejects it at the data.squashfs check
(0x38808118), before the migration check and before any sf command, so it reads, erases and
writes no flash. --result reads ota_log.txt (and the markers) after a run and compares it with
MANIFEST.txt: "RESULT: SUCCESS" only if every image was written and verified (1-4 compare
mismatches) or already identical (0); 5 mismatches = not verified; "Fail to unpack ota file!" =
nothing written although U-Boot writes ota_uboot_ok. For a canary, "RESULT: CANARY OK" only if
the log is exactly what the verified build prints for it.

Exit status: 0 PASS / SUCCESS / CANARY OK, 1 otherwise, 2 usage error. Python 3 standard library only.
"""
import argparse
import hashlib
import json
import os
import re
import struct
import sys

# ---- model of the stock binary (VA = boot.bin offset + 0x387F8800) -------------------------
UBOOT_SHA256 = "19fb74d005b6bb08b4dd2173f9619221dcec85bc1a7b05ac117a6e460ced221a"
VA_DELTA = 0x387F8800
TABLE_VA = 0x3881E7D4            # {char *name; u32 off; u32 size} x 6, NULL-terminated
BOARD_VA = 0x3881DD52            # "SWANN_2505AC_V2"
DELIM_VA = 0x3881B910            # strtok delimiter "\n"
FLASH_TABLE = (                  # what find_part (0x38807B94) returns, by exact strcmp
    ("u-boot-ratelvxx.bin", 0x000000, 0x030000),
    ("zImage-dtb",          0x040000, 0x300000),
    ("rootfs.squashfs",     0x340000, 0x200000),
    ("app.squashfs",        0x540000, 0x3E0000),
    ("swann.squashfs",      0x920000, 0x180000),
    ("data.squashfs",       0xAA0000, 0x500000),
)
BOARD = b"SWANN_2505AC_V2"
DEVINI_ZEROED = 0x1000           # memset(0x39000000, 0, 0x1000) before fatload dev.ini
VER_BUF, BIN_BUF = 16, 0x54      # stack buffers sp+0 / sp+0x10 of do_lsupdate
PKG_MAX = 0x1000000              # package at 0x39001000, read-back buffer at 0x3A001000
FLASH_END = 0x1000000
PROTECTED = ((0x000000, 0x040000, "boot + U-Boot environment"), (0xFA0000, 0x1000000, "config"))
ENV_RANGE = (0x030000, 0x010000)
AGENT_OFF = 0x920000             # upgrade_agent: sf write <buf> 0x920000 <P>, no bound; sf refuses past 16 MiB
TYPE2_UNSAFE = (0xFA0000 - AGENT_OFF, FLASH_END - AGENT_OFF)      # (0x680000, 0x6E0000]
PART_NAMES = ((0x000000, 0x030000, "boot"), (0x030000, 0x040000, "bootargs/env"),
              (0x040000, 0x340000, "kernel"), (0x340000, 0x540000, "rootfs"),
              (0x540000, 0x920000, "app"), (0x920000, 0xAA0000, "swann"),
              (0xAA0000, 0xFA0000, "data"), (0xFA0000, 0x1000000, "config"))
# ---- cctv-sd policy ------------------------------------------------------------------------
STOCK_KERNEL_SHA256 = "4ab7ca8967dba9c7e551926dbf45320e049c171abaa9f0e182fb8c3e345b2305"
POLICY_NAMES = {"zImage-dtb", "rootfs.squashfs", "app.squashfs", "data.squashfs", "swann.squashfs"}
KNOWN_SETS = {  # rootfs/app/data sha256 sets that ran together on hardware (warning only)
    "cctv-sd v0.7 on the reference camera (rootfs v0.7 + app/data v0.6)": (
        "cf85eba26a227f763bdb01e8346372114443fcc88aeb1538662ae07ebbc064c1",
        "0b4eabef90859c906a235520ab0396737ce9c2b302fae4cc99f71a41f79dd2fb",
        "6badf2ec1af4b724bc32fdbcf011f6b9c8fd3c401dc1263df49e976ce9d74a11"),
    "cctv-sd v0.10 RAM-verified on the reference camera (rootfs v0.10 + app/data v0.8)": (
        "2fb228d290be7a0403cb860b9f2c20e6e4fd23e1a8fe7e9fea928e32e90976a4",
        "58504f63b9760a0f689377ed6905ded8384999958d6f96fa611d558bf965c14f",
        "224f10be7de5e12959dc5b490742bc9289fc1ac877ec3555bc2f29450e8ff820"),
}
RECOMMENDED_DEVINI = b"updateEnable=0\n"
CANARY_NAME = b"cctv-sd-canary"  # the probe's only entry (type 0, 0 bytes, in no flash table)
STALE_RESULTS = ("ota_uboot_ok", "ota_uboot_fail", "ota_log.txt")

# ---- what lsupdate prints into ota_log.txt (otalog_printf 0x38809098; ANSI colours removed) ---
ANSI = re.compile(r"\x1b\[[0-9;]*m")
SEP = "=" * 40
L_START = "[INFO] Start to upgrade FW, OTA file 'UPDATE.bin'..."
L_TYPE, L_BOARD = "[INFO] TYPE                 : ", "[INFO] Board ID             : "
L_PLEN, L_PMD5 = "[INFO] Primary image len    : ", "[INFO] Primary image MD5    : "
L_SLEN = "[INFO] Secondary image len  : "
L_FTYPE, L_FNAME = "[INFO] File Type     : ", "[INFO] File Name     : "
L_FMD5, L_FSIZE = "[INFO] MD5           : ", "[INFO] OTA File Size : "
RE_MISMATCH = re.compile(r'^\[INFO\] MD5 sum is not the same for the file "(.*)"!$')       # flash_matches
RE_UNPACK_MD5 = re.compile(r'^\[ERROR\] MD5 sum is not the same for the file "(.*)"!$')    # parse loop
RE_NOT_FOUND = re.compile(r"^\[ERROR\] File '(.*)' not found in the flash memory!$")
L_FLAGS = {
    "[NOTICE] Upgrading FW!": "upgrading",
    "[WARNING] Using new partition!": "using_new",
    "[WARNING] Migrating to new partition!": "migrated",
    "[ERROR] Need new OTA file for new partition!": "no_data",
    "[ERROR] Fail to unpack ota file!": "unpack_failed",
    "[NOTICE] OTA DONE!": "done",
    "[ERROR] Fail to settle files!": "settle_failed",
    "[ERROR] MD5 of image does not match!": "md5_bad",
    "[ERROR] Invalid image type!": "type_bad",
    "[ERROR] Fail to load OTA file!": "load_failed",
}
MAX_TRIES = 5                    # sl = 5 at 0x38808142; no verify after the 5th write


class Undefined(Exception):
    """lsupdate would read bytes that are not in the card's files (stale RAM / stack)."""


def parts_of(off, ln):
    return [n for a, z, n in PART_NAMES if off < z and a < off + ln] or ["beyond flash"]


def find_ci(card, name):
    return [e for e in os.listdir(card) if e.lower() == name.lower() and os.path.isfile(os.path.join(card, e))]


def exists_ci(card, name):
    return any(e.lower() == name.lower() for e in os.listdir(card))   # fs_exists: file or dir


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


# ---- do_lsupdate 0x3880844C..0x38808544: dev.ini -> package file name ----------------------
def model_devini(data):
    """Returns (name_bytes, notes). name_bytes is what do_lsupdate passes to file_exists and fatload."""
    notes = []
    if len(data) == 0:
        notes.append("dev.ini is empty: U-Boot prints \"Fail to load 'dev.ini'!\" and uses UPDATE.bin")
        return b"UPDATE.bin", notes
    buf = bytearray(max(DEVINI_ZEROED, len(data)))
    buf[:len(data)] = data
    known = len(buf)                      # bytes beyond the file but inside the zeroed 4 KiB are 0
    if len(data) >= DEVINI_ZEROED and 0 not in data:
        raise Undefined("dev.ini is >= 4 KiB with no NUL: strtok runs into stale RAM after it")

    def byte(i):
        if i >= known:
            raise Undefined("dev.ini parser reads byte %#x of its buffer, past the file and the zeroed 4 KiB" % i)
        return buf[i]

    def cstr(i):
        j = i
        while byte(j) != 0:
            j += 1
        return bytes(buf[i:j])

    enable, ver, binv = 0, b"", b""
    pos = 0
    while True:                               # U-Boot lib/string.c strtok(s, "\n")
        while byte(pos) == 0x0A:
            pos += 1
        if byte(pos) == 0:
            break
        start = pos
        while byte(pos) not in (0x0A, 0x00):
            pos += 1
        last = byte(pos) == 0
        if not last:
            buf[pos] = 0                       # *send++ = '\0'
            pos += 1
        tok = cstr(start)
        if b"updateEnable" in tok:             # strstr; then tok[strlen(key) + 1] from the TOKEN START
            enable = 1 if byte(start + 13) != 0x30 else 0
            if not tok.startswith(b"updateEnable"):
                notes.append("dev.ini line %r contains updateEnable not at its start (e.g. a comment): "
                             "U-Boot still reads the byte at offset 13 of the line" % tok)
        elif b"updateFwVer" in tok:
            v = cstr(start + 12)
            if len(v) >= VER_BUF:
                raise Undefined("updateFwVer value of %d bytes overflows U-Boot's 16-byte stack buffer" % len(v))
            ver = v
        elif b"updateFwBin" in tok:
            v = cstr(start + 12)
            if len(v) >= BIN_BUF:
                raise Undefined("updateFwBin value of %d bytes overflows U-Boot's 84-byte stack buffer" % len(v))
            binv = v
        if last:
            break
    if enable and ver and binv:
        notes.append("dev.ini enables a custom package name %r (updateEnable/updateFwVer/updateFwBin)" % binv)
        return binv, notes
    return b"UPDATE.bin", notes


# ---- ota_settle 0x38807DA0 -----------------------------------------------------------------
class Pkg:
    def __init__(self, data):
        self.d = data

    def need(self, off, n, what):
        if off < 0 or n < 0 or off + n > len(self.d):
            raise Undefined("%s: bytes %#x..%#x of the package, but the file has %#x bytes "
                            "(U-Boot would use stale RAM)" % (what, off, off + n, len(self.d)))

    def u8(self, off, what):
        self.need(off, 1, what)
        return self.d[off]

    def u32(self, off, what):
        self.need(off, 4, what)
        return self.d[off] | self.d[off + 1] << 8 | self.d[off + 2] << 16 | self.d[off + 3] << 24

    def raw(self, off, n, what):
        self.need(off, n, what)
        return self.d[off:off + n]

    def cstr(self, off, what):
        self.need(off, 1, what)
        j = self.d.find(b"\0", off)
        if j < 0:
            raise Undefined("%s: string at %#x has no NUL inside the package" % (what, off))
        return self.d[off:j]


def simulate(pkg_bytes, migrate_done_is_1):
    """Returns dict(result, ops, entries, msgs, kind, reject). ops: worst-case flash operations."""
    p = Pkg(pkg_bytes)
    r = dict(ops=[], entries=[], msgs=[], kind=None, result=None, reject=None)
    ops, msgs = r["ops"], r["msgs"]

    def op(kind, off, ln, who, cond):
        ops.append(dict(op=kind, off=off, len=ln, end=off + ln, entry=who, cond=cond, parts=parts_of(off, ln)))

    typ = p.u32(0x38, "type")
    p.cstr(0x14, "board id (printed with %s)")
    plen = p.u32(0x00, "primary length")
    p.raw(0x04, 16, "primary md5")
    slen = p.u32(0x24, "secondary length")
    if slen:
        p.raw(0x28, 16, "secondary md5")
    r.update(type=typ, primary_len=plen, secondary_len=slen)
    if not 1 <= typ <= 2:
        msgs.append("Invalid image type! -> rejected")
        r["result"], r["reject"] = 4, "type"
        return r
    if p.raw(0x14, 15, "board id") != BOARD:
        msgs.append("Board ID does not match! -> rejected")
        r["result"], r["reject"] = 4, "board"
        return r
    prim = p.raw(0x80, plen, "primary image (MD5)")
    if hashlib.md5(prim).digest() != p.raw(0x04, 16, "primary md5"):
        msgs.append("MD5 of image does not match! -> rejected")
        r["result"], r["reject"] = 4, "md5"
        return r

    def agent(off, ln, who):
        name, foff, fsz = FLASH_TABLE[4]
        op("READ", foff, ln, who, "always (compare)")
        op("ERASE", foff, fsz, who, "if the flash differs")
        op("WRITE", foff, ln, who, "if the flash differs")

    if typ == 2:
        r["kind"] = "agent"
        msgs.append("TYPE 2: the whole primary image is written raw to swann (0x920000)")
        agent(0x920000, plen, "agent (type 2)")
        r["result"] = 0
        return r
    r["kind"] = "fw"
    count = p.u8(0x80, "file count")
    if count == 0:
        msgs.append("file count 0: \"Fail to unpack ota file!\", returns 0 (ok marker), nothing written")
        r["result"] = 0
        r["unpack_failed"] = True
        return r
    base, cur = 0x80, 1
    for i in range(count):
        e = dict(index=i)
        e["ftype"] = p.u8(base + cur, "entry %d type" % i)
        nl = p.u32(base + cur + 1, "entry %d name_len" % i)
        cur += 5
        e["name_off"], e["name_len"] = base + cur, nl
        e["name"] = p.cstr(base + cur, "entry %d name" % i)
        cur += nl
        pl = p.u32(base + cur, "entry %d path_len" % i)
        cur += 4
        e["path_off"], e["path_len"] = base + cur, pl
        e["path"] = p.cstr(base + cur, "entry %d path" % i)
        cur += pl
        e["md5"] = p.raw(base + cur, 16, "entry %d md5" % i)
        e["size"] = p.u32(base + cur + 16, "entry %d size" % i)
        cur += 20
        e["data_off"] = base + cur
        data = p.raw(base + cur, e["size"], "entry %d data" % i)
        e["md5_ok"] = hashlib.md5(data).digest() == e["md5"]
        e["data"] = data
        r["entries"].append(e)
        if not e["md5_ok"]:
            msgs.append("entry %d: MD5 sum is not the same -> \"Fail to unpack ota file!\", returns 0 "
                        "(ok marker), nothing written" % i)
            r["result"] = 0
            r["unpack_failed"] = True
            return r
        cur += e["size"]
        if base + cur > len(pkg_bytes):
            raise Undefined("entry %d ends past the file" % i)
    r["end_of_entries"] = base + cur
    if not any(e["name"] == b"data.squashfs" for e in r["entries"]):
        msgs.append("no entry named data.squashfs: \"Need new OTA file for new partition!\" -> rejected "
                    "(before the migration check and before any sf command)")
        r["result"], r["reject"] = 4, "no_data"
        return r
    op("ENV-SAVE", ENV_RANGE[0], ENV_RANGE[1], "U-Boot partition migration",
       "never (camera has migrate_done=1)" if migrate_done_is_1 else
       "only if the camera's env lacks migrate_done=1")
    table = {n.encode(): (o, s) for n, o, s in FLASH_TABLE}
    for e in r["entries"]:
        hit = table.get(e["name"])
        if hit is None:
            e["action"] = "ignored: name not in lsupdate's flash table"
            continue
        if e["ftype"] not in (4, 5):
            e["action"] = "ignored: type %d (only 4 and 5 are written)" % e["ftype"]
            continue
        off, esz = hit
        who = e["name"].decode("latin1")
        e["action"] = "compare; erase %#x+%#x and write %#x bytes if different (up to 5 tries)" % (off, esz, e["size"])
        op("READ", off, e["size"], who, "always (compare)")
        op("ERASE", off, esz, who, "if the flash differs")
        op("WRITE", off, e["size"], who, "if the flash differs")
    if slen:
        sec = p.raw(0x80 + plen, slen, "secondary image")
        if hashlib.md5(sec).digest() != p.raw(0x28, 16, "secondary md5"):
            msgs.append("secondary image MD5 mismatch: agent skipped, still returns 0")
        else:
            agent(0x920000, slen, "secondary (agent) image")
    r["result"] = 0
    return r


def type2_effect(plen):
    """What upgrade_agent would do if the header's type byte were 2 (erase swann, write P bytes)."""
    end = AGENT_OFF + plen
    if end > FLASH_END:
        return "swann erased; the write is refused by sf (past the end of the flash)"
    return "swann erased, %d bytes written from 0x920000 to %#x (%s)" % (plen, end, "/".join(parts_of(AGENT_OFF, plen)))


# ---- MANIFEST.txt ([check_sd_update] block written by make_sd_update.py) ---------------------
def read_manifest(path):
    """None if absent; {} if it has no machine block; else dict with 'entries'."""
    if not path or not os.path.isfile(path):
        return None
    text = read_bytes(path).decode("utf-8", "replace")
    if "[check_sd_update]" not in text:
        return {}
    d = {"entries": []}
    for ln in text.split("[check_sd_update]", 1)[1].splitlines():
        ln = ln.strip()
        if "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        if k == "entry":
            f = v.split()
            if len(f) != 4 or not f[1].isdigit() or not f[2].isdigit():
                return {}
            d["entries"].append(dict(name=f[0], ftype=int(f[1]), size=int(f[2]), md5=f[3]))
        else:
            d[k] = v
    for k in ("kind", "package_size", "package_md5", "package_sha256", "primary_len", "primary_md5"):
        if k not in d:
            return {}
    if not (d["package_size"].isdigit() and d["primary_len"].isdigit()):
        return {}
    return d


def card_manifest(card, override=None):
    if override:
        return read_manifest(override), override
    m = find_ci(card, "MANIFEST.txt")
    p = os.path.join(card, m[0]) if m else None
    return read_manifest(p), p


# ---- policy --------------------------------------------------------------------------------
def check_uboot(path, out):
    b = read_bytes(path)
    h = hashlib.sha256(b).hexdigest()
    if h != UBOOT_SHA256:
        out["fail"].append("%s is not the U-Boot this validator models (sha256 %s, expected %s)" % (path, h, UBOOT_SHA256))
        return

    def va(a, n):
        return b[a - VA_DELTA:a - VA_DELTA + n]

    def cs(a):
        o = a - VA_DELTA
        return b[o:b.find(b"\0", o)]
    rows, t = [], TABLE_VA
    while True:
        np_, off, sz = struct.unpack("<III", va(t, 12))
        if np_ == 0:
            break
        rows.append((cs(np_).decode(), off, sz))
        t += 12
    ok = tuple(rows) == FLASH_TABLE and va(BOARD_VA, 16) == BOARD + b"\0" and va(DELIM_VA, 2) == b"\n\0"
    if ok:
        out["info"].append("model constants (flash table, board ID, dev.ini delimiter) re-read from %s: identical" % path)
    else:
        out["fail"].append("flash table / board ID read from %s differ from this validator's model" % path)


def is_canary_sim(sim):
    return (sim.get("kind") == "fw" and sim.get("reject") == "no_data"
            and [(e["name"], e["ftype"], e["size"], e["md5_ok"]) for e in sim["entries"]] == [(CANARY_NAME, 0, 0, True)])


def validate(card, strict_env=False, allow_kernel=False, root=None, uboot=None, canary=False, manifest=None):
    out = dict(card=os.path.abspath(card), mode="canary" if canary else "firmware", fail=[], warn=[], info=[],
               ops=[], entries=[], verdict=None)
    try:
        _validate(out, card, strict_env, allow_kernel, root, uboot, canary, manifest)
    except OSError as e:
        out["fail"].append("cannot read the card: %s" % e)
    out["verdict"] = "FAIL" if out["fail"] else "PASS"          # every return path gets a verdict
    return out


def _validate(out, card, strict_env, allow_kernel, root, uboot, canary, manifest_path):
    F, W, I = out["fail"].append, out["warn"].append, out["info"].append
    if uboot:
        check_uboot(uboot, out)
    if not os.path.isdir(card):
        F("%s is not a directory" % card)
        return
    for stale in STALE_RESULTS:
        if find_ci(card, stale):
            F("%s is already on the card (from an earlier run): delete it first. Results would be ambiguous, "
              "and U-Boot gives ota_uboot_ok and ota_uboot_fail the same FAT short name (OTA_UB~1)" % stale)
    di = find_ci(card, "dev.ini")
    if len(di) > 1:
        F("several dev.ini spellings %r (a FAT card can hold only one)" % di)
        return
    if not di:
        F("dev.ini missing: do_lsupdate then picks the file name from uninitialised registers/stack "
          "(r5 = argv, sp+0, sp+0x10): the outcome is undefined")
        return
    dev = read_bytes(os.path.join(card, di[0]))
    try:
        name, notes = model_devini(dev)
    except Undefined as e:
        F("dev.ini: %s" % e)
        return
    for n in notes:
        W(n)
    out["devini"] = dict(file=di[0], size=len(dev), sha256=hashlib.sha256(dev).hexdigest(), package_name=name.decode("latin1"))
    if dev != RECOMMENDED_DEVINI:
        W("dev.ini is not exactly %r (recommended)" % RECOMMENDED_DEVINI.decode())
    if b"\r" in dev:
        W("dev.ini has CR characters (they stay in values)")
    if name != b"UPDATE.bin":
        F("dev.ini makes lsupdate use %r: with any name other than exactly UPDATE.bin U-Boot never deletes "
          "the package, writes no marker and never resets, and re-checks it at every boot" % name)
        return
    up = find_ci(card, name.decode("latin1"))
    if len(up) != 1:
        F("package %s %s" % (name.decode(), "missing" if not up else "ambiguous: %r" % up))
        return
    blob = read_bytes(os.path.join(card, up[0]))
    out["package"] = dict(file=up[0], size=len(blob), md5=hashlib.md5(blob).hexdigest(),
                          sha256=hashlib.sha256(blob).hexdigest())
    # the copy on the card against what make_sd_update.py built (covers the header too)
    man, mpath = card_manifest(card, manifest_path)
    if man is None:
        W("no MANIFEST.txt: the copy on the card cannot be compared with the build (copy MANIFEST.txt too)")
    elif not man:
        W("%s has no [check_sd_update] block (older make_sd_update.py?): the copy cannot be compared" % mpath)
    else:
        k = out["package"]
        if (k["size"], k["md5"], k["sha256"]) == (int(man["package_size"]), man["package_md5"], man["package_sha256"]):
            I("UPDATE.bin matches MANIFEST.txt (size, md5 and sha256): the copy on the card is intact")
            out["manifest_match"] = True
        else:
            F("UPDATE.bin does NOT match MANIFEST.txt (card: %d bytes md5 %s; manifest: %s bytes md5 %s): the copy "
              "is damaged or belongs to another build. Copy the package again"
              % (k["size"], k["md5"], man["package_size"], man["package_md5"]))
        if man.get("kind") != ("canary" if canary else "firmware"):
            F("MANIFEST.txt describes a %s card, but this check is for a %s card%s"
              % (man.get("kind"), "canary" if canary else "firmware", "" if canary else " (canary cards: --canary)"))
    if len(blob) == 0:
        F("UPDATE.bin is empty: U-Boot prints \"Fail to load OTA file!\" at every boot and does nothing")
        return
    if len(blob) > PKG_MAX:
        F("UPDATE.bin is %d bytes > 16 MiB: the flash read-back buffer (0x3A001000) overwrites the "
          "package's tail in RAM; later images would be written corrupted" % len(blob))
    try:
        sim = simulate(blob, migrate_done_is_1=False)
    except Undefined as e:
        F("package: %s" % e)
        return
    for m in sim["msgs"]:
        I("lsupdate: " + m)
    out["header"] = dict(type=sim.get("type"), primary_len=sim.get("primary_len"), secondary_len=sim.get("secondary_len"))
    plen = sim.get("primary_len") or 0
    if TYPE2_UNSAFE[0] < plen <= TYPE2_UNSAFE[1]:
        F("primary length %#x lies in %#x..%#x: no MD5 covers the header, and if its type byte were ever "
          "corrupted from 1 to 2, U-Boot would write the image raw from 0x920000 into config "
          "(%s). make_sd_update.py never emits such a length" % (plen, TYPE2_UNSAFE[0] + 1, TYPE2_UNSAFE[1], type2_effect(plen)))
    elif sim.get("type") == 1 and plen:
        I("if the header's type byte were corrupted to 2: %s (never config)" % type2_effect(plen))
    if blob[0x14:0x24] != BOARD + b"\0":
        F("board ID field must be exactly 'SWANN_2505AC_V2\\0'")
    if blob[0x3C:0x80] != bytes(0x44):
        W("header bytes 0x3C..0x7F are not zero (ignored by U-Boot)")
    if sim.get("type") != 1:
        F("header type must be 1 (file table); type %s is not allowed by policy" % sim.get("type"))
    if sim.get("secondary_len"):
        F("secondary (agent) image present: it is written raw to swann with one unverified attempt; not allowed")

    if is_canary_sim(sim):
        if not canary:
            F("this is a CANARY card: by design lsupdate rejects it and flashes nothing. Check it with --canary "
              "(build firmware cards with make_sd_update.py without --canary)")
            return
        _canary_checks(out, card, sim, blob)
        return
    if canary:
        F("--canary: this is not the probe package (make_sd_update.py --canary): it does not stop at the "
          "data.squashfs check with one empty %r entry" % CANARY_NAME.decode())
        return

    out["ops"] = sim["ops"]
    if sim["result"] != 0:
        F("lsupdate would REJECT this package (fail marker, nothing written, UPDATE.bin deleted)")
    if sim.get("unpack_failed"):
        F("lsupdate would report OTA DONE but write nothing (count 0 or an entry MD5 mismatch)")
    if sim["kind"] == "fw" and sim["result"] == 0 and not sim.get("unpack_failed"):
        if sim["end_of_entries"] != 0x80 + sim["primary_len"]:
            F("primary image has %d bytes after the last entry" % (0x80 + sim["primary_len"] - sim["end_of_entries"]))
        if 0x80 + sim["primary_len"] + sim["secondary_len"] != len(blob):
            F("file size %d != 0x80 + primary + secondary (%d)" % (len(blob), 0x80 + sim["primary_len"] + sim["secondary_len"]))
    # per-entry policy
    stock_kernel = None
    if root:
        kp = os.path.join(root, "dump", "sd", "kernel.bin")
        if os.path.isfile(kp):
            stock_kernel = read_bytes(kp)
    seen = set()
    table = {n.encode(): (o, s) for n, o, s in FLASH_TABLE}
    for e in sim["entries"]:
        nm = e["name"].decode("latin1")
        data = e.pop("data")
        out["entries"].append(dict(index=e["index"], name=nm, ftype=e["ftype"], size=e["size"],
                                   md5=hashlib.md5(data).hexdigest(), sha256=hashlib.sha256(data).hexdigest(),
                                   flash=("%#08x-%#08x" % (table[e["name"]][0], sum(table[e["name"]]))) if e["name"] in table else None,
                                   action=e.get("action")))
        if e["name_len"] != len(e["name"]) + 1 or e["path_len"] != len(e["path"]) + 1:
            F("entry %d: name_len/path_len must be the string length + 1 (one NUL)" % e["index"])
        if nm in seen:
            F("entry %d: %s appears twice" % (e["index"], nm))
        seen.add(nm)
        if nm == "u-boot-ratelvxx.bin":
            F("entry %d: u-boot-ratelvxx.bin erases and writes the boot partition (U-Boot)" % e["index"])
            continue
        if nm not in POLICY_NAMES:
            F("entry %d: name %r is not one of %s" % (e["index"], nm, sorted(POLICY_NAMES)))
            continue
        placeholder = nm == "data.squashfs" and e["ftype"] == 0 and e["size"] == 0
        if placeholder:
            I("entry %d: data.squashfs is an empty type-0 placeholder (never written; lsupdate requires the name)" % e["index"])
            continue
        if e["ftype"] != 4:
            F("entry %d (%s): type %d (policy: 4; U-Boot writes 4/5 and ignores the rest)" % (e["index"], nm, e["ftype"]))
        off, esz = table[e["name"]]
        if e["size"] == 0:
            F("entry %d (%s): empty image (compares 'same', never written)" % (e["index"], nm))
        if e["size"] > esz:
            F("entry %d (%s): %#x bytes > partition %#x: written past the erased range into %s"
              % (e["index"], nm, e["size"], esz, parts_of(off + esz, e["size"] - esz)))
        if nm == "zImage-dtb":
            same = (hashlib.sha256(data).hexdigest() == STOCK_KERNEL_SHA256 and len(data) == 0x300000
                    and (stock_kernel is None or stock_kernel == data))
            if same:
                I("zImage-dtb is byte-identical to the stock kernel (skipped on cameras that have it)")
            elif allow_kernel:
                W("zImage-dtb is NOT the stock kernel (accepted by --allow-kernel)")
            else:
                F("zImage-dtb is not byte-identical to the stock kernel dump/sd/kernel.bin (sha256 %s...)" % STOCK_KERNEL_SHA256[:16])
        elif nm == "swann.squashfs":
            if data != b"\xff" * esz:
                F("swann.squashfs must be exactly %d bytes of 0xFF (policy: erase the cloud agent only)" % esz)
        else:
            if data[:4] != b"hsqs":
                F("entry %d (%s): not a squashfs image" % (e["index"], nm))
            elif len(data) >= 48 and struct.unpack_from("<Q", data, 40)[0] > len(data):
                F("entry %d (%s): squashfs is truncated" % (e["index"], nm))
    by_name = {e["name"]: e["sha256"] for e in out["entries"] if e["size"]}
    trio = tuple(by_name.get(n) for n in ("rootfs.squashfs", "app.squashfs", "data.squashfs"))
    known = [k for k, v in KNOWN_SETS.items() if v == trio]
    if known:
        I("rootfs/app/data are the known-good set: %s" % known[0])
    elif any(trio):
        W("rootfs/app/data are not a set known to work together on hardware (%s): the flash is safe, "
          "but the camera may come up without video" % "; ".join(KNOWN_SETS))
    # range checks over every operation lsupdate can issue
    for o in out["ops"]:
        if o["op"] == "ENV-SAVE":
            continue
        if o["end"] > FLASH_END:
            F("%s %#x+%#x (%s) runs past the end of the flash" % (o["op"], o["off"], o["len"], o["entry"]))
        if o["op"] in ("ERASE", "WRITE"):
            for a, z, what in PROTECTED:
                if o["off"] < z and a < o["end"]:
                    F("%s %#08x-%#08x (%s) touches %s %#08x-%#08x" % (o["op"], o["off"], o["end"], o["entry"], what, a, z))
    erased = {}
    for o in out["ops"]:
        if o["op"] == "ERASE":
            erased[o["entry"]] = (o["off"], o["end"])
    for o in out["ops"]:
        if o["op"] == "WRITE" and o["entry"] in erased:
            a, z = erased[o["entry"]]
            if not (a <= o["off"] and o["end"] <= z):
                F("WRITE %#08x-%#08x (%s) leaves its erased range %#08x-%#08x" % (o["off"], o["end"], o["entry"], a, z))
    envs = [o for o in out["ops"] if o["op"] == "ENV-SAVE"]
    if envs:
        msg = ("CONDITIONAL: if the camera's U-Boot environment does not hold migrate_done=1, lsupdate erases and "
               "rewrites 0x030000-0x040000 before flashing (same variables + migrate_done=1, fileaddr, filesize, "
               "stock bootarg_mtdparts). Not caused by the package; no package can prevent it.")
        (F if strict_env else W)(msg)
    if exists_ci(card, "OTALOG"):
        I("OTALOG present: U-Boot writes its log to /ota_log.txt after the update")
    else:
        W("no OTALOG file: U-Boot will not write ota_log.txt, so the result cannot be checked (--result needs it)")
    out["after"] = ("UPDATE.bin deleted (fatrm), /ota_uboot_%s written (16 bytes of the dev.ini buffer), %sreset"
                    % ("ok" if sim["result"] == 0 else "fail", "/ota_log.txt written, " if exists_ci(card, "OTALOG") else ""))


def _canary_checks(out, card, sim, blob):
    F, I = out["fail"].append, out["info"].append
    e = sim["entries"][0]
    data = e.pop("data")
    out["entries"].append(dict(index=0, name=CANARY_NAME.decode(), ftype=0, size=0, md5=hashlib.md5(data).hexdigest(),
                               sha256=hashlib.sha256(data).hexdigest(), flash=None,
                               action="never reached: lsupdate stops at the data.squashfs check"))
    if e["name_len"] != len(e["name"]) + 1 or e["path_len"] != len(e["path"]) + 1:
        F("canary entry: name_len/path_len must be the string length + 1 (one NUL)")
    if sim["end_of_entries"] != 0x80 + sim["primary_len"] or 0x80 + sim["primary_len"] != len(blob):
        F("canary: bytes after the entry or outside the primary image")
    if not exists_ci(card, "OTALOG"):
        F("canary: OTALOG missing. The probe's only result is ota_log.txt")
    out["ops"] = []                            # nothing: no sf command, no env save
    I("canary: lsupdate prints \"Upgrading FW!\", then rejects it (\"Need new OTA file for new partition!\") before "
      "its environment migration and before any sf command: no flash read, erase or write, no env save")
    out["after"] = "UPDATE.bin deleted (fatrm), /ota_uboot_fail and /ota_log.txt written, reset; then the camera boots its own firmware"


# ---- --result: what U-Boot did (ota_log.txt + markers + MANIFEST.txt) ------------------------
def parse_log(text):
    lines = [s for s in (ANSI.sub("", ln).strip() for ln in text.split("\n")) if s]
    hdr, flags, blocks, other = {}, [], [], []
    cur = None
    for s in lines:
        if s == SEP:
            continue
        if s.startswith(L_TYPE):
            hdr["type"] = s[len(L_TYPE):]
        elif s.startswith(L_BOARD):
            hdr["board"] = s[len(L_BOARD):]
        elif s.startswith(L_PLEN):
            hdr["primary_len"] = s[len(L_PLEN):]
        elif s.startswith(L_PMD5):
            hdr["primary_md5"] = s[len(L_PMD5):]
        elif s.startswith(L_SLEN):
            hdr["secondary_len"] = s[len(L_SLEN):]
        elif s.startswith(L_FTYPE):
            cur = dict(ftype=s[len(L_FTYPE):], name=None, md5=None, size=None, mismatch=0, not_found=False)
            blocks.append(cur)
        elif s.startswith(L_FNAME) and cur is not None:
            cur["name"] = s[len(L_FNAME):]
        elif s.startswith(L_FMD5) and cur is not None:
            cur["md5"] = s[len(L_FMD5):]
        elif s.startswith(L_FSIZE) and cur is not None:
            cur["size"] = s[len(L_FSIZE):]
        elif s.startswith("[INFO] File Path     : ") or s == L_START:
            pass
        elif RE_MISMATCH.match(s):
            n = RE_MISMATCH.match(s).group(1)
            if cur is not None and cur["name"] == n:
                cur["mismatch"] += 1
            else:
                other.append(s)
        elif RE_NOT_FOUND.match(s) and cur is not None:
            cur["not_found"] = True
        elif RE_UNPACK_MD5.match(s):
            flags.append("unpack_md5")
        elif s in L_FLAGS:
            flags.append(L_FLAGS[s])
        else:
            other.append(s)
    return dict(lines=lines, header=hdr, flags=flags, blocks=blocks, other=other)


def expected_canary_log(man):
    return [L_START, L_TYPE + "1", L_BOARD + BOARD.decode(), L_PLEN + man["primary_len"], L_PMD5 + man["primary_md5"],
            "[NOTICE] Upgrading FW!", "[ERROR] Need new OTA file for new partition!", "[ERROR] Fail to settle files!"]


def check_result(card, manifest_path=None):
    out = dict(card=os.path.abspath(card), mode="result", fail=[], warn=[], info=[], images=[], result=None)
    try:
        out["result"] = _check_result(out, card, manifest_path)
    except OSError as e:
        out["fail"].append("cannot read the card: %s" % e)
        out["result"] = "FAILED"
    return out


def _check_result(out, card, manifest_path):
    F, W, I = out["fail"].append, out["warn"].append, out["info"].append
    if not os.path.isdir(card):
        F("%s is not a directory" % card)
        return "FAILED"
    names = {e.lower(): e for e in os.listdir(card)}
    man, mpath = card_manifest(card, manifest_path)
    has = lambda n: n.lower() in names and os.path.isfile(os.path.join(card, names[n.lower()]))
    out["card_files"] = sorted(names.values())
    for m in ("ota_uboot_ok", "ota_uboot_fail"):
        if has(m):
            I("%s is on the card (the Swann firmware deletes it when it starts; cctv-sd mounts the card read-only)" % m)
    if has("ota_uboot_ok") and has("ota_uboot_fail"):
        W("both ota_uboot_ok and ota_uboot_fail are on the card: two runs, and both have the FAT short name OTA_UB~1")
    if not man:
        F("no usable MANIFEST.txt (%s): the log cannot be matched to the package. Copy MANIFEST.txt from the "
          "package folder or give --manifest" % (mpath or "not on the card"))
    kind = man.get("kind") if man else None
    if not has("ota_log.txt"):
        if has("UPDATE.bin"):
            F("UPDATE.bin is still on the card and there is no ota_log.txt: U-Boot did not process the card (inserted "
              "after power-on, not MBR + FAT32 partition 1, a U-Boot without lsupdate), the power failed during the "
              "update, or the card is write-protected (then the camera restarts again and again)")
            return "NOT PROCESSED"
        if not names or not (has("dev.ini") or has("MANIFEST.txt") or has("README.txt")):
            F("the card is empty or holds none of the package files: the Swann firmware reformats cards that are not "
              "two FAT32 partitions (128 MiB + the rest), or the files were deleted. Nothing can be said about the flash")
            return "NO RESULT"
        if has("ota_uboot_ok") or has("ota_uboot_fail"):
            F("U-Boot processed the card (a marker is there) but wrote no ota_log.txt: OTALOG was missing")
        else:
            F("no ota_log.txt and no UPDATE.bin: the result is unknown (OTALOG missing, or UPDATE.bin deleted by the "
              "Swann firmware without U-Boot processing it)")
        return "NO RESULT"
    log = parse_log(read_bytes(os.path.join(card, names["ota_log.txt"])).decode("latin1"))
    out["log"] = dict(header=log["header"], flags=log["flags"], other=log["other"])
    if has("UPDATE.bin"):
        W("UPDATE.bin is (again) on the card: never insert this card into a camera you do not want to reflash")
    if "migrated" in log["flags"]:
        W("\"Migrating to new partition!\": U-Boot saved its environment once (migrate_done=1, stock bootarg_mtdparts, "
          "fileaddr, filesize; LSUPDATE_FORMAT.md 9)")
    if kind == "canary":
        want, got = expected_canary_log(man), log["lines"]
        if got == want:
            I("the log is line for line what the verified U-Boot build prints for this probe")
            return "CANARY OK" if not out["fail"] else "FAILED"
        diff = next((i for i in range(max(len(want), len(got))) if i >= len(want) or i >= len(got) or want[i] != got[i]), None)
        F("the log differs from what the verified U-Boot build prints for this probe, first at line %d: expected %r, "
          "got %r. Do not use the firmware card on this camera"
          % (diff + 1, want[diff] if diff < len(want) else "(end)", got[diff] if diff < len(got) else "(end)"))
        if "upgrading" in log["flags"] and "no_data" not in log["flags"]:
            F("this U-Boot does not refuse a package without data.squashfs: an older lsupdate (other flash layout?)")
        return "FAILED"
    # firmware card
    h = log["header"]
    if man:
        exp = dict(type="1", board=BOARD.decode(), primary_len=man["primary_len"], primary_md5=man["primary_md5"])
        bad = [k for k in exp if h.get(k) != exp[k]]
        if bad:
            F("the log does not belong to this package (%s: log %s, MANIFEST %s)"
              % (", ".join(bad), [h.get(k) for k in bad], [exp[k] for k in bad]))
    for flag, why in (("load_failed", "\"Fail to load OTA file!\": UPDATE.bin could not be read; nothing written"),
                      ("type_bad", "\"Invalid image type!\": rejected, nothing written"),
                      ("md5_bad", "\"MD5 of image does not match!\": rejected (damaged copy), nothing written"),
                      ("no_data", "\"Need new OTA file for new partition!\": rejected, nothing written"),
                      ("unpack_md5", "an entry's MD5 did not match while unpacking: nothing written"),
                      ("unpack_failed", "\"Fail to unpack ota file!\": NOTHING was written, although U-Boot reports "
                                        "OTA DONE and writes ota_uboot_ok"),
                      ("settle_failed", "\"Fail to settle files!\": the package was rejected, nothing written")):
        if flag in log["flags"]:
            F(why)
    if any(s.startswith("[ERROR] Board ID does not match!") for s in log["other"]):
        F("\"Board ID does not match!\": rejected (another camera model), nothing written")
    blocks = log["blocks"]
    exp_entries = man["entries"] if man else []
    if man and [b["name"] for b in blocks] != [e["name"] for e in exp_entries] and "upgrading" in log["flags"] \
            and not any(f in log["flags"] for f in ("no_data", "unpack_failed", "unpack_md5", "settle_failed")):
        F("the log lists the images %s, the package has %s (the run stopped early, or another package)"
          % ([b["name"] for b in blocks], [e["name"] for e in exp_entries]))
    by_name = {e["name"]: e for e in exp_entries}
    for b in blocks:
        e = by_name.get(b["name"])
        img = dict(name=b["name"], type=b["ftype"], mismatch=b["mismatch"])
        if e and (b["md5"] != e["md5"] or b["size"] != str(e["size"])):
            F("%s: log MD5/size %s/%s, MANIFEST %s/%s" % (b["name"], b["md5"], b["size"], e["md5"], e["size"]))
        if b["not_found"]:
            img["status"] = "NOT FOUND in this U-Boot's flash table (skipped)"
            F("%s: \"not found in the flash memory\": this U-Boot has another name table" % b["name"])
        elif b["ftype"] not in ("4", "5"):
            img["status"] = "type %s: never written (placeholder)" % b["ftype"]
        elif b["mismatch"] == 0:
            img["status"] = "already identical: not written"
        elif b["mismatch"] < MAX_TRIES:
            img["status"] = "written and verified (%d write%s)" % (b["mismatch"], "s" if b["mismatch"] > 1 else "")
        else:
            img["status"] = "NOT VERIFIED: still different after %d writes (flash fault?)" % b["mismatch"]
            F("%s: %d compare mismatches: the last write was not verified (U-Boot does not report this)"
              % (b["name"], b["mismatch"]))
        out["images"].append(img)
    if "done" not in log["flags"] and not out["fail"]:
        F("the log has no \"OTA DONE!\": the run did not finish")
    for s in log["other"]:
        if not s.startswith("[ERROR] Board ID does not match!"):
            W("unexpected log line: %r" % s)
    return "SUCCESS" if not out["fail"] else "FAILED"


# ---- output --------------------------------------------------------------------------------
def report(out):
    p = print
    p("check_sd_update: %s%s" % (out["card"], "  (canary)" if out.get("mode") == "canary" else ""))
    if "devini" in out:
        d = out["devini"]
        p("  dev.ini     %d bytes -> lsupdate opens %r" % (d["size"], d["package_name"]))
    if "package" in out:
        k = out["package"]
        p("  %-11s %d bytes  md5 %s" % (k["file"], k["size"], k["md5"]))
    if out.get("header"):
        h = out["header"]
        p("  header      type %s, board SWANN_2505AC_V2, primary %s bytes, secondary %s" % (h["type"], h["primary_len"], h["secondary_len"]))
    if out["entries"]:
        p("  entries (package order = write order):")
        for e in out["entries"]:
            p("    #%d %-20s type %d  %9d bytes  -> %s" % (e["index"], e["name"], e["ftype"], e["size"], e["action"] or "-"))
    if out["ops"]:
        p("  flash operations lsupdate can issue (worst case: every image differs from the camera):")
        for o in out["ops"]:
            p("    %-8s %#08x-%#08x  %-10s %-28s %s" % (o["op"], o["off"], o["end"], "/".join(o["parts"]), o["entry"], o["cond"]))
        touched = sorted({pn for o in out["ops"] if o["op"] in ("ERASE", "WRITE") for pn in o["parts"]})
        p("  partitions the package can erase/write: %s" % ", ".join(touched))
    elif out.get("mode") == "canary" and out.get("entries"):
        p("  flash operations lsupdate can issue: none")
    if out.get("after"):
        p("  afterwards: %s" % out["after"])
    for m in out["fail"]:
        p("  FAIL: " + m)
    for m in out["warn"]:
        p("  WARN: " + m)
    for m in out["info"]:
        p("  info: " + m)
    p("VERDICT: %s" % out["verdict"])


def report_result(out):
    p = print
    p("check_sd_update --result: %s" % out["card"])
    lg = out.get("log")
    if lg:
        h = lg["header"]
        p("  ota_log.txt  type %s, board %s, primary %s bytes, MD5 %s"
          % (h.get("type"), h.get("board"), h.get("primary_len"), h.get("primary_md5")))
    for i in out["images"]:
        p("    %-20s %s" % (i["name"], i["status"]))
    for m in out["fail"]:
        p("  FAIL: " + m)
    for m in out["warn"]:
        p("  WARN: " + m)
    for m in out["info"]:
        p("  info: " + m)
    p("RESULT: %s" % out["result"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("card", help="card root (FAT partition 1) or the directory to copy there")
    ap.add_argument("--strict-env", action="store_true", help="fail on the conditional env migration write")
    ap.add_argument("--allow-kernel", action="store_true", help="accept a zImage-dtb that is not the stock kernel")
    ap.add_argument("--canary", action="store_true", help="the card is a probe card (make_sd_update.py --canary)")
    ap.add_argument("--result", action="store_true", help="after use: read ota_log.txt and say what U-Boot did")
    ap.add_argument("--manifest", help="MANIFEST.txt to use instead of the one on the card")
    ap.add_argument("--json", help="write the full result as JSON")
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--root", default=os.path.dirname(here), help="cctv-1 checkout (dump/sd/kernel.bin, dump/boot.bin)")
    ap.add_argument("--uboot", help="boot.bin to re-read the model constants from (default <root>/dump/boot.bin if present)")
    ap.add_argument("-q", "--quiet", action="store_true", help="print only the verdict")
    a = ap.parse_args(argv)
    if a.result:
        if a.canary or a.strict_env or a.allow_kernel:
            ap.error("--result takes no other mode option")
        out = check_result(a.card, a.manifest)
        if a.quiet:
            print("RESULT: %s" % out["result"])
        else:
            report_result(out)
        ok = out["result"] in ("SUCCESS", "CANARY OK")
    else:
        ub = a.uboot or (os.path.join(a.root, "dump", "boot.bin") if os.path.isfile(os.path.join(a.root, "dump", "boot.bin")) else None)
        out = validate(a.card, a.strict_env, a.allow_kernel, a.root, ub, canary=a.canary, manifest=a.manifest)
        if a.quiet:
            print("VERDICT: %s" % out["verdict"])
        else:
            report(out)
        ok = out["verdict"] == "PASS"
    if a.json:
        with open(a.json, "w") as f:
            json.dump(out, f, indent=1, default=lambda b: b.decode("latin1") if isinstance(b, bytes) else str(b))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
