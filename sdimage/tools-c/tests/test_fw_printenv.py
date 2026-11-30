#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""test_fw_printenv.py - our fw_printenv against the stock one (U-Boot 2020.01), side by side.

usage: test_fw_printenv.py ROOT [--native BIN NATIVE_DIR] [--private-env FILE] [-k GROUP,...]

ROOT is a chroot directory made by test_fw_printenv.sh: the stock uClibc in /lib, the stock
/bin/fw_printenv.stock, ours as /bin/fw_printenv.cctv (ARM), the stock /etc/fw_env.config
(/dev/mtd1 0x0 0x10000 0x10000), /dev/mtd1 as a regular file (the environment under test),
/var/lock, /usr/libexec/qemu-arm-static, and /dev/null, /dev/zero bound to the real character
devices. Run as root of a user + mount namespace (for chroot and the bind mounts).
Both binaries are started the way the camera's callers start them: argv[0] "fw_printenv",
PATH=/bin:/sbin:/usr/bin:/usr/sbin, no other environment variables.

--native BIN NATIVE_DIR: also run a native (ASan/UBSan/LSan) build of ours, in every case: its
config file is NATIVE_DIR/fw_env.config (the chroot's, with /dev/mtd1 -> NATIVE_DIR/mtd1), and
its output is compared with those two paths mapped back to /etc/fw_env.config and /dev/mtd1.
--private-env FILE: the camera's real 64 KiB environment (from the flash dump; never printed:
only counts, form numbers and sizes appear in the output).

Groups: smoke forms options errors documented buffering readonly private (default: all that
apply).
"exact" means: same exit status, same stdout bytes, same stderr bytes, and the same bytes when
both streams go into one pipe.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True          # no __pycache__ in the source tree
spec = importlib.util.spec_from_file_location("mkenv", os.path.join(HERE, "mkenv.py"))
mkenv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mkenv)

ROOT = NATIVE = NATIVE_DIR = None
ENV = {"PATH": "/bin:/sbin:/usr/bin:/usr/sbin"}
STOCK_CONFIG = None
failures = []
counts = {"exact": 0, "documented": 0}


def check(cond, what):
    if not cond:
        failures.append(what)
        print("   FAIL: " + what)
    return cond


def run(which, args, merged=False, strace=False):
    """(rc, stdout, stderr) of /bin/fw_printenv.<which> (stock | cctv | native)"""
    if which == "native":
        cmd, exe = ["fw_printenv"] + args, NATIVE
    else:
        cmd = ["chroot", ROOT, "/usr/libexec/qemu-arm-static"] + (["-strace"] if strace else []) + \
              ["-0", "fw_printenv", "/bin/fw_printenv." + which] + args
        exe = None
    p = subprocess.run(cmd, executable=exe, env=dict(ENV, **(NATIVE_ENV if which == "native" else {})),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merged else subprocess.PIPE, timeout=60)
    return p.returncode, p.stdout, (b"" if merged else p.stderr)


NATIVE_ENV = {"ASAN_OPTIONS": "detect_leaks=1:abort_on_error=1", "UBSAN_OPTIONS": "print_stacktrace=1:halt_on_error=1"}


def native_paths():
    return os.path.join(NATIVE_DIR, "mtd1").encode(), os.path.join(NATIVE_DIR, "fw_env.config").encode()


def unmap(result):
    """a native run's (rc, stdout, stderr) with its two paths written as the chroot's"""
    dev, cfg = native_paths()
    return tuple(x.replace(dev, b"/dev/mtd1").replace(cfg, b"/etc/fw_env.config") if isinstance(x, bytes) else x
                 for x in result)


def put_device(data):
    with open(os.path.join(ROOT, "dev/mtd1"), "wb") as f:
        f.write(data)
    if NATIVE:
        with open(os.path.join(NATIVE_DIR, "mtd1"), "wb") as f:
            f.write(data)


def put_config(text):
    with open(os.path.join(ROOT, "etc/fw_env.config"), "wb") as f:
        f.write(text)
    if NATIVE:
        with open(os.path.join(NATIVE_DIR, "fw_env.config"), "wb") as f:
            f.write(text.replace(b"/dev/mtd1", native_paths()[0]))


