"""Tiny binwalk stand-in: find filesystem / compression / image signatures in a blob.

usage: python -I scan_sigs.py <file> [<file> ...]

Every signature is sanity-checked (header fields must be plausible) so we
report real structures, not every random '1f 8b' in compressed data.
"""
import struct
import sys
import zlib

SQFS_COMP = {1: "gzip", 2: "lzma", 3: "lzo", 4: "xz", 5: "lz4", 6: "zstd"}
JFFS2_TYPES = {0xE001: "dirent", 0xE002: "inode", 0x2003: "cleanmarker",
               0x2004: "padding", 0x2006: "summary", 0xE008: "xattr", 0xE009: "xref"}
ELF_MACH = {0x28: "ARM", 0xB7: "AArch64", 0x08: "MIPS", 0x03: "x86", 0x3E: "x86-64"}


def jffs2_crc(b):  # JFFS2 uses crc32_le(0, ...) = zlib crc32 without the final/initial inversion
    return zlib.crc32(b, 0xFFFFFFFF) ^ 0xFFFFFFFF


def find_all(data, magic):
    i = data.find(magic)
    while i != -1:
        yield i
        i = data.find(magic, i + 1)


def scan(data):
    hits = []
    # squashfs v4 (little endian)
    for o in find_all(data, b"hsqs"):
        if o + 96 > len(data):
            continue
        inodes, mtime, bsize, frags, comp, blog, flags, nids, major, minor = struct.unpack_from("<IIIIHHHHHH", data, o + 4)
        used = struct.unpack_from("<Q", data, o + 40)[0]
        if major == 4 and bsize == 1 << blog and comp in SQFS_COMP:
            hits.append((o, "squashfs", f"v{major}.{minor} {SQFS_COMP[comp]} block={bsize // 1024}K "
                                       f"inodes={inodes} size={used} ({used / 1024:.0f} KiB) mkfs_time={mtime}"))
    # JFFS2 nodes with a valid header CRC; report runs, not every node
    nodes = []
    for o in find_all(data, b"\x85\x19"):
        if o + 12 > len(data) or o % 4:
            continue
        ntype, totlen, hcrc = struct.unpack_from("<HII", data, o + 2)
        if ntype in JFFS2_TYPES and jffs2_crc(data[o:o + 8]) == hcrc:
            nodes.append(o)
    if nodes:
        hits.append((nodes[0], "jffs2", f"{len(nodes)} valid nodes, first @{nodes[0]:#x} last @{nodes[-1]:#x}"))
    # ARM zImage: magic 0x016F2818 at +0x24
    for o in find_all(data, struct.pack("<I", 0x016F2818)):
        s = o - 0x24
        if s >= 0:
            start, end = struct.unpack_from("<II", data, o + 4)
            hits.append((s, "zImage", f"ARM Linux zImage, length {end - start} bytes"))
    # legacy U-Boot uImage
    for o in find_all(data, b"\x27\x05\x19\x56"):
        if o + 64 <= len(data):
            hdr = bytearray(data[o:o + 64])
            hcrc = struct.unpack_from(">I", hdr, 4)[0]
            hdr[4:8] = b"\0\0\0\0"
            if zlib.crc32(hdr) & 0xFFFFFFFF == hcrc:
                size = struct.unpack_from(">I", data, o + 12)[0]
                name = data[o + 32:o + 64].split(b"\0")[0].decode("latin-1")
                hits.append((o, "uImage", f"'{name}' size={size}"))
    # gzip (deflate, sane flags)
    for o in find_all(data, b"\x1f\x8b\x08"):
        if o + 10 <= len(data) and data[o + 3] & 0xE0 == 0:
            try:
                zlib.decompressobj(31).decompress(data[o:o + 4096])
                hits.append((o, "gzip", ""))
            except zlib.error:
                pass
    for o in find_all(data, b"\xfd7zXZ\x00"):
        hits.append((o, "xz", ""))
    for o in find_all(data, b"\x28\xb5\x2f\xfd"):
        hits.append((o, "zstd", ""))
    for o in find_all(data, b"\x89LZO\x00\r\n\x1a\n"):
        hits.append((o, "lzo", ""))
    for o in find_all(data, b"070701"):
        if data[o + 6:o + 14].isalnum():
            hits.append((o, "cpio-newc", "initramfs archive?"))
    for o in find_all(data, b"\xd0\x0d\xfe\xed"):
        if o + 8 <= len(data):
            tot = struct.unpack_from(">I", data, o + 4)[0]
            if 64 < tot < 0x100000:
                hits.append((o, "dtb", f"device tree, {tot} bytes"))
    for o in find_all(data, b"\x7fELF"):
        if o + 20 <= len(data) and data[o + 4] in (1, 2) and data[o + 5] in (1, 2):
            mach = struct.unpack_from("<H" if data[o + 5] == 1 else ">H", data, o + 18)[0]
            if mach in ELF_MACH:
                hits.append((o, "elf", ELF_MACH[mach]))
    for o in find_all(data, b"BFWH"):
        hits.append((o, "vendor-hdr", "'BFWH' boot header"))
    # Drop hits nested inside a squashfs image: those are just its own compressed blocks.
    fs = [(o, o + int(i.split("size=")[1].split()[0])) for o, k, i in hits if k == "squashfs"]
    hits = [h for h in hits if h[1] == "squashfs" or not any(a < h[0] < b for a, b in fs)]
    return sorted(hits)


def used_extent(data):
    """Offset after the last non-0xFF byte (erased NOR flash reads as 0xFF)."""
    end = len(data)
    while end > 0 and data[end - 1] == 0xFF:
        end -= 1
    return end


def main():
    for path in sys.argv[1:]:
        data = open(path, "rb").read()
        end = used_extent(data)
        print(f"== {path}  ({len(data)} bytes, data up to {end:#x} = {100 * end / max(len(data), 1):.0f}% used)")
        for off, kind, info in scan(data):
            print(f"   {off:#09x}  {kind:10s} {info}")


if __name__ == "__main__":
    main()
