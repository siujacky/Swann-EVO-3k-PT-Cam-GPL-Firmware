# SPDX-License-Identifier: MIT
# Part of cctv-sd (sdimage/enable_sensor). Test tool only: it never ships on the camera.
"""Fake device models for gdbsys.py.

A model is a set of device nodes (regular files that gdbsys.py creates below the qemu
-L prefix) and, per node, the answers to the system calls made on it. The models are
deliberately simple and deterministic: both programs under test see exactly the same
answers, so their traces can be compared byte for byte.

  /dev/sys    xm_common's SYS device. ioctl 0xC00C5915 (_IOWR('Y', 0x15, 12 bytes):
              {u32 id, u32 op, u32 value}) - the SDK's "module control" call
              (sensor clock / reset). Answer: 0, structure unchanged.
  /dev/i2c-0  Linux i2c-dev. I2C_SLAVE / I2C_SLAVE_FORCE take a 7-bit address; write()
              sends one message to it; read() reads from the register pointer that the
              last write set (16-bit register addresses, 8-bit data, as the MIS4001 uses).

Results are raw register values (r0 as the kernel returns it), as signed 32-bit numbers:
a kernel error is -errno (-4095..-1); xm_common's ioctl can also return its own SDK codes
(0x80010001, sys_hal_sensor_clk_set's "invalid id"), which libc does NOT treat as errors.
"""
import struct

EPERM, ENOENT, EIO, ENXIO, EINVAL, ENOTTY, EREMOTEIO = 1, 2, 5, 6, 22, 25, 121


def s32(v):
    """a 32-bit register value as a signed number (0x80010001 -> -2147418111)"""
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v

I2C_RETRIES, I2C_TIMEOUT, I2C_SLAVE, I2C_TENBIT, I2C_FUNCS, I2C_SLAVE_FORCE = (
    0x0701, 0x0702, 0x0703, 0x0704, 0x0705, 0x0706)
SYS_CTRL = 0xC00C5915


def hexw(b):
    """bytes as hex, grouped in little-endian 32-bit words (ioctl structures)."""
    if not b:
        return "-"
    return ".".join(b[i:i + 4].hex() for i in range(0, len(b), 4))


O_NAMES = [(0x40, "O_CREAT"), (0x80, "O_EXCL"), (0x100, "O_NOCTTY"), (0x200, "O_TRUNC"),
           (0x400, "O_APPEND"), (0x800, "O_NONBLOCK"), (0x1000, "O_DSYNC"),
           (0x4000, "O_DIRECTORY"), (0x8000, "O_NOFOLLOW"), (0x20000, "O_LARGEFILE"),
           (0x80000, "O_CLOEXEC")]


def oflags(f):
    s = ["O_RDONLY", "O_WRONLY", "O_RDWR", "O_ACCMODE"][f & 3]
    rest = f & ~3
    for bit, name in O_NAMES:
        if rest & bit:
            s += "|" + name
            rest &= ~bit
    if rest:
        s += "|%#x" % rest
    return s


class Node:
    """A fake device node. An absent node is simply not created (open gives ENOENT)."""

    def ioctl(self, cmd, arg, data):
        return -ENOTTY, None

    def write(self, data):
        return -EINVAL

    def read(self, n):
        return -EINVAL, b""


class SysDev(Node):
    """/dev/sys: the module-control ioctl succeeds and leaves the structure as it is.
    fail_at=N makes the N-th call (1-based) return `ret` instead (fail_at=0: none fails):
    by default -EINVAL, or any other raw value (an SDK code, a positive number).
    readback=True: every successful call writes another `value` back into the structure
    (the SDK's wrapper copies it back to its caller; the next calls must not change)."""

    def __init__(self, fail_at=0, ret=-EINVAL, readback=False):
        self.fail_at = fail_at
        self.ret = s32(ret)
        self.readback = readback
        self.calls = []

    def ioctl(self, cmd, arg, data):
        if cmd != SYS_CTRL or len(data) != 12:
            return -ENOTTY, None
        self.calls.append(struct.unpack("<3I", data))
        if len(self.calls) == self.fail_at:
            return self.ret, None
        if self.readback:
            i, o, v = struct.unpack("<3I", data)
            return 0, struct.pack("<3I", i, o, v ^ 0xA5A5A5A5)
        return 0, data


