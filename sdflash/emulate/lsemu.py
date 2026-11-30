#!/usr/bin/env python3
"""lsemu.py - run the REAL stock U-Boot SD flasher `lsupdate` of the Swann SWIFI-SE3KPT
(U-Boot 2020.01 "ratelvxx", dump/boot.bin sha256 19fb74d0...) in Unicorn, against a fake SD
card (a host directory) and a fake 16 MiB SPI-NOR flash, and record what it does.

Runs natively (stock machine code): main_loop() from its entry until bootdelay_process():
  cli_init (hush), run_command("lsupdate", 0), the hush parser, the vendor cmd_process,
  do_lsupdate, the dev.ini parser, ota_settle (package parser, file table walk, migration
  check, write loop), the vendor MD5, the OTA log, printf/vsnprintf, string functions and the
  env_get_hex/_ulong and env_set_hex/_ulong wrappers.
Stubbed in Python (high-level emulation, HLE): console puts/putc, the malloc family, the env
  primitives env_get/env_set/env_save, file_exists, the GPIO pad write, and the command
  handlers fatload/fatwrite/fatrm/fat*/sf/mmc/reset/saveenv/setenv/env/printenv/... (they get
  argv exactly as the native hush parser split it). Console lines printed by stubs are marked.
Fake SD = FAT partition 1, root directory, case-insensitive names (a host directory).
Fake flash = NOR model: erase -> 0xFF in 64 KiB blocks, program = AND (over-programming
  non-erased bytes is counted), optional power cut after N erase/write operations.

Pure file in / report out: no hardware, no network. Adapted from the sdflash "emulate" role's
harness (2026-11-29); addresses re-checked against the binary by the builder role.
"""
import hashlib
import os
import re
import struct
import sys
import time
import zlib

from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE, UC_PROT_ALL
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                               UC_ARM_REG_R5, UC_ARM_REG_R9, UC_ARM_REG_SP, UC_ARM_REG_LR,
                               UC_ARM_REG_PC)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ubimg import Img  # noqa: E402

# ---- addresses in U-Boot proper (VA = boot.bin offset + 0x387F8800) -------------------------
BSS_START, BSS_END = 0x38821C5C, 0x38833A08          # crt0 clear_bss literals @0x388006A0
MAIN_LOOP = 0x38803E7C                                # run_command("lsupdate", 0) @0x38803E8C
BOOTDELAY_PROCESS = 0x3880533C                        # next call in main_loop: normal boot goes on
DO_LSUPDATE = 0x3880844C                              # U_BOOT_CMD "lsupdate" @0x388219A4
LS_NAME_CHOICE = 0x388084AE                           # if (enable && ver[0] && bin[0]) name = bin
OTA_SETTLE = 0x38807DA0                               # ota_settle(mode 0, 0x39001000, filesize)
OTA_SETTLE_RET = 0x388085B6
FIND_PART = 0x38807B94                                # name -> {name, off, size} @0x3881E7D4
FLASH_MD5_MATCH = 0x38807C94                          # (md5, off, len, name) -> 1 = identical
FLASH_MD5_RET_SITES = (0x38808158, 0x38807D5C)
UPGRADE_AGENT = 0x38807D10
VENDOR_MD5 = 0x38808F68                               # md5(buf, len, out16)
DEFAULT_ENV_KEY = b"bootcmd=run update_bootenv"
OTALOG_HDR = 0x3B001000                               # "GOLR" log buffer, 3 MiB
DEVINI_ADDR, OTA_ADDR, READBACK_ADDR = 0x39000000, 0x39001000, 0x3A001000