def ours(args):
    """ours (ARM) - and the native ASan/UBSan/LSan build, which must give the same (paths mapped)"""
    o = run("cctv", args)
    if NATIVE:
        n = unmap(run("native", args))
        check(n == o, "%r: native build %r, ARM %r" % (args, n, o))
    return o


def exact(label, args, native=True, private=False):
    """stock and ours: same status, stdout, stderr, merged stream"""
    s, o = run("stock", args), run("cctv", args)
    sm, om = run("stock", args, merged=True), run("cctv", args, merged=True)
    same = s == o and sm == om
    if not same:
        def diff(a, b):
            return next((i for i in range(min(len(a), len(b))) if a[i] != b[i]), min(len(a), len(b)))
        # sizes, offsets and where stderr lands in the merged stream; contents only if not private
        detail = "rc %d/%d, stdout %d/%d bytes (first difference at %d), stderr %d/%d bytes, merged %d/%d bytes " \
                 "(first difference at %d; '## Error' at %s / %s)" % (
                     s[0], o[0], len(s[1]), len(o[1]), diff(s[1], o[1]), len(s[2]), len(o[2]), len(sm[1]), len(om[1]),
                     diff(sm[1], om[1]), [m.start() for m in re.finditer(rb"## Error", sm[1])],
                     [m.start() for m in re.finditer(rb"## Error", om[1])])
        if not private:
            detail += "; stock %r / ours %r" % ((s[0], s[1][:120], s[2][:120]), (o[0], o[1][:120], o[2][:120]))
        check(False, "%s: %s" % (label, detail))
    if same and native and NATIVE:
        n, nm = unmap(run("native", args)), unmap(run("native", args, merged=True))
        same = check(n == s and nm == sm, "%s: native build differs: %r" % (label, n if not private else (n[0], len(n[1]), len(n[2]))))
    counts["exact"] += 1
    return same, s


def forms(names, skip=()):
    """the argument lists to compare, for an environment with these variable names (stored order)"""
    missing = "no_such_variable"
    out = [[]]
    for n in names:
        if n in skip:
            continue
        out += [[n], ["-n", n]]
    out += [[missing], ["-n", missing], ["-n"], ["--noheader"]]
    if names:
        a = names[0]
        b = names[-1]
        out += [[a, missing, b], [missing, a], [a, a], [b, a], list(dict.fromkeys(n for n in names if n not in skip)),
                ["-n", a, b], ["--noheader", a], ["--nohead", a], ["--no", a], ["--n", a], [a, "-n"],
                ["--", a], ["--", "-n", a], ["-", a], ["-nn", a], ["-n", "--", a], [a + "=whatever"], [a + "="],
                ["-n", a + "=x"], [""], [a + "x"], [missing, missing]]
        if len(a) > 1:
            out.append([a[:-1]])
    return out


# ---------------------------------------------------------------- groups
def g_smoke():
    """a few forms on the camera-like environment: exact (quick; used by mutants.py)"""
    put_device(mkenv.image("camera"))
    for f in ([], ["bootdelay"], ["-n", "wlan_mac"], ["nope"], ["bootcmd", "nope", "wlan_mac"], ["wlan_mac", "-n"],
              ["bootdelay=x"], ["-n", "nope"]):
        exact("smoke %r" % f, f)


