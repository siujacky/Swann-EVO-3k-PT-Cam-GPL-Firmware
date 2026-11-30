"""Disassemble functions of an ARM (Thumb-2) Linux kernel module, with relocations.

usage: python -E -P disasm_ko.py <module.ko> <function> [<function> ...]

A .ko is a relocatable object: calls to kernel helpers (copy_from_user, ...)
show up as relocations against the call site, so we print those next to the
instruction. Reads the file as data only.
"""
import sys

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs
from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection


def main():
    path, wanted = sys.argv[1], set(sys.argv[2:])
    f = open(path, "rb")
    elf = ELFFile(f)
    symtab = elf.get_section_by_name(".symtab")
    syms = list(symtab.iter_symbols())

    # relocations per target section index: offset -> symbol name
    relocs = {}
    for sec in elf.iter_sections():
        if isinstance(sec, RelocationSection):
            tgt = sec["sh_info"]
            for r in sec.iter_relocations():
                s = syms[r["r_info_sym"]]
                name = s.name or elf.get_section(s["st_shndx"]).name if s["st_shndx"] not in ("SHN_UNDEF", "SHN_ABS") else s.name
                relocs.setdefault(tgt, {})[r["r_offset"]] = name

    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    for s in syms:
        if s.name not in wanted or s["st_info"]["type"] != "STT_FUNC":
            continue
        sec_idx = s["st_shndx"]
        sec = elf.get_section(sec_idx)
        start = s["st_value"] & ~1                    # thumb bit
        code = sec.data()[start:start + s["st_size"]]
        print(f"\n===== {s.name} ({sec.name}+{start:#x}, {s['st_size']} bytes) =====")
        rel = relocs.get(sec_idx, {})
        for ins in md.disasm(code, start):
            note = ""
            for o in range(ins.address, ins.address + ins.size):
                if o in rel:
                    note = f"   ; reloc -> {rel[o]}"
            print(f"  {ins.address:05x}: {ins.mnemonic:8s} {ins.op_str}{note}")


if __name__ == "__main__":
    main()
