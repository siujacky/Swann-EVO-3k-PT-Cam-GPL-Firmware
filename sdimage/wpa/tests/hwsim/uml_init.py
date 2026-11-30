#!/usr/bin/python3 -I
"""uml_init.py - pid 1 of the User-Mode Linux test kernel (see run_hwsim.sh).

Mounts the usual file systems (tmpfs over /tmp, /run, /var/log, /mnt with /mnt/c bound back, so
nothing on the host is touched), registers qemu-arm for ARM ELF programs (binfmt_misc, F flag),
runs hwsim_tests.py as a child, reaps every orphan (as the camera's init does: musl's daemon()
double-forks), writes the child's exit status to $WPAT/rc and powers the UML kernel off.
Lines starting with "HWSIM: " are what run_hwsim.sh shows.
"""
import ctypes
import os
import subprocess
import sys

T = os.environ["WPAT"]
QEMU = os.environ["WPAQEMU"]
HERE = os.environ["WPAHERE"]


def sh(*cmd):
    subprocess.run(cmd, check=True)


def main():
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    sh("mount", "-t", "proc", "proc", "/proc")
    sh("mount", "-t", "sysfs", "sysfs", "/sys")
    for d in ("/tmp", "/run"):
        sh("mount", "-t", "tmpfs", "-o", "mode=1777", "tmpfs", d)
    os.makedirs("/tmp/c", exist_ok=True)
    sh("mount", "--bind", "/mnt/c", "/tmp/c")          # /mnt becomes a tmpfs: keep C:\ reachable
    sh("mount", "-t", "tmpfs", "tmpfs", "/mnt")
    os.makedirs("/mnt/c", exist_ok=True)
    sh("mount", "--move", "/tmp/c", "/mnt/c")
    sh("mount", "-t", "tmpfs", "tmpfs", "/var/log")
    sh("mount", "-t", "binfmt_misc", "binfmt_misc", "/proc/sys/fs/binfmt_misc")
    magic = (r"\x7fELF\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x28\x00")
    mask = (r"\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff")
    with open("/proc/sys/fs/binfmt_misc/register", "w") as f:
        f.write(":qemu-arm:M::%s:%s:%s:F" % (magic, mask, QEMU))
    sh("ip", "link", "set", "lo", "up")
    rc = 99
    pid = os.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-I", os.path.join(HERE, "hwsim_tests.py")])
    while True:
        try:
            p, st = os.wait()
        except ChildProcessError:
            break
        if p == pid:
            rc = os.waitstatus_to_exitcode(st)
            break
    with open(os.path.join(T, "rc"), "w") as f:
        f.write("%d\n" % rc)
    os.sync()


try:
    main()
except Exception as e:                                     # never leave pid 1 hanging
    print("HWSIM: FAIL uml_init: %r" % (e,), flush=True)
    try:
        with open(os.path.join(T, "rc"), "w") as f:
            f.write("98\n")
    except OSError:
        pass
ctypes.CDLL(None).reboot(0x4321FEDC)                       # LINUX_REBOOT_CMD_POWER_OFF