def g_forms():
    """every caller's form, on synthetic environments: exact"""
    for kind in ("camera", "basic", "noeq", "binary", "single", "empty", "big", "huge"):
        put_device(mkenv.image(kind))
        names = [(e if isinstance(e, bytes) else e.encode("latin-1")).split(b"=", 1)[0].decode("latin-1")
                 for e in mkenv.KINDS[kind]]
        # an entry without "=" looked up by its exact name: U-Boot's envmatch() reads past the
        # end of the name there (undefined), so that one lookup is not compared
        skip = [n for n, e in zip(names, mkenv.KINDS[kind]) if b"=" not in (e if isinstance(e, bytes) else e.encode("latin-1"))]
        fs = forms([n for n in names if n not in skip], skip)
        if kind == "big":               # 220 variables: every 11th is enough here (g_buffering has the rest)
            fs = forms(names[::11])
        ok = sum(exact("%s %r" % (kind, f), f)[0] for f in fs)
        print("   %-7s %3d forms: %d identical" % (kind, len(fs), ok))
    put_device(mkenv.image("camera"))
    pipe = "fw_printenv | grep wlan_mac | awk -F '=' '{print $2}'"      # S04gpio, the vendor app
    outs = []
    for which in ("stock", "cctv"):
        p = subprocess.run(["sh", "-c", "%s /bin/fw_printenv.%s | grep wlan_mac | awk -F '=' '{print $2}'" %
                            ("chroot %s /usr/libexec/qemu-arm-static -0 fw_printenv" % ROOT, which)],
                           stdout=subprocess.PIPE, env=ENV)
        outs.append(p.stdout)
    check(outs[0] == outs[1] == b"02:00:5e:10:20:30\n", "S04gpio pipeline %r: %r" % (pipe, outs))


def g_options():
    """option handling: exact where U-Boot's options mean the same here"""
    put_device(mkenv.image("basic"))
    for f in (["-n", "foo", "-n"], ["-nn", "-n", "foo"], ["foo", "--", "-n"], ["--noheader", "--", "foo"],
              ["-n", "-"], ["--"], ["--", "--"], ["foo", "baz", "-n"]):
        exact("options %r" % f, f)
    # usage errors: same status and stdout, same first stderr line (the usage text after it is ours)
    for f in (["-x"], ["-x", "foo"], ["-nx", "foo"], ["-nfoo"], ["--noheader=1", "foo"], ["--unknown"],
              ["--nohelp", "foo"], ["--help=x"], ["--version=1"]):
        s, o = run("stock", f), run("cctv", f)
        check(s[0] == o[0] == 1 and s[1] == o[1] == b"" and s[2].split(b"\n")[0] == o[2].split(b"\n")[0] and
              b"Usage: fw_printenv" in o[2], "usage error %r: stock %r / ours %r" % (f, s, o))
        counts["documented"] += 1
    for f in (["--help"], ["--he"]):
        s, o = run("stock", f), run("cctv", f)
        check(s[0] == o[0] == 0 and s[1] == o[1] == b"" and o[2].startswith(b"Usage: fw_printenv [-n] [VARIABLE]..."),
              "%r: stock %r / ours %r" % (f, s[:2], o))
    for f in (["-v"], ["--version"], ["--vers"], ["-n", "-v"], ["foo", "-v"]):
        s, o = run("stock", f), run("cctv", f)
        check(s[0] == o[0] == 0 and s[1] == o[1] == b"" and s[2] == b"Compiled with U-Boot 2020.01\n" and
              o[2] == b"fw_printenv (cctv-sd, read-only; output as U-Boot 2020.01's fw_printenv)\n",
              "%r: stock %r / ours %r" % (f, s, o))