class I2CDev(Node):
    """/dev/i2c-0 with one 16-bit-address / 8-bit-data device behind it."""

    def __init__(self, present=(0x30,), write_err=0, fail_first=0, regs=None, slave_err=0,
                 slave_ret=0):
        self.present = set(present)   # 7-bit addresses that answer
        self.write_err = write_err    # errno for every write (0 = writes succeed)
        self.fail_first = fail_first  # the first N writes fail with EREMOTEIO, then OK
        self.slave_err = slave_err    # errno for I2C_SLAVE / I2C_SLAVE_FORCE (0 = accepted)
        self.slave_ret = s32(slave_ret)  # raw result of an accepted I2C_SLAVE(_FORCE)
        self.slave = None
        self.ptr = 0
        self.regs = dict(regs or {})
        self.nwrites = 0

    def ioctl(self, cmd, arg, data):
        if cmd in (I2C_SLAVE, I2C_SLAVE_FORCE):
            if self.slave_err:
                return -self.slave_err, None
            if arg > 0x7F:
                return -EINVAL, None
            self.slave = arg
            return self.slave_ret, None
        if cmd in (I2C_TENBIT, I2C_RETRIES, I2C_TIMEOUT):
            return 0, None
        return -ENOTTY, None

    def write(self, data):
        self.nwrites += 1
        if self.write_err:
            return -self.write_err
        if self.nwrites <= self.fail_first:
            return -EREMOTEIO
        if self.slave not in self.present:
            return -EREMOTEIO            # no ACK from that address
        if len(data) >= 2:
            self.ptr = (data[0] << 8) | data[1]
            for i, b in enumerate(data[2:]):
                self.regs[(self.ptr + i) & 0xFFFF] = b
        return len(data)

    def read(self, n):
        if self.slave not in self.present:
            return -EREMOTEIO, b""
        out = bytes(self.regs.get((self.ptr + i) & 0xFFFF, 0) for i in range(n))
        return n, out


class Model:
    def __init__(self, nodes):
        self.nodes = nodes            # path -> factory() or None (node absent)

    def device(self, path):
        f = self.nodes.get(path)
        return f() if f else None

    def files(self):
        return [p for p, f in self.nodes.items() if f]


def make_model(name):
    """The named device model. Nodes not listed do not exist (open gives ENOENT)."""
    if name == "ok":            # clock/reset ioctls succeed; the sensor ACKs at 7-bit 0x30
        return Model({"/dev/sys": SysDev, "/dev/i2c-0": I2CDev})
    if name == "ok-0x60":       # the sensor ACKs at 7-bit 0x60 instead
        return Model({"/dev/sys": SysDev, "/dev/i2c-0": lambda: I2CDev(present=(0x60,))})
    if name == "nosys":         # no /dev/sys (xm_common not loaded)
        return Model({"/dev/i2c-0": I2CDev})
    if name.startswith("sysfail@"):   # the N-th module-control ioctl fails (EINVAL)
        n = int(name.split("@")[1])
        return Model({"/dev/sys": lambda: SysDev(fail_at=n), "/dev/i2c-0": I2CDev})
    if name.startswith("sysret@"):    # sysret@N=0xV: the N-th module-control ioctl returns V
        n, v = name[len("sysret@"):].split("=")
        n, v = int(n), int(v, 16)
        return Model({"/dev/sys": lambda: SysDev(fail_at=n, ret=v), "/dev/i2c-0": I2CDev})
    if name == "sysreadback":   # every module-control ioctl writes another value back
        return Model({"/dev/sys": lambda: SysDev(readback=True), "/dev/i2c-0": I2CDev})
    if name == "noi2c":         # no /dev/i2c-0
        return Model({"/dev/sys": SysDev})
    if name == "i2cslavefail":  # I2C_SLAVE_FORCE refused (EINVAL)
        return Model({"/dev/sys": SysDev, "/dev/i2c-0": lambda: I2CDev(slave_err=EINVAL)})
    if name.startswith("i2cret="):    # I2C_SLAVE_FORCE accepted, but returns the raw value V
        v = int(name[len("i2cret="):], 16)
        return Model({"/dev/sys": SysDev, "/dev/i2c-0": lambda: I2CDev(slave_ret=v)})
    if name == "i2cnak":        # nothing answers on the bus: every write NAKs
        return Model({"/dev/sys": SysDev, "/dev/i2c-0": lambda: I2CDev(present=())})
    if name == "i2cflaky":      # the first 2 writes NAK, then the sensor answers
        return Model({"/dev/sys": SysDev, "/dev/i2c-0": lambda: I2CDev(fail_first=2)})
    raise SystemExit("unknown model %r (known: %s)" % (name, ", ".join(MODELS)))


# The tool makes 5 module-control calls: sysfail@1..5 make each one fail in turn (-EINVAL).
# sysret@N=V: other raw results of call N, as the kernel can return them - xm_common's own SDK
# code 0x80010001 (before and after the reset sleep), a positive value, and both sides of
# libc's error range (-4095 is still "-1, errno 4095"; -4096 is a plain return value).
MODELS = ["ok", "ok-0x60", "nosys"] + ["sysfail@%d" % n for n in range(1, 6)] + [
    "sysret@1=0x80010001", "sysret@2=0x80010001", "sysret@5=0x80010001",
    "sysret@1=0x00000001", "sysret@4=0x00000001",
    "sysret@1=0xfffff001", "sysret@1=0xfffff000", "sysreadback",
    "noi2c", "i2cslavefail", "i2cret=0x00000001", "i2cret=0x80010001", "i2cnak", "i2cflaky"]
# every node any model can create (gdbsys.py refuses to run if one exists on the host; an
# open of any OTHER path that would reach a host device node is refused when it is made)
ALL_NODES = ["/dev/sys", "/dev/i2c-0"]