HLE_FUNCS = {
    0x38805F68: "puts", 0x38805FA0: "putc",
    0x388064BC: "malloc", 0x38806350: "free", 0x388068D4: "calloc",
    0x38806970: "realloc", 0x38806C48: "memalign",
    0x38803DCC: "env_get", 0x38803C8C: "env_set", 0x3880D690: "env_save",
    0x3880E478: "file_exists", 0x388141F8: "gpio_pad_set",
}
CMD_FUNCS = {      # cmd field of the 41 U_BOOT_CMD entries @0x388217EC (re-read from the binary)
    0x3880126E: "fatload", 0x3880127C: "fatls", 0x3880128C: "fatinfo", 0x388012E0: "fatwrite",
    0x388013B0: "fatrm", 0x388013BE: "fatmkdir", 0x38801260: "fatsize",
    0x3880303C: "sf", 0x38800F80: "reset", 0x3880208C: "mmc", 0x3880280C: "mmcinfo",
    0x388039C4: "saveenv", 0x38803C78: "setenv", 0x388039D4: "env", 0x38803A88: "printenv",
    0x38801128: "bootz", 0x38801724: "loadb/x/y", 0x388038F0: "lzmadec", 0x38801C40: "md",
    0x38801D08: "mw", 0x3880201C: "cp", 0x38801E10: "cmp", 0x38801FF8: "mm", 0x3880200A: "nm",
    0x38801D8C: "loop", 0x38801CE0: "base", 0x38814038: "getinfo",
}

FLASH_SIZE = 0x1000000
ERASE_SIZE = 0x10000          # vendor fmc100 erases 64 KiB blocks (assumed; lsupdate's ranges are aligned)
PARTS = [  # sfc:192K(boot),64K(bootargs),3M(kernel),2M(rootfs),3968K(app),1536K(swann),5M(data),384K(config)
    ("boot", 0x000000, 0x030000),
    ("bootargs", 0x030000, 0x010000),
    ("kernel", 0x040000, 0x300000),
    ("rootfs", 0x340000, 0x200000),
    ("app", 0x540000, 0x3E0000),
    ("swann", 0x920000, 0x180000),
    ("data", 0xAA0000, 0x500000),
    ("config", 0xFA0000, 0x060000),
]
ENV_OFF, ENV_SIZE = 0x30000, 0x10000

RAM_BASE, RAM_SIZE = 0x38000000, 0x08000000
TRAMP = 0x37FF0000
MAGIC_RET = TRAMP + 0x100
HEAP_BASE, HEAP_END = 0x3C800000, 0x3DF00000
GD_ADDR, BD_ADDR = 0x3DF80000, 0x3DF81000
STACK_TOP = 0x3DF70000
MMIO = [(0x10000000, 0x00200000), (0x20000000, 0x00200000)]
TIMER_REG = 0x200100B4                  # get_ticks() source (24 MHz assumed)
GD_FLG_RELOC, GD_FLG_DEVINIT = 0x1, 0x2
GD_FLG_ENV_READY, GD_FLG_FULL_MALLOC_INIT = 0x80, 0x200


def ranges_part(off, ln):
    return [n for n, o, s in PARTS if off < o + s and off + ln > o]


class PowerCut(Exception):
    pass


class Stop(Exception):
    pass


class FakeFlash:
    def __init__(self, data, power_cut_after=None):
        assert len(data) == FLASH_SIZE
        self.data = bytearray(data)
        self.ops = []
        self.power_cut_after = power_cut_after

    def _tick(self):
        if self.power_cut_after is not None:
            if sum(1 for o in self.ops if o["op"] != "read") >= self.power_cut_after:
                self.power_cut_after = None
                raise PowerCut()

    def erase(self, off, ln, ctx):
        self._tick()
        self.data[off:off + ln] = b"\xff" * ln
        self.ops.append(dict(op="erase", off=off, len=ln, parts=ranges_part(off, ln), ctx=ctx))

    def write(self, off, buf, ctx):
        self._tick()
        old = bytes(self.data[off:off + len(buf)])
        bad = 0
        if old != b"\xff" * len(old):
            bad = sum(1 for a, b in zip(old, buf) if (a & b) != b)
            buf = bytes(a & b for a, b in zip(old, buf))
        self.data[off:off + len(buf)] = buf
        self.ops.append(dict(op="write", off=off, len=len(buf), parts=ranges_part(off, len(buf)),
                             md5=hashlib.md5(buf).hexdigest(), not_erased_bytes=bad, ctx=ctx))

    def read(self, off, ln, ctx):
        self.ops.append(dict(op="read", off=off, len=ln, parts=ranges_part(off, ln), ctx=ctx))
        return bytes(self.data[off:off + ln])


