#!/usr/bin/env python3
"""tty_run.py CMD [ARG...] - host-side helper of the init-script dry run (run with python3 -I).
Not shipped.

Runs CMD with a fresh pseudo-terminal as its standard input (standard output and error are
inherited) and exits with CMD's status. On the camera, init starts rcS with the serial console as
stdin, so every command an init script runs in the foreground has a terminal there. A command
started in the background ("cmd &") gets /dev/null instead: a shell without job control must do
that (POSIX 2.9.3.1; BusyBox ash forkchild(): FORK_BG -> close(0), open(_PATH_DEVNULL)). stub.sh
checks "[ -t 0 ]", so a backgrounded command shows up in the trace ("NOTTY ...").
"""
import os
import subprocess
import sys


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    master, slave = os.openpty()
    try:
        proc = subprocess.Popen(sys.argv[1:], stdin=slave)
    finally:
        os.close(slave)
    rc = proc.wait()          # the master stays open until the command is done
    os.close(master)
    sys.exit(rc if rc >= 0 else 128 - rc)


if __name__ == "__main__":
    main()
