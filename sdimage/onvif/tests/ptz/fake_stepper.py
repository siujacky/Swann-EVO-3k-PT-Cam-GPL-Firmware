#!/usr/bin/env python3
"""fake_stepper.py - a stand-in for the camera's motor.ko in the onvifd tests.

A FUSE file system written in plain Python (standard library; ctypes only for mount(2), no
libfuse) whose files stepper0 (tilt) and stepper1 (pan) behave like /dev/stepper0 and
/dev/stepper1 of motor.ko, as decoded from its disassembly (stepper_write, stepper_read,
unified_kthread_fn; see sdimage/onvif/ptz/INTEGRATION.md "Evidence"):

  write "0 n[,us]" / "2 n[,us]"  relative move of n steps, target clamped to the limits; a period
                                  us (at least 500) given with it stays for later moves. '0' and
                                  '2' are the same: the module's busy test for '0' looks at the
                                  command byte == 0, so it never fires
  write "1 p[,us]"               absolute move (clamped); -EBUSY while the motor moves
  write "3"                      stop (remaining steps := 0)
  write "4"                      position := 0 (also while moving: the move goes on from there)
  write "5 t"                    limits [-t/2, t/2]; "5 0" = none (INT_MIN..INT_MAX);
                                 -EINVAL for t < 0 or a position outside the new limits
  write "6 1" / "6 0"            IR on / off (the stepping thread spends 400 ms on it)
  anything else, > 63 bytes      -EINVAL
  read                           "pos: %ld, status: moving|idle, limits: [%ld, %ld]\\n" = min, max
  every read and write first sleeps 10 ms (msleep(10) in the module)
  one stepping thread for both motors: a motor's move runs to its end before the other one
  steps (dev 0 first, then dev 1), one step per period (usleep_range(d, d + 100)).

Physics (not in the module; for the tests): each axis has mechanical end stops. A step beyond
one does not move the axis (it grinds there: counted), but the module counts it, as an
open-loop stepper does.

Test hooks: speed (time scale), stall (a motor that never finishes), inject (another writer -
"the vendor app" - sends a command once the axis has made N steps), on_write (called after each
write), swallow (a command answered OK that does nothing), and a log of everything (writes, the
stepping thread, and the time of every read).
"""
import ctypes
import errno
import os
import struct
import threading
import time

INT_MIN, INT_MAX = -2 ** 31, 2 ** 31 - 1
STEP_OVERHEAD_US = 60          # usleep_range(d, d + 100) plus 4 GPIO writes and 2 mutex pairs