def g_errors():
    """config file and device problems: exact"""
    good = mkenv.image("basic")
    cases = [
        ("missing config", None, good),
        ("config: comments only", b"# MTD device name\tDevice offset\tEnv. size\n\n#x\n", good),
        ("config: a commented-out device line", b"#/dev/mtd2 0x0 0x10000 0x10000\n/dev/mtd1 0x0 0x10000 0x10000\n", good),
        ("config: a directory", "DIR", good),
        ("config: 3 fields", b"/dev/mtd1 0x0 0x10000\n", good),
        ("config: 4 fields, tabs", b"/dev/mtd1\t0x0\t0x10000\t0x10000\n", good),
        ("config: leading blanks, CRLF", b"  # c\r\n\t /dev/mtd1  0  0x10000  0x10000  1\r\n", good),
        ("config: hex without 0x", b"/dev/mtd1 0 10000 10000 1\n", good),
        ("config: trailing junk", b"/dev/mtd1 0x0 0x10000 0x10000 1 trailing junk\n", good),
        ("config: first line incomplete", b"/dev/mtd9 0x0\n/dev/mtd1 0x0 0x10000\n", good),
        ("config: no newline at the end", b"/dev/mtd1 0x0 0x10000 0x10000", good),
        ("config: offset 0x10000", b"/dev/mtd1 0x10000 0x10000 0x10000\n", b"\xff" * 0x10000 + good),
        ("config: octal offset 0200000", b"/dev/mtd1 0200000 0x10000 0x10000\n", b"\x00" * 0x10000 + good),
        ("unaligned offset", b"/dev/mtd1 0x100 0x10000 0x10000\n", good),
        ("does not fit", b"/dev/mtd1 0x0 0x20000 0x10000 1\n", good + good),
        ("negative offset, regular file", b"/dev/mtd1 -0x10000 0x10000\n", good),
        ("missing device", STOCK_CONFIG, None),
        ("device is a directory", STOCK_CONFIG, "DIR"),
        # character devices that are not an MTD (both tools: MEMGETINFO fails)
        ("device /dev/zero (not an MTD)", b"/dev/zero 0x0 0x10000 0x10000\n", good),
        ("device /dev/null, 3 fields", b"/dev/null 0x0 0x10000\n", good),
        ("device /dev/zero, negative offset", b"/dev/zero -0x10000 0x10000\n", good),
    ]
    devs = [os.path.join(ROOT, "dev/mtd1")] + ([os.path.join(NATIVE_DIR, "mtd1")] if NATIVE else [])
    cfgs = [os.path.join(ROOT, "etc/fw_env.config")] + ([os.path.join(NATIVE_DIR, "fw_env.config")] if NATIVE else [])
    for label, config, device in cases:
        for p in cfgs + devs:
            if os.path.isdir(p):
                os.rmdir(p)
            elif os.path.exists(p):
                os.unlink(p)
        if config == "DIR":
            for p in cfgs:
                os.mkdir(p)
        elif config is not None:
            put_config(config)
        if device == "DIR":
            for p in devs:
                os.mkdir(p)
        elif device is not None:
            put_device(device)
        for f in ([], ["foo"], ["-n", "foo"]):
            exact("%s %r" % (label, f), f)
    for p in cfgs + devs:
        if os.path.isdir(p):
            os.rmdir(p)
    put_config(STOCK_CONFIG)
    put_device(good)


