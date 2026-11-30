#!/usr/bin/env python3
# (copy of sdimage/dropbear/tests/camera_kernel.py, kept here so the wpa tests are self-contained)
"""Run a command with the camera kernel's missing features emulated by a seccomp filter.

usage: python3 -I camera_kernel.py PROGRAM [ARGS...]      (x86_64 host, e.g. WSL)

The cctv-sd camera runs a vendor Linux 5.10 without IPv6, timerfd and eventfd. An ARM program
run under qemu-arm-static makes the same system calls on the host (qemu passes them through),
so a filter installed here - inherited by every child - makes the host behave like the camera:

    socket(AF_INET6, ...)                       -> EAFNOSUPPORT  (no IPv6)
    timerfd_create, eventfd, eventfd2           -> ENOSYS        (not in the vendor kernel)
    signalfd, signalfd4, epoll_*, inotify_init* -> ENOSYS        (stricter: nothing may need them)

plus one sandbox fix that has nothing to do with the camera:

    setgroups                                   -> 0 (no-op)     an unprivileged user namespace
                                                                 forbids it, so a program that
                                                                 drops to root's own groups
                                                                 (dropbear: initgroups) would fail

Standard library only (ctypes prctl). Nothing outside the calling process tree is affected.
"""
import ctypes
import os
import struct
import sys

AUDIT_ARCH_X86_64 = 0xC000003E
NR = {"socket": 41, "setgroups": 116, "epoll_create": 213, "epoll_wait": 232, "epoll_ctl": 233,
      "inotify_init": 253, "signalfd": 282, "timerfd_create": 283, "eventfd": 284,
      "epoll_pwait": 281, "signalfd4": 289, "eventfd2": 290, "epoll_create1": 291,
      "inotify_init1": 294, "epoll_pwait2": 441}
ENOSYS = ["timerfd_create", "eventfd", "eventfd2", "signalfd", "signalfd4", "epoll_create",
          "epoll_create1", "epoll_ctl", "epoll_wait", "epoll_pwait", "epoll_pwait2",
          "inotify_init", "inotify_init1"]
AF_INET6, E_NOSYS, E_AFNOSUPPORT = 10, 38, 97
RET_ALLOW, RET_ERRNO = 0x7FFF0000, 0x00050000
LD_ABS_W, JEQ_K, RET_K = 0x20, 0x15, 0x06            # BPF_LD|BPF_W|BPF_ABS, BPF_JMP|BPF_JEQ|BPF_K, BPF_RET|BPF_K
OFF_NR, OFF_ARCH, OFF_ARG0 = 0, 4, 16                 # struct seccomp_data


def program():
    p = [(LD_ABS_W, 0, 0, OFF_ARCH), (JEQ_K, 1, 0, AUDIT_ARCH_X86_64), (RET_K, 0, 0, RET_ALLOW),
         (LD_ABS_W, 0, 0, OFF_NR)]
    tail = [  # jump targets, in this order, after the comparisons
        ("allow", (RET_K, 0, 0, RET_ALLOW)),
        ("enosys", (RET_K, 0, 0, RET_ERRNO | E_NOSYS)),
        ("noop", (RET_K, 0, 0, RET_ERRNO | 0)),
        ("socket", (LD_ABS_W, 0, 0, OFF_ARG0)),
        ("socket2", (JEQ_K, 0, 1, AF_INET6)),
        ("afno", (RET_K, 0, 0, RET_ERRNO | E_AFNOSUPPORT)),
        ("allow2", (RET_K, 0, 0, RET_ALLOW)),
    ]
    checks = [(NR[n], "enosys") for n in ENOSYS] + [(NR["setgroups"], "noop"), (NR["socket"], "socket")]
    first_tail = len(p) + len(checks) + 1                  # +1: the "no match -> allow" jump
    where = {}
    for i, (name, _) in enumerate(tail):
        where[name] = first_tail + i
    for i, (nr, target) in enumerate(checks):
        pc = len(p)
        p.append((JEQ_K, where[target] - pc - 1, 0, nr))
    p.append((0x05, 0, 0, where["allow"] - len(p) - 1))   # BPF_JMP|BPF_JA
    p.extend(ins for _, ins in tail)
    return p


def install():
    libc = ctypes.CDLL(None, use_errno=True)
    prog = program()
    raw = b"".join(struct.pack("=HBBI", *ins) for ins in prog)
    buf = ctypes.create_string_buffer(raw, len(raw))

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    fprog = SockFprog(len(prog), ctypes.cast(buf, ctypes.c_void_p))
    if libc.prctl(38, 1, 0, 0, 0) != 0:                          # PR_SET_NO_NEW_PRIVS
        sys.exit("prctl(NO_NEW_PRIVS): " + os.strerror(ctypes.get_errno()))
    if libc.prctl(22, 2, ctypes.byref(fprog), 0, 0) != 0:        # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
        sys.exit("prctl(SECCOMP): " + os.strerror(ctypes.get_errno()))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    install()
    os.execvp(sys.argv[1], sys.argv[1:])
