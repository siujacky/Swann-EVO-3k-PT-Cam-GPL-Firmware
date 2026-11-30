#!/usr/bin/env python3
"""make_sd_update.py - build an SD-card firmware package (UPDATE.bin + dev.ini) for the stock
U-Boot SD flasher `lsupdate` of the Swann SWIFI-SE3KPT (U-Boot 2020.01 "ratelvxx" of
Apr 22 2026 14:44:11 +0800, dump/boot.bin sha256 19fb74d0...; no other U-Boot build has been
verified). Format: LSUPDATE_FORMAT.md in this directory.

  python -I make_sd_update.py --out DIR --rootfs ROOTFS.sq [--app APP.sq] [--data DATA.sq]
                              [--erase-swann] [--kernel FILE [--allow-kernel]] [--no-kernel]
                              [--no-otalog] [--force]
  python -I make_sd_update.py --out DIR --canary [--force]
  (--image SLOT=FILE is the same as --SLOT FILE; SLOT = kernel|rootfs|app|data)

Writes DIR/UPDATE.bin, DIR/dev.ini, DIR/OTALOG (empty: asks U-Boot for /ota_log.txt),
DIR/README.txt and DIR/MANIFEST.txt. Copy them to the root of FAT32 partition 1 of a card with
two FAT32 partitions (README.txt), then check the card: check_sd_update.py CARD (before use)
and check_sd_update.py CARD --result (afterwards).

--canary builds a probe card instead: a valid header (board ID, MD5, type 1) with one empty,
never-written entry whose name is in no U-Boot table, and no data.squashfs entry. The verified
U-Boot rejects it after "Upgrading FW!" with "Need new OTA file for new partition!", before its
environment migration and before any sf command: no flash read, erase or write, no env save.
Its ota_log.txt shows whether another camera's U-Boot behaves like the verified build.

What this tool can write on a camera, by construction:
  kernel  zImage-dtb       0x040000..0x340000  only the stock kernel, byte-identical to
                                               dump/sd/kernel.bin (else --allow-kernel)
  rootfs  rootfs.squashfs  0x340000..0x540000  squashfs, <= 2 MiB
  app     app.squashfs     0x540000..0x920000  squashfs, <= 3968 KiB
  data    data.squashfs    0xAA0000..0xFA0000  squashfs, <= 5 MiB; without --data a
                                               never-written placeholder entry is added
                                               (lsupdate refuses packages without one)
  swann   swann.squashfs   0x920000..0xAA0000  only --erase-swann (all 0xFF)
It never emits the U-Boot entry (u-boot-ratelvxx.bin), and lsupdate has no entry for the
environment (0x30000) or config (0xFA0000) partitions. Every entry is re-checked against the
protected ranges 0x000000-0x040000 (boot + env) and 0xFA0000-0x1000000 (config) before
anything is written, and the finished package is parsed again independently.
No MD5 covers the 128-byte header. The one header corruption that could reach a protected
range is the type field turning from 1 into 2: U-Boot would then write the whole primary image
raw from 0x920000. The packer never emits a primary length in 0x680001..0x6E0000, the only
lengths for which that write would reach config (longer ones are refused by sf as past the end
of the flash, shorter ones end in swann/data).

Not controllable by any package: on a camera whose U-Boot environment does not hold
migrate_done=1, lsupdate itself rewrites the environment once (same variables plus
migrate_done=1, fileaddr, filesize and the stock bootarg_mtdparts) before it flashes.
See LSUPDATE_FORMAT.md 9.

Python 3 standard library only; runs on Windows (python -I) and Linux/WSL.
"""
import argparse
import hashlib
import os
import struct
import sys

# --------------------------------------------------------------------------------------------
# Constants from the stock U-Boot (VA = boot.bin file offset + 0x387F8800), LSUPDATE_FORMAT.md
# --------------------------------------------------------------------------------------------
UBOOT_BUILD = "U-Boot 2020.01 (Apr 22 2026 - 14:44:11 +0800)ratelvxx"
UBOOT_SHA256 = "19fb74d005b6bb08b4dd2173f9619221dcec85bc1a7b05ac117a6e460ced221a"
BOARD_ID = b"SWANN_2505AC_V2"          # memcmp(15 bytes) at 0x38807F44, literal at 0x3881DD52
HEADER_LEN = 0x80
PKG_TYPE_FW = 1                         # header type 1 = file table ("Upgrading FW!")
FTYPE_WRITE = 4                         # entry types 4 and 5 are written; 4 is used here
FTYPE_PLACEHOLDER = 0                   # listed by lsupdate but never written
ENTRY_PATH = "cctv-sd"                  # printed only ("path/name")
MAX_PACKAGE = 0x1000000                 # 0x39001000 + 16 MiB = 0x3A001000 = flash read-back buffer
DEVINI = b"updateEnable=0\n"            # -> lsupdate uses the fixed name "UPDATE.bin"
FLASH_SIZE = 0x1000000