def g_documented():
    """the documented differences: checked against what ours must print"""
    ours_crc = b"## Error: bad CRC in the U-Boot environment on /dev/mtd1 - not printed " \
               b"(U-Boot itself boots with its built-in default environment then)\n"
    for kind in ("badcrc-camera", "badcrc-basic"):
        put_device(mkenv.image(kind))
        for f in ([], ["bootdelay"], ["-n", "bootdelay"], ["wlan_mac"], ["foo"]):
            s, o = run("stock", f), ours(f)
            check(s[2].startswith(b"Warning: Bad CRC, using default environment\n"), "stock %s %r: %r" % (kind, f, s[2][:80]))
            check(o == (1, b"", ours_crc), "%s %r: ours %r" % (kind, f, o))
            counts["documented"] += 1
        # the stock tool's default environment has no wlan_mac either: S04gpio gets "" from both
        outs = [subprocess.run(["sh", "-c", "chroot %s /usr/libexec/qemu-arm-static -0 fw_printenv /bin/fw_printenv.%s "
                                "2>/dev/null | grep wlan_mac | awk -F '=' '{print $2}'" % (ROOT, w)],
                               stdout=subprocess.PIPE, env=ENV).stdout for w in ("stock", "cctv")]
        check(outs == [b"", b""], "%s: S04gpio pipeline %r" % (kind, outs))
    s = run("stock", [])
    print("   bad CRC: stock warns and prints its built-in default (%d variables, exit %d); ours: error, exit 1"
          % (s[1].count(b"\n"), s[0]))
    put_device(mkenv.image("unterminated"))
    for f, want in (([], (1, b"a=1\nb=2\n", b"## Error: environment not terminated\n")),
                    (["b"], (0, b"b=2\n", b"")),
                    (["zz"], (1, b"", b"## Error: environment not terminated\n## Error: \"zz\" not defined\n")),
                    (["-n", "zz"], (1, b"", b"## Error: environment not terminated\n## Error: \"zz\" not defined\n"))):
        o = ours(f)
        check(o == want, "unterminated %r: ours %r" % (f, o))
        counts["documented"] += 1
    s = run("stock", [])
    print("   unterminated: stock (reads past its buffer) exit %d, %d stdout bytes; ours: error after the complete entries"
          % (s[0], len(s[1])))
    put_device(mkenv.full())
    o = ours([])
    check(o[0] == 0 and o[2] == b"" and o[1].endswith(b"\nz=" + b"Z" * 9 + b"\n") and o[1].count(b"\n") > 3000,
          "area filled to its last byte: ours %r" % ((o[0], len(o[1]), o[2]),))
    o = ours(["z"])
    check(o[0] == 0 and o[1].startswith(b"z=ZZZ") and o[1].endswith(b"Z\n"), "full area, last variable: %r" % ((o[0], len(o[1])),))
    counts["documented"] += 2
    put_device(mkenv.image("basic"))
    put_config(b"/dev/mtd1 0x0 0x10000 0x10000 1\n/dev/mtd1 0x0 0x10000 0x10000 1\n")
    o = ours(["foo"])
    check(o == (1, b"", b"Cannot use config file '/etc/fw_env.config': redundant environments (two device lines) "
                        b"are not supported by this fw_printenv\n"), "redundant config: ours %r" % (o,))
    put_config(STOCK_CONFIG)
    put_device(mkenv.image("basic")[:100])
    s, o = run("stock", []), ours([])
    check(s == (1, b"", b"Read error on /dev/mtd1: Success\n") and
          o == (1, b"", b"Read error on /dev/mtd1: short read (100 of 65536 bytes)\n"), "short device: stock %r / ours %r" % (s, o))
    put_device(mkenv.image("basic"))
    s, o = run("stock", ["-h"]), ours(["-h"])
    check(s[0] == 1 and o[0] == 0 and o[2].startswith(b"Usage: fw_printenv [-n] [VARIABLE]..."), "-h: stock %r / ours %r" % (s[:2], o))
    for f, opt in ((["-c", "/etc/fw_env.config", "foo"], b"-c"), (["-l", "/var/lock", "foo"], b"-l"),
                   (["-a", "00", "foo"], b"-a"), (["-s", "x"], b"-s"), (["--config", "x"], b"--config"),
                   (["--lo=x"], b"--lock"), (["--scr"], b"--script")):
        o = ours(f)
        check(o[0] == 1 and o[1] == b"" and o[2].startswith(b"fw_printenv: option " + opt + b" is not supported by "
                                                          b"this read-only fw_printenv\nUsage:"), "%r: ours %r" % (f, o))
        counts["documented"] += 1
    for f in (["-c", "/etc/fw_env.config", "foo"], ["-l", "/var/lock", "foo"], ["-a", "00", "foo"]):
        check(run("stock", f) == (0, b"foo=bar\n", b""), "stock %r (what ours refuses)" % f)


def g_buffering():
    """stdout as uClibc's 4 KiB stdio buffer sends it, against stderr: merged stream exact"""
    put_device(mkenv.image("big"))
    names = [e.split("=", 1)[0] for e in mkenv.KINDS["big"]]
    for f in (names[:150] + ["nope"] + names[150:] + ["nope2"], ["nope"] + names, names[:60] + ["nope"] * 3):
        exact("big, %d names with missing ones" % len(f), f)
    put_device(mkenv.image("huge"))
    for f in (["huge", "nope", "small", "huge2", "nope2", "after"], ["small", "nope", "huge2"], ["-n", "huge2"]):
        exact("huge entries %r" % f, f)


ALLOWED = {"openat", "open", "read", "write", "writev", "close", "fstat", "fstat64", "statx", "newfstatat",
           "fstatat64", "lseek", "_llseek", "ioctl", "brk", "mmap", "mmap2", "munmap", "mremap", "madvise",
           "exit_group", "exit", "set_tid_address", "set_tls", "rt_sigprocmask", "getpid", "gettid", "fcntl64"}


