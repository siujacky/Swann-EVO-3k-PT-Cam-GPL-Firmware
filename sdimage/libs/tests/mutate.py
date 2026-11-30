#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Negative controls for code_compare.py: a copy of a rebuilt library with one deliberate change
(python3 -I; test-only).

  mutate.py KIND LIB SYMS ALLOW OUT
      KIND  imm      an immediate operand in a local (non-exported) function that is not allow-listed
            literal  a literal-pool word (a constant or a GOT offset) of a function not allow-listed
            branch   the target of a BL in a function not allow-listed (moved to the next function)
            unwind   the unwind opcodes of an .ARM.exidx entry with inline opcodes
            data     a word of .data that has no relocation
            rodata   one byte of an object in .rodata
            allowed  an immediate operand inside an allow-listed region (as the review's mutant M1b:
                     libc's __malloc_consolidate)
Prints what was changed. code_compare.py compare must FAIL on every OUT.
"""
import os
import struct
import sys

sys.dont_write_bytecode = True                      # no __pycache__ in the component directory
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import code_compare as cc  # noqa: E402


def dp_imm(w):
    """data-processing with an immediate operand (mov/add/sub/cmp ... rX, #imm), cond AL"""
    return w >> 28 == 0xE and (w >> 25) & 7 == 1 and (w & 0xFF) != 0


def main(argv):
    if len(argv) != 6:
        print(__doc__)
        return 2
    kind, lib, symf, allowf, out = argv[1:]
    e = cc.Elf(lib)
    syms = cc.load_syms(symf)
    allow = cc.load_allow(allowf, os.path.basename(lib))
    regs = cc.make_regions(e, syms)
    local = {name for a, size, bind, name in syms["funcs"] if bind == "L"}
    exported = {nm for nm, v, sz, info, sh in e.dynsyms if sh}
    plain = [r for r in regs if r.name not in allow and not r.thumb and not r.name.startswith("(")]
    d = bytearray(e.data)
    off = lambda va: e.section_at(va)["off"] + va - e.section_at(va)["addr"]   # noqa: E731

    def put(va, w, what):
        old = struct.unpack_from("<I", d, off(va))[0]
        struct.pack_into("<I", d, off(va), w)
        print(f"{what} at {va:#x}: {old:08x} -> {w:08x}")

    maps = sorted(syms["maps"])
    data_words = set()
    for (a, k), nxt in zip(maps, maps[1:] + [(None, "a")]):
        sec = e.section_at(a)
        if k != "d" or sec is None or not sec["flags"] & cc.SHF_EXECINSTR:
            continue                                # literal pools: $d inside executable sections only
        end = sec["addr"] + sec["size"]
        data_words.update(range(a & ~3, min(nxt[0], end) if nxt[0] is not None else end, 4))
    if kind == "imm":
        for r in plain:
            if not set(r.names) & local or set(r.names) & exported:
                continue
            for va in range(r.start, r.end, 4):
                w = e.word(va)
                if va not in data_words and dp_imm(w):
                    put(va, w ^ 1, f"imm: {r.name}+{va - r.start:#x}")
                    break
            else:
                continue
            break
    elif kind == "literal":
        for r in plain:
            vas = [va for va in range(r.start, r.end, 4) if va in data_words and 0 < e.word(va) < 0x10000]
            if vas:
                put(vas[0], e.word(vas[0]) + 0x10, f"literal: {r.name}+{vas[0] - r.start:#x}")
                break
    elif kind == "branch":
        starts = sorted(r.start for r in regs)
        done = False
        for r in plain:
            for va in range(r.start, r.end, 4):
                w = e.word(va)
                bt = None if va in data_words or w >> 28 != 0xE or (w >> 24) & 0xF != 0xB else cc.branch_target(w, va)
                if bt and bt[0] in starts:
                    i = starts.index(bt[0])
                    if i + 1 < len(starts):
                        t = starts[i + 1]
                        put(va, (w & 0xFF000000) | (((t - va - 8) >> 2) & 0xFFFFFF), f"branch: {r.name}+{va - r.start:#x} (bl to the next function)")
                        done = True
                        break
            if done:
                break
    elif kind == "unwind":
        s = e.sec.get(".ARM.exidx", {"addr": 0, "size": 0})
        for k in range(s["size"] // 8):
            a = s["addr"] + 8 * k + 4
            w = e.word(a)
            if w & 0x80000000 and w != 1:
                put(a, w ^ 0x00000004, f"unwind: .ARM.exidx entry {k}")
                break
    elif kind == "data":
        s = e.sec[".data"]
        for va in range(s["addr"], s["addr"] + s["size"], 4):
            if va not in e.rels and e.word(va):
                put(va, e.word(va) + 1, "data: .data word")
                break
    elif kind == "rodata":
        s = e.sec.get(".rodata", {"addr": 0, "size": 0})
        objs = [(a, sz, nm) for a, sz, nm in syms["objs"] if s["addr"] <= a < s["addr"] + s["size"] and sz >= 8]
        if objs:
            a, sz, nm = objs[len(objs) // 2]
            d[off(a + 3)] ^= 0x01
            print(f"rodata: object {nm} byte 3 at {a + 3:#x} flipped")
    elif kind == "allowed":
        cands = [x for x in regs if x.name in allow and x.name != "__libc_print_version"]
        r = next((x for x in cands if x.name in ("__malloc_consolidate", "unwind_phase2_forced")), cands[0] if cands else None)
        for va in range(r.start, r.end, 4) if r else ():
            w = e.word(va)
            if va not in data_words and dp_imm(w) and (w >> 21) & 0xF in (2, 4):     # sub/add #imm
                put(va, (w & ~0xFF) | (((w & 0xFF) - 2) & 0xFF), f"allowed: {r.name}+{va - r.start:#x} (immediate - 2)")
                break
    else:
        print(__doc__)
        return 2
    if bytes(d) == e.data:
        print(f"FAIL: no place found for {kind}")
        return 1
    open(out, "wb").write(bytes(d))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
