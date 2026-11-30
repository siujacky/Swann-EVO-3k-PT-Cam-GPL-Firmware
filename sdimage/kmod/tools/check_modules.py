#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check that our .ko files can load into the camera's stock kernel. Reads files as data only.

usage: check_modules.py <vendor exports.txt> <stock_dir> <our.ko>...

For each <our.ko> (and the stock module of the same file name in <stock_dir>):
  - vermagic identical to the stock module's
  - no __versions section (the kernel has no MODVERSIONS), license is GPL-compatible
  - .gnu.linkonce.this_module: same size, and init_module / cleanup_module relocated at the
    same offsets as in the stock module (struct module 0x1C0, init 0xD0, exit 0x194)
  - every undefined symbol is exported by the vendor kernel (exports.txt from vendor_abi.py)
  - no sections that need kernel features the stock kernel does not have (__jump_table,
    __tracepoints, __mcount_loc, ...), and only relocation types the stock module uses too
Exit status 0 only if every check passes.
"""
import struct
import sys

# relocation types arch/arm/kernel/module.c (5.10) handles
ARM_RELOCS = {0: "R_ARM_NONE", 2: "R_ARM_ABS32", 3: "R_ARM_REL32", 1: "R_ARM_PC24", 28: "R_ARM_CALL",
              29: "R_ARM_JUMP24", 38: "R_ARM_TARGET1", 40: "R_ARM_V4BX", 42: "R_ARM_PREL31",
              43: "R_ARM_MOVW_ABS_NC", 44: "R_ARM_MOVT_ABS", 45: "R_ARM_MOVW_PREL_NC",
              46: "R_ARM_MOVT_PREL", 10: "R_ARM_THM_CALL", 30: "R_ARM_THM_JUMP24",
              47: "R_ARM_THM_MOVW_ABS_NC", 48: "R_ARM_THM_MOVT_ABS", 49: "R_ARM_THM_MOVW_PREL_NC",
              50: "R_ARM_THM_MOVT_PREL"}
# sections the camera kernel would not process (no JUMP_LABEL, TRACEPOINTS, FTRACE, BPF_EVENTS,
# MODVERSIONS, SMP, FUNCTION_ERROR_INJECTION, static calls)
BAD_SECTIONS = ("__jump_table", "__tracepoints", "__tracepoints_ptrs", "__mcount_loc", "_ftrace_events",
                "__bpf_raw_tp_map", "__versions", ".data..percpu", "__kcrctab",
                "_error_injection_whitelist", "__static_call_sites", ".static_call_sites")


class Elf:
    def __init__(self, path):
        self.d = d = open(path, "rb").read()
        assert d[:4] == b"\x7fELF" and d[4] == 1 and d[5] == 1, f"{path}: not ELF32 LE"
        (self.type, self.machine, _, _, _, shoff, _, _, _, _, shentsize, shnum, shstrndx) = \
            struct.unpack_from("<HHIIIIIHHHHHH", d, 16)
        assert self.machine == 40, "not ARM"
        self.sh = []
        for i in range(shnum):
            self.sh.append(struct.unpack_from("<IIIIIIIIII", d, shoff + i * shentsize))
        strtab = self.sh[shstrndx]
        self.names = [self._str(strtab[4], s[0]) for s in self.sh]
        self.syms = []
        for i, s in enumerate(self.sh):
            if s[1] == 2:  # SHT_SYMTAB
                st = self.sh[s[6]]
                for k in range(s[5] // 16):
                    nm, val, size, info, other, shndx = struct.unpack_from("<IIIBBH", d, s[4] + 16 * k)
                    self.syms.append((self._str(st[4], nm), val, size, info, shndx))

    def _str(self, off, idx):
        e = self.d.find(b"\0", off + idx)
        return self.d[off + idx:e].decode()

    def section(self, name):
        for i, n in enumerate(self.names):
            if n == name:
                return i, self.sh[i]
        return None, None

    def data(self, name):
        _, s = self.section(name)
        return None if s is None else self.d[s[4]:s[4] + s[5]]

    def rels(self, target_name):
        out = []
        for i, s in enumerate(self.sh):
            if s[1] == 9 and self.names[s[7]] == target_name:  # SHT_REL, sh_info = target
                for k in range(s[5] // 8):
                    off, info = struct.unpack_from("<II", self.d, s[4] + 8 * k)
                    out.append((off, info & 0xFF, self.syms[info >> 8][0]))
        return out

    def all_rel_types(self):
        t = set()
        for s in self.sh:
            if s[1] == 9:
                for k in range(s[5] // 8):
                    t.add(struct.unpack_from("<II", self.d, s[4] + 8 * k)[1] & 0xFF)
        return t

    def modinfo(self):
        d = self.data(".modinfo") or b""
        return [x.decode() for x in d.split(b"\0") if x]

    def undefined(self):
        return sorted({n for n, v, sz, info, shndx in self.syms if shndx == 0 and n})


def main():
    exports_path, stock_dir, mods = sys.argv[1], sys.argv[2], sys.argv[3:]
    exports = {}
    for line in open(exports_path):
        f = line.split()
        exports[f[0]] = f[1]
    ok = True

    def check(cond, msg):
        nonlocal ok
        print(("   ok   " if cond else "   FAIL ") + msg)
        ok &= bool(cond)

    for path in mods:
        name = path.rsplit("/", 1)[-1]
        ours, stock = Elf(path), Elf(f"{stock_dir}/{name}")
        print(f"== {name}")
        mi_o = dict(x.split("=", 1) for x in ours.modinfo())
        mi_s = dict(x.split("=", 1) for x in stock.modinfo())
        check(mi_o.get("vermagic") == mi_s.get("vermagic"),
              f"vermagic '{mi_o.get('vermagic')}' == stock '{mi_s.get('vermagic')}'")
        check(mi_o.get("name") == mi_s.get("name"), f"module name '{mi_o.get('name')}' == stock")
        check(mi_o.get("license") in ("GPL", "GPL v2", "GPL and additional rights", "Dual BSD/GPL",
                                      "Dual MIT/GPL", "Dual MPL/GPL"), f"license '{mi_o.get('license')}'")
        check(ours.section("__versions")[1] is None and stock.section("__versions")[1] is None,
              "no __versions (no MODVERSIONS), as stock")
        to, ts = ours.section(".gnu.linkonce.this_module")[1], stock.section(".gnu.linkonce.this_module")[1]
        check(to[5] == ts[5] == 0x1C0, f"struct module size {to[5]:#x} == stock {ts[5]:#x}")
        ro = {s: o for o, t, s in ours.rels(".gnu.linkonce.this_module")}
        rs = {s: o for o, t, s in stock.rels(".gnu.linkonce.this_module")}
        for fn in ("init_module", "cleanup_module"):
            check(fn in ro and ro.get(fn) == rs.get(fn),
                  f"{fn} at {ro.get(fn, -1):#x} == stock {rs.get(fn, -1):#x}")
        und = ours.undefined()
        missing = [s for s in und if s not in exports]
        check(not missing, f"{len(und)} undefined symbols, all exported by the vendor kernel"
              + (f" - MISSING: {missing}" if missing else ""))
        gpl = [s for s in und if exports.get(s) == "EXPORT_SYMBOL_GPL"]
        print(f"        (GPL-only among them: {' '.join(gpl) or 'none'})")
        extra = sorted(set(und) - set(stock.undefined()))
        print(f"        (not used by the stock module: {' '.join(extra) or 'none'})")
        bad = [n for n in ours.names if n in BAD_SECTIONS or n.startswith("__tracepoint")]
        check(not bad, "no sections needing kernel features the camera lacks" + (f": {bad}" if bad else ""))
        rt, rts = ours.all_rel_types(), stock.all_rel_types()
        check(rt <= rts, "relocation types are a subset of the stock module's: "
              + " ".join(ARM_RELOCS.get(t, str(t)) for t in sorted(rt)))
    print("RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