def g_readonly():
    """ours never opens anything for writing, never writes but to stdout/stderr (qemu -strace)"""
    put_device(mkenv.image("camera"))
    seen = set()
    for f in ([], ["bootdelay"], ["-n", "wlan_mac"], ["nope"], ["-x"], "chr"):
        if f == "chr":                  # a character device: MEMGETINFO (it only reads)
            put_config(b"/dev/zero 0x0 0x10000 0x10000\n")
            f = []
        rc, _, err = run("cctv", f, strace=True)
        calls = re.findall(rb"^\d+ ([a-z_0-9]+)\((.*)$", err, re.M)
        check(len(calls) > 3, "strace output %r" % err[:200])
        for name, rest in calls:
            name = name.decode()
            seen.add(name)
            check(name in ALLOWED, "%r: syscall %s" % (f, name))
            if name in ("open", "openat"):
                check(b"O_RDONLY" in rest and not re.search(rb"O_(WRONLY|RDWR|CREAT|TRUNC|APPEND)", rest),
                      "%r: %s(%s" % (f, name, rest.decode("latin-1")))
            if name in ("write", "writev"):
                check(rest.split(b",")[0] in (b"1", b"2"), "%r: %s(%s" % (f, name, rest.decode("latin-1")))
            if name == "ioctl":         # musl's isatty(1); MEMGETINFO (_IOR: the kernel fills a struct)
                check(re.match(rb"(1,TIOCGWINSZ,|3,(MEMGETINFO|0x80204d01),)", rest) is not None,
                      "%r: ioctl(%s" % (f, rest.decode("latin-1")))
            if name == "fcntl64":       # musl's open(O_CLOEXEC) sets FD_CLOEXEC once more
                check(re.match(rb"[0-9]+,F_SETFD,1\)", rest) is not None, "%r: fcntl64(%s" % (f, rest.decode("latin-1")))
    put_config(STOCK_CONFIG)
    print("   ours: syscalls %s" % " ".join(sorted(seen)))
    rc, _, err = run("stock", [], strace=True)
    lock = re.search(rb'open(at)?\([^\n]*"/var/lock/fw_printenv.lock",[^\n]*O_CREAT', err) and re.search(rb"\d+ flock\(", err)
    check(lock is not None, "stock creates and locks /var/lock/fw_printenv.lock (contrast)")
    print("   stock: opens /var/lock/fw_printenv.lock O_WRONLY|O_CREAT|O_TRUNC and flock()s it, even to read")