# The ONLY targets this tool can produce: lsupdate's name table (0x3881E7D4) minus its first row
# (u-boot-ratelvxx.bin -> 0x000000, 0x30000 = the whole boot partition).
SLOTS = {
    #  slot      lsupdate name       flash offset  erase size (= partition size)
    "kernel": ("zImage-dtb",      0x040000, 0x300000),
    "rootfs": ("rootfs.squashfs", 0x340000, 0x200000),
    "app":    ("app.squashfs",    0x540000, 0x3E0000),
    "data":   ("data.squashfs",   0xAA0000, 0x500000),
    "swann":  ("swann.squashfs",  0x920000, 0x180000),
}
ORDER = ("kernel", "rootfs", "app", "data", "swann")      # package order = lsupdate write order
ALLOWED_NAMES = {v[0] for v in SLOTS.values()}
NEVER_NAMES = {"u-boot-ratelvxx.bin"}
PROTECTED = ((0x000000, 0x040000, "boot (U-Boot) + bootargs (U-Boot environment)"),
             (0xFA0000, 0x1000000, "config (per-camera settings and credentials)"))
REFUSED_SLOTS = {
    "boot": "the boot partition (boot ROM header, DDR set-up, U-Boot)",
    "uboot": "the boot partition (U-Boot)",
    "u-boot": "the boot partition (U-Boot)",
    "u-boot-ratelvxx.bin": "the boot partition (U-Boot)",
    "bootloader": "the boot partition (U-Boot)",
    "bootargs": "the U-Boot environment (holds each camera's Wi-Fi MAC)",
    "env": "the U-Boot environment (holds each camera's Wi-Fi MAC)",
    "environment": "the U-Boot environment (holds each camera's Wi-Fi MAC)",
    "config": "the config partition (per-camera settings and credentials)",
}
SLOT_ALIASES = {v[0]: k for k, v in SLOTS.items()}
SLOT_ALIASES.update({"zimage": "kernel", "zimage-dtb": "kernel"})
# Header type 2 ("Agent", upgrade_agent 0x38807D10): erase swann (find_part("swann.squashfs")), then
# `sf write <hdr+0x80> 0x920000 P` with no bound. The vendor sf refuses offset+len past the flash
# (0x388031B2 / 0x38803268). A corrupted type byte (1 -> 2) would therefore reach config only for
# 0x680000 < P <= 0x6E0000; the packer never emits such a primary length.
AGENT_OFF, CONFIG_OFF = 0x920000, 0xFA0000
TYPE2_UNSAFE = (CONFIG_OFF - AGENT_OFF, FLASH_SIZE - AGENT_OFF)       # P in (0x680000, 0x6E0000]
CANARY_NAME = "cctv-sd-canary"          # in no row of lsupdate's name table (find_part never matches)

STOCK_KERNEL_SHA256 = "4ab7ca8967dba9c7e551926dbf45320e049c171abaa9f0e182fb8c3e345b2305"
STOCK_KERNEL_SIZE = 0x300000
# rootfs/app/data combinations that have run together on hardware. Not a safety gate for the flash
# (that is check_target), but a mismatch usually means a camera without video: e.g. the v0.7 rootfs
# runs /mnt/app/enable_sensor (its S97media), which app images built for v0.8 no longer contain.
KNOWN_GOOD_SETS = (
    ("cctv-sd v0.7 as running on the reference camera since 2026-11-28 "
     "(sdimage/release/v0.7/rootfs.sq + sdimage/out/v0.6-parts/app.sq, data.sq)",
     {"rootfs.squashfs": "cf85eba26a227f763bdb01e8346372114443fcc88aeb1538662ae07ebbc064c1",
      "app.squashfs": "0b4eabef90859c906a235520ab0396737ce9c2b302fae4cc99f71a41f79dd2fb",
      "data.squashfs": "6badf2ec1af4b724bc32fdbcf011f6b9c8fd3c401dc1263df49e976ce9d74a11"}),
    ("cctv-sd v0.10 RAM-verified on the reference camera on 2026-11-29 "
     "(stage-vf/rootfs-vfrawweb.sq + sdimage/release/v0.8/app.sq, data.sq)",
     {"rootfs.squashfs": "2fb228d290be7a0403cb860b9f2c20e6e4fd23e1a8fe7e9fea928e32e90976a4",
      "app.squashfs": "58504f63b9760a0f689377ed6905ded8384999958d6f96fa611d558bf965c14f",
      "data.squashfs": "224f10be7de5e12959dc5b490742bc9289fc1ac877ec3555bc2f29450e8ff820"}),
)
SQUASHFS_MAGIC = b"hsqs"
ZIMAGE_MAGIC_OFF, ZIMAGE_MAGIC = 0x24, 0x016F2818


class Refused(Exception):
    """A request this tool will not turn into a package."""


def md5(b):
    return hashlib.md5(b).digest()


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def overlaps(a0, a1, b0, b1):
    return a0 < b1 and b0 < a1


