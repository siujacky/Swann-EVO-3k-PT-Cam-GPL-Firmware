#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""mkenv.py - synthetic U-Boot environment images (single copy, CRC-32 + data) for the tests.

usage: mkenv.py KIND OUT [SIZE]      (KIND: one of KINDS below; SIZE default 0x10000)
       (test_fw_printenv.py imports it: image(KIND, size) -> bytes)

The "camera" kind has the variable names and the order of the camera's environment (sorted,
then the ones added later appended). Its values are invented, except the generic U-Boot settings
and the vendor boot settings that the repo already documents (DOCUMENTED below: STOCK_AUDIT.md
2.1 / 2.2, tools/sd_boot.py's STOCK_BOOTCMD); the device identity (wlan_mac: a locally
administered MAC, P2P_Id) and the vendor OTA state are made up. test_fw_printenv.py checks that
against the real environment when it has the flash dump (it compares, it never prints a value).
The other kinds are made up entirely.
"""
import struct
import sys
import zlib

CAMERA = [
    "arch=arm", "baudrate=115200", "bootarg_init=/sbin/init", "bootarg_initrd_addr=0x38A08000",
    "bootarg_initrd_size=0x200000", "bootarg_kernel_addr=0x38008000", "bootarg_kernel_size=0x300000",
    "bootarg_mtdparts=sfc:192K(boot)ro,64K(bootargs)ro,3M(kernel)ro,2M(rootfs)ro,3968K(app)ro,"
    "1536K(swann)ro,5M(data)ro,384K(config)",
    "bootarg_root=/dev/ram0", "bootarg_rootfstype=squashfs",
    "bootcmd=run update_bootenv; run set_bootargs; sf probe 0;run read_kernel; run read_rootfs;run bootz_cmd",
    "bootdelay=1", "bootz_cmd=bootz ${bootarg_kernel_addr} ${bootarg_initrd_addr}:${bootarg_initrd_size}",
    "cpu=armv7", "cur_swann_sec=3", "fileaddr=38a08000", "filesize=200000", "first_boot=00", "loglevel=7",
    "migrate_done=yes", "read_kernel=sf read ${bootarg_kernel_addr} 0x040000 ${bootarg_kernel_size`}",
    "read_rootfs=sf read ${bootarg_initrd_addr} 0x0340000 ${bootarg_initrd_size}",
    "set_bootargs=setenv bootargs mem=${bootarg_mem} console=${bootarg_console} loglevel=${loglevel} "
    "root=${bootarg_root} rootfstype=${bootarg_rootfstype} initrd=${bootarg_initrd_addr},${bootarg_initrd_size} "
    "init=${bootarg_init} mtdparts=${bootarg_mtdparts} lpj=3997696 earlyprintk",
    "soc=ratelvxx", "stderr=serial", "stdin=serial", "stdout=serial",
    "update_bootenv=if test ${first_boot} = 1; then setenv first_boot 0; saveenv; fi", "verify=n",
    "bootarg_mem=67M", "silent=1", "bootarg_console=null", "P2P_Id=TESTP2PID-0000-0000-0000",
    "wlan_mac=02:00:5e:10:20:30",
]
# camera entries whose value is generic U-Boot or documented in the repo (may equal the real ones)
DOCUMENTED = {"arch", "baudrate", "cpu", "stdin", "stdout", "stderr", "verify", "bootdelay", "bootcmd", "soc",
              "silent", "loglevel", "bootarg_mem", "bootarg_console", "bootarg_root", "bootarg_rootfstype",
              "bootarg_init", "bootarg_initrd_addr", "bootarg_initrd_size", "bootarg_kernel_addr"}
IDENTITY = ("wlan_mac", "P2P_Id")
KINDS = {
    "camera": CAMERA,
    "basic": ["foo=bar", "baz=", "x=1=2", "=lead", "dup=1", "dup=2", "sp=a b", "tab=\tx\t",
              "quote=\"q\" 'q' `q`", "dollar=$HOME ${x} $(id)", "bs=a\\b\\nc", "eqeq==", "last=z"],
    "noeq": ["a=1", "noequal", "b=2", "noequalprefix=3"],
    "binary": [b"ctl=\x01\x02\x1b[0m\x7f", "utf8=caf\u00e9 \u2028x".encode("utf-8"), b"high=" + bytes(range(0x80, 0x100)),
               b"z=9"],
    "big": ["var%03d=%s" % (i, "v" * (i % 97)) for i in range(220)],          # ~11 KiB of output
    "huge": ["small=1", "huge=" + "H" * 5000, "after=2", "huge2=" + "J" * 9000, "end=3"],
    "empty": [],
    "single": ["only=1"],
}


def pack(entries, size=0x10000, good_crc=True, terminate=True):
    """single-copy image: CRC32 (LE) over the data, entries NUL-separated + a final NUL"""
    data = b"".join((e if isinstance(e, bytes) else e.encode("latin-1")) + b"\0" for e in entries)
    data += b"\0" if terminate else b""
    room = size - 4
    if len(data) > room:
        raise ValueError("environment too large")
    data = data.ljust(room, b"\0")
    crc = zlib.crc32(data) & 0xffffffff
    return struct.pack("<I", crc ^ (0 if good_crc else 0x00010000)) + data


def unterminated(size=0x10000):
    """valid CRC, but the last entry runs to the end of the area without a NUL"""
    head = b"a=1\0b=2\0"
    data = head + b"C" * (size - 4 - len(head))
    return struct.pack("<I", zlib.crc32(data) & 0xffffffff) + data


def full(size=0x10000):
    """valid CRC, entries fill the area exactly; the last NUL is the area's last byte"""
    room = size - 4
    data = b""
    i = 0
    while len(data) + 20 <= room:
        data += b"f%04d=" % i + b"F" * 8 + b"\0"
        i += 1
    last = room - len(data) - 1
    data += b"z=" + b"Z" * (last - 2) + b"\0"
    assert len(data) == room
    return struct.pack("<I", zlib.crc32(data) & 0xffffffff) + data


def image(kind, size=0x10000):
    if kind == "unterminated":
        return unterminated(size)
    if kind == "full":
        return full(size)
    if kind.startswith("badcrc-"):
        return pack(KINDS[kind[7:]], size, good_crc=False)
    return pack(KINDS[kind], size)


def main():
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    size = int(sys.argv[3], 0) if len(sys.argv) == 4 else 0x10000
    with open(sys.argv[2], "wb") as f:
        f.write(image(sys.argv[1], size))


if __name__ == "__main__":
    main()
