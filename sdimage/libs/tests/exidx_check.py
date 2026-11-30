#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""ARM EHABI unwind tables of a binary: which personality routines and descriptors it uses.

  exidx_check.py BINARY

The vendor app imports __aeabi_unwind_cpp_pr0/pr1 (libgcc_s) and no C++ personality routine.
libgcc_s's personality code calls libstdc++'s __cxa_begin_cleanup / __cxa_type_match /
__cxa_call_unexpected (weak references; with the libstdc++ shim they stay unresolved) only for
cleanup, catch and exception-specification DESCRIPTORS in pr1/pr2 table entries, and only while a
C++ exception propagates. This tool lists every .ARM.exidx entry and fails (exit 1) if any pr1/pr2
entry carries a descriptor or any entry uses another personality routine (generic model).
"""
import re
import struct
import subprocess
import sys

READELF = "readelf"


def sections(path):
    out = subprocess.run([READELF, "-SW", path], check=True, capture_output=True, text=True).stdout
    sec = {}
    for line in out.splitlines():
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
        if m:
            sec[m.group(1)] = (int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16))
    return sec


def prel31(word, place):
    v = word & 0x7FFFFFFF
    if v & 0x40000000:
        v -= 0x80000000
    return (place + v) & 0xFFFFFFFF


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    path = argv[1]
    data = open(path, "rb").read()
    sec = sections(path)
    if ".ARM.exidx" not in sec:
        print("no .ARM.exidx")
        return 1
    xaddr, xoff, xsize = sec[".ARM.exidx"]
    eaddr, eoff, esize = sec.get(".ARM.extab", (0, 0, 0))

    def word_at(addr):
        if eaddr <= addr < eaddr + esize:
            return struct.unpack_from("<I", data, eoff + addr - eaddr)[0]
        raise ValueError(f"address {addr:#x} outside .ARM.extab")

    n = {"cantunwind": 0, "inline-pr0": 0, "extab-pr0": 0, "extab-pr1": 0, "extab-pr2": 0, "generic": 0}
    bad = []
    generic_targets = set()
    for i in range(xsize // 8):
        fn_w, d = struct.unpack_from("<II", data, xoff + 8 * i)
        fn = prel31(fn_w, xaddr + 8 * i)
        if d == 1:
            n["cantunwind"] += 1
            continue
        if d & 0x80000000:
            if (d >> 24) & 0xF != 0:
                bad.append(f"{fn:#x}: inline entry with personality index {(d >> 24) & 0xF}")
            n["inline-pr0"] += 1
            continue
        tab = prel31(d, xaddr + 8 * i + 4)
        w0 = word_at(tab)
        if w0 & 0x80000000:
            idx = (w0 >> 24) & 0xF
            if idx == 0:
                n["extab-pr0"] += 1
            elif idx in (1, 2):
                n[f"extab-pr{idx}"] += 1
                extra = (w0 >> 16) & 0xFF
                desc = word_at(tab + 4 * (1 + extra))
                if desc != 0:
                    bad.append(f"{fn:#x}: pr{idx} entry with descriptors (first word {desc:#x})")
            else:
                bad.append(f"{fn:#x}: compact entry with personality index {idx}")
        else:
            n["generic"] += 1
            generic_targets.add(prel31(w0, tab))
            bad.append(f"{fn:#x}: generic-model entry (personality routine at {prel31(w0, tab):#x})")
    total = xsize // 8
    print(f"{path}: {total} unwind entries: " + ", ".join(f"{k} {v}" for k, v in n.items()))
    if bad:
        print(f"FAIL: {len(bad)} entries need more than pr0/pr1/pr2 without descriptors:")
        for b in bad[:20]:
            print("   " + b)
        return 1
    print("no descriptors and no other personality routine: libgcc's pr0/pr1 only unwind, they never call "
          "__cxa_begin_cleanup / __cxa_type_match / __cxa_call_unexpected for these frames")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
