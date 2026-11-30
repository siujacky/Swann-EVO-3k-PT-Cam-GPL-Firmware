#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Part of cctv-sd (sdimage/enable_sensor). Test tool only.
"""Reduce a qemu-arm-static -strace log to the calls on the fake device nodes.

qemu's own log is a second, independent record of a gdbsys.py run: it shows every
system call as qemu executed it (before the device model replaced a result). Kept:
open/openat of the fake nodes (path, flags, result), ioctl/read/write/close on their
descriptors (descriptor numbers become node names; ioctl pointer arguments are dropped,
scalar arguments kept), every sleep, and exit_group. Everything else (the dynamic
loader, malloc, stdio) is left out on purpose: it is process-internal and differs
between a dynamic uClibc and a static musl program by design.

usage: strace_norm.py STRACE_LOG > normalized
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakedev  # noqa: E402

CALL = re.compile(r"^\d+ (\w+)\((.*)\) = (.*)$")
EXIT = re.compile(r"^\d+ exit_group\((-?\d+)\)$")


def split_args(s):
    """split a qemu argument list at top-level commas (not inside {} or quotes)"""
    out, depth, cur, q = [], 0, "", False
    for ch in s:
        if ch == '"':
            q = not q
        if not q and ch in "{[":
            depth += 1
        if not q and ch in "}]":
            depth -= 1
        if ch == "," and depth == 0 and not q:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


def main():
    fds, counts, out = {}, {}, []
    with open(sys.argv[1], errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\n")
            m = EXIT.match(line)
            if m:
                out.append("exit_group(%s)" % m.group(1))
                continue
            m = CALL.match(line)
            if not m:
                continue
            name, args, ret = m.groups()
            a = split_args(args)
            if name in ("open", "openat"):
                path_i = 0 if name == "open" else 1
                path = a[path_i].strip('"')
                if path not in fakedev.ALL_NODES:
                    continue
                r = ret.split()[0]
                if not r.startswith("-"):
                    n = counts[path] = counts.get(path, 0) + 1
                    fds[r] = "%s#%d" % (path, n)
                    ret = fds[r]
                a[path_i] = '"%s"' % path
                if name == "openat":
                    a[0] = "AT_FDCWD" if a[0] in ("-100", "AT_FDCWD") else a[0]
                out.append("%s(%s) = %s" % (name, ",".join(a), ret))
            elif name == "ioctl" and a[0] in fds:
                cmd = a[1]
                try:
                    c = int(cmd, 0)
                    pointer = ((c >> 30) & 3) != 0 and ((c >> 16) & 0x3FFF) != 0
                except ValueError:
                    pointer = True           # a named (known) ioctl: keep the name only
                arg = "<ptr>" if pointer else a[2]
                out.append("ioctl(%s,%s,%s) = %s" % (fds[a[0]], cmd, arg, ret))
            elif name in ("read", "write") and a[0] in fds:
                out.append("%s(%s,<buf>,%s) = %s" % (name, fds[a[0]], a[2], ret))
            elif name == "close" and a[0] in fds:
                out.append("close(%s) = %s" % (fds.pop(a[0]), ret))
            elif name in ("nanosleep", "clock_nanosleep", "clock_nanosleep_time64"):
                b = ["<ptr>" if re.match(r"^0x[0-9a-f]+$", x) else x for x in a]
                out.append("%s(%s) = %s" % (name, ",".join(b), ret))
    sys.stdout.write("".join(x + "\n" for x in out))


if __name__ == "__main__":
    main()
