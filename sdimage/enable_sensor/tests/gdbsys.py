#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Part of cctv-sd (sdimage/enable_sensor). Test tool only: it never ships on the camera.
"""Fake devices at the system-call level for an ARM Linux program run by qemu-arm-static.

The program runs UNMODIFIED (static musl or dynamic uClibc) under qemu-arm-static with
qemu's gdb stub on a UNIX socket. A breakpoint sits on every `svc #0` instruction the
program can execute: its own code and, for a dynamic program, the shared libraries
given with --lib (their load address is taken from a GOT slot once main() is reached).
At each stop the system call is

  1. recorded (number, arguments, the bytes it passes in: paths, ioctl structures,
     write data, sleep times),
  2. executed by qemu as usual (the harness continues to a temporary breakpoint right
     behind the svc: qemu's own -strace log therefore sees every call with its real
     number and arguments), and
  3. for a call on a fake device, its result (r0) and, for reads and _IOC_READ ioctls,
     its output buffer are replaced with the answer of the device model (fakedev.py).

The fake device nodes are regular files below the qemu -L prefix (PREFIX/dev/sys,
PREFIX/dev/i2c-0, ...): qemu opens them for real, so every byte written to a fake
device also lands in that file (an independent record of the I2C stream).

No real device is ever reached. qemu takes an absolute path from the -L prefix only if it
exists there and otherwise from the HOST, so (1) a fake node's path that exists on the host
makes the harness refuse to start, and (2) every open/openat is checked BEFORE qemu runs it:
if the host file it would open is a character or block device (other than /dev/null and
the like), the program is killed at that instruction (exit status 3, "refusing: ...").

Output: a canonical trace of every device access (one event per line, fds replaced by
device names, no addresses or times), so the traces of two different programs can be
compared byte for byte.

usage: gdbsys.py --prefix DIR --trace OUT [--model NAME] [--strace FILE]
                 [--start-at ADDR --lib FILE --anchor SYM@GOTADDR] [--env VAR=VAL]...
                 -- PROGRAM [ARGS...]
"""
import argparse
import os
import re
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakedev  # noqa: E402

OBJDUMP = os.environ.get("OBJDUMP", "arm-linux-gnueabihf-objdump")
READELF = os.environ.get("READELF", "arm-linux-gnueabihf-readelf")

# ARM EABI system call numbers used below
NR = dict(exit=1, read=3, write=4, open=5, close=6, lseek=19, ioctl=54, fcntl=55,
          dup=41, dup2=63, mmap2=192, readv=145, writev=146, nanosleep=162,
          pread64=180, pwrite64=181, fcntl64=221, exit_group=248, clock_nanosleep=265,
          openat=322, dup3=358, clock_nanosleep_time64=407, clone=120, llseek=140,
          set_tid_address=256, ARM_set_tls=0xF0005, brk=45, rt_sigprocmask=175,
          rt_sigaction=174, set_robust_list=338, ugetrlimit=191, mprotect=125, munmap=91)
NAME = {v: k for k, v in NR.items()}
AT_FDCWD = -100
# host device nodes a program under test may open for real (harmless). The vendor tool's
# uClibc start-up reads /dev/urandom, but before main(), where no breakpoint is set yet.
SAFE_HOST_DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom")


def s32(v):
    return v - (1 << 32) if v & 0x80000000 else v


class GdbError(Exception):
    pass


class HostDeviceRefused(Exception):
    pass