def check_target(name, size, ftype):
    """Every entry passes here before it is serialized."""
    if name in NEVER_NAMES:
        raise Refused("entry %r would erase and write the boot partition (U-Boot): never" % name)
    if name not in ALLOWED_NAMES:
        raise Refused("entry %r is not one of %s" % (name, sorted(ALLOWED_NAMES)))
    slot = SLOT_ALIASES[name]
    _, off, erase = SLOTS[slot]
    if ftype == FTYPE_PLACEHOLDER:
        if name != "data.squashfs" or size != 0:
            raise Refused("only an empty data.squashfs placeholder may use type 0")
        return
    if ftype != FTYPE_WRITE:
        raise Refused("entry type must be %d" % FTYPE_WRITE)
    if not 0 < size <= erase:
        raise Refused("%s: image of %d bytes does not fit its %d-byte partition" % (name, size, erase))
    end = off + max(size, erase)                  # lsupdate erases `erase`, writes `size`
    if not (0x040000 <= off and end <= 0xFA0000):
        raise Refused("%s: range %#x..%#x leaves 0x040000..0xFA0000" % (name, off, end))
    for p0, p1, what in PROTECTED:
        if overlaps(off, end, p0, p1):
            raise Refused("%s: range %#x..%#x touches %s" % (name, off, end, what))


def entry_bytes(name, data, ftype):
    check_target(name, len(data), ftype)
    n = name.encode("ascii") + b"\0"              # lengths include the NUL (used as C strings)
    p = ENTRY_PATH.encode("ascii") + b"\0"
    return (bytes([ftype]) + struct.pack("<I", len(n)) + n + struct.pack("<I", len(p)) + p
            + md5(data) + struct.pack("<I", len(data)) + data)


def check_type2_window(plen, who=""):
    """The header has no MD5. If its type byte were corrupted from 1 to 2, upgrade_agent would write
    the whole primary image raw from 0x920000; refuse the lengths for which that reaches config."""
    if TYPE2_UNSAFE[0] < plen <= TYPE2_UNSAFE[1]:
        raise Refused("%sthe primary image would be %d bytes (%#x). No MD5 covers the header: if its type "
                      "byte were ever corrupted from 1 to 2, U-Boot would write the whole image raw from "
                      "0x920000, and for a length in %#x..%#x that write reaches the config partition "
                      "(longer ones are refused by sf as past the end of the flash). This tool never emits "
                      "such a length: add or leave out an image (e.g. --erase-swann adds 1.5 MiB, the stock "
                      "kernel 3 MiB) to move the package out of that window."
                      % (who, plen, plen, TYPE2_UNSAFE[0] + 1, TYPE2_UNSAFE[1]))


def assemble(primary):
    """128-byte header (type 1, board ID, primary length + MD5, no secondary) + primary image."""
    check_type2_window(len(primary))
    hdr = bytearray(HEADER_LEN)
    struct.pack_into("<I", hdr, 0x00, len(primary))
    hdr[0x04:0x14] = md5(primary)
    hdr[0x14:0x24] = BOARD_ID + b"\0"
    struct.pack_into("<I", hdr, 0x24, 0)                  # no secondary ("Agent") image
    struct.pack_into("<I", hdr, 0x38, PKG_TYPE_FW)
    blob = bytes(hdr) + primary
    if len(blob) > MAX_PACKAGE:
        raise Refused("package is %d bytes; lsupdate needs <= %d (16 MiB): its flash read-back "
                      "buffer at 0x3A001000 would overwrite the rest of the package in RAM"
                      % (len(blob), MAX_PACKAGE))
    return blob


def build_package(entries):
    """entries: list of (lsupdate name, data, ftype) in write order -> UPDATE.bin bytes."""
    if not 0 < len(entries) <= 255:
        raise Refused("1..255 entries needed")
    names = [e[0] for e in entries]
    if len(set(names)) != len(names):
        raise Refused("duplicate entries: %s" % names)
    if "data.squashfs" not in names:
        raise Refused("lsupdate refuses packages without a data.squashfs entry")
    return assemble(bytes([len(entries)]) + b"".join(entry_bytes(*e) for e in entries))


def build_canary():
    """Probe package: one empty type-0 entry named CANARY_NAME (in no flash table) and no
    data.squashfs entry, so lsupdate stops at 0x38808118 ("Need new OTA file for new partition!",
    return 4) before the migration check (0x38808204) and before any sf command."""
    if CANARY_NAME in ALLOWED_NAMES | NEVER_NAMES or CANARY_NAME == "data.squashfs":
        raise Refused("canary name must not be in lsupdate's flash table")
    n = CANARY_NAME.encode("ascii") + b"\0"
    p = ENTRY_PATH.encode("ascii") + b"\0"
    entry = (bytes([FTYPE_PLACEHOLDER]) + struct.pack("<I", len(n)) + n + struct.pack("<I", len(p)) + p
             + md5(b"") + struct.pack("<I", 0))
    return assemble(bytes([1]) + entry)


