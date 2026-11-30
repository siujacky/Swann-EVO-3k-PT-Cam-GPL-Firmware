#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Facts about the stock camera kernel, read from its zImage as data (nothing is executed).

  vendor_abi.py image  <kernel.bin> <out Image>       unpack the LZMA payload of the zImage
  vendor_abi.py ksyms  <Image> <out kallsyms.txt> <out exports.txt>
        kallsyms: "<addr> <type> <name>" (the kernel has text symbols only: no KALLSYMS_ALL)
        exports : "<name> <EXPORT_SYMBOL|EXPORT_SYMBOL_GPL> <addr>" from __ksymtab / __ksymtab_gpl

Linux 5.10, 32-bit ARM, CONFIG_KALLSYMS_BASE_RELATIVE, no CONFIG_HAVE_ARCH_PREL32_RELOCATIONS
(struct kernel_symbol = {unsigned long value; const char *name; const char *namespace;}, 12 bytes).
The Image is linked at 0xC0008000 (PAGE_OFFSET 0xC0000000 + TEXT_OFFSET 0x8000); this is
checked against the kallsyms address of _stext and against every function export.
"""
import hashlib
import lzma
import struct
import sys

LOAD = 0xC0008000


def cmd_image(zimage, out):
    z = open(zimage, "rb").read()
    i = z.find(b"\x5d\x00\x00")
    while i >= 0:
        try:
            img = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(z[i:])
            if len(img) > 1_000_000:
                open(out, "wb").write(img)
                print(f"payload: lzma at {i:#x}, {len(img)} bytes, sha256 {hashlib.sha256(img).hexdigest()}")
                return
        except lzma.LZMAError:
            pass
        i = z.find(b"\x5d\x00\x00", i + 1)
    sys.exit("no LZMA payload found")


def u32(d, o):
    return struct.unpack_from("<I", d, o)[0]


def find_token_index(d):
    """kallsyms_token_index: 256 ascending u16, [0] == 0, directly after kallsyms_token_table."""
    for p in range(0, len(d) - 512, 2):
        if d[p] or d[p + 1]:
            continue
        idx = struct.unpack_from("<256H", d, p)
        if not all(idx[k] < idx[k + 1] for k in range(255)) or idx[255] > 4096 or idx[1] > 32:
            continue
        # the token table ends right before p (after padding): find its start
        for pad in range(0, 16):
            start = p - pad - (idx[255] + 1)
            last_end = d.find(b"\0", start + idx[255])
            if last_end < 0 or last_end + 1 > p:
                continue
            if last_end + 1 + pad != p and d[last_end + 1:p].strip(b"\0"):
                continue
            ok = all(d[start + idx[k + 1] - 1] == 0 and d[start + idx[k]] != 0 for k in range(255))
            if ok and d[start + idx[255]] != 0:
                toks = [d[start + idx[k]:d.find(b"\0", start + idx[k])] for k in range(256)]
                return start, p, toks
    raise SystemExit("kallsyms_token_index not found")


def cmd_ksyms(image, out_syms, out_exports):
    d = open(image, "rb").read()
    tt_start, ti_start, toks = find_token_index(d)
    # kallsyms_markers (u32 per 256 symbols) end right before the token table (4-byte aligned)
    m_end = tt_start
    while m_end % 4:
        m_end -= 1
    # walk back over an ascending run of u32 that starts with 0
    o = m_end - 4
    vals = []
    while o >= 0:
        v = u32(d, o)
        if vals and v >= vals[-1]:
            break
        vals.append(v)
        if v == 0:
            break
        o -= 4
    markers = vals[::-1]
    m_start = o
    assert markers[0] == 0, "markers"
    # kallsyms_num_syms + names: names end before the markers; num_syms is the word right
    # before names. Try candidate positions: num_syms in ((len(markers)-1)*256, len(markers)*256]
    found = None
    for ns_off in range(m_start - 8, max(0, m_start - 3_000_000), -4):
        n = u32(d, ns_off)
        if (len(markers) - 1) * 256 < n <= len(markers) * 256:
            names = ns_off + 4
            # decode all names; markers must agree
            pos = names
            ok = True
            syms = []
            for k in range(n):
                if k % 256 == 0 and pos - names != markers[k // 256]:
                    ok = False
                    break
                ln = d[pos]
                syms.append(b"".join(toks[c] for c in d[pos + 1:pos + 1 + ln]))
                pos += 1 + ln
            if ok and pos <= m_start:
                found = (ns_off, n, syms)
                break
    if not found:
        raise SystemExit("kallsyms_num_syms/names not found")
    ns_off, n, syms = found
    rel_base = u32(d, ns_off - 4)
    off_start = ns_off - 4 - 4 * n
    offs = struct.unpack_from(f"<{n}I", d, off_start)
    addrs = [(rel_base + x) & 0xFFFFFFFF for x in offs]   # no KALLSYMS_ABSOLUTE_PERCPU on ARM
    table = []
    for a, s in zip(addrs, syms):
        typ, name = chr(s[0]), s[1:].decode()
        table.append((a, typ, name))
    by_name = {}
    for a, t, nme in table:
        by_name.setdefault(nme, []).append((a, t))
    st = [a for a, t, nme in table if nme == "_stext"]
    assert st and st[0] >= LOAD, "_stext"
    with open(out_syms, "w") as f:
        for a, t, nme in table:
            f.write(f"{a:08x} {t} {nme}\n")
    print(f"kallsyms: {n} symbols, relative_base {rel_base:#x}, token_table at image+{tt_start:#x}")

    # ---- __ksymtab / __ksymtab_gpl: runs of {value, name*, namespace*} with names that are
    # NUL-terminated C identifiers inside the image
    end = LOAD + len(d)

    def cstr(va, empty_ok=False):
        if not (LOAD <= va < end):
            return None
        o2 = va - LOAD
        e = d.find(b"\0", o2, o2 + 128)
        if e < o2 or (e == o2 and not empty_ok):
            return None
        s = d[o2:e]
        if not all(c == 0x5F or 0x30 <= c <= 0x39 or 0x41 <= c <= 0x5A or 0x61 <= c <= 0x7A for c in s):
            return None
        return s.decode()

    def entry(o2):
        v, nm, ns = struct.unpack_from("<III", d, o2)
        if not (LOAD <= v < end + 0x2000000):
            return None
        name = cstr(nm)
        if name is None:
            return None
        # the namespace pointer points to "" (__kstrtabns_<sym>) for symbols without one
        nsname = cstr(ns, empty_ok=True) if ns else ""
        if nsname is None:
            return None
        return (v, name, nsname)

    best = []
    o2 = 0
    while o2 < len(d) - 12:
        e0 = entry(o2)
        if not e0:
            o2 += 4
            continue
        run = []
        p = o2
        while p < len(d) - 12:
            e1 = entry(p)
            if not e1:
                break
            run.append(e1)
            p += 12
        if len(run) > 100:
            best.append((o2, run))
            o2 = p
        else:
            o2 += 4
    if not best:
        raise SystemExit("no __ksymtab found")
    # the exports form one contiguous block: __ksymtab (sorted) then __ksymtab_gpl (sorted)
    start, run = max(best, key=lambda x: len(x[1]))
    split = None
    for k in range(1, len(run)):
        if run[k][1] < run[k - 1][1]:
            split = k
            break
    assert split, "no sort break between __ksymtab and __ksymtab_gpl"
    for k in range(split + 1, len(run)):
        assert run[k][1] > run[k - 1][1], f"second sort break at {k}: more than two export tables?"
    bad = 0
    with open(out_exports, "w") as f:
        for k, (v, name, ns) in enumerate(run):
            kind = "EXPORT_SYMBOL" if k < split else "EXPORT_SYMBOL_GPL"
            ks = by_name.get(name)
            if ks and not any((a & ~1) == (v & ~1) for a, _ in ks):
                bad += 1
            f.write(f"{name} {kind} {v:08x}{(' ns=' + ns) if ns else ''}\n")
    print(f"__ksymtab at image+{start:#x}: {split} EXPORT_SYMBOL + {len(run) - split} EXPORT_SYMBOL_GPL; "
          f"address mismatches against kallsyms: {bad}")
    if bad:
        sys.exit("export addresses do not match kallsyms")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "image":
        cmd_image(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 5 and sys.argv[1] == "ksyms":
        cmd_ksyms(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        sys.exit(__doc__)
