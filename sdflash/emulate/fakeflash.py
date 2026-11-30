#!/usr/bin/env python3
"""fakeflash.py - synthetic 16 MiB flash images of a Swann SWIFI-SE3KPT for the lsupdate
emulator. No per-camera data is used:

  boot, kernel, rootfs, app, swann, data   stock partition images (dump/sd/*.bin), or the same
                                           ranges read from dump/flash_full.bin (--source full:
                                           only these ranges are ever read from that file)
  bootargs (U-Boot environment, 0x30000)   SYNTHESIZED: U-Boot's built-in default environment +
                                           first_boot=0 + a fake wlan_mac (02:00:00:00:00:01),
                                           with a valid CRC32; migrate_done as asked
  config (0xFA0000)                        SYNTHETIC pattern (not 0xFF, so any erase shows)

usage: fakeflash.py OUT.bin [--source sd|full] [--migrate-done N | --no-migrate-done]
                            [--our-camera]   # rootfs v0.7, app/data v0.6, swann blank
"""
import argparse
import hashlib
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lsemu  # noqa: E402
from ubimg import Img, ROOT  # noqa: E402

SD = os.path.join(ROOT, "dump", "sd")
FULL = os.path.join(ROOT, "dump", "flash_full.bin")
LAYOUT = [("boot.bin", 0x000000, 0x030000), ("kernel.bin", 0x040000, 0x300000),
          ("rootfs.bin", 0x340000, 0x200000), ("app.bin", 0x540000, 0x3E0000),
          ("swann.bin", 0x920000, 0x180000), ("data.bin", 0xAA0000, 0x500000)]
PRIVATE = [(0x030000, 0x040000), (0xFA0000, 0x1000000)]       # env, config: never read
FAKE_MAC = "02:00:00:00:00:01"                                 # locally administered, fake
OUR_MTDPARTS = ("sfc:192K(boot)ro,64K(bootargs)ro,3M(kernel)ro,2M(rootfs)ro,"
                "3968K(app)ro,1536K(swann)ro,5M(data)ro,384K(config)")   # what sd_boot.py flash sets
PART = {n: (o, s) for n, o, s in lsemu.PARTS}


def config_pattern():
    out, i = bytearray(b"CCTV-SDFLASH SYNTHETIC CONFIG PARTITION (not camera data)\n"), 0
    while len(out) < 0x60000:
        out += hashlib.sha256(b"sdflash-config-%d" % i).digest()
        i += 1
    return bytes(out[:0x60000])


def synthetic_env(img, migrate_done="1", extra=None):
    env = lsemu.default_env(img)
    env["first_boot"] = "0"
    env["wlan_mac"] = FAKE_MAC
    if migrate_done is None:
        env.pop("migrate_done", None)
    else:
        env["migrate_done"] = migrate_done
    env.update(extra or {})
    return env


def _read_ranges_from_full():
    """Only the non-private ranges of the original dump; env and config are skipped by seek."""
    fl = bytearray(b"\xff" * lsemu.FLASH_SIZE)
    with open(FULL, "rb") as f:
        for _, off, size in LAYOUT:
            for a, z in PRIVATE:
                assert off + size <= a or off >= z
            f.seek(off)
            fl[off:off + size] = f.read(size)
    return fl


def stock_camera(source="sd", migrate_done="1", env_extra=None):
    img = Img()
    if source == "full":
        fl = _read_ranges_from_full()
    else:
        fl = bytearray(b"\xff" * lsemu.FLASH_SIZE)
        for name, off, size in LAYOUT:
            with open(os.path.join(SD, name), "rb") as f:
                b = f.read()
            assert len(b) == size, (name, len(b))
            fl[off:off + size] = b
    fl[lsemu.ENV_OFF:lsemu.ENV_OFF + lsemu.ENV_SIZE] = lsemu.env_image(synthetic_env(img, migrate_done, env_extra))
    fl[0xFA0000:0x1000000] = config_pattern()
    return bytes(fl)


def put(flash, part, image):
    """partition <- image + 0xFF padding (what an erase + write leaves)."""
    off, size = PART[part]
    assert len(image) <= size
    b = bytearray(flash)
    b[off:off + size] = image + b"\xff" * (size - len(image))
    return bytes(b)


def our_camera(rootfs, app, data, migrate_done="1"):
    """Our own camera as flashed (2026-11-28): stock boot/kernel, env with the ro mtdparts,
    rootfs v0.7, app/data v0.6, swann erased."""
    fl = stock_camera(migrate_done=migrate_done, env_extra={"bootarg_mtdparts": OUR_MTDPARTS})
    fl = put(fl, "rootfs", rootfs)
    fl = put(fl, "app", app)
    fl = put(fl, "data", data)
    return put(fl, "swann", b"")


def sd_matches_full():
    """sha256 of each non-private range of flash_full.bin vs the dump/sd image (no data printed)."""
    res = {}
    with open(FULL, "rb") as f:
        for name, off, size in LAYOUT:
            f.seek(off)
            a = hashlib.sha256(f.read(size)).hexdigest()
            with open(os.path.join(SD, name), "rb") as g:
                b = hashlib.sha256(g.read()).hexdigest()
            res[name] = a == b
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--source", choices=("sd", "full"), default="sd")
    ap.add_argument("--migrate-done", default="1")
    ap.add_argument("--no-migrate-done", action="store_true")
    ap.add_argument("--our-camera", action="store_true")
    a = ap.parse_args()
    md = None if a.no_migrate_done else a.migrate_done
    if a.our_camera:
        rd = lambda p: open(os.path.join(ROOT, p), "rb").read()
        fb = our_camera(rd("sdimage/release/v0.7/rootfs.sq"), rd("sdimage/out/v0.6-parts/app.sq"),
                        rd("sdimage/out/v0.6-parts/data.sq"), md)
    else:
        fb = stock_camera(a.source, md)
    with open(a.out, "wb") as f:
        f.write(fb)
    print("wrote", a.out)