def g_private():
    """the camera's real environment (flash dump, 0x30000): every form exact, bad-CRC copies"""
    with open(PRIVATE, "rb") as f:
        img = f.read()
    check(len(img) == 0x10000, "private env is %d bytes" % len(img))
    import struct
    import zlib
    if not check(struct.unpack("<I", img[:4])[0] == zlib.crc32(img[4:]) & 0xffffffff,
                 "the real environment's CRC is not valid: wrong offset in the dump?"):
        return
    data = img[4:]
    end = data.find(b"\0\0")
    entries = data[:end].split(b"\0")
    names = [e.split(b"=", 1)[0].decode("latin-1") for e in entries]
    # mkenv.py's "camera" kind copies no value from the camera beyond the documented ones, and
    # its device identity is not the camera's (compared here; no value is printed)
    same = sorted({e.split("=", 1)[0] for e in mkenv.CAMERA if e.encode("latin-1") in entries})
    real = dict(e.split(b"=", 1) for e in entries if b"=" in e)
    mine = dict(e.encode("latin-1").split(b"=", 1) for e in mkenv.CAMERA)
    check(set(same) <= mkenv.DOCUMENTED, "mkenv.py 'camera' values equal to the camera's beyond DOCUMENTED: %s"
          % sorted(set(same) - mkenv.DOCUMENTED))
    check(all(real.get(k.encode()) != mine.get(k.encode()) for k in mkenv.IDENTITY),
          "mkenv.py 'camera' has a device identity value of the camera")
    print("   mkenv.py 'camera': %d of %d values equal to the camera's, all generic or documented; identity differs"
          % (len(same), len(mkenv.CAMERA)))
    put_device(img)
    fs = forms(names)
    ok = sum(exact("private form #%d" % i, f, private=True)[0] for i, f in enumerate(fs))
    print("   real environment: %d variables, %d forms: %d identical (values not shown)" % (len(names), len(fs), ok))
    outs = [subprocess.run(["sh", "-c", "chroot %s /usr/libexec/qemu-arm-static -0 fw_printenv /bin/fw_printenv.%s "
                            "| grep wlan_mac | awk -F '=' '{print $2}'" % (ROOT, w)],
                           stdout=subprocess.PIPE, env=ENV).stdout for w in ("stock", "cctv")]
    check(outs[0] == outs[1] and re.fullmatch(rb"([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\n", outs[0] or b"x") is not None,
          "S04gpio pipeline on the real environment: same MAC-shaped line from both (%d/%d bytes)" % tuple(map(len, outs)))
    print("   S04gpio / vendor-app pipeline: the same MAC from both (not shown)")
    for label, bad in (("a padding byte flipped", img[:-1] + bytes([img[-1] ^ 0x5a])),
                       ("the CRC field flipped", bytes([img[0] ^ 1]) + img[1:])):
        put_device(bad)
        s, o = run("stock", []), run("cctv", [])
        check(s[0] == 0 and s[2] == b"Warning: Bad CRC, using default environment\n" and o[0] == 1 and o[1] == b""
              and o[2].startswith(b"## Error: bad CRC"), "real env, %s: stock rc %d / ours %r" % (label, s[0], (o[0], len(o[1]), o[2][:30])))
        outs = [subprocess.run(["sh", "-c", "chroot %s /usr/libexec/qemu-arm-static -0 fw_printenv /bin/fw_printenv.%s "
                                "2>/dev/null | grep wlan_mac | awk -F '=' '{print $2}'" % (ROOT, w)],
                               stdout=subprocess.PIPE, env=ENV).stdout for w in ("stock", "cctv")]
        check(outs == [b"", b""], "real env, %s: S04gpio gets no MAC from either" % label)
        print("   real environment, %s: stock prints its default environment (exit 0), ours an error (exit 1)" % label)
    put_device(mkenv.image("basic"))


GROUPS = [g_smoke, g_forms, g_options, g_errors, g_documented, g_buffering, g_readonly, g_private]
PRIVATE = None


def main():
    global ROOT, NATIVE, NATIVE_DIR, PRIVATE, STOCK_CONFIG
    argv = sys.argv[1:]
    only = None
    if not argv:
        sys.exit(__doc__)
    ROOT = argv.pop(0)
    while argv:
        a = argv.pop(0)
        if a == "--native":
            NATIVE, NATIVE_DIR = argv.pop(0), argv.pop(0)
        elif a == "--private-env":
            PRIVATE = argv.pop(0)
        elif a == "-k":
            only = set(argv.pop(0).split(","))
        else:
            sys.exit(__doc__)
    with open(os.path.join(ROOT, "etc/fw_env.config"), "rb") as f:
        STOCK_CONFIG = f.read()
    for d in ("null", "zero"):          # real character devices in the chroot (user + mount namespace)
        target = os.path.join(ROOT, "dev", d)
        open(target, "wb").close()
        subprocess.run(["mount", "--bind", "/dev/" + d, target], check=True)
    put_config(STOCK_CONFIG)
    for g in GROUPS:
        name = g.__name__[2:]
        if (only and name not in only) or (name == "private" and not PRIVATE):
            if name == "private" and not PRIVATE:
                print("-- private: SKIPPED (no flash dump given)")
            continue
        print("-- %s: %s" % (name, g.__doc__))
        n = len(failures)
        g()
        if len(failures) == n:
            print("   ok")
    print("== %d exact comparisons, %d checks of documented differences: %d failure(s)"
          % (counts["exact"], counts["documented"], len(failures)))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
