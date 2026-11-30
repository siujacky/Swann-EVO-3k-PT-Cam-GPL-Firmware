"""Import the partition files U-Boot wrote to the SD card, cross-check, assemble.

usage: python -I import_sd.py <sd_root, e.g. E:\\> [--dump C:\\cctv-1\\dump]

1. copies <name>.bin from the card into <dump>\\sd\\
2. checks sizes and the U-Boot env CRC, and compares every 64 KiB chunk the
   serial dump already captured (an independent transport path) byte for byte
3. assembles <dump>\\flash_full.bin (16 MiB) and writes <dump>\\SHA256SUMS.txt
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # our own tools dir
from dump_flash import CHUNK, FLASH_SIZE, PARTS  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sd_root")
    ap.add_argument("--dump", default=r"C:\cctv-1\dump")
    a = ap.parse_args()

    dst = os.path.join(a.dump, "sd")
    os.makedirs(dst, exist_ok=True)
    full = bytearray(b"\xff" * FLASH_SIZE)
    sums = []
    for name, (off, size) in sorted(PARTS.items(), key=lambda kv: kv[1][0]):
        local = os.path.join(dst, f"{name}.bin")
        shutil.copyfile(os.path.join(a.sd_root, f"{name}.bin"), local)
        data = open(local, "rb").read()
        if len(data) != size:
            sys.exit(f"{name}.bin is {len(data)} bytes, expected {size}")
        full[off:off + size] = data
        digest = hashlib.sha256(data).hexdigest()
        sums.append(f"{digest}  sd/{name}.bin")
        print(f"{name:9s} @{off:#08x} {size:8d} bytes  sha256 {digest[:16]}...")

    env = full[0x30000:0x40000]
    env_ok = struct.unpack("<I", env[:4])[0] == zlib.crc32(env[4:]) & 0xFFFFFFFF
    print("U-Boot env CRC32:", "OK" if env_ok else "MISMATCH")

    prog = os.path.join(a.dump, "progress.json")
    if os.path.exists(prog):
        with open(prog) as f:
            done = json.load(f)["done"]
        with open(os.path.join(a.dump, "flash.bin"), "rb") as f:
            serial = f.read()
        bad = [o for o in done if serial[o:o + CHUNK] != full[o:o + CHUNK]]
        print(f"serial-vs-SD cross-check: {len(done) - len(bad)}/{len(done)} chunks identical"
              + (f"  MISMATCH at {[hex(o) for o in bad]}" if bad else ""))

    out = os.path.join(a.dump, "flash_full.bin")
    with open(out, "wb") as f:
        f.write(full)
    digest = hashlib.sha256(full).hexdigest()
    sums.insert(0, f"{digest}  flash_full.bin")
    with open(os.path.join(a.dump, "SHA256SUMS.txt"), "w") as f:
        f.write("\n".join(sums) + "\n")
    print(f"assembled {out}  sha256 {digest}")


if __name__ == "__main__":
    main()
