#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""test_cctv_wpa.py - cctv-wpa against fake_wpas.py, at the camera's paths.

usage: test_cctv_wpa.py [-k NAME[,NAME]...] -- CLIENT [ARG]...
  CLIENT...  how to run cctv-wpa, e.g.  qemu-arm-static build/cctv-wpa   or  ./cctv-wpa.asan
  -k         run only the named tests

Must run where /var/run is a private, writable tmpfs (test_cctv_wpa.sh sets that up in a user +
mount namespace): wpa_supplicant's socket is /var/run/wpa_supplicant/wlan0 and the client binds
/var/run/cctv-wpa-<pid>, exactly as on the camera. Exit status 0 = all passed.
"""
import glob
import importlib.util
import os
import signal
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True          # no __pycache__ in the source tree
spec = importlib.util.spec_from_file_location("fake_wpas", os.path.join(HERE, "fake_wpas.py"))
fake_wpas = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fake_wpas)
STATES = fake_wpas.STATES

CTRL = "/var/run/wpa_supplicant"
SOCK = CTRL + "/wlan0"
STATE_FILE = "/var/run/test-state"
LOG = "/var/run/test-fake.log"
CLIENT = []
failures = []


def check(cond, what):
    if not cond:
        failures.append(what)
        print("   FAIL: " + what)
    return cond


def run(args, timeout=30, **kw):
    t = time.monotonic()
    p = subprocess.run(CLIENT + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, **kw)
    return p.returncode, p.stdout, p.stderr.decode("latin-1"), time.monotonic() - t


def leftovers():
    return glob.glob("/var/run/cctv-wpa-*")


class Fake:
    """fake_wpas.py as wpa_supplicant (/var/run/wpa_supplicant/wlan0)"""
    def __init__(self, *extra):
        os.makedirs(CTRL, exist_ok=True)
        for f in (STATE_FILE, LOG):
            if os.path.exists(f):
                os.unlink(f)
        self.p = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "fake_wpas.py"), CTRL, "wlan0",
                                   "--state-file", STATE_FILE, "--log", LOG] + list(extra))
        for _ in range(200):
            if os.path.exists(SOCK):
                break
            time.sleep(0.02)
        assert os.path.exists(SOCK), "fake wpa_supplicant did not start"

    def state(self, name):
        with open(STATE_FILE, "w") as f:
            f.write(name + "\n")

    def requests(self):
        try:
            with open(LOG) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def stop(self):
        self.p.send_signal(signal.SIGTERM)
        self.p.wait(10)


# ---------------------------------------------------------------- tests
def t_status_states():
    """STATUS in every state: the reply, byte for byte, exit 0"""
    f = Fake()
    try:
        for name, text in STATES.items():
            if name == "FAIL":
                continue
            f.state(name)
            rc, out, err, _ = run(["STATUS"])
            check(rc == 0 and out == text.encode() and err == "", "STATUS %s: rc=%d out=%r err=%r" % (name, rc, out[:60], err))
        f.state("STATION")
        rc, out, _, _ = run(["-i", "wlan0", "-p", CTRL, "-t", "2000", "STATUS"])
        check(rc == 0 and out == STATES["STATION"].encode(), "explicit -i/-p/-t")
        rc, out, _, _ = run(["-iwlan0", "-p" + CTRL, "-t2000", "STATUS"])
        check(rc == 0 and out == STATES["STATION"].encode(), "attached option values")
        rc, out, _, _ = run(["PING"])
        check(rc == 0 and out == b"PONG\n", "PING")
        check(f.requests().count("b'STATUS'") == len(STATES) + 1, "one datagram per command, sent as is")
    finally:
        f.stop()


def t_fail_replies():
    """FAIL..., UNKNOWN COMMAND: printed, exit 1"""
    f = Fake()
    try:
        f.state("DISCONNECTED")
        rc, out, _, _ = run(["SIGNAL_POLL"])
        check(rc == 1 and out == b"FAIL\n", "SIGNAL_POLL while disconnected: rc=%d out=%r" % (rc, out))
        rc, out, _, _ = run(["T_FAILBUSY"])
        check(rc == 1 and out == b"FAIL-BUSY\n", "FAIL-BUSY: rc=%d" % rc)
        rc, out, _, _ = run(["status"])
        check(rc == 1 and out == b"UNKNOWN COMMAND\n", "lower-case command: rc=%d out=%r" % (rc, out))
        f.state("STATION")
        rc, out, _, _ = run(["SIGNAL_POLL"])
        check(rc == 0 and out.startswith(b"RSSI=-52\n"), "SIGNAL_POLL while connected: rc=%d" % rc)
    finally:
        f.stop()


def t_not_running():
    """no wpa_supplicant: exit 3 at once, also for a socket file nobody listens on"""
    for d in glob.glob(CTRL + "/*"):
        os.unlink(d)
    if os.path.isdir(CTRL):
        os.rmdir(CTRL)
    rc, out, err, dt = run(["STATUS"])
    check(rc == 3 and out == b"" and "not running" in err and dt < 1.5, "no control dir: rc=%d dt=%.2f err=%r" % (rc, dt, err))
    os.makedirs(CTRL)
    rc, out, err, dt = run(["STATUS"])
    check(rc == 3 and "not running" in err and dt < 1.5, "no socket: rc=%d dt=%.2f" % (rc, dt))
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)         # wpa_supplicant killed by SIGKILL
    s.bind(SOCK)
    s.close()
    rc, out, err, dt = run(["STATUS"])
    check(rc == 3 and "not running" in err and "refused" in err and dt < 1.5, "stale socket: rc=%d dt=%.2f err=%r" % (rc, dt, err))
    os.unlink(SOCK)
    rc, _, err, _ = run(["-i", "wlan1", "STATUS"])
    check(rc == 3, "other interface: rc=%d" % rc)
    check(not leftovers(), "client socket files left: %s" % leftovers())


def t_timeout():
    """a wpa_supplicant that never answers: exit 4 after the timeout, not before"""
    f = Fake("--silent")
    try:
        rc, out, err, dt = run(["-t", "700", "STATUS"])
        check(rc == 4 and out == b"" and "no reply" in err and 0.65 <= dt < 2.5, "-t 700: rc=%d dt=%.2f err=%r" % (rc, dt, err))
        rc, out, err, dt = run(["STATUS"])
        check(rc == 4 and 2.95 <= dt < 5, "default 3000 ms: rc=%d dt=%.2f" % (rc, dt))
    finally:
        f.stop()
    f = Fake()
    try:
        rc, out, _, dt = run(["-t", "2000", "T_SLOW", "400"])
        check(rc == 0 and out == b"SLOW-REPLY\n", "slow reply within the timeout: rc=%d dt=%.2f" % (rc, dt))
        rc, out, _, dt = run(["-t", "300", "T_SLOW", "1500"])
        check(rc == 4 and dt < 1.4, "slow reply after the timeout: rc=%d dt=%.2f" % (rc, dt))
        time.sleep(1.5)                 # the late reply goes to a removed socket: no harm
        rc, out, _, _ = run(["PING"])
        check(rc == 0 and out == b"PONG\n", "next command after a late reply")
    finally:
        f.stop()
    check(not leftovers(), "client socket files left: %s" % leftovers())


def t_replies():
    """events skipped; empty, 4 KiB and 64 KiB replies exact; a larger one is an error"""
    f = Fake()
    try:
        rc, out, _, _ = run(["T_EVENTS", "40"])
        check(rc == 0 and out == b"EVENTS-DONE\n", "events before the reply: rc=%d out=%r" % (rc, out[:40]))
        rc, out, _, _ = run(["T_EMPTY"])
        check(rc == 0 and out == b"", "empty reply: rc=%d out=%r" % (rc, out))
        for n in (1, 4096, 65536):
            rc, out, _, _ = run(["T_LEN", str(n)])
            check(rc == 0 and out == b"x" * (n - 1) + b"\n", "%d-byte reply: rc=%d len=%d" % (n, rc, len(out)))
        rc, out, err, _ = run(["T_LEN", "65537"])
        check(rc == 5 and out == b"" and "larger than" in err, "65537-byte reply: rc=%d err=%r" % (rc, err))
    finally:
        f.stop()


def t_command_line():
    """the command as sent; usage errors send nothing"""
    f = Fake()
    try:
        rc, out, _, _ = run(["T_ECHO", "a", "b c", "", "d"])
        check(rc == 0 and out == b"ECHO:T_ECHO a b c  d", "arguments joined with single spaces: %r" % out)
        rc, out, _, _ = run(["--", "T_ECHO", "-x"])
        check(rc == 0 and out == b"ECHO:T_ECHO -x", "-- ends the options: %r" % out)
        rc, out, _, _ = run(["T_ECHO", "-i", "x"])
        check(rc == 0 and out == b"ECHO:T_ECHO -i x", "options only before COMMAND: %r" % out)
        rc, out, _, _ = run(["T_ECHO", "\u00e9\x01"])
        check(rc == 0 and out == b"ECHO:T_ECHO " + "\u00e9\x01".encode(), "bytes passed unchanged: %r" % out)
        long_ok = "T_ECHO " + "y" * (4096 - 7)
        rc, out, _, _ = run([long_ok])
        check(rc == 0 and out == b"ECHO:" + long_ok.encode(), "4096-byte command: rc=%d" % rc)
        before = len(f.requests())
        bad = [[], ["-t", "0", "PING"], ["-t", "60001", "PING"], ["-t", "1x", "PING"], ["-x", "PING"],
               ["-i"], ["-i", "a/b", "PING"], ["-i", "", "PING"], ["-p", "", "PING"], ["ATTACH"],
               ["ATTACH", "x"], [""], ["T_ECHO", "z" * 4090], ["-p", "/" + "d" * 110, "PING"], ["-"]]
        for args in bad:
            rc, out, err, _ = run(args)
            check(rc == 2 and out == b"" and "Usage:" in err, "usage error %r: rc=%d" % ([a[:12] for a in args], rc))
        check(len(f.requests()) == before, "usage errors sent nothing")
        rc, out, err, _ = run(["-h"])
        check(rc == 0 and out.startswith(b"Usage: cctv-wpa ") and err == "", "-h: rc=%d" % rc)
    finally:
        f.stop()
    check(not leftovers(), "client socket files left: %s" % leftovers())


def t_cleanup():
    """the client socket file never outlives the client"""
    f = Fake("--silent")
    try:
        for sig, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130), (signal.SIGHUP, 129)):
            p = subprocess.Popen(CLIENT + ["-t", "20000", "STATUS"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for _ in range(200):        # wait until it is bound and waiting
                if leftovers():
                    break
                time.sleep(0.02)
            check(len(leftovers()) == 1, "client socket while waiting: %s" % leftovers())
            time.sleep(0.2)
            p.send_signal(sig)
            p.communicate(timeout=10)
            check(p.returncode == code and not leftovers(), "signal %d: rc=%s left %s" % (sig, p.returncode, leftovers()))
    finally:
        f.stop()
    f = Fake()
    try:
        cmd = " ".join("'%s'" % a for a in CLIENT)
        rc = subprocess.run(["sh", "-c", "exec %s STATUS >&-" % cmd], stderr=subprocess.PIPE)
        check(rc.returncode == 5 and b"cannot write the reply" in rc.stderr and not leftovers(),
              "stdout closed: rc=%d err=%r" % (rc.returncode, rc.stderr))
        # a socket file left with our pid (a SIGKILLed run): replaced; anything else: untouched
        mk = ("import socket,sys; s=socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.bind(sys.argv[1]); s.close()")
        p = subprocess.run(["sh", "-c", "%s -I -c '%s' /var/run/cctv-wpa-$$ && exec %s STATUS" % (sys.executable, mk, cmd)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        check(p.returncode == 0 and p.stdout == STATES["STATION"].encode() and not leftovers(),
              "stale client socket replaced: rc=%d err=%r left %s" % (p.returncode, p.stderr, leftovers()))
        p = subprocess.run(["sh", "-c", "echo keep > /var/run/cctv-wpa-$$ && exec %s STATUS" % cmd],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        files = leftovers()
        kept = len(files) == 1 and open(files[0]).read() == "keep\n"
        check(p.returncode == 5 and b"cannot bind /var/run/cctv-wpa-" in p.stderr and kept,
              "a regular file at the client path is not removed: rc=%d err=%r" % (p.returncode, p.stderr))
        for x in files:
            os.unlink(x)
    finally:
        f.stop()


def t_full_queue():
    """a wpa_supplicant that does not read (full queue): send waits, then exit 4"""
    os.makedirs(CTRL, exist_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(SOCK)
    filler = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    filler.setblocking(False)
    n = 0
    try:
        while n < 10000:
            filler.sendto(b"x" * 64, SOCK)
            n += 1
    except BlockingIOError:
        pass
    try:
        rc, out, err, dt = run(["-t", "600", "STATUS"])
        check(rc == 4 and 0.55 <= dt < 2.5 and "no reply" in err, "full queue (%d queued): rc=%d dt=%.2f err=%r" % (n, rc, dt, err))
    finally:
        filler.close()
        srv.close()
        os.unlink(SOCK)
    check(not leftovers(), "client socket files left: %s" % leftovers())


def t_parallel():
    """20 clients at once: each gets its own reply"""
    f = Fake()
    try:
        ps = [subprocess.Popen(CLIENT + ["T_ECHO", "n%d" % i], stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(20)]
        outs = [p.communicate(timeout=30) for p in ps]
        ok = all(p.returncode == 0 and o == ("ECHO:T_ECHO n%d" % i).encode() for i, (p, (o, _)) in enumerate(zip(ps, outs)))
        check(ok, "parallel clients: %s" % [(p.returncode, o[:20]) for p, (o, _) in zip(ps, outs)])
    finally:
        f.stop()
    check(not leftovers(), "client socket files left: %s" % leftovers())


TESTS = [t_status_states, t_fail_replies, t_not_running, t_timeout, t_replies, t_command_line, t_cleanup,
         t_full_queue, t_parallel]


def main():
    global CLIENT
    argv = sys.argv[1:]
    only = None
    if argv[:1] == ["-k"]:
        only = set(argv[1].split(","))
        argv = argv[2:]
    if argv[:1] != ["--"] or len(argv) < 2:
        sys.exit(__doc__)
    CLIENT = argv[1:]
    assert os.access("/var/run", os.W_OK), "/var/run is not writable: run test_cctv_wpa.sh"
    for t in TESTS:
        if only and t.__name__[2:] not in only:
            continue
        print("-- %s: %s" % (t.__name__[2:], t.__doc__))
        n = len(failures)
        try:
            t()
        except Exception as e:      # a hung client (subprocess timeout) or a broken setup
            check(False, "%s raised %r" % (t.__name__, e))
        if len(failures) == n:
            print("   ok")
    print("== %s: %d failure(s)" % (" ".join(CLIENT), len(failures)))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
