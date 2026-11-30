"""Copy every flash partition to the camera's SD card from U-Boot, verifying each one.

usage: python -I sd_dump.py [--port COM52] [--dev "mmc 0:1"]

Per partition:  sf read -> RAM A,  fatwrite A -> <name>.bin,
                fatload <name>.bin -> RAM B,  cmp.l A B   (proves the card copy is exact)

Safety:
  * only creates NEW files on the FAT card - refuses if a target name exists;
  * never writes the SPI flash or the U-Boot environment;
  * every command's output is checked; on anything unexpected it stops and
    sends nothing further;
  * RAM A = 0x38008000, RAM B = 0x38600000 (each <= 5 MiB) - both inside the
    range the stock boot already fills on every boot (0x38008000..0x38FC8000),
    so they cannot collide with U-Boot itself.
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # our own tools dir
from dump_flash import PARTS  # noqa: E402
from uboot_cmd import at_prompt, open_port, resync, run  # noqa: E402

BUF_A = 0x38008000
BUF_B = 0x38600000
ORDER = ["bootargs", "boot", "kernel", "rootfs", "app", "swann", "data", "config"]


def step(s, cmd, expect, timeout):
    out = run(s, cmd, timeout=timeout)
    text = out.decode("utf-8", "replace")
    if not at_prompt(out):
        sys.exit(f"STOP: no prompt after `{cmd}` - sending nothing else.\n{text.strip()[-300:]}")
    if not re.search(expect, text):
        sys.exit(f"STOP: unexpected output from `{cmd}`:\n{text.strip()[-300:]}")
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM52")
    ap.add_argument("--dev", default="mmc 0:1")
    a = ap.parse_args()

    with open_port(a.port) as s:
        resync(s)
        listing = step(s, f"fatls {a.dev}", r"file\(s\)", 60)
        existing = {ln.split()[-1].lower() for ln in listing.splitlines()
                    if ln.strip()[:1].isdigit()}
        clash = [f"{n}.bin" for n in ORDER if f"{n}.bin" in existing]
        if clash:
            sys.exit(f"STOP: card already has {clash} - not overwriting anything.")

        step(s, "sf probe 0", r"", 30)
        t_all = time.time()
        for name in ORDER:
            off, size = PARTS[name]
            fn, words = f"{name}.bin", size // 4
            t = time.time()
            step(s, f"sf read {BUF_A:#x} {off:#x} {size:#x}", r"Read: OK", 60)
            step(s, f"fatwrite {a.dev} {BUF_A:#x} {fn} {size:#x}", rf"\b{size} bytes written", 300)
            step(s, f"fatload {a.dev} {BUF_B:#x} {fn}", rf"\b{size} bytes read", 300)
            step(s, f"cmp.l {BUF_A:#x} {BUF_B:#x} {words:#x}",
                 rf"Total of {words} word\(s\) were the same", 120)
            print(f"{fn:13s} {size:8d} bytes  written, read back, compared OK  ({time.time() - t:4.1f}s)",
                  flush=True)
        print(f"all partitions done in {time.time() - t_all:.0f}s\n")
        print(step(s, f"fatls {a.dev}", r"file\(s\)", 60).strip())


if __name__ == "__main__":
    main()