class Gdb:
    """Minimal GDB remote-protocol client (no-ack mode, hex memory packets)."""

    def __init__(self, path, timeout=20.0):
        deadline = time.time() + timeout
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(path)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                s.close()
                if time.time() > deadline:
                    raise GdbError("qemu gdb stub did not come up at " + path)
                time.sleep(0.02)
        self.s = s
        self.buf = b""
        self.ack = True
        if self.cmd("QStartNoAckMode") == "OK":
            self.ack = False

    def _recv(self):
        while True:
            m = re.search(rb"\$([^#]*)#[0-9a-fA-F]{2}", self.buf)
            if m:
                self.buf = self.buf[m.end():]
                if self.ack:
                    self.s.sendall(b"+")
                return m.group(1).decode("latin-1")
            chunk = self.s.recv(65536)
            if not chunk:
                raise GdbError("gdb stub closed the connection")
            self.buf += chunk

    def cmd(self, pkt):
        data = pkt.encode("latin-1")
        frame = b"$" + data + b"#" + ("%02x" % (sum(data) & 0xFF)).encode()
        self.s.sendall(frame)
        return self._recv()

    def regs(self):
        """r0..r15 and cpsr. qemu sends r0-r15, (old versions: 8 empty FPA regs + fps), cpsr."""
        h = self.cmd("g")
        if h.startswith("E"):
            raise GdbError("g: " + h)
        raw = bytes.fromhex(h)
        r = list(struct.unpack_from("<16I", raw, 0))
        if len(raw) >= 168:      # legacy layout with FPA registers
            cpsr = struct.unpack_from("<I", raw, 164)[0]
        elif len(raw) >= 68:
            cpsr = struct.unpack_from("<I", raw, 64)[0]
        else:
            raise GdbError("short g reply (%d bytes)" % len(raw))
        return r, cpsr

    def set_reg(self, n, v):
        rep = self.cmd("P%x=%s" % (n, struct.pack("<I", v & 0xFFFFFFFF).hex()))
        if rep != "OK":
            raise GdbError("P%x: %s" % (n, rep))

    def read(self, addr, n):
        out = b""
        while n > 0:
            k = min(n, 1024)
            rep = self.cmd("m%x,%x" % (addr, k))
            if rep.startswith("E") or len(rep) != 2 * k:
                raise GdbError("m%x,%x: %s" % (addr, k, rep[:20]))
            out += bytes.fromhex(rep)
            addr += k
            n -= k
        return out

    def write(self, addr, data):
        for i in range(0, len(data), 1024):
            part = data[i:i + 1024]
            rep = self.cmd("M%x,%x:%s" % (addr + i, len(part), part.hex()))
            if rep != "OK":
                raise GdbError("M%x: %s" % (addr + i, rep))

    def cstr(self, addr, limit=4096):
        out = b""
        while len(out) < limit:
            chunk = self.read(addr + len(out), 64)
            z = chunk.find(b"\0")
            if z >= 0:
                return (out + chunk[:z]).decode("latin-1")
            out += chunk
        return out.decode("latin-1")

    def bp(self, addr, kind, on=True):
        rep = self.cmd("%s0,%x,%x" % ("Z" if on else "z", addr, kind))
        if rep != "OK":
            raise GdbError("Z0/z0 %x: %s" % (addr, rep))


def svc_sites(path):
    """(offset, size) of every `svc #0` in the executable sections of an ARM ELF file."""
    out = subprocess.run([OBJDUMP, "-d", path], check=True, capture_output=True,
                         text=True).stdout
    sites = []
    for m in re.finditer(r"^\s*([0-9a-f]+):\s+([0-9a-f]+)(?: ([0-9a-f]+))?\s+svc\s+(0x0+|0)\s*$",
                         out, re.M):
        addr = int(m.group(1), 16)
        op = m.group(2) + (m.group(3) or "")
        if op in ("ef000000",):
            sites.append((addr, 4))
        elif op in ("df00",):
            sites.append((addr, 2))
    return sites


def sym_value(path, name):
    out = subprocess.run([READELF, "-sW", path], check=True, capture_output=True,
                         text=True).stdout
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 8 and f[7] == name and f[3] == "FUNC":
            return int(f[1], 16)
    raise SystemExit("symbol %s not found in %s" % (name, path))


IOC_DIR = {0: "-", 1: "W", 2: "R", 3: "RW"}


