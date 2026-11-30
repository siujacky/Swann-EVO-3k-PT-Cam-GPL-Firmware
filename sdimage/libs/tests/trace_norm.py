#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Normalise and compare qemu-user "-d strace" logs of two runs of the same program.

  trace_norm.py TRACE [--until-signal SIG] [--no-mm]           print the normalised main-thread calls
  trace_norm.py compare TRACE_A TRACE_B [--no-mm] [--ignore RE] [--until-signal SIG]
                                                                 exit 0 if equal, else print a diff

Keeps the main thread (the first pid in the log) from its first libc start-up call
(set_tid_address, i.e. after the dynamic loader) up to the first delivery of SIG (default SIGSEGV;
qemu prints signal deliveries without a pid) or the end, and masks what differs between any two runs:
addresses and other hex values, time values, process/thread ids, numbers of 4 or more digits (sizes of
/proc files, leftover register values that qemu prints as extra arguments).
Other threads and children (a popen child inherits qemu's log file) write to the same log, so lines can
interleave: the parent's calls from vfork/fork to the matching wait4 become one "(child)" line, and a
main-thread line with another process's output glued to it keeps its call and arguments with the
result "?", which "compare" accepts as equal to any result.
Returns from signal handlers (sigreturn) are dropped: when an asynchronous signal such as the popen
child's SIGCHLD arrives depends on timing. --no-mm drops mmap2/munmap/mprotect/madvise/brk lines
(allocator internals); --ignore drops lines matching the regular expression. The last line is
"END <reason>"."""
import difflib
import re
import sys

MM = ("mmap2", "munmap", "mprotect", "madvise", "brk", "mremap")


def norm(path, sig="SIGSEGV", no_mm=False, ignore=None):
    main_pid, started, reason, in_child, last_thread = None, False, "end of log", False, None
    out = []
    with open(path, errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("--- " + sig):
                if started:
                    reason = sig + " " + re.sub(r".*(si_addr=0x[0-9a-f]+).*", r"\1", line)
                    # the signal line carries no thread id: if a thread was created before it, the
                    # fault may be in that thread, and the main thread's later calls race with it
                    if last_thread is not None and last_thread < len(out) - 1:
                        out = out[:last_thread + 1]
                        reason += " (main-thread calls after the last thread creation dropped)"
                    break
                continue
            m = re.match(r"^(\d+) (.*)$", line)
            if not m:
                continue                         # an orphaned result of an interleaved line
            pid, rest = m.groups()
            if main_pid is None:
                main_pid = pid
            if pid != main_pid:
                continue
            if not started:
                if rest.startswith("set_tid_address("):
                    started = True
                else:
                    continue
            glued = re.search(r"\)\d+ [a-z_0-9]+\(", rest)
            if glued:                            # another process's line glued to this one
                rest = rest[:glued.start() + 1] + " = ?"
            name = rest.split("(", 1)[0]
            if in_child:
                if name == "wait4":
                    in_child = False
                    out.append("(child: vfork ... wait4)")
                continue
            if name in ("vfork", "fork") or (name == "clone" and "CLONE_THREAD" not in rest):
                in_child = True
                continue
            if no_mm and name in MM:
                continue
            if name in ("sigreturn", "rt_sigreturn"):
                continue                         # returns from asynchronous signal handlers (timing)
            rest = re.sub(r"tv_(sec|nsec|usec) = \d+", r"tv_\1 = _", rest)
            rest = re.sub(r"0x[0-9a-fA-F]+", "0x_", rest)
            rest = re.sub(r"\b(set_tid_address|getpid|gettid|clone)\((.*)\) = \d+", r"\1(\2) = _", rest)
            rest = re.sub(r"\b(kill|tgkill|tkill)\(\d+", r"\1(_", rest)
            rest = re.sub(r"\b\d{4,}\b", "_", rest)
            if ignore and re.search(ignore, rest):
                continue
            if name == "clone":
                last_thread = len(out)
            out.append(rest)
    out.append("END " + reason)
    return out


def same(a, b):
    if a == b:
        return True
    ca, ra = (a.rsplit(" = ", 1) + [""])[:2]
    cb, rb = (b.rsplit(" = ", 1) + [""])[:2]
    return ca == cb and "?" in (ra, rb)


def main(argv):
    args = argv[1:]
    opt = {"sig": "SIGSEGV", "no_mm": False, "ignore": None}
    if "--no-mm" in args:
        args.remove("--no-mm")
        opt["no_mm"] = True
    for flag, key in (("--until-signal", "sig"), ("--ignore", "ignore")):
        if flag in args:
            i = args.index(flag)
            opt[key] = args[i + 1]
            del args[i:i + 2]
    if len(args) == 3 and args[0] == "compare":
        a, b = norm(args[1], **opt), norm(args[2], **opt)
        if len(a) == len(b) and all(same(x, y) for x, y in zip(a, b)):
            print(f"identical: {len(a) - 1} calls, {a[-1]}")
            return 0
        sys.stdout.writelines(difflib.unified_diff([x + "\n" for x in a], [y + "\n" for y in b], args[1], args[2], n=2))
        return 1
    if len(args) == 1:
        print("\n".join(norm(args[0], **opt)))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