class FakeSD:
    """FAT partition 1 of the card, backed by a host directory (root directory only)."""
    def __init__(self, path, readonly=False):
        self.path = path            # None = no card inserted
        self.readonly = readonly    # write-protected / failing card: writes and deletes fail
        self.ops = []

    def _find(self, name, want_file=True):
        if self.path is None:
            return None
        n = name.lstrip("/")
        for e in os.listdir(self.path):
            p = os.path.join(self.path, e)
            if e.lower() == n.lower() and (os.path.isfile(p) or not want_file):
                return e
        return None

    def exists(self, name):          # U-Boot fs_exists(): file or directory
        r = self._find(name, want_file=False) is not None
        self.ops.append(dict(op="exists", name=name, result=r))
        return r

    def read(self, name):
        f = self._find(name)
        if f is None:
            self.ops.append(dict(op="read", name=name, result="missing"))
            return None
        with open(os.path.join(self.path, f), "rb") as fh:
            b = fh.read()
        self.ops.append(dict(op="read", name=name, file=f, len=len(b), md5=hashlib.md5(b).hexdigest()))
        return b

    def write(self, name, data):
        if self.readonly:
            self.ops.append(dict(op="write-failed", name=name, len=len(data)))
            return False
        f = self._find(name) or name.lstrip("/")
        with open(os.path.join(self.path, f), "wb") as fh:
            fh.write(data)
        self.ops.append(dict(op="write", name=name, file=f, len=len(data)))
        return True

    def remove(self, name):
        if self.readonly:
            self.ops.append(dict(op="remove-failed", name=name))
            return False
        f = self._find(name)
        if f is None:
            self.ops.append(dict(op="remove", name=name, result="missing"))
            return False
        os.remove(os.path.join(self.path, f))
        self.ops.append(dict(op="remove", name=name, file=f))
        return True

    def listing(self):
        if self.path is None:
            return None
        return sorted((e, os.path.getsize(os.path.join(self.path, e))) for e in os.listdir(self.path)
                      if os.path.isfile(os.path.join(self.path, e)))


# ---- U-Boot environment image (0x30000, 64 KiB, CRC32 + "k=v\0"..., one copy) ----------------
def parse_env_blob(b):
    env = {}
    for kv in b.split(b"\0"):
        if not kv:
            break
        k, _, v = kv.partition(b"=")
        env[k.decode("latin1")] = v.decode("latin1")
    return env


def default_env(img):
    i = img.body.find(DEFAULT_ENV_KEY)
    e = img.body.find(b"\0\0", i)
    return parse_env_blob(img.body[i:e + 1])


def env_image(env):
    data = b"".join(("%s=%s" % (k, env[k])).encode("latin1") + b"\0" for k in sorted(env)) + b"\0"
    data = data.ljust(ENV_SIZE - 4, b"\0")
    return struct.pack("<I", zlib.crc32(data) & 0xffffffff) + data


def env_from_flash(flash_bytes, img):
    blk = bytes(flash_bytes[ENV_OFF:ENV_OFF + ENV_SIZE])
    crc = struct.unpack_from("<I", blk)[0]
    if zlib.crc32(blk[4:]) & 0xffffffff == crc:
        return parse_env_blob(blk[4:]), True
    return default_env(img), False


