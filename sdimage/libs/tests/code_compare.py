#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Machine-code comparison of a rebuilt library with the stock one: EVERY function, not only the
exported ones (python3 -I; no external modules).

  code_compare.py syms UNSTRIPPED STRIPPED
      Prints the symbol file of a build (written by build_libs.sh to symbols/<lib>.syms): the
      function, object and ARM mapping symbols of the unstripped library, the section layout and
      the SHA-256 of the stripped (shipped) file it belongs to.
  code_compare.py compare STOCK NEW SYMS [--allow FILE] [--lib NAME] [--quiet]
      Exit 0 only if every code region of NEW is identical to code in STOCK, or is listed in the
      allow-list with exactly its bytes (SHA-256 of the region), and the unwind tables, the RW
      segment (data, GOT, dynamic section, relocations) and the .rodata objects that the code
      references agree. Exit 1 otherwise (each unexpected item is printed).
  code_compare.py allowlist STOCK NEW SYMS --lib NAME
      Prints allow-list lines for the regions that differ now (for review; group "?").
  code_compare.py show STOCK NEW SYMS REGION
      Disassembly of a region of NEW (objdump) and of its stock counterpart if it was located.
  code_compare.py ranges ALLOW --lib LIB:NEW:SYMS... MAPS
      qemu -dfilter list (start+size) of the allow-listed regions at the load addresses that MAPS (a
      copy of the program's /proc/self/maps) shows.
  code_compare.py covered ALLOW [--static GROUP,...] --lib LIB:NEW:SYMS... --run MAPS:EXEC_LOG...
      Which allow-listed regions ran: a translated block in a qemu "-d exec" log starts inside them
      (each run with its own load addresses). Exit 1 if one did not run (except the --static groups).

What "identical" means. NEW's .text (and every other executable section) is cut into regions at
every function symbol of the unstripped build (local and global, from SYMS); code between two
functions without a symbol of its own becomes a "gap" region (alignment padding is skipped). The
STOCK file is stripped, so each region is searched for in the whole stock .text. Instruction words
must be equal bit for bit, except:
  - branch offsets (B/BL/BLX): instead, every branch target is resolved on both sides and must be
    the same place: the same offset in the matching stock copy of the target function, or a PLT
    entry of the same imported symbol;
  - literal-pool words (ARM mapping symbol $d in NEW, and every word a PC-relative load reads):
    compared as values; a value that differs must be the same address in both files, read as
    PC-relative (from an "add rX, pc, rY" / "ldr rX, [pc, rY]" use in the region) or GOT-relative:
    the same offset in the RW segment (its internal layout is the same in both files), the same
    code (as above), or .rodata with identical contents at both places (the whole object if the
    unstripped build has an object symbol there, else the NUL-terminated string, else 16 bytes).
Anything else that differs makes the region "differ". The allow-list pins each differing region by
the SHA-256 of its exact bytes, so any further change to such a region is reported as well.
"""
import bisect
import collections
import hashlib
import os
import re
import struct
import subprocess
import sys

SHF_EXECINSTR = 0x4
SHF_ALLOC = 0x2
SHT_NOBITS = 8
PAD_WORDS = {0x00000000, 0xE1A00000, 0xE320F000}      # alignment fill: 0, mov r0,r0, nop
R_ARM_ABS32, R_ARM_TLS_DTPMOD32, R_ARM_TLS_DTPOFF32, R_ARM_TLS_TPOFF32 = 2, 17, 18, 19
R_ARM_GLOB_DAT, R_ARM_JUMP_SLOT, R_ARM_RELATIVE = 21, 22, 23


def sx(v, bits):
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def prel31(w, place):
    return (place + sx(w & 0x7FFFFFFF, 31)) & 0xFFFFFFFF


def ror(v, r):
    r &= 31
    return ((v >> r) | (v << (32 - r))) & 0xFFFFFFFF if r else v


class Elf:
    def __init__(self, path):
        self.path = path
        d = self.data = open(path, "rb").read()
        if d[:4] != b"\x7fELF" or d[4] != 1 or d[5] != 1:
            raise SystemExit(f"{path}: not a 32-bit little-endian ELF file")
        (_, _, _, self.entry, phoff, shoff, _, _, phes, phn, shes, shn, shstrndx) = struct.unpack_from("<HHIIIIIHHHHHH", d, 16)
        self.secs = []
        for i in range(shn):
            nm, ty, fl, ad, of, sz, lk, inf, al, es = struct.unpack_from("<10I", d, shoff + i * shes)
            self.secs.append(dict(name=nm, type=ty, flags=fl, addr=ad, off=of, size=sz, link=lk, entsize=es, idx=i))
        sh = self.secs[shstrndx]
        for s in self.secs:
            s["name"] = self.cstr(sh["off"] + s["name"])
        self.sec = {s["name"]: s for s in self.secs}
        self.phdrs = [struct.unpack_from("<8I", d, phoff + i * phes) for i in range(phn)]
        rw = [p for p in self.phdrs if p[0] == 1 and p[6] & 2]
        self.rw = (rw[0][2], rw[0][5], rw[0][4]) if rw else (0, 0, 0)          # vaddr, memsz, filesz
        self.dynsyms = self._syms(".dynsym", ".dynstr")
        self.rels = {}
        for s in self.secs:
            if s["type"] == 9:                                                  # SHT_REL
                for k in range(s["size"] // 8):
                    off, info = struct.unpack_from("<II", d, s["off"] + 8 * k)
                    sym = info >> 8
                    self.rels[off] = (info & 0xFF, self.dynsyms[sym][0] if sym else "")
        self.dyn = []
        if ".dynamic" in self.sec:
            s = self.sec[".dynamic"]
            for k in range(s["size"] // 8):
                t, v = struct.unpack_from("<iI", d, s["off"] + 8 * k)
                self.dyn.append((t, v))
                if t == 0:
                    break
        self.got = next((v for t, v in self.dyn if t == 3), self.sec.get(".got", {}).get("addr", 0))
        self.plt = self._plt()

    def cstr(self, off):
        return self.data[off:self.data.index(b"\0", off)].decode("latin-1")

    def _syms(self, symsec, strsec):
        if symsec not in self.sec:
            return []
        s, st = self.sec[symsec], self.sec[strsec]
        out = []
        for k in range(s["size"] // 16):
            nm, val, size, info, oth, shndx = struct.unpack_from("<IIIBBH", self.data, s["off"] + 16 * k)
            out.append((self.cstr(st["off"] + nm), val, size, info, shndx))
        return out

    def _plt(self):
        """PLT entry address -> imported symbol (ARM PLT: 20-byte PLT0, 12-byte entries)"""
        out = {}
        s = self.sec.get(".plt")
        if not s:
            return out
        a = s["addr"] + 20
        while a + 12 <= s["addr"] + s["size"]:
            w0, w1, w2 = (self.word(a + 4 * i) for i in range(3))
            if (w0 & 0xFFFFF000) == 0xE28FC000 and (w1 & 0xFFFFF000) == 0xE28CC000 and (w2 & 0xFFFFF000) == 0xE5BCF000:
                slot = (a + 8 + ror(w0 & 0xFF, 2 * ((w0 >> 8) & 0xF)) + ror(w1 & 0xFF, 2 * ((w1 >> 8) & 0xF)) + (w2 & 0xFFF)) & 0xFFFFFFFF
                out[a] = self.rels.get(slot, (0, f"?slot@{slot:#x}"))[1]
            a += 12
        return out

    def section_at(self, va):
        for s in self.secs:
            if s["flags"] & SHF_ALLOC and s["addr"] <= va < s["addr"] + s["size"]:
                return s
        return None

    def read(self, va, n):
        s = self.section_at(va)
        if s is None or s["type"] == SHT_NOBITS:
            return None
        o = va - s["addr"]
        return self.data[s["off"] + o:s["off"] + min(o + n, s["size"])]

    def word(self, va):
        b = self.read(va, 4)
        return struct.unpack("<I", b)[0] if b and len(b) == 4 else None

    def exec_secs(self):
        return [s for s in self.secs if s["flags"] & SHF_EXECINSTR and s["type"] == 1 and s["name"] != ".plt"]

    def in_rw(self, va):
        return self.rw[0] <= va < self.rw[0] + self.rw[1]

    def in_ro_data(self, va):
        s = self.section_at(va)
        return s is not None and not s["flags"] & SHF_EXECINSTR and not s["flags"] & 1 and s["type"] != SHT_NOBITS


# ----------------------------------------------------------------------------- ARM decoding
def branch_target(w, a):
    """(target, to_thumb) of B/BL/BLX(imm), else None"""
    if (w >> 25) & 7 != 0b101:
        return None
    if w >> 28 != 0xF:
        return ((a + 8 + (sx(w & 0xFFFFFF, 24) << 2)) & 0xFFFFFFFF, False)
    return ((a + 8 + (sx(w & 0xFFFFFF, 24) << 2) + (((w >> 24) & 1) << 1)) & 0xFFFFFFFF, True)


def mask_word(w):
    if (w >> 25) & 7 == 0b101:
        return w & (0xFE000000 if w >> 28 == 0xF else 0xFF000000)
    return w


def pc_loads(w, a):
    """[(target, nbytes)] read by a PC-relative load at a (ARM state), else []"""
    if w >> 28 == 0xF:
        return []
    if (w & 0x0F3F0000) == 0x051F0000:                                  # LDR/LDRB rT, [pc, #+-imm12]
        off = w & 0xFFF
        return [((a + 8 + (off if w & (1 << 23) else -off)) & 0xFFFFFFFF, 1 if w & (1 << 22) else 4)]
    if (w & 0x0F6F0090) == 0x014F0090 and (w >> 5) & 3:                # LDRD/LDRH/LDRSB/LDRSH literal
        off = ((w >> 4) & 0xF0) | (w & 0xF)
        sh, ld = (w >> 5) & 3, (w >> 20) & 1
        n = {(0, 2): 8, (1, 1): 2, (1, 2): 1, (1, 3): 2}.get((ld, sh))
        return [((a + 8 + (off if w & (1 << 23) else -off)) & 0xFFFFFFFF, n)] if n else []
    if (w & 0x0F3F0E00) == 0x0D1F0A00:                                  # VLDR literal
        off = (w & 0xFF) * 4
        return [(((a + 8) & ~3) + (off if w & (1 << 23) else -off) & 0xFFFFFFFF, 8 if w & 0x100 else 4)]
    return []


def pc_use_reg(w):
    """add rD, pc, rM / add rD, rN, pc / ldr rT, [pc, rM]: the register whose value is used
    PC-relative, else None"""
    if w >> 28 == 0xF:
        return None
    if (w & 0x0FE00FF0) == 0x00800000:
        rn, rm = (w >> 16) & 15, w & 15
        if rn == 15:
            return rm
        if rm == 15:
            return rn
    if (w & 0x0E100FF0) == 0x06100000 and ((w >> 16) & 15) == 15:
        return w & 15
    return None


def pc_use(w):
    return pc_use_reg(w) is not None


def ldr_literal_reg(w):
    """rT of a plain LDR rT, [pc, #imm] (word), else None"""
    if w >> 28 != 0xF and (w & 0x0F7F0000) == 0x051F0000:
        return (w >> 12) & 15
    return None


def writes_reg(w, reg):
    """does the ARM instruction w (maybe) write register reg? (approximate, errs on yes)"""
    top = (w >> 25) & 7
    if w >> 28 == 0xF:
        return top == 5 and reg in (0, 1, 2, 3, 12, 14)                 # BLX(imm) is a call
    if top == 7:                                                    # SVC (result in r0) / MRC, VMOV rT, sN
        return reg == 0 if w & (1 << 24) else bool(w & (1 << 20) and w & 0x10 and (w >> 12) & 15 == reg)
    if top == 6:                                                    # VLDR/VLDM writeback, VMOV rT, rT2, dM
        if (w >> 21) & 0x7F == 0b1100010 and w & (1 << 20):
            return reg in ((w >> 12) & 15, (w >> 16) & 15)
        return (w >> 16) & 15 == reg and bool(w & (1 << 21))
    if (w >> 26) & 3 == 0:
        if top == 0 and (w & 0x90) == 0x90:                         # multiply / extra load-store
            if (w >> 5) & 3 == 0:                                   # multiply: Rd in 19-16 (and 15-12 long)
                return reg in ((w >> 16) & 15, (w >> 12) & 15)
            if w & (1 << 20) or (w >> 5) & 3 == 2:                  # loads, LDRD
                return reg in ((w >> 12) & 15, ((w >> 12) & 15) + 1, (w >> 16) & 15)
            return reg == (w >> 16) & 15 and bool(w & (1 << 21) or not w & (1 << 24))
        op = (w >> 21) & 15
        if 8 <= op <= 11 and w & (1 << 20):                         # TST/TEQ/CMP/CMN
            return False
        return (w >> 12) & 15 == reg
    if (w >> 26) & 3 == 1:                                          # LDR/STR
        if w & (1 << 20) and (w >> 12) & 15 == reg:
            return True
        return (w >> 16) & 15 == reg and bool(w & (1 << 21) or not w & (1 << 24))
    if top == 4:                                                    # LDM/STM
        return bool(w & (1 << 20) and w & (1 << reg)) or (bool(w & (1 << 21)) and (w >> 16) & 15 == reg)
    if top == 5:                                                    # B/BL/BLX: calls clobber r0-r3, ip, lr
        return bool(w & (1 << 24) or w >> 28 == 0xF) and reg in (0, 1, 2, 3, 12, 14)
    return True


# ----------------------------------------------------------------------------- symbols file
def make_syms(unstripped, stripped):
    u = Elf(unstripped)
    st = Elf(stripped)
    out = [f"# code_compare.py syms: symbols of {os.path.basename(stripped)} from the unstripped build",
           f"sha256 {hashlib.sha256(st.data).hexdigest()}"]
    for s in st.secs:
        if s["flags"] & SHF_ALLOC:
            out.append(f"S {s['name']} {s['addr']:08x} {s['size']:x}")
    syms = u._syms(".symtab", ".strtab")
    for name, val, size, info, shndx in sorted(set(syms), key=lambda x: (x[1], x[0])):
        typ, bind = info & 15, info >> 4
        if shndx == 0 or shndx >= 0xFF00:
            continue
        if typ == 2:                                    # binding: L(ocal) G(lobal) W(eak)
            out.append(f"F {val:08x} {size} {'LGW'[bind] if bind < 3 else '?'} {name}")
        elif typ == 1:
            out.append(f"O {val:08x} {size} {name}")
        elif typ == 0 and name[:2] in ("$a", "$d", "$t") and (len(name) == 2 or name[2] == "."):
            out.append(f"M {val:08x} {name[1]}")
    return "\n".join(out) + "\n"


def load_syms(path):
    f = dict(sha=None, secs={}, funcs=[], objs=[], maps=[])
    for line in open(path):
        p = line.split()
        if not p or p[0].startswith("#"):
            continue
        if p[0] == "sha256":
            f["sha"] = p[1]
        elif p[0] == "S":
            f["secs"][p[1]] = (int(p[2], 16), int(p[3], 16))
        elif p[0] == "F":
            f["funcs"].append((int(p[1], 16), int(p[2]), p[3], p[4]))
        elif p[0] == "O":
            f["objs"].append((int(p[1], 16), int(p[2]), p[3]))
        elif p[0] == "M":
            f["maps"].append((int(p[1], 16), p[2]))
    return f


# ----------------------------------------------------------------------------- regions
class Region:
    __slots__ = ("name", "start", "end", "thumb", "names", "lits", "cands", "status", "why", "sha")

    def __init__(self, name, start, end, thumb, names):
        self.name, self.start, self.end, self.thumb, self.names = name, start, end, thumb, names
        self.lits, self.cands, self.status, self.why, self.sha = set(), [], None, "", ""


def make_regions(new, syms):
    """cut every executable section of NEW at the function symbols (a function: its symbol size, or
    up to the next symbol if the size is 0); code between functions that has no symbol of its own
    becomes a "gap" region; alignment fill (PAD_WORDS) around gaps and after size-0 symbols is
    skipped"""
    by_start = collections.defaultdict(list)
    for a, size, bind, name in syms["funcs"]:
        by_start[a & ~1].append((size, bind, name, a & 1))
    out = []

    def half(x):
        b = new.read(x, 2)
        return struct.unpack("<H", b)[0] if b and len(b) == 2 else None

    def gap(a, e, label):
        while a < e and (a % 4 or e - a < 4) and half(a) in (0xBF00, 0x46C0):   # Thumb nop fill
            a += 2
        while a < e and new.word(a) in PAD_WORDS:
            a += 4
        while e > a and (e % 4 or e - a < 4) and half(e - 2) in (0xBF00, 0x46C0):
            e -= 2
        while e > a and new.word(e - 4) in PAD_WORDS:
            e -= 4
        if e > a:
            out.append(Region(label, a, e, bool(a % 4 or e % 4), [label]))

    for sec in new.exec_secs():
        lo, hi = sec["addr"], sec["addr"] + sec["size"]
        starts = sorted(a for a in by_start if lo <= a < hi)
        pos = lo
        for i, a in enumerate(starts):
            nxt = starts[i + 1] if i + 1 < len(starts) else hi
            if pos < a:
                gap(pos, a, f"(code before {by_start[a][0][2]})")
            ents = by_start[a]
            size = max(e[0] for e in ents)
            thumb = any(e[3] for e in ents)
            names = sorted({e[2] for e in ents}, key=lambda n: (n.startswith("__GI_"), n.startswith("_"), n))
            if size:
                end = a + size
            else:
                end = nxt
                while end > a + 4 and not thumb and new.word(end - 4) in PAD_WORDS:
                    end -= 4
            if end > a:
                out.append(Region(names[0], a, end, thumb, names))
            pos = max(pos, end)
        if pos < hi:
            gap(pos, hi, f"(code at the end of {sec['name']})")
    seen = collections.Counter(r.name for r in out)
    for r in out:
        if seen[r.name] > 1:
            r.name = f"{r.name}@{r.start:x}"
    return out


# ----------------------------------------------------------------------------- comparison
class Compare:
    def __init__(self, stock, new, syms):
        self.s, self.n, self.syms = stock, new, syms
        self.problems = []           # unexpected findings (besides differing regions)
        self.notes = []
        self.stats = collections.Counter()
        self.objs = sorted((a, sz, nm) for a, sz, nm in syms["objs"] if sz > 0)
        self.obj_starts = [o[0] for o in self.objs]
        self.inferred = collections.defaultdict(set)    # (region, offset) -> stock targets (differing regions)
        self.bss_map = collections.defaultdict(set)     # NEW .bss object -> stock addresses (moved objects)
        self.ro_ok = set()                              # .rodata bytes of NEW verified by content
        self.s_export = {}                              # stock exported function name -> address
        for nm, val, size, info, shndx in stock.dynsyms:
            if info & 15 == 2 and shndx:
                self.s_export[nm] = val & ~1
        self.bounds_n = self.bounds(new)
        self.bounds_s = self.bounds(stock)
        self.check_layout()
        self.regions = make_regions(new, syms)
        self.rstarts = [r.start for r in self.regions]
        maps = sorted(syms["maps"])
        self.map_addr = [m[0] for m in maps]
        self.map_kind = [m[1] for m in maps]
        # every word of STOCK's executable sections (but the PLT), searchable by its masked value
        self.s_addrs, self.s_words = [], []
        for sec in self.s.exec_secs():
            for a in range(sec["addr"], sec["addr"] + sec["size"] - 3, 4):
                self.s_addrs.append(a)
                self.s_words.append(self.s.word(a))
        self.index = collections.defaultdict(list)
        for i, w in enumerate(self.s_words):
            self.index[mask_word(w)].append(i)

    def check_layout(self):
        want = self.syms["secs"]
        have = {s["name"]: (s["addr"], s["size"]) for s in self.n.secs if s["flags"] & SHF_ALLOC}
        if want != have:
            raise SystemExit(f"FAIL: the symbol file does not describe {self.n.path} (section layout differs)")
        sha = hashlib.sha256(self.n.data).hexdigest()
        if sha != self.syms["sha"]:
            self.notes.append(f"note: {os.path.basename(self.n.path)} is not the file the symbol file was made for "
                              f"(sha256 {sha[:16]} != {self.syms['sha'][:16]}; same section layout): a modified copy?")

    # -- helpers
    @staticmethod
    def bounds(elf):
        out = collections.defaultdict(set)
        for s in elf.secs:
            if s["flags"] & SHF_ALLOC and s["name"]:
                out[s["addr"]].add((s["name"], "start"))
                out[s["addr"] + s["size"]].add((s["name"], "end"))
        return out

    def obj_at(self, va):
        i = bisect.bisect_right(self.obj_starts, va) - 1
        best = None
        for j in range(max(0, i - 8), i + 1):
            a, sz, nm = self.objs[j]
            if a <= va < a + sz and (best is None or sz < best[1]):
                best = (a, sz, nm)
        return best

    def region_at(self, va):
        i = bisect.bisect_right(self.rstarts, va) - 1
        if i >= 0 and self.regions[i].start <= va < self.regions[i].end:
            return self.regions[i]
        return None

    def is_data_word(self, va):
        i = bisect.bisect_right(self.map_addr, va) - 1
        return i >= 0 and self.map_kind[i] == "d"

    def s_exec(self, va):
        s = self.s.section_at(va)
        return s is not None and s["flags"] & SHF_EXECINSTR

    def content(self, tn, ts):
        """do NEW's .rodata at tn and STOCK's at ts hold the same object?"""
        best = self.obj_at(tn)
        if best:
            a, sz, nm = best
            bn, bs = self.n.read(a, sz), self.s.read(ts - (tn - a), sz)
            ok = bn is not None and bn == bs
            if ok:
                self.ro_ok.update(range(a, a + sz))
            return ok
        bn = self.n.read(tn, 4096) or b""
        z = bn.find(b"\0")
        if 0 <= z and all(32 <= c < 127 or c in (9, 10, 13) or c >= 0x80 for c in bn[:z]):
            n = z + 1                                   # a string (maybe ""): up to its NUL
        else:
            n = min(16, len(bn))                        # anything else: 16 bytes, not all zero
            if not any(bn[:n]):
                return False
        ok = n > 0 and self.s.read(ts, n) == bn[:n]
        if ok:
            self.ro_ok.update(range(tn, tn + n))
        return ok

    def correspond(self, tn, ts, region=None):
        """is address tn of NEW the same place as address ts of STOCK? True / False / "inferred" """
        n, s = self.n, self.s
        if self.bounds_n.get(tn) and self.bounds_n[tn] & self.bounds_s.get(ts, set()):
            return True                                 # start/end of the same section (__exidx_start ...)
        if n.in_rw(tn) or s.in_rw(ts):
            if not (n.in_rw(tn) and s.in_rw(ts)):
                return False
            if tn - n.rw[0] == ts - s.rw[0]:
                return True
            # a .bss object at another offset (same .bss size, other order): consistent map, checked later
            o = self.obj_at(tn)
            sec = n.section_at(tn)
            if o and sec and sec["type"] == SHT_NOBITS:
                self.bss_map[o].add(ts - (tn - o[0]))
                return "moved"
            return False
        if tn in n.plt or ts in s.plt:
            return n.plt.get(tn) is not None and n.plt.get(tn) == s.plt.get(ts)
        r = self.region_at(tn)
        if r is not None:
            if not self.s_exec(ts):
                return False
            off = tn - r.start
            if r.status == "same" or (r.status is None and r.cands):
                return any(c + off == ts for c in r.cands)
            exp = [self.s_export[x] for x in r.names if x in self.s_export]
            if exp:                                     # a differing exported function: its stock address
                return exp[0] + off == ts
            self.inferred[(r.name, off)].add(ts)
            return "inferred"
        if n.in_ro_data(tn) and s.in_ro_data(ts):
            return self.content(tn, ts)
        return False

    # -- one region against one stock position
    def masked(self, r):
        words = [self.n.word(a) for a in range(r.start, r.end, 4)]
        lits = set()
        for k, w in enumerate(words):
            a = r.start + 4 * k
            if self.is_data_word(a):
                lits.add(k)
        for k, w in enumerate(words):
            if k in lits:
                continue
            for t, nb in pc_loads(w, r.start + 4 * k):
                for x in range((t - r.start) // 4, (t + nb - 1 - r.start) // 4 + 1):
                    if 0 <= x < len(words):
                        lits.add(x)
        r.lits = lits
        return words, [None if k in lits else mask_word(w) for k, w in enumerate(words)]

    def find(self, r):
        """stock word indexes where the region's masked words appear"""
        words, m = self.masked(r)
        keys = [(k, v) for k, v in enumerate(m) if v is not None]
        if not keys:
            return words, m, []
        # anchor: the rarest of the first 8 non-literal words
        k0, v0 = min(keys[:8], key=lambda kv: len(self.index.get(kv[1], ())))
        out = []
        n = len(m)
        for p in self.index.get(v0, ()):
            st = p - k0
            if st < 0 or st + n > len(self.s_words) or self.s_addrs[st + n - 1] - self.s_addrs[st] != 4 * (n - 1):
                continue
            if all(v is None or mask_word(self.s_words[st + k]) == v for k, v in enumerate(m)):
                out.append(self.s_addrs[st])
        return words, m, out

    def verify(self, r, words, c, record=False):
        """resolve branch targets and literals of region r against stock copy at c: list of problems"""
        bad = []
        use_sites = [k for k, w in enumerate(words) if k not in r.lits and pc_use(w)]
        loads = collections.defaultdict(list)       # literal index -> indexes of the LDRs that read it
        for j, w in enumerate(words):
            rt = None if j in r.lits else ldr_literal_reg(w)
            if rt is not None:
                t = pc_loads(w, r.start + 4 * j)[0][0]
                if (t - r.start) % 4 == 0 and 0 <= (t - r.start) // 4 < len(words):
                    loads[(t - r.start) // 4].append((j, rt))
        for k, w in enumerate(words):
            an, as_ = r.start + 4 * k, c + 4 * k
            ws = self.s.word(as_)
            if k in r.lits:
                if w == ws:
                    self.stats["lit_equal"] += record
                    continue
                ok = False
                for j, rt in loads.get(k, ()):
                    # the instruction that uses the loaded value: PC-relative (sym - (.LPIC + 8)) or,
                    # if there is none before the register is overwritten, GOT-relative
                    u = None
                    cl = words[j] >> 28
                    for x in range(j + 1, min(len(words), j + 64)):
                        if x in r.lits:
                            continue
                        cx = words[x] >> 28
                        if cl < 14 and cx < 14 and cx == cl ^ 1:
                            continue                # runs only when the load did not (ldreq ... ldrne)
                        if pc_use_reg(words[x]) == rt:
                            u = x
                            break
                        if writes_reg(words[x], rt):
                            break
                    if u is not None:
                        res = self.correspond((w + r.start + 4 * u + 8) & 0xFFFFFFFF, (ws + c + 4 * u + 8) & 0xFFFFFFFF, r)
                    else:
                        res = self.correspond((self.n.got + w) & 0xFFFFFFFF, (self.s.got + ws) & 0xFFFFFFFF, r)
                    if res:
                        ok = res
                        break
                if not ok and k not in loads:       # not read by a plain LDR: the strict interpretations only
                    for u in use_sites:
                        res = self.correspond((w + r.start + 4 * u + 8) & 0xFFFFFFFF, (ws + c + 4 * u + 8) & 0xFFFFFFFF, r)
                        if res and res != "moved":
                            ok = res
                            break
                    if not ok:
                        res = self.correspond((self.n.got + w) & 0xFFFFFFFF, (self.s.got + ws) & 0xFFFFFFFF, r)
                        ok = res if res != "moved" else False
                if ok:
                    self.stats["lit_resolved"] += record
                    continue
                bad.append(f"literal at +{4 * k:#x}: {w:#010x} vs {ws:#010x} (not the same address)")
                continue
            bt = branch_target(w, an)
            if bt is None:
                if w != ws:
                    bad.append(f"+{4 * k:#x}: {w:08x} vs {ws:08x}")
                continue
            bs = branch_target(ws, as_)
            if bs is None or bs[1] != bt[1]:
                bad.append(f"+{4 * k:#x}: branch kind")
                continue
            if r.start <= bt[0] < r.end:                        # inside the region: same offset
                if bt[0] - r.start != bs[0] - c:
                    bad.append(f"+{4 * k:#x}: local branch target")
                continue
            res = self.correspond(bt[0], bs[0], r)
            if not res:
                bad.append(f"+{4 * k:#x}: branch to {self.describe(bt[0])} vs stock {bs[0]:#x}")
            elif record:
                self.stats["branch_plt" if bt[0] in self.n.plt else ("branch_inferred" if res == "inferred" else "branch_ok")] += 1
        return bad

    def describe(self, va):
        if va in self.n.plt:
            return f"{self.n.plt[va]}@plt"
        r = self.region_at(va)
        return f"{r.name}+{va - r.start:#x}" if r else f"{va:#x}"

    def thumb_find(self, r):
        """Thumb code (libgcc's tiny __gnu_thumb1_case_* helpers): byte-identical copies"""
        b = self.n.read(r.start, r.end - r.start)
        out = []
        for st in self.s.exec_secs():
            text = self.s.data[st["off"]:st["off"] + st["size"]]
            i = text.find(b)
            while i >= 0:
                if i % 2 == 0:
                    out.append(st["addr"] + i)
                i = text.find(b, i + 1)
        return out

    def run(self):
        # pass 1: structural candidates (instructions with branch offsets and literals masked)
        cache = {}
        for r in self.regions:
            r.sha = hashlib.sha256(self.n.read(r.start, r.end - r.start)).hexdigest()[:16]
            if r.thumb:
                r.cands = self.thumb_find(r)
                cache[r.name] = None
                continue
            words, m, c = self.find(r)
            r.cands = c
            cache[r.name] = words
        # a function exported by the stock library must be found at its stock address
        for r in self.regions:
            exp = [self.s_export[x] for x in r.names if x in self.s_export]
            if exp and r.cands and exp[0] not in r.cands:
                r.why = f"the same code is in stock, but not at stock {r.names[0]} ({exp[0]:#x})"
            if exp:
                r.cands = [c for c in r.cands if c == exp[0]]
        # pass 2..: resolve branch targets and literals; small regions that match several stock
        # places are pinned by a neighbour at the same distance; until nothing changes
        for _ in range(10):
            changed = False
            for r in self.regions:
                if r.thumb or not r.cands:
                    continue
                keep = [c for c in r.cands if not self.verify(r, cache[r.name], c)]
                if keep != r.cands:
                    if not keep:
                        r.why = "; ".join(self.verify(r, cache[r.name], r.cands[0])[:3])
                    r.cands, changed = keep, True
            for i, r in enumerate(self.regions):
                if len(r.cands) < 2:
                    continue
                for j in (i - 1, i + 1, i - 2, i + 2):
                    q = self.regions[j] if 0 <= j < len(self.regions) else None
                    if q and len(q.cands) == 1 and q.cands[0] + (r.start - q.start) in r.cands:
                        r.cands, changed = [q.cands[0] + (r.start - q.start)], True
                        break
            if not changed:
                break
        self.inferred.clear()
        self.bss_map.clear()
        for r in self.regions:
            r.status = "same" if r.cands else "differs"
        self.ambiguous = [r for r in self.regions if len(r.cands) > 1]
        for r in self.regions:                                   # final pass with statistics
            if r.status == "same" and not r.thumb and len(r.cands) == 1:
                self.verify(r, cache[r.name], r.cands[0], record=True)
        for (name, off), targets in sorted(self.inferred.items()):
            if len(targets) > 1:
                self.problems.append(f"branches/addresses into the differing region {name}+{off:#x} reach "
                                     f"{len(targets)} different stock places: {sorted(hex(t) for t in targets)[:4]}")
        # moved .bss objects: one stock place each, no two at the same place, inside stock's .bss
        sb = self.s.sec.get(".bss", {"addr": 0, "size": 0})
        taken = []
        for (a, sz, nm), bases in sorted(self.bss_map.items()):
            if len(bases) > 1:
                self.problems.append(f".bss object {nm} is referenced as {len(bases)} different stock places")
                continue
            b = next(iter(bases))
            if not sb["addr"] <= b <= b + sz <= sb["addr"] + sb["size"]:
                self.problems.append(f".bss object {nm} maps outside the stock .bss ({b:#x})")
            taken.append((b, b + sz, nm))
        taken.sort()
        for (b1, e1, n1), (b2, e2, n2) in zip(taken, taken[1:]):
            if b2 < e1:
                self.problems.append(f".bss objects {n1} and {n2} map to overlapping stock places")
        self.stats["bss_moved"] = len(taken)
        # the other direction: stock code that no identical new region accounts for (it must be the
        # stock counterparts of the differing regions; a stock function missing from the new build
        # would show up here)
        covered = set()
        for r in self.regions:
            for c in r.cands:
                covered.update(range(c, c + r.end - r.start, 4))
        left = [a for a, w in zip(self.s_addrs, self.s_words) if a not in covered and w not in PAD_WORDS]
        self.stats["stock_left"] = 4 * len(left)
        self.stats["stock_left_runs"] = sum(1 for i, a in enumerate(left) if i == 0 or left[i - 1] != a - 4)
        self.stats["new_diff_bytes"] = sum(r.end - r.start for r in self.regions if r.status == "differs")
        self.check_unwind()
        self.check_rw()
        self.check_rodata()

    # -- allow-list group "wrapper-store": checked, not only stated
    def wrapper_store(self, r):
        """None if region r is the stock function of the same name with only "str rT, [sp, #o]"
        inserted, each storing back the value "ldr rT, [sp, #o]" loaded earlier in the function (rT not
        written in between); instructions compared with branch offsets masked, literal-pool words
        (addresses) skipped. Else what differs."""
        name = next((x for x in r.names if x in self.s_export), None)
        if name is None:
            return "no stock function of that name"
        sa = self.s_export[name]
        ssz = next(sz for nm, v, sz, i, sh in self.s.dynsyms if nm == name)
        nw = [self.n.word(a) for a in range(r.start, r.end, 4)]
        sw = [self.s.word(a) for a in range(sa, sa + ssz, 4)]
        self.masked(r)
        i = j = stores = 0
        pairs, loads = {}, []                       # new word index -> stock word index; PC-relative loads
        while i < len(sw) or j < len(nw):
            if i < len(sw) and j < len(nw):
                a, b = nw[j], sw[i]
                if j in r.lits or mask_word(a) == mask_word(b):
                    pairs[j], i, j = i, i + 1, j + 1
                    continue
                ra, rb = ldr_literal_reg(a), ldr_literal_reg(b)
                if ra is not None and ra == rb and (a & 0xFFFFF000) == (b & 0xFFFFF000):
                    # the same load from a literal pool that moved: must read the matching literal
                    loads.append(((pc_loads(a, r.start + 4 * j)[0][0] - r.start) // 4,
                                  (pc_loads(b, sa + 4 * i)[0][0] - sa) // 4))
                    pairs[j], i, j = i, i + 1, j + 1
                    continue
            w = nw[j] if j < len(nw) else None
            if w is not None and (w & 0xFFFF0000) == 0xE58D0000:            # str rT, [sp, #imm12]
                rt, off = (w >> 12) & 15, w & 0xFFF
                k = max((x for x in range(j) if nw[x] == 0xE59D0000 | (rt << 12) | off), default=None)
                if k is not None and not any(writes_reg(nw[x], rt) for x in range(k + 1, j)):
                    stores, j = stores + 1, j + 1
                    continue
            return f"other difference at new +{4 * j:#x} / stock +{4 * i:#x}"
        if any(pairs.get(tj) != ti for tj, ti in loads):
            return "a PC-relative load reads another literal"
        return None if stores else "no inserted store"

    # -- unwind tables: the entry that covers each instruction
    def exidx(self, elf):
        s = elf.sec.get(".ARM.exidx")
        ents = []
        if not s:
            return [], []
        for k in range(s["size"] // 8):
            a = s["addr"] + 8 * k
            w0, w1 = elf.word(a), elf.word(a + 4)
            fn = prel31(w0, a)
            if w1 == 1:
                d = ("cantunwind",)
            elif w1 & 0x80000000:
                d = ("inline", w1)
            else:
                ea = prel31(w1, a + 4)
                e0 = elf.word(ea)
                if e0 & 0x80000000:
                    n = 0 if (e0 >> 24) & 15 == 0 else (e0 >> 16) & 0xFF
                    ws = [elf.word(ea + 4 * i) for i in range(n + 1)]
                    if (e0 >> 24) & 15 in (1, 2):              # descriptors follow, 0-terminated
                        x = ea + 4 * (n + 1)
                        while True:
                            v = elf.word(x)
                            ws.append(v)
                            x += 4
                            if v == 0 or len(ws) > 64:
                                break
                    d = ("extab",) + tuple(ws)
                else:
                    d = ("generic", prel31(e0, ea))
            ents.append((fn, d))
        ents.sort()
        return [e[0] for e in ents], [e[1] for e in ents]

    def check_unwind(self):
        na, nd = self.exidx(self.n)
        sa, sd = self.exidx(self.s)
        self.stats["exidx_new"], self.stats["exidx_stock"] = len(na), len(sa)
        if any(d[0] == "generic" for d in nd + sd):
            self.problems.append("unwind tables with generic-model (personality routine) entries: not handled")
        if not na and not sa:
            return
        bad = 0
        for r in self.regions:
            if r.status != "same":
                continue
            step = 2 if r.thumb else 4
            ok_any = False
            for c in r.cands:
                ok = True
                for off in range(0, r.end - r.start, step):
                    i = bisect.bisect_right(na, r.start + off) - 1
                    j = bisect.bisect_right(sa, c + off) - 1
                    if (nd[i] if i >= 0 else None) != (sd[j] if j >= 0 else None):
                        ok = False
                        break
                if ok:
                    ok_any = True
                    break
            if not ok_any:
                bad += 1
                self.problems.append(f"unwind entry differs inside the identical region {r.name}")
            else:
                self.stats["unwind_regions"] += 1

    # -- RW segment: word by word (same internal layout), relocations resolved
    def check_rw(self):
        n, s = self.n, self.s
        if n.rw[2] != s.rw[2] or n.rw[1] != s.rw[1]:
            self.problems.append(f"RW segment sizes differ: {n.rw} vs {s.rw}")
            return
        dyn_n = n.sec.get(".dynamic", {"addr": -1, "size": 0})
        got_n = n.sec.get(".got", {"addr": -1, "size": 0})
        for k in range(0, n.rw[2] - 3, 4):
            an, as_ = n.rw[0] + k, s.rw[0] + k
            wn, ws = n.word(an), s.word(as_)
            rn, rs = n.rels.get(an), s.rels.get(as_)
            self.stats["rw_words"] += 1
            if (rn is None) != (rs is None) or (rn and rn != rs):
                self.problems.append(f"RW +{k:#x}: relocation {rn} vs stock {rs}")
                continue
            if rn:
                self.stats["rw_reloc"] += 1
                typ = rn[0]
                if typ == R_ARM_RELATIVE:
                    if wn != ws and not self.correspond(wn, ws):
                        self.problems.append(f"RW +{k:#x}: relative pointer {self.describe(wn)} vs stock {ws:#x}")
                elif typ == R_ARM_JUMP_SLOT:
                    if not (wn == n.sec[".plt"]["addr"] and ws == s.sec[".plt"]["addr"]) and wn != ws:
                        self.problems.append(f"RW +{k:#x}: PLT slot initial value {wn:#x} vs {ws:#x}")
                elif wn != ws:
                    self.problems.append(f"RW +{k:#x}: {rn} addend {wn:#x} vs {ws:#x}")
                continue
            if wn == ws:
                continue
            in_dyn = dyn_n["addr"] <= an < dyn_n["addr"] + dyn_n["size"] and (an - dyn_n["addr"]) % 8 == 4
            got0 = an == got_n["addr"]
            if (in_dyn or got0) and self.correspond(wn, ws):
                self.stats["rw_addr"] += 1
                continue
            self.problems.append(f"RW +{k:#x} ({(n.section_at(an) or {}).get('name')}): {wn:#010x} vs stock {ws:#010x}")

    # -- .rodata: what the code and the RW pointers reference was compared by content above; in
    # addition every string of one file must occur (NUL-terminated, maybe as the tail of a longer
    # string) in the other's .rodata
    def check_rodata(self):
        self.only_stock, self.only_new = [], []
        s, n = self.s.sec.get(".rodata"), self.n.sec.get(".rodata")
        self.stats["rodata"] = n["size"] if n else 0
        if not s or not n:
            return
        bs = self.s.data[s["off"]:s["off"] + s["size"]]
        bn = self.n.data[n["off"]:n["off"] + n["size"]]
        if bs == bn:                                    # the whole .rodata is byte-identical
            self.ro_ok.update(range(n["addr"], n["addr"] + n["size"]))
        # (the version banner names the compiler: compared with the stock compiler's version put in)
        ver_n = re.search(rb"GNU CC version ([0-9.]+)", bn)
        ver_s = re.search(rb"GNU CC version ([0-9.]+)", bs)
        same_len = ver_n and ver_s and len(ver_n.group(1)) == len(ver_s.group(1))
        bn_v = bn.replace(ver_n.group(0), ver_s.group(0)) if same_len else bn
        # objects of NEW's .rodata not reached above: their exact bytes must occur in stock's .rodata
        self.ro_missing = []
        for a, sz, nm in self.objs:
            if not n["addr"] <= a < n["addr"] + n["size"] or all(x in self.ro_ok for x in range(a, a + sz)):
                continue
            b = self.n.read(a, sz)
            if b and bs.find(b) >= 0:
                self.ro_ok.update(range(a, a + sz))
                self.stats["ro_found"] += 1
            elif b and same_len and ver_n.group(0) in b and bs.find(b.replace(ver_n.group(0), ver_s.group(0))) >= 0:
                self.stats["ro_banner"] += 1             # equal but for the compiler version
                self.ro_ok.update(range(a, a + sz))
            else:
                self.ro_missing.append(nm)

        def strs(b):
            return {c for c in b.split(b"\0") if len(c) >= 4 and all(32 <= x < 127 or x in (9, 10, 13) for x in c)}
        self.only_new = sorted(x for x in strs(bn_v) if x + b"\0" not in bs)
        self.only_stock = sorted(x for x in strs(bs) if x + b"\0" not in bn_v)
        self.banner = (ver_s.group(1).decode(), ver_n.group(1).decode()) if ver_n and ver_s else None
        for o in self.ro_missing:
            self.problems.append(f".rodata object {o}: its bytes are nowhere in stock's .rodata")
        # exported read-only data objects (reached through the GOT, not checked above): same bytes
        new_obj = {nm: (v, sz) for nm, v, sz, info, shndx in self.n.dynsyms if info & 15 == 1 and shndx}
        for nm, v, sz, info, shndx in self.s.dynsyms:
            if info & 15 != 1 or not shndx or not sz or self.s.in_rw(v):
                continue
            self.stats["ro_exports"] += 1
            nv = new_obj.get(nm)
            if not nv or nv[1] != sz or self.n.read(nv[0], sz) != self.s.read(v, sz):
                self.problems.append(f"exported read-only object {nm}: contents differ")
            else:
                self.ro_ok.update(range(nv[0], nv[0] + sz))
        self.stats["rodata_ok"] = sum(1 for x in self.ro_ok if n["addr"] <= x < n["addr"] + n["size"])


def load_allow(path, lib):
    allow = {}
    if not path:
        return allow
    for line in open(path):
        p = line.split("#", 1)[0].split()
        if len(p) >= 4 and p[0] == lib:
            allow[p[1]] = (p[2], p[3])
    return allow


def allow_regions(spec, allow_path):
    """LIB:NEW:SYMS -> (lib, [(name, start, end, group)]) of the allow-listed regions (file addresses)"""
    lib, new, syms = spec.split(":")
    allow = load_allow(allow_path, lib)
    regs = {r.name: r for r in make_regions(Elf(new), load_syms(syms))}
    missing = sorted(set(allow) - set(regs))
    if missing:
        raise SystemExit(f"FAIL: allow-listed regions not in {lib}: {' '.join(missing)}")
    return lib, [(nm, regs[nm].start, regs[nm].end, allow[nm][1]) for nm in sorted(allow, key=lambda x: regs[x].start)]


def load_bases(maps):
    """library file name -> load address (the mapping with file offset 0), from /proc/self/maps"""
    out = {}
    for line in open(maps):
        p = line.split()
        if len(p) >= 6 and int(p[2], 16) == 0:
            out.setdefault(os.path.basename(p[5]), int(p[0].split("-")[0], 16))
    return out


def coverage(argv):
    allow_path, rest = argv[2], argv[3:]
    static, libs, runs = set(), [], []
    it = iter(rest)
    for x in it:
        if x == "--static":
            static = set(next(it).split(","))
        elif x == "--lib":
            libs.append(allow_regions(next(it), allow_path))
        elif x == "--run":
            runs.append(next(it))
        else:
            runs.append(x)
    if argv[1] == "ranges":
        bases = load_bases(runs[0])
        print(",".join(f"{bases[lib] + a:#x}+{e - a:#x}" for lib, regs in libs for _, a, e, _ in regs))
        return 0
    hit = set()
    pat = re.compile(r"^Trace \d+: \S+ \[[0-9a-f]+/([0-9a-f]+)/")
    nblocks = 0
    for run in runs:
        maps, log = run.split(":", 1)
        bases = load_bases(maps)
        starts = sorted({int(m.group(1), 16) for m in (pat.match(line) for line in open(log, errors="replace")) if m})
        nblocks += len(starts)
        for lib, regs in libs:
            if lib not in bases:
                continue
            for nm, a, e, grp in regs:
                i = bisect.bisect_left(starts, bases[lib] + a)
                if i < len(starts) and starts[i] < bases[lib] + e:
                    hit.add((lib, nm))
    total = sum(len(regs) for _, regs in libs)
    print(f"executed under the tests: {len(hit)} of {total} allow-listed regions ("
          + ", ".join(f"{lib} {sum(1 for h in hit if h[0] == lib)} of {len(regs)}" for lib, regs in libs)
          + f"; {nblocks} block addresses logged in {len(runs)} runs)")
    bad = 0
    for lib, regs in libs:
        for nm, a, e, grp in regs:
            if (lib, nm) not in hit:
                print(f"   not executed: {lib} {nm} ({grp}{': static check only' if grp in static else ''})")
                bad += grp not in static
    return 1 if bad else 0


def main(argv):
    if len(argv) == 4 and argv[1] == "syms":
        sys.stdout.write(make_syms(argv[2], argv[3]))
        return 0
    if len(argv) >= 4 and argv[1] in ("ranges", "covered"):
        return coverage(argv)
    if len(argv) >= 5 and argv[1] in ("compare", "allowlist", "show"):
        opts, pos = {}, []
        it = iter(argv[2:])
        for x in it:
            if x in ("--allow", "--lib"):
                opts[x] = next(it)
            elif x == "--quiet":
                opts[x] = True
            else:
                pos.append(x)
        stock, new = Elf(pos[0]), Elf(pos[1])
        syms = load_syms(pos[2])
        lib = opts.get("--lib", os.path.basename(pos[1]))
        cmp_ = Compare(stock, new, syms)
        cmp_.run()
        regs = cmp_.regions
        diff = [r for r in regs if r.status == "differs"]
        if argv[1] == "allowlist":
            for r in diff:
                print(f"{lib} {r.name} {r.sha} ?")
            return 0
        if argv[1] == "show":
            r = next((x for x in regs if x.name == pos[3] or pos[3] in x.names), None)
            if not r:
                print(f"no region {pos[3]}")
                return 2
            objdump = os.environ.get("OBJDUMP", "arm-linux-gnueabihf-objdump")
            print(f"== NEW {r.name} {r.start:#x}..{r.end:#x} ({r.status}; {r.why})")
            subprocess.run([objdump, "-d", "--no-show-raw-insn", f"--start-address={r.start:#x}", f"--stop-address={r.end:#x}", pos[1]])
            c, size = (r.cands[0], r.end - r.start) if r.cands else (None, 0)
            if c is None:                               # a differing region: where stock has it
                exp = [x for x in r.names if x in cmp_.s_export]
                if exp:
                    c = cmp_.s_export[exp[0]]
                    size = next(sz for nm, v, sz, i, sh in stock.dynsyms if nm == exp[0]) or (r.end - r.start)
                else:
                    t = cmp_.inferred.get((r.name, 0))
                    if t and len(t) == 1:
                        c, size = next(iter(t)), int(os.environ.get("STOCK_SIZE", "0"), 0) or (r.end - r.start)
            if c is not None:
                print(f"== STOCK {'copy' if r.cands else 'counterpart (export address / callers)'} at {c:#x}, {size} bytes")
                subprocess.run([objdump, "-d", "--no-show-raw-insn", f"--start-address={c:#x}", f"--stop-address={c + size:#x}", pos[0]])
            return 0
        allow = load_allow(opts.get("--allow"), lib)
        st = cmp_.stats
        nb = sum(r.end - r.start for r in regs)
        same = [r for r in regs if r.status == "same"]
        print(f"== {lib}: {len(regs)} code regions ({sum(1 for r in regs if not r.name.startswith('('))} at function symbols,"
              f" {sum(1 for r in regs if r.name.startswith('('))} unnamed), {nb} bytes")
        for x in cmp_.notes:
            print("   " + x)
        print(f"   identical to stock code: {len(same)} regions, {sum(r.end - r.start for r in same)} bytes"
              f" (literal words: {st['lit_equal']} equal, {st['lit_resolved']} same address after the layout change;"
              f" branch targets: {st['branch_ok']} same place, {st['branch_plt']} same PLT symbol,"
              f" {st['branch_inferred']} into differing local functions, each to one stock place)")
        amb = getattr(cmp_, "ambiguous", [])
        if amb:
            print(f"   (of these, {len(amb)} small regions have several identical stock copies and are not pinned to one:"
                  f" {' '.join(r.name for r in amb[:8])}{' ...' if len(amb) > 8 else ''})")
        if st["bss_moved"]:
            print(f"   .bss: {st['bss_moved']} objects the code references are at other offsets in stock's .bss"
                  f" (same .bss size; a consistent one-to-one map)")
        bad = list(cmp_.problems)
        unexpected = 0
        for r in diff:
            a = allow.get(r.name)
            tag = ""
            if a is None:
                tag = "NOT IN THE ALLOW-LIST"
                unexpected += 1
            elif a[0] != r.sha:
                tag = f"ALLOW-LISTED WITH OTHER BYTES ({a[0]} != {r.sha})"
                unexpected += 1
            else:
                tag = f"allowed: {a[1]}"
                if a[1] == "wrapper-store":
                    why = cmp_.wrapper_store(r)
                    if why:
                        bad.append(f"{r.name}: allow-listed as wrapper-store, but {why}")
                    else:
                        tag += " (checked: stock code + re-stores of loaded stack arguments)"
            if not opts.get("--quiet") or tag.startswith(("NOT", "ALLOW")):
                print(f"   differs: {r.name} ({r.end - r.start} bytes, sha {r.sha}) - {tag}" + (f" [{r.why}]" if r.why and tag.startswith(("NOT", "ALLOW")) else ""))
        stale = sorted(set(allow) - {r.name for r in diff})
        for nm in stale:
            bad.append(f"allow-list entry {nm}: the region does not differ (or does not exist): remove it")
        print(f"   differing regions: {len(diff)} ({len(diff) - unexpected} allow-listed with their exact bytes, {unexpected} unexpected)")
        print(f"   stock code not matched by an identical new region: {st['stock_left']} bytes in {st['stock_left_runs']} pieces"
              f" (the differing new regions: {st['new_diff_bytes']} bytes)")
        print(f"   unwind tables ({st['exidx_new']} entries, stock {st['exidx_stock']}): the entry covering each instruction of the"
              f" {st['unwind_regions']} identical regions equals stock's")
        print(f"   RW segment: {st['rw_words']} words, {st['rw_reloc']} with relocations (same type/symbol, targets resolved),"
              f" {st['rw_addr']} link-time addresses resolved; others equal")
        if st["rodata"]:
            print(f"   .rodata: {st['rodata_ok']} of {st['rodata']} bytes verified equal (objects and strings the code and"
                  f" the RW pointers reference, {st['ro_exports']} exported objects, {st['ro_found']} further object symbols"
                  f" found byte-identical in stock's .rodata)")
            if cmp_.banner:
                print(f"   version banner: 'GNU CC version {cmp_.banner[0]}' in stock, '{cmp_.banner[1]}' in new"
                      f" ({st['ro_banner']} object equal but for that)")
            print(f"   text strings (NUL-terminated, >= 4 printable bytes) missing in the other file's .rodata: {len(cmp_.only_stock)}"
                  f" of stock's, {len(cmp_.only_new)} of new's (a heuristic: table bytes that look like text count too)")
            for x in cmp_.only_stock[:6]:
                print(f"      stock only: {x[:100]!r}")
            for x in cmp_.only_new[:6]:
                print(f"      new only:   {x[:100]!r}")
        for x in bad:
            print("   FAIL: " + x)
        ok = not bad and unexpected == 0
        print("   == " + ("OK" if ok else "FAILED"))
        return 0 if ok else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