def reparse(blob, canary=False):
    """Second, independent walk over the serialized bytes (the way lsupdate reads them).
    Returns [(name, ftype, off, erase, size, data)]; raises Refused on any violation."""
    def u32(o):
        if o + 4 > len(blob):
            raise Refused("re-parse: read past the end at %#x" % o)
        return struct.unpack_from("<I", blob, o)[0]
    if len(blob) < HEADER_LEN + 1 or len(blob) > MAX_PACKAGE:
        raise Refused("re-parse: bad package size")
    plen = u32(0)
    if HEADER_LEN + plen != len(blob) or blob[4:0x14] != md5(blob[HEADER_LEN:]):
        raise Refused("re-parse: primary length/MD5 wrong")
    check_type2_window(plen, "re-parse: ")
    if blob[0x14:0x24] != BOARD_ID + b"\0" or u32(0x24) != 0 or blob[0x28:0x38] != bytes(16):
        raise Refused("re-parse: board ID or secondary fields wrong")
    if u32(0x38) != PKG_TYPE_FW or blob[0x3C:HEADER_LEN] != bytes(HEADER_LEN - 0x3C):
        raise Refused("re-parse: type/reserved fields wrong")
    prim = blob[HEADER_LEN:]
    cur, out = 1, []
    for _ in range(prim[0]):
        ft = prim[cur]
        nl = struct.unpack_from("<I", prim, cur + 1)[0]
        cur += 5
        name_b = prim[cur:cur + nl]
        cur += nl
        pl = struct.unpack_from("<I", prim, cur)[0]
        cur += 4
        path_b = prim[cur:cur + pl]
        cur += pl
        emd5 = prim[cur:cur + 16]
        size = struct.unpack_from("<I", prim, cur + 16)[0]
        cur += 20
        data = prim[cur:cur + size]
        cur += size
        if cur > len(prim) or len(data) != size or md5(data) != emd5:
            raise Refused("re-parse: entry truncated or MD5 wrong")
        if not (name_b.endswith(b"\0") and b"\0" not in name_b[:-1]
                and path_b.endswith(b"\0") and b"\0" not in path_b[:-1]):
            raise Refused("re-parse: name/path not one NUL-terminated string")
        name = name_b[:-1].decode("ascii")
        if canary:
            if (name, ft, size) != (CANARY_NAME, FTYPE_PLACEHOLDER, 0):
                raise Refused("re-parse: canary entry wrong")
            out.append((name, ft, None, None, size, data))
            continue
        check_target(name, size, ft)
        _, off, erase = SLOTS[SLOT_ALIASES[name]]
        out.append((name, ft, off, erase, size, data))
    if cur != len(prim):
        raise Refused("re-parse: %d trailing bytes" % (len(prim) - cur))
    names = [e[0] for e in out]
    if canary:
        if names != [CANARY_NAME]:
            raise Refused("re-parse: a canary has exactly one entry")
    elif "data.squashfs" not in names:
        raise Refused("re-parse: no data.squashfs entry")
    return out


