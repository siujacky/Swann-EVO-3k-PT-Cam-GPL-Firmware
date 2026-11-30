"""Build a string cross-reference map of a non-PIE ARM (A32) ELF with capstone (analysis only).
A linear sweep over .text with a tiny constant tracker (ldr-literal, movw/movt, adr, add/sub #imm,
add Rd,pc,Rm, mov). Whenever a register gets the address of a string in the image (or one of the
extra values given), the instruction address is written as: <insn va> TAB <value> TAB <string|TARGET>.
usage: python -E -P xmap.py <elf> <out.tsv> [<extra hex value> ...]     (needs the capstone module)
Used for INTEGRATION.md section 2 on swann_2505ac (17,6xx references found); the binary is only read
as data. Combine with arm-linux-gnueabihf-objdump -d --start-address=... to read the functions."""
import struct, sys
import capstone
from capstone import arm as A


def load(path):
    b = open(path, "rb").read()
    e_phoff, = struct.unpack_from("<I", b, 0x1C)
    e_phentsize, e_phnum = struct.unpack_from("<HH", b, 0x2A)
    segs = []
    for i in range(e_phnum):
        p_type, p_off, p_vaddr, _, p_filesz, _, p_flags, _ = struct.unpack_from("<8I", b, e_phoff + i * e_phentsize)
        if p_type == 1:
            segs.append((p_off, p_vaddr, p_filesz, p_flags))
    return b, segs


def strings(b, segs, minlen=4):
    out = {}
    # .rodata sits in the first (R+X) segment: scan all loadable bytes for NUL-terminated strings
    for o, v, sz, fl in segs:
        i, end = o, o + sz
        while i < end:
            if 32 <= b[i] < 127 or b[i] in (9, 10, 13):
                j = i
                while j < end and (32 <= b[j] < 127 or b[j] in (9, 10, 13)):
                    j += 1
                if j < end and b[j] == 0 and j - i >= minlen and (i == o or b[i - 1] == 0):
                    out[v + i - o] = b[i:j].decode("latin1")
                i = j + 1
            else:
                i += 1
    return out


def main():
    path, outp = sys.argv[1], sys.argv[2]
    targets = {int(x, 16) for x in sys.argv[3:]}   # extra values to report (e.g. globals)
    b, segs = load(path)
    strs = strings(b, segs)
    # .text bounds from section headers
    e_shoff, = struct.unpack_from("<I", b, 0x20)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", b, 0x2E)
    sh = [struct.unpack_from("<10I", b, e_shoff + k * e_shentsize) for k in range(e_shnum)]
    shstr = sh[e_shstrndx]
    def nm(s):
        q = shstr[4] + s[0]
        return b[q:b.index(b"\0", q)].decode()
    text = [s for s in sh if nm(s) == ".text"][0]
    t_addr, t_off, t_size = text[3], text[4], text[5]
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM)
    md.detail = True
    md.skipdata = True
    regs = {}
    out = open(outp, "w", encoding="utf-8")
    n = 0
    def word(va):
        for o, v, sz, _ in segs:
            if v <= va < v + sz - 3:
                return struct.unpack_from("<I", b, o + va - v)[0]
        return None
    code = b[t_off:t_off + t_size]
    for ins in md.disasm(code, t_addr):
        if ins.id == 0:      # skipped data
            regs.clear(); continue
        m = ins.mnemonic
        ops = ins.operands
        val = None; dst = None
        try:
            if ins.id == A.ARM_INS_LDR and len(ops) == 2 and ops[1].type == A.ARM_OP_MEM and ops[1].mem.base == A.ARM_REG_PC and ops[1].mem.index == 0:
                dst = ops[0].reg
                val = word(ins.address + 8 + ops[1].mem.disp)
            elif ins.id == A.ARM_INS_MOVW and ops[1].type == A.ARM_OP_IMM:
                dst = ops[0].reg; val = ops[1].imm & 0xFFFF
            elif ins.id == A.ARM_INS_MOVT and ops[1].type == A.ARM_OP_IMM:
                dst = ops[0].reg
                lo = regs.get(dst)
                val = ((lo or 0) & 0xFFFF) | ((ops[1].imm & 0xFFFF) << 16) if lo is not None else None
            elif ins.id == A.ARM_INS_ADR:
                dst = ops[0].reg; val = ops[1].imm
            elif ins.id in (A.ARM_INS_ADD, A.ARM_INS_SUB) and len(ops) == 3 and ops[2].type == A.ARM_OP_IMM and ops[1].type == A.ARM_OP_REG:
                dst = ops[0].reg
                if ops[1].reg == A.ARM_REG_PC:
                    base = ins.address + 8
                else:
                    base = regs.get(ops[1].reg)
                if base is not None:
                    val = (base + ops[2].imm if ins.id == A.ARM_INS_ADD else base - ops[2].imm) & 0xFFFFFFFF
            elif ins.id == A.ARM_INS_ADD and len(ops) == 3 and ops[1].type == A.ARM_OP_REG and ops[2].type == A.ARM_OP_REG \
                    and ops[2].shift.type == 0:
                dst = ops[0].reg
                def rv(r):
                    return ins.address + 8 if r == A.ARM_REG_PC else regs.get(r)
                x, y = rv(ops[1].reg), rv(ops[2].reg)
                if x is not None and y is not None:
                    val = (x + y) & 0xFFFFFFFF
            elif ins.id == A.ARM_INS_MOV and len(ops) == 2 and ops[1].type == A.ARM_OP_REG:
                dst = ops[0].reg; val = regs.get(ops[1].reg)
            elif ins.id == A.ARM_INS_MOV and len(ops) == 2 and ops[1].type == A.ARM_OP_IMM:
                dst = ops[0].reg; val = ops[1].imm & 0xFFFFFFFF
        except Exception:
            dst = None
        # writes
        try:
            _, written = ins.regs_access()
        except Exception:
            written = []
        for r in written:
            regs.pop(r, None)
        if ins.id in (A.ARM_INS_BL, A.ARM_INS_BLX):
            for r in (A.ARM_REG_R0, A.ARM_REG_R1, A.ARM_REG_R2, A.ARM_REG_R3, A.ARM_REG_R12, A.ARM_REG_LR):
                regs.pop(r, None)
        if dst is not None and val is not None and ins.cc in (A.ARM_CC_AL, A.ARM_CC_INVALID):
            regs[dst] = val
            if val in strs:
                out.write(f"{ins.address:#x}\t{val:#x}\t{strs[val]!r}\n"); n += 1
            elif val in targets:
                out.write(f"{ins.address:#x}\t{val:#x}\tTARGET\n"); n += 1
        if ins.id == A.ARM_INS_B and ins.cc == A.ARM_CC_AL or (ins.id == A.ARM_INS_BX and ins.cc == A.ARM_CC_AL) \
                or (ins.id == A.ARM_INS_POP and any(o.type == A.ARM_OP_REG and o.reg == A.ARM_REG_PC for o in ops)) \
                or (ins.id == A.ARM_INS_LDM and any(o.type == A.ARM_OP_REG and o.reg == A.ARM_REG_PC for o in ops)):
            regs.clear()
    out.close()
    print(f"{len(strs)} strings, {n} references -> {outp}")


if __name__ == "__main__":
    main()
