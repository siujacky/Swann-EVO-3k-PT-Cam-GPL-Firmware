"""ubimg.py - model of the stock U-Boot image of the Swann SWIFI-SE3KPT (dump/boot.bin).

boot.bin (192 KiB, sha256 19fb74d0...): BFWH header + DDR table 0x0-0x1000, DDR start-up code
0x2000-0x7200, a 0x600-byte ARM stub at 0x7200 (the ROM loads the file at 0x38700000, entry
0x38707200), U-Boot proper 0x7800-0x2F5A4, RISC-V stub 0x2F800.
The stub copies file[0x7800:0x2F5A4] to 0x38800000 and jumps there (0x387072C4..0x3870768C),
so U-Boot proper runs at VA = file offset + 0x387F8800; its C code is Thumb-2.
(Adapted from the sdflash "emulate" role's harness, 2026-11-29.)
"""
import hashlib
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("CCTV_ROOT") or os.path.dirname(os.path.dirname(HERE))   # .../cctv-1
BOOT = os.environ.get("UB_BOOT") or os.path.join(ROOT, "dump", "boot.bin")
BOOT_SHA256 = "19fb74d005b6bb08b4dd2173f9619221dcec85bc1a7b05ac117a6e460ced221a"
FILE_START, FILE_END = 0x7800, 0x2F5A4
BASE = 0x38800000
DELTA = BASE - FILE_START          # 0x387F8800


class Img:
    def __init__(self, path=BOOT, check=True):
        with open(path, "rb") as f:
            self.raw = f.read()
        if check and hashlib.sha256(self.raw).hexdigest() != BOOT_SHA256:
            raise SystemExit("boot.bin sha256 mismatch: this harness models only the stock image")
        self.body = self.raw[FILE_START:FILE_END]
        self.base = BASE
        self.end = BASE + len(self.body)

    def u32(self, va):
        return struct.unpack_from("<I", self.body, va - self.base)[0]

    def bytes(self, va, n):
        return self.body[va - self.base: va - self.base + n]

    def cstr(self, va, maxlen=256):
        o = va - self.base
        e = self.body.find(b"\0", o, o + maxlen)
        return None if e < 0 else self.body[o:e].decode("latin1")