class Axis:
    def __init__(self, idx, name, mech_range, phys):
        self.idx, self.name = idx, name
        self.pos, self.remaining, self.delay = 0, 0, 1200     # module init: pos 0, 1200 us, no limits
        self.min, self.max = INT_MIN, INT_MAX
        self.stop_lo, self.stop_hi = -(mech_range // 2), mech_range - mech_range // 2
        self.phys = phys                                       # physical position (0 = mechanical middle)
        self.grind_lo = self.grind_hi = 0                      # steps lost against the end stops
        self.steps = 0                                         # steps made in total
        self.stall = False
        self.coils_on = False


class Motor:
    """motor.ko model. All times are real time divided by `speed`."""

    def __init__(self, speed=1.0, io_sleep=0.010, tilt=(896, 0), pan=(4096, 0)):
        self.speed, self.io_sleep = float(speed), io_sleep
        self.cv = threading.Condition()
        self.axes = [Axis(0, "tilt", *tilt), Axis(1, "pan", *pan)]
        self.ir_req = 0
        self.ir = None
        self.log = []                 # (t, who, dev, text, result)
        self.reads = []               # (t, dev): every read of a stepper file
        self.on_write = None          # test hook: f(dev, text) after each write (FUSE thread: must not block)
        self.swallow = []             # test hook: [(dev, text)] answered OK but not done (once each)
        self.injections = []          # [axis, after_steps, cmd]
        self.quit = False
        self.t0 = time.monotonic()
        self.thread = threading.Thread(target=self._kthread, daemon=True)
        self.thread.start()

    # ------------------------------------------------------------ file interface
    def write(self, dev, data, who="onvifd"):
        if len(data) > 63:
            return -errno.EINVAL
        time.sleep(self.io_sleep)
        text = data.split(b"\0")[0].decode("latin-1")
        with self.cv:
            if (dev, text) in self.swallow:                 # (a command that does not take)
                self.swallow.remove((dev, text))
                rc = 0
            else:
                rc = self._command(dev, text)
            self.log.append((time.monotonic() - self.t0, who, dev, text, rc))
            self.cv.notify_all()
        hook = self.on_write
        if hook:
            hook(dev, text)
        return len(data) if rc == 0 else rc

    def read(self, dev):
        time.sleep(self.io_sleep)
        with self.cv:
            a = self.axes[dev]
            self.reads.append((time.monotonic() - self.t0, dev))
            return ("pos: %d, status: %s, limits: [%d, %d]\n" % (a.pos, "moving" if a.remaining else "idle",
                                                                a.min, a.max)).encode()

    # ------------------------------------------------------------ stepper_write
    @staticmethod
    def _scan(s, two):
        """the module's sscanf(args, "%ld,%u") (two) or ("%ld"): the numbers converted, in order"""
        out, i = [], 0
        for k in range(2 if two else 1):
            if k == 1:                                   # the literal ',' must come next
                if i >= len(s) or s[i] != ",":
                    break
                i += 1
            while i < len(s) and s[i] in " \t\n":
                i += 1
            j = i + (1 if i < len(s) and s[i] in "+-" else 0)
            e = j
            while e < len(s) and s[e].isdigit():
                e += 1
            if e == j:
                break
            out.append(int(s[i:e]))
            i = e
        return out

    def _command(self, dev, text):
        sp = text.find(" ")
        code, args = (text[:sp], text[sp + 1:]) if sp >= 0 else (text, "")
        a = self.axes[dev]
        c = code[:1]
        if c in ("0", "2", "1"):
            v = self._scan(args, True)
            if not v:
                return -errno.EINVAL
            if c == "1":
                tgt = min(max(v[0], a.min), a.max)
                if a.remaining:
                    return -errno.EBUSY
                a.remaining = tgt - a.pos
            else:
                tgt = a.pos + v[0]
                steps = v[0]
                if a.max < tgt:
                    steps = a.max - a.pos
                elif a.min > tgt:
                    steps = a.min - a.pos
                a.remaining = steps
            if len(v) == 2:
                us = v[1] & 0xFFFFFFFF
                a.delay = max(us, 500)
            return 0
        if c == "3":
            a.remaining = 0
            return 0
        if c == "4":
            a.pos = 0
            return 0
        if c == "5":
            v = self._scan(args, False)
            if len(v) != 1 or v[0] < 0:
                return -errno.EINVAL
            if v[0] == 0:
                a.min, a.max = INT_MIN, INT_MAX
                return 0
            half = v[0] // 2
            if a.pos > half or a.pos < -half:
                return -errno.EINVAL
            a.min, a.max = -half, half
            return 0
        if c == "6":
            v = self._scan(args, False)
            if len(v) != 1 or v[0] not in (0, 1):
                return -errno.EINVAL
            self.ir_req = 1 if v[0] == 1 else 2
            return 0
        return -errno.EINVAL

    # ------------------------------------------------------------ unified_kthread_fn
    def _kthread(self):
        while True:
            with self.cv:
                while not self.quit and not self.ir_req and not any(x.remaining for x in self.axes):
                    self.cv.wait(0.05)
                if self.quit:
                    return
                ir, self.ir_req = self.ir_req, 0
            if ir:
                time.sleep(0.4 / self.speed)                 # IR-cut pulse + IR LED: 4 x msleep(100)
                with self.cv:
                    self.ir = ir == 1
                    self.log.append((time.monotonic() - self.t0, "kthread", 0, "ir %s" % ("on" if ir == 1 else "off"), 0))
            for a in self.axes:                              # dev 0, then dev 1
                self._run(a)

    def _run(self, a):
        moved = False
        base, done, per = time.monotonic(), 0, None
        while True:
            with self.cv:
                if self.quit or a.remaining == 0:
                    break
                if not moved:
                    moved = True
                    a.coils_on = True
                    self.log.append((time.monotonic() - self.t0, "kthread", a.idx, "start %+d from %d" % (a.remaining, a.pos), 0))
                p = (a.delay + STEP_OVERHEAD_US) / 1e6 / self.speed
                if p != per:
                    base, done, per = time.monotonic(), 0, p
                due = int((time.monotonic() - base) / per) - done
                while due > 0 and a.remaining and not a.stall:
                    d = 1 if a.remaining > 0 else -1
                    a.pos += d
                    a.remaining -= d
                    a.steps += 1
                    if d > 0:
                        if a.phys < a.stop_hi:
                            a.phys += 1
                        else:
                            a.grind_hi += 1
                    else:
                        if a.phys > a.stop_lo:
                            a.phys -= 1
                        else:
                            a.grind_lo += 1
                    due -= 1
                    done += 1
                    for inj in list(self.injections):
                        if inj[0] == a.idx and a.steps >= inj[1]:
                            self.injections.remove(inj)
                            rc = self._command(inj[0], inj[2])
                            self.log.append((time.monotonic() - self.t0, "app", inj[0], inj[2], rc))
                if a.stall:
                    base, done = time.monotonic(), 0
            time.sleep(0.0005)
        if moved:
            with self.cv:
                a.coils_on = False                           # stepper_power_off
                self.log.append((time.monotonic() - self.t0, "kthread", a.idx, "end at %d (phys %d)" % (a.pos, a.phys), 0))

    # ------------------------------------------------------------ test helpers
    def inject(self, axis, after_steps, cmd):
        """another writer (the vendor app's tracking) sends cmd once `axis` has made after_steps steps"""
        with self.cv:
            self.injections.append([axis, self.axes[axis].steps + after_steps, cmd])

    def commands(self, who="onvifd"):
        with self.cv:
            return [(t, dev, text, rc) for (t, w, dev, text, rc) in self.log if w == who]

    def events(self):
        with self.cv:
            return list(self.log)

    def read_count(self, dev, t0, t1):
        """reads of stepper<dev> between t0 and t1 (fake's clock)"""
        with self.cv:
            return sum(1 for (t, d) in self.reads if d == dev and t0 <= t < t1)

    def idle(self):
        with self.cv:
            return not any(x.remaining for x in self.axes)

    def stop(self):
        with self.cv:
            self.quit = True
            self.cv.notify_all()
        self.thread.join(2)


# ====================================================================== FUSE
FUSE_LOOKUP, FUSE_FORGET, FUSE_GETATTR, FUSE_SETATTR = 1, 2, 3, 4
FUSE_OPEN, FUSE_READ, FUSE_WRITE, FUSE_STATFS, FUSE_RELEASE = 14, 15, 16, 17, 18
FUSE_FSYNC, FUSE_FLUSH, FUSE_INIT, FUSE_OPENDIR, FUSE_READDIR, FUSE_RELEASEDIR = 20, 25, 26, 27, 28, 29
FUSE_ACCESS, FUSE_INTERRUPT, FUSE_DESTROY, FUSE_BATCH_FORGET = 34, 36, 38, 42
FOPEN_DIRECT_IO = 1                        # every read()/write() reaches us, no page cache
IN_HDR = struct.Struct("<IIQQIIII")       # len opcode unique nodeid uid gid pid padding (40)
OUT_HDR = struct.Struct("<IiQ")           # len error unique (16)
ATTR = struct.Struct("<QQQQQQIIIIIIIIII")  # struct fuse_attr (88)
NAMES = {b"stepper0": 2, b"stepper1": 3}


class FuseServer:
    """mounts a FUSE file system with stepper0 / stepper1 at `mountpoint`; `self.motor` serves
    them (swap it to start a test with a fresh motor)"""

    def __init__(self, mountpoint, motor):
        self.motor = motor
        self.mountpoint = mountpoint
        self.fd = os.open("/dev/fuse", os.O_RDWR)
        self.fh = 0
        self.open = {}
        self.uid, self.gid = os.getuid(), os.getgid()
        libc = ctypes.CDLL(None, use_errno=True)
        self.libc = libc
        opts = "fd=%d,rootmode=40000,user_id=%d,group_id=%d" % (self.fd, self.uid, self.gid)
        if libc.mount(b"fakestepper", mountpoint.encode(), b"fuse", 2 | 4, opts.encode()) != 0:  # nosuid nodev
            e = ctypes.get_errno()
            raise OSError(e, "mount fuse on %s: %s" % (mountpoint, os.strerror(e)))
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def close(self):
        self.libc.umount2(self.mountpoint.encode(), 2)              # MNT_DETACH
        self.thread.join(2)

    def _reply(self, unique, data=b"", err=0):
        try:
            os.write(self.fd, OUT_HDR.pack(OUT_HDR.size + len(data), -err, unique) + data)
        except OSError:
            pass                                                     # interrupted request

    def _attr(self, ino):
        t = int(time.time())
        mode, nlink, size = (0o040755, 2, 0) if ino == 1 else (0o100666, 1, 4096)
        return ATTR.pack(ino, size, 0, t, t, t, 0, 0, 0, mode, nlink, self.uid, self.gid, 0, 4096, 0)

    def _loop(self):
        while True:
            try:
                req = os.read(self.fd, 1 << 17)
            except OSError as e:
                if e.errno in (errno.EINTR, errno.ENOENT, errno.EAGAIN):
                    continue
                return                                               # ENODEV: unmounted
            if len(req) < IN_HDR.size:
                continue
            _, op, unique, node = IN_HDR.unpack_from(req)[:4]
            body = req[IN_HDR.size:]
            try:
                self._handle(op, unique, node, body)
            except Exception as e:                                   # never wedge the client
                print("fake_stepper: op %d failed: %r" % (op, e), flush=True)
                self._reply(unique, err=errno.EIO)

    def _handle(self, op, unique, node, body):
        if op == FUSE_INIT:
            max_ra = struct.unpack_from("<III", body)[2]
            self._reply(unique, struct.pack("<IIIIHHIIHHI", 7, 31, max_ra, 0, 16, 12, 4096, 1, 32, 0, 0) + b"\0" * 28)
        elif op == FUSE_LOOKUP:
            ino = NAMES.get(body.split(b"\0")[0]) if node == 1 else None
            if not ino:
                self._reply(unique, err=errno.ENOENT)
            else:
                self._reply(unique, struct.pack("<QQQQII", ino, 0, 1, 1, 0, 0) + self._attr(ino))
        elif op in (FUSE_GETATTR, FUSE_SETATTR):
            self._reply(unique, struct.pack("<QII", 1, 0, 0) + self._attr(node))
        elif op in (FUSE_OPEN, FUSE_OPENDIR):
            self.fh += 1
            self.open[self.fh] = node
            self._reply(unique, struct.pack("<QII", self.fh, FOPEN_DIRECT_IO if op == FUSE_OPEN else 0, 0))
        elif op == FUSE_READ:
            fh, off, size = struct.unpack_from("<QQI", body)
            dev = self.open.get(fh, node) - 2
            data = self.motor.read(dev) if dev in (0, 1) else b""
            self._reply(unique, data[off:off + size])
        elif op == FUSE_WRITE:
            fh, off, size = struct.unpack_from("<QQI", body)
            dev = self.open.get(fh, node) - 2
            if dev not in (0, 1):
                self._reply(unique, err=errno.EINVAL)
                return
            rc = self.motor.write(dev, body[40:40 + size])
            if rc < 0:
                self._reply(unique, err=-rc)
            else:
                self._reply(unique, struct.pack("<II", size, 0))
        elif op == FUSE_READDIR:
            off = struct.unpack_from("<QQI", body)[1]
            out = b""
            for i, (name, ino, typ) in enumerate(((b".", 1, 4), (b"..", 1, 4), (b"stepper0", 2, 8), (b"stepper1", 3, 8))):
                if i < off:
                    continue
                ent = struct.pack("<QQII", ino, i + 1, len(name), typ) + name
                out += ent + b"\0" * (-len(ent) % 8)
            self._reply(unique, out)
        elif op in (FUSE_RELEASE, FUSE_RELEASEDIR):
            self.open.pop(struct.unpack_from("<Q", body)[0], None)
            self._reply(unique)
        elif op in (FUSE_FLUSH, FUSE_FSYNC, FUSE_ACCESS):
            self._reply(unique)
        elif op == FUSE_STATFS:
            self._reply(unique, struct.pack("<QQQQQIIII", 0, 0, 0, 0, 0, 4096, 255, 4096, 0) + b"\0" * 24)
        elif op in (FUSE_FORGET, FUSE_BATCH_FORGET, FUSE_INTERRUPT):
            pass                                                     # no reply
        elif op == FUSE_DESTROY:
            self._reply(unique)
        else:
            self._reply(unique, err=errno.ENOSYS)