class Tracer:
    def __init__(self, args):
        self.a = args
        self.model = fakedev.make_model(args.model)
        self.fds = {}            # guest fd -> (label, device)
        self.events = []         # canonical trace lines
        self.verbose = []        # every system call, with raw values
        self.counts = {}
        self.sites = {}          # address -> kind
        self.exit_status = None
        self.text = {1: b"", 2: b""}     # what the program wrote to stdout / stderr
        self.pid = None                  # the qemu process (= the guest: same cwd and fds)

    # --- events -------------------------------------------------------------------
    def ev(self, line):
        self.events.append(line)

    def dev_of(self, fd):
        return self.fds.get(fd)

    # --- no real device -------------------------------------------------------------
    def host_path(self, path, dirfd):
        """The host file the kernel will open for this guest path. qemu's rule (util/path.c):
        an absolute path that exists below the -L prefix (access(F_OK), links followed) is
        taken from there, any other absolute path from the host. A relative path is resolved
        against the guest's cwd or dirfd, which are qemu's own."""
        if path.startswith("/"):
            if self.a.prefix:
                p = os.path.join(self.a.prefix, path.lstrip("/"))
                if os.path.exists(p):
                    return p
            return path
        if dirfd == AT_FDCWD:
            return os.path.join("/proc/%d/cwd" % self.pid, path)
        return os.path.join("/proc/%d/fd/%d" % (self.pid, dirfd), path)

    def refuse_host_device(self, path, dirfd):
        t = self.host_path(path, dirfd)
        try:
            st = os.stat(t)
        except OSError:
            return          # nothing there: the open fails without touching anything
        if stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode):
            real = os.path.realpath(t)
            if real not in SAFE_HOST_DEVICES:
                raise HostDeviceRefused("refusing: the program opens %r, which is the host device "
                                        "%s (the call was not executed)" % (path, real))

    # --- system call handling -------------------------------------------------------
    def syscall(self, g, r, pc, kind):
        nr = r[7]
        a = r[0:6]
        name = NAME.get(nr, "nr%d" % nr)
        pre = None
        if nr in (NR["open"], NR["openat"]):
            if nr == NR["open"]:
                p_addr, flags, mode, how = a[0], a[1], a[2], "open"
            else:
                p_addr, flags, mode = a[1], a[2], a[3]
                how = "openat(dirfd=%s)" % ("AT_FDCWD" if s32(a[0]) == AT_FDCWD else s32(a[0]))
            pre = (g.cstr(p_addr), flags, mode, how)
            # still stopped AT the svc: the open has not run yet
            self.refuse_host_device(pre[0], AT_FDCWD if nr == NR["open"] else s32(a[0]))
        elif nr == NR["ioctl"] and self.dev_of(a[0]):
            cmd = a[1]
            size = (cmd >> 16) & 0x3FFF
            d = (cmd >> 30) & 3
            data = g.read(a[2], size) if (d and size) else b""
            pre = (cmd, d, size, data)
        elif nr == NR["write"]:
            pre = g.read(a[1], a[2]) if a[2] else b""
        elif nr in (NR["nanosleep"], NR["clock_nanosleep"], NR["clock_nanosleep_time64"]):
            if nr == NR["nanosleep"]:
                sec, nsec = struct.unpack("<iI", g.read(a[0], 8))
                how = "nanosleep(rem=%s)" % ("NULL" if a[1] == 0 else "ptr")
            elif nr == NR["clock_nanosleep"]:
                sec, nsec = struct.unpack("<iI", g.read(a[2], 8))
                how = "clock_nanosleep(clock=%d,flags=%d,rem=%s)" % (
                    a[0], a[1], "NULL" if a[3] == 0 else "ptr")
            else:
                sec, nsec = struct.unpack("<qQ", g.read(a[2], 16))
                how = "clock_nanosleep_time64(clock=%d,flags=%d,rem=%s)" % (
                    a[0], a[1], "NULL" if a[3] == 0 else "ptr")
            pre = (sec, nsec, how)
        elif nr in (NR["exit"], NR["exit_group"]):
            self.exit_status = a[0] & 0xFF

        # execute it (qemu does the real call: its -strace log sees it). qemu's single step
        # over an svc also runs the next instruction, so stop on a temporary breakpoint
        # right behind the svc instead (before the libc wrapper looks at r0).
        g.bp(pc, kind, False)
        nxt = pc + kind
        tmp_bp = nxt not in self.sites
        if tmp_bp:
            g.bp(nxt, kind, True)
        rep = g.cmd("c")
        if rep[:1] in ("W", "X"):
            self.verbose.append("%s(%s) -> process ended (%s)" % (
                name, ",".join("%#x" % v for v in a[:3]), rep))
            return rep
        if tmp_bp:
            g.bp(nxt, kind, False)
        g.bp(pc, kind, True)
        r2, _ = g.regs()
        if r2[15] != nxt:
            raise GdbError("svc at %#x: stopped at %#x, not behind it" % (pc, r2[15]))
        ret = s32(r2[0])
        new = None   # replacement result

        if nr in (NR["open"], NR["openat"]):
            path, flags, mode, how = pre
            what = "%s %s flags=%s mode=%o" % (how, path, fakedev.oflags(flags), mode)
            dev = self.model.device(path)
            if dev is not None:
                if ret < 0:
                    raise GdbError("fake node %s missing below the prefix (%d)" % (path, ret))
                n = self.counts[path] = self.counts.get(path, 0) + 1
                label = "%s#%d" % (path, n)
                self.fds[ret] = (label, dev)
                self.ev("%s = %s" % (what, label))
            elif path.startswith("/dev/") or path.startswith("/proc/") or path.startswith("/sys/"):
                # absent fake nodes give ENOENT here; a real host node is refused up front
                self.ev("%s = %s" % (what, ret if ret < 0 else "fd(real)"))
        elif nr == NR["close"] and self.dev_of(a[0]):
            label, dev = self.fds.pop(a[0])
            self.ev("close %s = 0" % label)
        elif nr == NR["ioctl"] and self.dev_of(a[0]):
            label, dev = self.dev_of(a[0])
            cmd, d, size, data = pre
            res, out = dev.ioctl(cmd, a[2], data)
            new = res
            if out is not None:
                if d & 2:
                    g.write(a[2], out[:size])
            desc = "ioctl %s cmd=%#010x(%s,'%s',%#x,%d)" % (
                label, cmd, IOC_DIR[d], chr((cmd >> 8) & 0xFF) if 32 < (cmd >> 8) & 0xFF < 127
                else "\\x%02x" % ((cmd >> 8) & 0xFF), cmd & 0xFF, size)
            if d and size:
                desc += " in=" + fakedev.hexw(data)
            else:
                desc += " arg=%#x" % a[2]
            desc += " = %d" % res
            if out is not None and d & 2:
                desc += " out=" + fakedev.hexw(out[:size])
            self.ev(desc)
        elif nr == NR["write"]:
            if self.dev_of(a[0]):
                label, dev = self.dev_of(a[0])
                res = dev.write(pre)
                new = res
                self.ev("write %s len=%d data=%s = %d" % (label, len(pre), pre.hex(), res))
            elif a[0] in (1, 2) and ret > 0:
                self.text[a[0]] += pre[:ret]
        elif nr == NR["read"] and self.dev_of(a[0]):
            label, dev = self.dev_of(a[0])
            res, data = dev.read(a[2])
            new = res
            if data:
                g.write(a[1], data)
            self.ev("read %s len=%d = %d data=%s" % (label, a[2], res, (data or b"").hex()))
        elif nr in (NR["nanosleep"], NR["clock_nanosleep"], NR["clock_nanosleep_time64"]):
            sec, nsec, how = pre
            self.ev("sleep %s %d.%09d s = %d" % (how, sec, nsec, ret))
        elif nr in (NR["mmap2"],) and self.dev_of(a[4]):
            raise GdbError("mmap of a fake device: not modelled")
        elif nr in (NR["readv"], NR["writev"], NR["pread64"], NR["pwrite64"], NR["lseek"],
                    NR["llseek"], NR["fcntl"], NR["fcntl64"], NR["dup"], NR["dup2"],
                    NR["dup3"]) and self.dev_of(a[0]):
            raise GdbError("%s on a fake device: not modelled" % name)
        elif nr == NR["clone"]:
            self.ev("clone (thread or process) = %d" % ret)

        if new is not None and new != ret:
            g.set_reg(0, new)
        self.verbose.append("%s(%s) = %d%s" % (name, ",".join("%#x" % v for v in a[:4]), ret,
                                               "" if new is None or new == ret else
                                               " -> model %d" % new))
        return None

    # --- run ------------------------------------------------------------------------------
    def make_nodes(self):
        """Fresh, empty regular files for the model's device nodes below the prefix. A node
        path that exists on the HOST is refused: qemu falls back to host paths that are
        missing below the prefix, and a test must never reach a real device."""
        if not self.a.prefix:
            raise SystemExit("--prefix is required (the fake device nodes live there)")
        for path in fakedev.ALL_NODES:
            if os.path.lexists(path):
                raise SystemExit("refusing to run: %s exists on this host" % path)
            p = os.path.join(self.a.prefix, path.lstrip("/"))
            if os.path.lexists(p):
                os.unlink(p)
        for path in self.model.files():
            p = os.path.join(self.a.prefix, path.lstrip("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").close()

    def node_summary(self):
        import hashlib
        for path in self.model.files():
            with open(os.path.join(self.a.prefix, path.lstrip("/")), "rb") as f:
                data = f.read()
            self.ev("node %s holds %d bytes sha256=%s" % (path, len(data),
                                                           hashlib.sha256(data).hexdigest()))

    def run(self):
        a = self.a
        self.make_nodes()
        # the gdb stub's UNIX socket lives next to the prefix (inside the test's work dir)
        tmp = tempfile.mkdtemp(prefix="gdbsys-", dir=os.path.dirname(os.path.abspath(a.prefix)))
        sock = os.path.join(tmp, "gdb.sock")
        cmd = [a.qemu, "-g", sock]
        if a.prefix:
            cmd += ["-L", a.prefix]
        if a.strace:
            cmd += ["-strace"]
        for e in a.env:
            cmd += ["-E", e]
        cmd += a.prog
        errf = open(a.strace, "w") if a.strace else open(os.devnull, "w")
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errf)
        self.pid = p.pid
        try:
            g = Gdb(sock)
            rep = g.cmd("?")
            main_sites = svc_sites(a.prog[0])
            if a.start_at is not None:
                g.bp(a.start_at, 4, True)
            else:
                self.add_sites(g, main_sites, 0)
            while True:
                rep = g.cmd("c")
                if rep[:1] in ("W", "X"):
                    break
                if not rep.startswith(("T05", "S05")):
                    raise GdbError("unexpected stop: " + rep)
                r, cpsr = g.regs()
                pc = r[15]
                if a.start_at is not None and pc == a.start_at and pc not in self.sites:
                    g.bp(a.start_at, 4, False)
                    self.add_sites(g, main_sites, 0)
                    for lib, anchor in zip(a.lib, a.anchor):
                        sym, got = anchor.split("@")
                        addr = struct.unpack("<I", g.read(int(got, 0), 4))[0]
                        base = addr - sym_value(lib, sym)
                        if g.read(base, 4) != b"\x7fELF":
                            raise GdbError("no ELF header at computed base %#x of %s" % (base, lib))
                        self.verbose.append("lib %s at %#x" % (lib, base))
                        self.add_sites(g, svc_sites(lib), base)
                    a.start_at = None
                    continue
                kind = self.sites.get(pc)
                if kind is None:
                    raise GdbError("stop at %#x is not a breakpoint of ours (%s)" % (pc, rep))
                try:
                    end = self.syscall(g, r, pc, kind)
                except HostDeviceRefused:
                    p.kill()             # the guest is stopped at the svc: the call never runs
                    raise
                if end:
                    rep = end
                    break
            if rep[:1] == "W":
                status = int(rep[1:3], 16)
                self.ev("exit %d" % status)
            else:
                self.ev("killed by signal %d" % int(rep[1:3], 16))
            self.node_summary()
        finally:
            try:
                out, _ = p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                out, _ = p.communicate()
            errf.close()
            try:
                os.unlink(sock)
            except OSError:
                pass
            os.rmdir(tmp)
        self.stdout_real = out
        return self

    def add_sites(self, g, sites, base):
        for off, kind in sites:
            addr = base + off
            if addr not in self.sites:
                g.bp(addr, kind, True)
                self.sites[addr] = kind


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--qemu", default="qemu-arm-static")
    ap.add_argument("--prefix", help="qemu -L prefix (guest libraries and fake /dev files)")
    ap.add_argument("--model", default="ok", help="device model: " + ", ".join(fakedev.MODELS))
    ap.add_argument("--trace", required=True, help="canonical device trace output file")
    ap.add_argument("--verbose-log", help="every system call with raw values")
    ap.add_argument("--strace", help="qemu -strace log output file")
    ap.add_argument("--start-at", type=lambda x: int(x, 0),
                    help="dynamic program: set the svc breakpoints when this address (main) runs")
    ap.add_argument("--lib", action="append", default=[], help="shared library to cover")
    ap.add_argument("--anchor", action="append", default=[],
                    help="SYMBOL@GOTADDR per --lib: GOT slot that holds SYMBOL (needs LD_BIND_NOW)")
    ap.add_argument("--env", action="append", default=[], help="guest environment VAR=VALUE")
    ap.add_argument("prog", nargs="+")
    a = ap.parse_args()
    if len(a.lib) != len(a.anchor):
        ap.error("one --anchor per --lib")
    try:
        t = Tracer(a).run()
    except HostDeviceRefused as e:
        print(e, file=sys.stderr)
        sys.exit(3)
    if t.stdout_real != t.text[1]:     # qemu's pipe must agree with the intercepted writes
        raise SystemExit("stdout mismatch: pipe %r, write() calls %r" % (t.stdout_real, t.text[1]))
    with open(a.trace, "w") as f:
        for line in t.events:
            f.write(line + "\n")
        for fd, name in ((1, "stdout"), (2, "stderr")):
            for line in t.text[fd].decode("latin-1").splitlines(keepends=True):
                f.write("%s %s\n" % (name, line.encode("unicode_escape").decode()))
    if a.verbose_log:
        with open(a.verbose_log, "w") as f:
            f.write("\n".join(t.verbose) + "\n")
    print("%s [%s]: %d device events, %d system calls" % (
        os.path.basename(a.prog[0]), a.model, len(t.events), len(t.verbose)))


if __name__ == "__main__":
    main()