# --------------------------------------------------------------------------------------------
# image loading / content checks
# --------------------------------------------------------------------------------------------
def read_file(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:                          # missing file, a directory, no permission ...
        raise Refused("cannot read %s: %s" % (path, e.strerror or e))


def load_squashfs(slot, path):
    data = read_file(path)
    name, _, erase = SLOTS[slot]
    if not data:
        raise Refused("%s: %s is empty" % (slot, path))
    if len(data) > erase:
        raise Refused("%s: %s is %d bytes, larger than the %d-byte partition (lsupdate would "
                      "write past it into the next partition)" % (slot, path, len(data), erase))
    if data[:4] != SQUASHFS_MAGIC or len(data) < 96:
        raise Refused("%s: %s is not a squashfs image (no 'hsqs' magic)" % (slot, path))
    bytes_used = struct.unpack_from("<Q", data, 40)[0]
    if bytes_used > len(data):
        raise Refused("%s: %s is truncated (squashfs says %d bytes, file has %d)"
                      % (slot, path, bytes_used, len(data)))
    return data


def load_kernel(path, allow_other, stock_ref):
    data = read_file(path)
    h = sha256(data)
    stock = h == STOCK_KERNEL_SHA256 and len(data) == STOCK_KERNEL_SIZE
    if stock and stock_ref is not None and stock_ref != data:
        stock = False                              # constant and reference file disagree
    if stock:
        return data, True
    if not allow_other:
        raise Refused("kernel %s (sha256 %s) is not byte-identical to the stock kernel "
                      "dump/sd/kernel.bin (sha256 %s); pass --allow-kernel only if you really "
                      "mean to flash another kernel" % (path, h, STOCK_KERNEL_SHA256))
    if not 0 < len(data) <= SLOTS["kernel"][2]:
        raise Refused("kernel %s does not fit the 3 MiB kernel partition" % path)
    if len(data) < 0x30 or struct.unpack_from("<I", data, ZIMAGE_MAGIC_OFF)[0] != ZIMAGE_MAGIC:
        raise Refused("kernel %s is not an ARM zImage (no magic at 0x24)" % path)
    return data, False


def default_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --------------------------------------------------------------------------------------------
# card files
# --------------------------------------------------------------------------------------------
CARD_LAYOUT = """The card: two FAT32 partitions (required)
  A microSD card of 32 GB or less, with an MBR partition table: partition 1 = 128 MiB FAT32,
  partition 2 = the rest, FAT32 (the stock layout). U-Boot reads only partition 1. Whenever
  the Swann firmware boots with a card inserted (a rejected package, a card U-Boot did not
  read), it repartitions and reformats every card that is not laid out like this, and that
  erases ota_log.txt. On Windows, in a command prompt run as administrator (this erases the
  card: pick it by its size in "list disk", never another disk):
       diskpart
       list disk
       select disk N                  (N = the SD card)
       clean
       convert mbr
       create partition primary size=128
       format fs=fat32 quick label=CCTV1
       assign
       create partition primary
       format fs=fat32 quick label=CCTV2
       assign
       exit
  Copy the files into the root of the 128 MB drive (partition 1).
"""

README = """cctv-sd firmware card for the Swann SWIFI-SE3KPT (stock U-Boot "lsupdate" SD flasher)
=====================================================================================

Read this first
  * Verified with ONE U-Boot build only:
        "%(build)s"
        boot partition sha256 %(ubsha)s
    The camera's own U-Boot reads this card, and its only check is the board ID
    SWANN_2505AC_V2. On a camera with other firmware, that U-Boot decides where the images
    go: run the canary card first (make_sd_update.py --canary) on every new camera, and use
    this card only after "RESULT: CANARY OK".
  * This replaces the Swann firmware: the Swann app and cloud stop working. Going back to the
    Swann firmware needs the serial cable.
  * A camera flashed this way keeps the stock flash layout in its U-Boot environment, without
    the "ro" flags that a serial install (sd_boot.py flash) sets: Linux root could write the
    U-Boot and environment partitions. cctv-sd itself never does.

Files (all in the root of partition 1)
  UPDATE.bin   the firmware package (contents: MANIFEST.txt)
  dev.ini      one line, "updateEnable=0": tells U-Boot to use the file name UPDATE.bin
  OTALOG       empty marker: asks U-Boot to write its log to ota_log.txt
  README.txt, MANIFEST.txt   for you and for check_sd_update.py; U-Boot ignores them

%(layout)s
Check the card before use (required)
  Eject the card and insert it again (so the PC reads the card, not its cache), then run
       python -I check_sd_update.py E:\\        (E: = partition 1 of the card)
  It must print "UPDATE.bin matches MANIFEST.txt" and "VERDICT: PASS". No MD5 covers the
  package header, so a damaged copy can make U-Boot misbehave. Anything else: copy the files
  again, or use another card.

How to use it
  1. Unplug the camera. Insert this card. Plug the camera in.
  2. Wait, and do not unplug it. U-Boot checks and writes the flash (a few minutes; the red
     light blinks about once a second, and the infrared LEDs around the lens may flicker with
     it). Then the camera restarts by itself, boots the new firmware and pans/tilts to its
     end stops once.
  3. It is done when the blue light blinks: the camera opens the open Wi-Fi hotspot
     "CCTV-Setup-XXXX" (it has no Wi-Fi settings yet). No blue blinking after 15 minutes:
     see "How to check the result" below.
  4. Unplug the camera, take the card out, plug it in again.
  5. Factory reset (scrubs the old Swann Wi-Fi password that the stock firmware left on the
     camera): hold the reset button 10 seconds, let go when the red light flashes fast.
     The camera restarts into the setup hotspot (blue light blinking). Join
     "CCTV-Setup-XXXX" with a phone; the setup page opens (or browse to http://192.168.4.1/).

How to check the result (put the card in a PC)
       python -I check_sd_update.py E:\\ --result
  It reads ota_log.txt and MANIFEST.txt. "RESULT: SUCCESS" means U-Boot wrote and verified
  every image of this package, or found it already identical. ota_uboot_ok alone does NOT
  mean success: U-Boot also writes it when an image still differs after 5 writes, and when it
  wrote nothing at all ("Fail to unpack ota file!").
  Without Python, read ota_log.txt. Per image, count the lines
  "[INFO] MD5 sum is not the same for the file "<name>"!":
       0 = already identical, not written;  1-4 = written and verified;  5 = NOT verified.
  "Fail to unpack ota file!" = nothing written; "Fail to settle files!" = rejected, nothing
  written (the reason is in the ERROR line above it); "Migrating to new partition!" = U-Boot
  also rewrote its own environment once (LSUPDATE_FORMAT.md 9).

If it did not work
  * ota_log.txt ends with "Fail to settle files!": the package was rejected, nothing was
    written, the Swann firmware runs on. (The Swann firmware deletes ota_uboot_fail, and may
    delete UPDATE.bin, when it starts.)
  * The card is empty, or was reformatted into 128 MiB + the rest: the Swann firmware booted
    with a card that was not laid out as above. The card cannot tell what happened. If the
    camera still runs the Swann firmware, nothing was written: prepare the card as above
    and try again.
  * UPDATE.bin still there and no ota_log.txt: U-Boot did not process the card (inserted
    after power-on, not MBR + FAT32 partition 1, or a U-Boot without lsupdate).
  * No ota_log.txt and no UPDATE.bin, the other files still there: OTALOG was missing, or
    U-Boot did not process the card and the Swann firmware deleted UPDATE.bin.
  * The camera keeps restarting every few seconds, or hangs, while the card is inserted: the
    card is write-protected or damaged (U-Boot cannot delete UPDATE.bin) or the package is
    damaged. Take the card out; the camera then boots what its flash holds.
  * The power failed during the update: plug the camera in again with the card still
    inserted. U-Boot repeats the update; images that are already right are skipped.

Afterwards delete all files from the card. Never leave UPDATE.bin on a card: U-Boot runs the
update at every power-on as long as it is there. (U-Boot gives ota_uboot_ok and ota_uboot_fail
the same FAT short name, OTA_UB~1: do not keep both on one card.)
"""

CANARY_README = """cctv-sd CANARY card for the Swann SWIFI-SE3KPT: a probe that flashes NOTHING
=========================================================================

What it is
  A package that the verified U-Boot build
        "%(build)s"
        boot partition sha256 %(ubsha)s
  reads and accepts (board ID, MD5, type), and then rejects with "Need new OTA file for new
  partition!", before its environment migration and before any flash command: it reads,
  erases and writes no flash. Its log, ota_log.txt, shows whether this camera's U-Boot behaves
  like the verified build before you use the firmware card.

%(layout)s
Use it
  1. Copy UPDATE.bin, dev.ini, OTALOG, README.txt and MANIFEST.txt into the root of
     partition 1. Eject the card, insert it again, and check it:
       python -I check_sd_update.py E:\\ --canary      (must print "VERDICT: PASS")
  2. Unplug the camera, insert the card, plug the camera in, and wait 2 minutes. U-Boot
     rejects the probe within seconds and restarts; then the Swann firmware boots as before.
  3. Unplug the camera, take the card out, put it in the PC:
       python -I check_sd_update.py E:\\ --result
     "RESULT: CANARY OK": this camera's lsupdate printed exactly what the verified build prints
     for this probe. Delete all files from the card, then prepare the firmware card.
     Anything else: STOP, do not use the firmware card on this camera.

What it cannot tell
  The probe stops before lsupdate looks up flash offsets. A U-Boot build with the same messages
  but a different name-to-flash table would also pass. What it does catch is a U-Boot that
  reads the card differently, has no data.squashfs check (an older layout) or no lsupdate.
"""


def manifest_block(kind, blob, entries):
    """Machine-readable part of MANIFEST.txt (read by check_sd_update.py, before and after use)."""
    lines = ["[check_sd_update]", "kind=%s" % kind, "uboot_sha256=%s" % UBOOT_SHA256,
             "package_size=%d" % len(blob), "package_md5=%s" % hashlib.md5(blob).hexdigest(),
             "package_sha256=%s" % sha256(blob),
             "primary_len=%d" % struct.unpack_from("<I", blob, 0)[0], "primary_md5=%s" % blob[4:0x14].hex()]
    for name, ft, _off, _erase, size, data in entries:
        lines.append("entry=%s %d %d %s" % (name, ft, size, hashlib.md5(data).hexdigest()))
    return lines


def manifest_text(entries, blob, sources, notes):
    lines = ["cctv-sd SD-card update package (stock U-Boot lsupdate, board %s)" % BOARD_ID.decode(),
             "Verified only with %s (boot partition sha256 %s)" % (UBOOT_BUILD, UBOOT_SHA256),
             "",
             "UPDATE.bin  %d bytes (limit %d)  md5 %s  sha256 %s"
             % (len(blob), MAX_PACKAGE, hashlib.md5(blob).hexdigest(), sha256(blob)),
             "            header: type 1, primary image %d bytes, MD5 %s (U-Boot prints both in ota_log.txt)"
             % (struct.unpack_from("<I", blob, 0)[0], blob[4:0x14].hex()),
             "dev.ini     %r  sha256 %s" % (DEVINI.decode(), sha256(DEVINI)),
             "",
             "Entries in write order (lsupdate erases the whole partition, writes the image, "
             "and skips an image the flash already holds):",
             "  %-16s %-4s %-19s %9s %9s  %-32s  %s" % ("name", "type", "flash range", "size",
                                                        "partition", "md5", "sha256")]
    for name, ft, off, erase, size, data in entries:
        rng = "%#08x-%#08x" % (off, off + erase)
        if ft == FTYPE_PLACEHOLDER:
            lines.append("  %-16s %-4d %-19s %9d %9d  %-32s  %s" % (
                name, ft, "(never written)", 0, erase, hashlib.md5(b"").hexdigest(),
                "placeholder: lsupdate needs a data.squashfs entry"))
            continue
        lines.append("  %-16s %-4d %-19s %9d %9d  %-32s  %s" % (
            name, ft, rng, size, erase, hashlib.md5(data).hexdigest(), sha256(data)))
        lines.append("  %-16s      source: %s" % ("", sources.get(name, "?")))
    lines.append("")
    lines.append("Never written by this package: 0x000000-0x040000 (boot + U-Boot environment), "
                 "0xFA0000-0x1000000 (config).")
    lines += notes
    lines += [""] + manifest_block("firmware", blob, entries)
    return "\n".join(lines) + "\n"


def canary_manifest_text(entries, blob):
    lines = ["cctv-sd CANARY probe (stock U-Boot lsupdate, board %s): flashes nothing" % BOARD_ID.decode(),
             "Verified only with %s (boot partition sha256 %s)" % (UBOOT_BUILD, UBOOT_SHA256),
             "",
             "UPDATE.bin  %d bytes  md5 %s  sha256 %s" % (len(blob), hashlib.md5(blob).hexdigest(), sha256(blob)),
             "            header: type 1, primary image %d bytes, MD5 %s"
             % (struct.unpack_from("<I", blob, 0)[0], blob[4:0x14].hex()),
             "dev.ini     %r  sha256 %s" % (DEVINI.decode(), sha256(DEVINI)),
             "",
             "One entry: %r, type 0, 0 bytes (in no flash table, never written). No data.squashfs entry:"
             % CANARY_NAME,
             "the verified U-Boot prints \"Upgrading FW!\", then \"Need new OTA file for new partition!\" and",
             "\"Fail to settle files!\", deletes UPDATE.bin, writes /ota_uboot_fail and /ota_log.txt and resets,",
             "before its environment migration and before any sf (flash) command.",
             "", ]
    lines += manifest_block("canary", blob, entries)
    return "\n".join(lines) + "\n"


def write_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    with open(path, "rb") as f:
        if f.read() != data:
            raise SystemExit("ERROR: %s does not read back identically" % path)


# --------------------------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="output directory (then copy its files to the card)")
    ap.add_argument("--rootfs", help="rootfs squashfs (e.g. sdimage/release/v0.7/rootfs.sq)")
    ap.add_argument("--app", help="app squashfs (optional)")
    ap.add_argument("--data", help="data squashfs (optional; else a never-written placeholder)")
    ap.add_argument("--erase-swann", action="store_true", help="blank the swann (cloud agent) partition")
    ap.add_argument("--kernel", help="kernel image (default: <root>/dump/sd/kernel.bin, the stock one)")
    ap.add_argument("--allow-kernel", action="store_true", help="accept a kernel that is not the stock one")
    ap.add_argument("--no-kernel", action="store_true", help="leave the kernel entry out")
    ap.add_argument("--image", action="append", default=[], metavar="SLOT=FILE",
                    help="same as --SLOT FILE (kernel|rootfs|app|data); boot/env/config are refused")
    ap.add_argument("--no-otalog", action="store_true", help="do not ask U-Boot for ota_log.txt")
    ap.add_argument("--canary", action="store_true",
                    help="build the probe card instead (flashes nothing; checks another camera's U-Boot)")
    ap.add_argument("--root", default=default_root(), help="cctv-1 checkout (for dump/sd/kernel.bin)")
    ap.add_argument("--force", action="store_true", help="overwrite files already in --out")
    a = ap.parse_args(argv)
    try:
        return run(a)
    except Refused as e:
        print("REFUSED: %s" % e, file=sys.stderr)
        print("Nothing was written.", file=sys.stderr)
        return 1
    except OSError as e:                           # writing --out failed (disk full, permissions ...)
        print("ERROR: %s" % e, file=sys.stderr)
        print("The files in %s may be incomplete: delete them and build again." % a.out, file=sys.stderr)
        return 1


def readme_text(template):
    return template % dict(build=UBOOT_BUILD, ubsha=UBOOT_SHA256, layout=CARD_LAYOUT)


def write_card(a, blob, readme, man):
    out = a.out
    if os.path.exists(out) and not os.path.isdir(out):
        raise Refused("--out %s is not a directory" % out)
    os.makedirs(out, exist_ok=True)
    existing = [f for f in os.listdir(out) if f.lower() in ("update.bin", "dev.ini", "otalog",
                                                             "ota_uboot_ok", "ota_uboot_fail", "ota_log.txt")]
    if existing and not a.force:
        raise Refused("%s already holds %s (use --force to overwrite)" % (out, existing))
    for f in existing:
        if f.lower() in ("ota_uboot_ok", "ota_uboot_fail", "ota_log.txt", "otalog"):
            os.remove(os.path.join(out, f))         # stale results from an earlier run
    write_atomic(os.path.join(out, "UPDATE.bin"), blob)
    write_atomic(os.path.join(out, "dev.ini"), DEVINI)
    if not a.no_otalog:
        write_atomic(os.path.join(out, "OTALOG"), b"")
    write_atomic(os.path.join(out, "README.txt"), readme.replace("\n", "\r\n").encode("utf-8"))
    write_atomic(os.path.join(out, "MANIFEST.txt"), man.replace("\n", "\r\n").encode("utf-8"))
    print(man)
    print("Written to %s: UPDATE.bin, dev.ini%s, README.txt, MANIFEST.txt"
          % (os.path.abspath(out), "" if a.no_otalog else ", OTALOG"))


def run_canary(a):
    if a.rootfs or a.app or a.data or a.kernel or a.image or a.erase_swann or a.allow_kernel or a.no_kernel:
        raise Refused("--canary takes no images: the probe card never carries a flash image")
    if a.no_otalog:
        raise Refused("--canary needs OTALOG: the probe's only result is ota_log.txt")
    blob = build_canary()
    parsed = reparse(blob, canary=True)
    write_card(a, blob, readme_text(CANARY_README), canary_manifest_text(parsed, blob))
    print("Check it before use:  python -I check_sd_update.py \"%s\" --canary" % os.path.abspath(a.out))
    return 0


def run(a):
    if a.canary:
        return run_canary(a)
    for spec in a.image:
        slot, sep, path = spec.partition("=")
        key = slot.strip().lower()
        if not sep or not path:
            raise Refused("--image needs SLOT=FILE, got %r" % spec)
        if key in REFUSED_SLOTS:
            raise Refused("%r targets %s. This tool never writes the boot, environment or config "
                          "partitions (and lsupdate has no entry for the last two)." % (slot, REFUSED_SLOTS[key]))
        key = SLOT_ALIASES.get(key, key)
        if key not in SLOTS:
            raise Refused("unknown slot %r (kernel, rootfs, app, data; swann only via --erase-swann)" % slot)
        if key == "swann":
            raise Refused("the swann partition can only be blanked (--erase-swann)")
        if getattr(a, key):
            raise Refused("%s given twice" % key)
        setattr(a, key, path)
    if not a.rootfs:
        raise Refused("--rootfs is required")
    if a.no_kernel and (a.kernel or a.allow_kernel):
        raise Refused("--no-kernel contradicts --kernel/--allow-kernel")

    images, sources, notes = {}, {}, []
    stock_path = os.path.join(a.root, "dump", "sd", "kernel.bin")
    stock_ref = read_file(stock_path) if os.path.isfile(stock_path) else None
    if not a.no_kernel:
        kpath = a.kernel or stock_path
        if not os.path.isfile(kpath):
            raise Refused("kernel %s not found (give --kernel, or --no-kernel)" % kpath)
        kdata, is_stock = load_kernel(kpath, a.allow_kernel, stock_ref)
        images["kernel"] = kdata
        sources["zImage-dtb"] = kpath
        notes.append("Kernel: %s. lsupdate compares it with the camera's kernel first and does not "
                     "erase it when they are identical." % ("the stock kernel (sha256 %s)" % STOCK_KERNEL_SHA256
                                                           if is_stock else "NOT the stock kernel (--allow-kernel)"))
    for slot in ("rootfs", "app", "data"):
        path = getattr(a, slot)
        if path:
            images[slot] = load_squashfs(slot, path)
            sources[SLOTS[slot][0]] = path
    if a.erase_swann:
        images["swann"] = b"\xff" * SLOTS["swann"][2]
        sources["swann.squashfs"] = "1,572,864 bytes of 0xFF (blank partition)"

    entries = []
    for slot in ORDER:
        if slot in images:
            entries.append((SLOTS[slot][0], images[slot], FTYPE_WRITE))
        elif slot == "data":
            entries.append(("data.squashfs", b"", FTYPE_PLACEHOLDER))
            notes.append("No --data: the package carries an empty type-0 data.squashfs entry, which "
                         "lsupdate requires and never writes. The data partition stays as it is.")
    if "app" not in images:
        notes.append("No --app: the app partition stays as it is.")
    if "swann" not in images:
        notes.append("No --erase-swann: the swann (stock cloud agent) partition stays as it is.")
    chosen = {SLOTS[s][0]: sha256(images[s]) for s in ("rootfs", "app", "data") if s in images}
    match = [label for label, want in KNOWN_GOOD_SETS if want == chosen]
    if match:
        notes.append("Image set: matches the known-good set %s." % match[0])
    else:
        warn = ("WARNING: this rootfs/app/data combination is not a set known to work together on "
                "hardware (known: %s). A camera flashed with a mismatched set may boot without video, "
                "e.g. the v0.7 rootfs needs the vendor enable_sensor in app, which v0.8 app images lack."
                % "; ".join(label for label, _ in KNOWN_GOOD_SETS))
        notes.append(warn)
        print(warn, file=sys.stderr)
    notes.append("U-Boot environment: if the camera's environment lacks migrate_done=1, lsupdate saves it "
                 "once before flashing (same variables plus migrate_done=1, fileaddr, filesize and the stock "
                 "bootarg_mtdparts). No package can prevent that. The stock default has migrate_done=1.")
    notes.append("Flash protection: the package cannot change U-Boot variables, so the camera keeps the stock "
                 "bootarg_mtdparts without 'ro' flags (a serial install with sd_boot.py flash sets them).")

    blob = build_package(entries)
    parsed = reparse(blob)                          # independent re-check of the bytes
    if [(p[0], p[1], p[4]) for p in parsed] != [(e[0], e[2], len(e[1])) for e in entries]:
        raise Refused("re-parse does not match the entries")
    write_card(a, blob, readme_text(README), manifest_text(parsed, blob, sources, notes))
    print("Check it before use:  python -I check_sd_update.py \"%s\"" % os.path.abspath(a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
