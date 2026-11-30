"""Dump the camera's 16 MiB SPI NOR flash over the U-Boot console (sf read + md.l).

usage:
  python -I dump_flash.py --out C:\\cctv-1\\dump                  # everything, priority order
  python -I dump_flash.py --out C:\\cctv-1\\dump --parts bootargs  # one partition (quick test)

Read-only by construction: the only commands ever sent are `sf probe 0`,
`sf read <ram> <off> <len>` and `md.l <ram> <count>` (plus Ctrl-C to abort a
running md). Nothing is erased, written or saved to flash/env.

How it works
  * Each 64 KiB chunk is copied flash -> RAM at 0x38008000 (where the stock
    boot loads the kernel, so it cannot collide with U-Boot itself), then
    hex-dumped with md.l: 16 bytes per 67-char line, ~15% faster than md.b.
  * Every line is validated (address continuity, hex format, and the ASCII
    column re-derived from the parsed bytes); a bad chunk is simply re-read.
  * Progress is saved after every chunk, so a stopped dump resumes where it
    left off. Each partition is written to parts/<name>.bin once complete.
"""
import argparse
import json
import os
import re
import struct
import sys
import time
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # our own tools dir
from uboot_cmd import at_prompt, open_port, run  # noqa: E402

FLASH_SIZE = 0x1000000
CHUNK = 0x10000
RAM_BUF = 0x38008000

# From the camera's bootarg_mtdparts:
#   sfc:192K(boot),64K(bootargs),3M(kernel),2M(rootfs),3968K(app),1536K(swann),5M(data),384K(config)
PARTS = {
    "boot":     (0x000000, 0x030000),
    "bootargs": (0x030000, 0x010000),
    "kernel":   (0x040000, 0x300000),
    "rootfs":   (0x340000, 0x200000),
    "app":      (0x540000, 0x3E0000),
    "swann":    (0x920000, 0x180000),
    "data":     (0xAA0000, 0x500000),
    "config":   (0xFA0000, 0x060000),
}
# Env first (self-checking via CRC32), then backdoor-relevant code, bulk data last.
PRIORITY = ["bootargs", "rootfs", "app", "swann", "config", "kernel", "boot", "data"]

LINE_RE = re.compile(rb"^([0-9a-f]{8}):((?: [0-9a-f]{8}){4})    (.{16})$")


class ChunkError(Exception):
    pass


def log(msg, logf=None):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    if logf:
        logf.write(line + "\n")
        logf.flush()


def ascii_column(data):
    """Exactly what U-Boot's print_buffer() shows: 0x20..0x7e as-is, else '.'."""
    return bytes(b if 0x20 <= b < 0x7F else 0x2E for b in data)


def parse_md_l(raw, base, size):
    """Turn `md.l` console output back into bytes, validating every line."""
    out = bytearray()
    expect = base
    for line in raw.split(b"\n"):
        m = LINE_RE.match(line.rstrip(b"\r"))
        if not m:
            continue  # command echo / prompt; a mangled data line shows up below
        addr = int(m.group(1), 16)
        if addr != expect:
            raise ChunkError(f"address jump: got {addr:#x}, expected {expect:#x}")
        data = struct.pack("<4I", *(int(w, 16) for w in m.group(2).split()))
        if ascii_column(data) != m.group(3):
            raise ChunkError(f"ASCII column mismatch at {addr:#x}")
        out += data
        expect += 16
    if len(out) != size:
        raise ChunkError(f"got {len(out)} bytes, expected {size}")
    return bytes(out)


def resync(s):
    """Abort anything running (Ctrl-C at an idle prompt is harmless) and drain."""
    s.write(b"\x03")
    quiet_since = time.time()
    while time.time() - quiet_since < 0.5:
        if s.read(8192):
            quiet_since = time.time()