# ---------------------------------------------------------------------------------------------
class LsEmu:
    def __init__(self, flash, sd, env=None, img=None, trace=False, max_seconds=900,
                 env_overrides=None, env_unset=(), reserved_start=0x3C000000, stack_fill=None):
        self.stack_fill = stack_fill
        self.img = img or Img()
        self.flash = flash
        self.sd = sd
        self.trace = trace
        self.max_seconds = max_seconds
        self.reserved_start = reserved_start
        if env is None:
            env, ok = env_from_flash(flash.data, self.img)
            self.env_source = "flash" if ok else "default (bad CRC)"
        else:
            self.env_source = "given"
        self.env = dict(env)
        for k, v in (env_overrides or {}).items():
            self.env[k] = v
        for k in env_unset:
            self.env.pop(k, None)
        self.env_at_boot = dict(self.env)
        self.console = []           # (source, text): source "uboot" (native) or "hle" (a stub)
        self.events, self.env_ops, self.gpio, self.unexpected = [], [], [], []
        self.mmio = {}
        self.reset = False
        self.ticks = 0
        self.heap_ptr = HEAP_BASE
        self.allocs, self.env_strs = {}, {}
        self.stop_reason = None
        self._setup()

    # ---- memory / cpu ----
    def _setup(self):
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        uc.mem_map(RAM_BASE, RAM_SIZE, UC_PROT_ALL)
        uc.mem_map(TRAMP, 0x10000, UC_PROT_ALL)
        uc.mem_write(TRAMP, b"\xfe\xe7" * 0x8000)            # 'b .'
        uc.mem_write(self.img.base, self.img.body)
        uc.mem_write(BSS_START, b"\0" * (BSS_END - BSS_START))
        for base, size in MMIO:
            uc.mmio_map(base, size, self._mmio_read, base, self._mmio_write, base)
        gd = bytearray(0x100)
        flags = GD_FLG_RELOC | GD_FLG_DEVINIT | GD_FLG_ENV_READY | GD_FLG_FULL_MALLOC_INIT
        struct.pack_into("<I", gd, 0x00, BD_ADDR)
        struct.pack_into("<I", gd, 0x04, flags)
        struct.pack_into("<I", gd, 0x08, 115200)
        struct.pack_into("<I", gd, 0x1C, 1)                   # have_console
        struct.pack_into("<I", gd, 0x24, 1)                   # env_valid
        struct.pack_into("<I", gd, 0x30, RAM_BASE)
        struct.pack_into("<I", gd, 0x34, RAM_BASE + RAM_SIZE)
        struct.pack_into("<I", gd, 0x38, self.img.base)       # relocaddr (runs unrelocated)
        struct.pack_into("<I", gd, 0x3C, RAM_SIZE)
        uc.mem_write(GD_ADDR, bytes(gd))
        uc.reg_write(UC_ARM_REG_R9, GD_ADDR)
        uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
        if self.stack_fill:
            pat = (self.stack_fill * (0x20000 // len(self.stack_fill) + 1))[:0x20000]
            uc.mem_write(STACK_TOP - 0x20000, pat)
        for a, n in HLE_FUNCS.items():
            uc.hook_add(UC_HOOK_CODE, self._hle_hook, n, begin=a, end=a)
        for a, n in CMD_FUNCS.items():
            uc.hook_add(UC_HOOK_CODE, self._cmd_hook, n, begin=a, end=a)
        uc.hook_add(UC_HOOK_CODE, self._stop_hook, "ret", begin=MAGIC_RET, end=MAGIC_RET)
        uc.hook_add(UC_HOOK_CODE, self._stop_hook, "bootdelay_process",
                    begin=BOOTDELAY_PROCESS, end=BOOTDELAY_PROCESS)
        for a, n in [(DO_LSUPDATE, "do_lsupdate"), (LS_NAME_CHOICE, "name_choice"),
                     (OTA_SETTLE, "ota_settle"), (OTA_SETTLE_RET, "ota_settle_ret"),
                     (FLASH_MD5_MATCH, "flash_md5_match"), (UPGRADE_AGENT, "upgrade_agent"),
                     (FIND_PART, "find_part")] + [(x, "flash_md5_ret") for x in FLASH_MD5_RET_SITES]:
            uc.hook_add(UC_HOOK_CODE, self._obs_hook, n, begin=a, end=a)

    def _mmio_read(self, uc, off, size, base):
        addr = base + off
        key = "r%#x" % addr
        self.mmio[key] = self.mmio.get(key, 0) + 1
        if addr == TIMER_REG:
            self.ticks += 24000                         # 1 ms per read at 24 MHz (assumed)
            return self.ticks & 0xffffffff
        if addr == 0x20009084:                          # UART0 status: TX ready, RX empty
            return 0x3f
        return 0

    def _mmio_write(self, uc, off, size, value, base):
        key = "w%#x" % (base + off)
        self.mmio[key] = self.mmio.get(key, 0) + 1

    # ---- helpers ----
    def r(self, n):
        return self.uc.reg_read([UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3][n])

    def cstr(self, p, maxlen=4096):
        if p == 0:
            return None
        out = bytearray()
        while len(out) < maxlen:
            chunk = bytes(self.uc.mem_read(p + len(out), 64))
            z = chunk.find(b"\0")
            if z >= 0:
                out += chunk[:z]
                break
            out += chunk
        return out.decode("latin1")

    def u32(self, p):
        return struct.unpack("<I", self.uc.mem_read(p, 4))[0]

    def ret(self, val):
        self.uc.reg_write(UC_ARM_REG_R0, val & 0xffffffff)
        self.uc.reg_write(UC_ARM_REG_PC, self.uc.reg_read(UC_ARM_REG_LR))

    def alloc(self, n, align=16, zero=True):
        p = (self.heap_ptr + align - 1) & ~(align - 1)
        if p + n > HEAP_END:
            return 0
        self.heap_ptr = p + max(n, 1)
        self.allocs[p] = n
        if zero and n:
            self.uc.mem_write(p, b"\0" * n)
        return p

    def out(self, s, src="hle"):
        self.console.append((src, s))

    def ev(self, kind, **kw):
        kw["ev"] = kind
        self.events.append(kw)
        if self.trace:
            print("  [%s] %s" % (kind, {k: v for k, v in kw.items() if k != "ev"}), file=sys.stderr)

    # ---- hooks ----
    def _stop_hook(self, uc, addr, size, what):
        self.stop_reason = what
        uc.emu_stop()

    def _obs_hook(self, uc, addr, size, what):
        if what == "do_lsupdate":
            self.ev("do_lsupdate_entry", r5=uc.reg_read(UC_ARM_REG_R5), sp=uc.reg_read(UC_ARM_REG_SP))
        elif what == "name_choice":
            sp = uc.reg_read(UC_ARM_REG_SP)
            self.ev("name_choice", enable_r5=uc.reg_read(UC_ARM_REG_R5),
                    updateFwVer=self.cstr(sp, 64), updateFwBin=self.cstr(sp + 0x10, 128))
        elif what == "ota_settle":
            self.ev("ota_settle", mode=self.r(0), buf=self.r(1), size=self.r(2))
        elif what == "ota_settle_ret":
            self.ev("ota_settle_ret", ret=self.r(0))
        elif what == "flash_md5_match":
            self.ev("flash_md5_compare", md5=bytes(uc.mem_read(self.r(0), 16)).hex(), off=self.r(1),
                    len=self.r(2), name=self.cstr(self.r(3)))
        elif what == "flash_md5_ret":
            self.ev("flash_md5_compare_ret", same=self.r(0))
        elif what == "upgrade_agent":
            self.ev("upgrade_agent", buf=self.r(0), len=self.r(1))
        elif what == "find_part":
            self.ev("find_part", name=self.cstr(self.r(0)))

    def _hle_hook(self, uc, addr, size, name):
        try:
            getattr(self, "hle_" + name)()
        except Stop:
            uc.emu_stop()

    def _cmd_hook(self, uc, addr, size, name):
        argc, argvp = self.r(2), self.r(3)           # do_xxx(cmdtp, flag, argc, argv)
        argv = [self.cstr(self.u32(argvp + 4 * i)) for i in range(argc)]
        self.ev("cmd", argv=argv)
        fn = getattr(self, "cmd_" + argv[0], None) if argv else None
        if fn is None:
            self.unexpected.append(argv)
            self.out("[lsemu] UNEXPECTED command %r (not emulated)\n" % (argv,))
            self.ret(1)
            return
        try:
            self.ret(fn(argv))
        except Stop:
            uc.emu_stop()
        except PowerCut:
            self.stop_reason = "POWER-CUT"
            self.ev("POWER_CUT", argv=argv)
            uc.emu_stop()

    # ---- HLE: console / malloc ----
    def hle_puts(self):
        self.out(self.cstr(self.r(0), 1 << 20), "uboot")
        self.ret(0)

    def hle_putc(self):
        self.out(chr(self.r(0) & 0xff), "uboot")
        self.ret(0)

    def hle_malloc(self):
        self.ret(self.alloc(self.r(0)))

    def hle_calloc(self):
        self.ret(self.alloc(self.r(0) * self.r(1)))

    def hle_memalign(self):
        self.ret(self.alloc(self.r(1), align=max(16, self.r(0))))

    def hle_free(self):
        self.ret(0)

    def hle_realloc(self):
        old, n = self.r(0), self.r(1)
        p = self.alloc(n)
        if old and p:
            self.uc.mem_write(p, bytes(self.uc.mem_read(old, min(n, self.allocs.get(old, n)))))
        self.ret(p)

    # ---- HLE: environment ----
    def hle_env_get(self):
        name = self.cstr(self.r(0))
        v = self.env.get(name)
        self.env_ops.append(("get", name, v is not None))
        if v is None:
            self.ret(0)
            return
        key = (name, v)
        p = self.env_strs.get(key)
        if p is None:
            b = v.encode("latin1") + b"\0"
            p = self.alloc(len(b))
            self.uc.mem_write(p, b)
            self.env_strs[key] = p
        self.ret(p)

    def hle_env_set(self):
        name, val = self.cstr(self.r(0)), self.cstr(self.r(1))
        self.env_ops.append(("set", name, val))
        if val is None or val == "":
            self.env.pop(name, None)
        else:
            self.env[name] = val
        self.ret(0)

    def hle_env_save(self):
        try:
            self.do_saveenv("env_save()")
        except PowerCut:
            self.stop_reason = "POWER-CUT"
            self.ev("POWER_CUT", argv=["saveenv"])
            raise Stop()
        self.ret(0)

    def do_saveenv(self, why):
        img = env_image(self.env)
        self.out("Saving Environment to SPIFlash... Erasing SPI flash...Writing to SPI flash...done\nOK\n")
        self.flash.erase(ENV_OFF, ENV_SIZE, "saveenv")
        self.flash.write(ENV_OFF, img, "saveenv")
        changed = sorted(k for k in set(self.env) | set(self.env_at_boot)
                         if self.env_at_boot.get(k) != self.env.get(k))
        self.ev("ENV_SAVE", via=why, changed_vars=changed)

    # ---- HLE: misc ----
    def hle_file_exists(self):
        dev, part, f = self.cstr(self.r(0)), self.cstr(self.r(1)), self.cstr(self.r(2))
        if self.sd.path is None:
            self.out("MMC: no card present\n")
            r = 0
        else:
            r = 1 if self.sd.exists(f) else 0
        self.ev("file_exists", dev=dev, part=part, file=f, result=r)
        self.ret(r)

    def hle_gpio_pad_set(self):
        self.gpio.append((self.r(0), self.r(1)))
        self.ret(0)

    # ---- HLE: commands ----
    @staticmethod
    def _hex(s):
        """simple_strtoul(s, &end, 16): optional 0x; returns (value, fully consumed)"""
        m = re.match(r"\s*(0[xX])?([0-9a-fA-F]*)", s)
        digits = m.group(2)
        return (int(digits, 16) if digits else 0), (m.end() == len(s) and bool(digits))

    def _ram_ok(self, addr, ln):
        return RAM_BASE <= addr and addr + ln <= RAM_BASE + RAM_SIZE

    def cmd_fatload(self, a):
        if len(a) < 5:
            self.unexpected.append(a)
            return 1
        if self.sd.path is None:
            self.out("MMC: no card present\n** Bad device specification %s %s **\n" % (a[1], a[2]))
            return 1
        addr, _ = self._hex(a[3])
        data = self.sd.read(a[4])
        if data is None:
            self.out("** Unable to read file %s **\n" % a[4])
            return 1
        pos = self._hex(a[6])[0] if len(a) > 6 else 0
        nbytes = self._hex(a[5])[0] if len(a) > 5 else 0
        data = data[pos:]
        if nbytes:
            data = data[:nbytes]
        if addr + len(data) > self.reserved_start:
            self.out("** Reading file would overwrite reserved memory **\n")
            self.ev("fatload_reserved", addr=addr, len=len(data))
            return 1
        if not self._ram_ok(addr, len(data)):
            return 1
        self.uc.mem_write(addr, data)
        self.out("%d bytes read\n" % len(data))
        # real do_load (fs.c): env_set_hex("fileaddr", addr) @0x3880E3EE, env_set_hex("filesize", len) @0x3880E3F6
        self.env["fileaddr"] = "%x" % addr
        self.env["filesize"] = "%x" % len(data)
        self.ev("fatload", file=a[4], addr=addr, len=len(data))
        return 0

    def cmd_fatsize(self, a):
        data = self.sd.read(a[3]) if self.sd.path else None
        if data is None:
            return 1
        self.env["filesize"] = "%x" % len(data)
        return 0

    def cmd_fatwrite(self, a):
        if self.sd.path is None:
            self.out("MMC: no card present\n")
            return 1
        addr, _ = self._hex(a[3])
        n = self._hex(a[5])[0] if len(a) > 5 else 0
        data = bytes(self.uc.mem_read(addr, n)) if n else b""
        if not self.sd.write(a[4], data):
            self.out("** Unable to write file %s **\n" % a[4])
            return 1
        self.out("%d bytes written\n" % n)
        self.ev("fatwrite", file=a[4], addr=addr, len=n)
        return 0

    def cmd_fatrm(self, a):
        if self.sd.path is None:
            self.out("MMC: no card present\n")
            return 1
        ok = self.sd.remove(a[3])
        self.ev("fatrm", file=a[3], ok=ok)
        if not ok:
            self.out("%s: cannot delete\n" % a[3])
            return 1
        return 0

    def cmd_fatls(self, a):
        self.unexpected.append(a)
        return 1

    cmd_fatinfo = cmd_fatmkdir = cmd_fatls

    def cmd_mmc(self, a):
        self.unexpected.append(a)
        return 0 if self.sd.path else 1

    def cmd_reset(self, a):
        self.reset = True
        self.out("resetting ...\n")
        self.ev("RESET")
        self.stop_reason = "reset"
        raise Stop()

    def cmd_saveenv(self, a):
        self.do_saveenv("saveenv command")
        return 0

    def cmd_setenv(self, a):
        if len(a) >= 3:
            self.env[a[1]] = " ".join(a[2:])
        elif len(a) == 2:
            self.env.pop(a[1], None)
        self.env_ops.append(("setenv-cmd", a[1] if len(a) > 1 else None, None))
        return 0

    def cmd_sf(self, a):
        sub = a[1] if len(a) > 1 else ""
        ctx = self.cur_ctx()
        if sub == "probe":
            self.out("SF: Detected py25q128ha with page size 256 Bytes, erase size 64 KiB, total 16 MiB\n")
            return 0
        if sub in ("read", "write"):
            if len(a) < 5:
                return 1
            addr, ok1 = self._hex(a[2])
            off, ok2 = self._hex(a[3])
            ln, ok3 = self._hex(a[4])
            if not (ok1 and ok2 and ok3):
                self.out("[lsemu] sf %s: bad number %r\n" % (sub, a))
                return 1
            if off + ln > FLASH_SIZE:
                self.out("ERROR: attempting %s past flash size (%#x)\n" % (sub, FLASH_SIZE))
                self.ev("sf_error", argv=a)
                return 1
            if not self._ram_ok(addr, ln):
                return 1
            if sub == "read":
                self.uc.mem_write(addr, self.flash.read(off, ln, ctx))
            else:
                self.flash.write(off, bytes(self.uc.mem_read(addr, ln)), ctx)
            self.out("device 0 offset %#x, size %#x\nSF: %d bytes @ %#x %s: OK\n"
                     % (off, ln, ln, off, "Read" if sub == "read" else "Written"))
            return 0
        if sub == "erase":
            if len(a) < 4:
                return 1
            off, ok2 = self._hex(a[2])
            ln, ok3 = self._hex(a[3].lstrip("+"))
            if a[3].startswith("+"):
                ln = (ln + ERASE_SIZE - 1) // ERASE_SIZE * ERASE_SIZE
            if not (ok2 and ok3):
                return 1
            if off + ln > FLASH_SIZE:
                self.out("ERROR: attempting erase past flash size (%#x)\n" % FLASH_SIZE)
                self.ev("sf_error", argv=a)
                return 1
            if off % ERASE_SIZE or ln % ERASE_SIZE:
                self.out("fmc100: Error: Erase start address/length is not alignment.\n")
                self.ev("sf_error", argv=a, why="alignment (assumed 64 KiB)")
                return 1
            self.flash.erase(off, ln, ctx)
            self.out("SF: %d bytes @ %#x Erased: OK\n" % (ln, off))
            return 0
        self.unexpected.append(a)
        return 1

    def cur_ctx(self):
        for e in reversed(self.events):
            if e["ev"] in ("flash_md5_compare", "upgrade_agent", "ota_settle"):
                return e.get("name") or e["ev"]
        return None

    # ---- run ----
    def run_boot(self):
        """main_loop() from its entry to bootdelay_process() (normal boot continues) or to the
        `reset` command: one power-on, as far as lsupdate is concerned."""
        uc = self.uc
        uc.reg_write(UC_ARM_REG_LR, MAGIC_RET | 1)
        t0 = time.time()
        try:
            uc.emu_start(MAIN_LOOP | 1, MAGIC_RET, timeout=int(self.max_seconds * 1e6))
        except UcError as e:
            self.stop_reason = "CRASH %s pc=%#x lr=%#x" % (e, uc.reg_read(UC_ARM_REG_PC), uc.reg_read(UC_ARM_REG_LR))
        self.seconds = time.time() - t0
        if self.stop_reason is None:
            self.stop_reason = "timeout/unknown pc=%#x" % uc.reg_read(UC_ARM_REG_PC)
        return self.stop_reason

    def call(self, fn, *args):
        """Call a native (Thumb) function with up to 4 register args; returns r0."""
        uc = self.uc
        for reg, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            uc.reg_write(reg, v)
        uc.reg_write(UC_ARM_REG_SP, STACK_TOP - 0x1000)
        uc.reg_write(UC_ARM_REG_LR, MAGIC_RET | 1)
        self.stop_reason = None
        uc.emu_start(fn | 1, MAGIC_RET, timeout=int(self.max_seconds * 1e6))
        return uc.reg_read(UC_ARM_REG_R0)

    def otalog(self):
        try:
            magic, ver, cap, x, used = struct.unpack("<5I", bytes(self.uc.mem_read(OTALOG_HDR, 0x14)))
            if magic != 0x524C4F47:
                return None
            return bytes(self.uc.mem_read(OTALOG_HDR + 0x14, min(used, cap))).decode("latin1")
        except UcError:
            return None

    def console_text(self, mark_hle=False):
        if not mark_hle:
            return "".join(t for _, t in self.console)
        out = []
        for src, t in self.console:
            if src == "hle":
                out.append("".join("[stub] " + ln + "\n" for ln in t.rstrip("\n").split("\n")))
            else:
                out.append(t)
        return "".join(out)

    def report(self):
        return dict(
            stop=self.stop_reason, reset=self.reset, seconds=round(getattr(self, "seconds", 0), 2),
            env_source=self.env_source, console=self.console_text(), console_marked=self.console_text(True),
            otalog=self.otalog(), flash_ops=list(self.flash.ops),
            sd_ops=self.sd.ops, sd_after=self.sd.listing(), events=self.events, unexpected=self.unexpected,
            env_changed={k: self.env.get(k) for k in set(self.env) | set(self.env_at_boot)
                         if self.env.get(k) != self.env_at_boot.get(k)},
            gpio_writes=list(self.gpio),
        )