def read_chunk(s, off, size):
    out = run(s, f"sf read {RAM_BUF:#x} {off:#x} {size:#x}", timeout=8)
    if b"Read: OK" not in out:
        raise ChunkError("sf read failed: " + out.decode(errors="replace").strip()[-120:])
    out = run(s, f"md.l {RAM_BUF:#x} {size // 4:#x}", timeout=8)
    if not at_prompt(out):
        raise ChunkError("md.l output stalled (no prompt)")
    return parse_md_l(out, RAM_BUF, size)


def part_chunks(name):
    off, size = PARTS[name]
    return range(off, off + size, CHUNK)


def save_progress(path, done):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"chunk": CHUNK, "flash_size": FLASH_SIZE, "done": sorted(done)}, f)
    os.replace(tmp, path)


def export_part(img_path, out_dir, name, logf):
    off, size = PARTS[name]
    with open(img_path, "rb") as f:
        f.seek(off)
        data = f.read(size)
    with open(os.path.join(out_dir, "parts", f"{name}.bin"), "wb") as f:
        f.write(data)
    note = ""
    if name == "bootargs":  # U-Boot env: CRC32 (LE) of the remaining 65532 bytes
        ok = struct.unpack("<I", data[:4])[0] == zlib.crc32(data[4:]) & 0xFFFFFFFF
        note = "  env CRC32 " + ("OK - end-to-end dump check passed" if ok else "MISMATCH!")
    log(f"partition {name} complete -> parts/{name}.bin ({size // 1024} KiB){note}", logf)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="COM52")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--parts", default=",".join(PRIORITY), help="comma-separated partitions, in dump order")
    ap.add_argument("--retries", type=int, default=5)
    a = ap.parse_args()

    names = [p.strip() for p in a.parts.split(",") if p.strip()]
    bad = [n for n in names if n not in PARTS]
    if bad:
        sys.exit(f"unknown partition(s) {bad}; known: {', '.join(PARTS)}")

    os.makedirs(os.path.join(a.out, "parts"), exist_ok=True)
    img_path = os.path.join(a.out, "flash.bin")
    prog_path = os.path.join(a.out, "progress.json")
    done = set()
    if os.path.exists(prog_path):
        with open(prog_path) as f:
            done = set(json.load(f)["done"])
    if not os.path.exists(img_path):
        with open(img_path, "wb") as f:
            f.truncate(FLASH_SIZE)

    todo = [(n, off) for n in names for off in part_chunks(n) if off not in done]
    logf = open(os.path.join(a.out, "dump.log"), "a")
    log(f"{len(done)} chunks already done, {len(todo)} to go ({len(todo) * CHUNK // 1024} KiB)", logf)

    with open_port(a.port, a.baud) as s, open(img_path, "r+b") as img:
        resync(s)
        if not at_prompt(run(s, "sf probe 0")):
            sys.exit(f"no 'livingstyle#' prompt on {a.port} - is the camera sitting in U-Boot?")
        t0 = time.time()
        for i, (name, off) in enumerate(todo, 1):
            t = time.time()
            for attempt in range(1, a.retries + 1):
                try:
                    data = read_chunk(s, off, CHUNK)
                    break
                except ChunkError as e:
                    log(f"  {name} @{off:#08x} attempt {attempt} failed: {e}", logf)
                    resync(s)
            else:
                log(f"giving up on chunk {off:#x}; progress saved, re-run to resume", logf)
                sys.exit(1)
            img.seek(off)
            img.write(data)
            img.flush()
            os.fsync(img.fileno())
            done.add(off)
            save_progress(prog_path, done)

            el = time.time() - t0
            rate = i * CHUNK / el
            eta = (len(todo) - i) * CHUNK / rate
            log(f"[{i:3d}/{len(todo)}] {name:8s} @{off:#08x} {time.time() - t:5.1f}s "
                f"{rate:6.0f} B/s  elapsed {el / 60:5.1f}m  ETA {eta / 60:5.1f}m", logf)
            if all(c in done for c in part_chunks(name)):
                export_part(img_path, a.out, name, logf)

    if len(done) == FLASH_SIZE // CHUNK:
        log("FULL FLASH DUMPED -> flash.bin", logf)
    logf.close()


if __name__ == "__main__":
    main()
