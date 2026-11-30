#!/usr/bin/env python3
"""cctv-sd SSH runtime test - driven by test_dropbear.sh inside a private user/mount/net/pid/uts
namespace. argv[1] = work dir T; T/root = the unpacked camera rootfs (ARM dropbear, S95ssh,
BusyBox, passwd/shadow, directory modes as in out/rootfs.sq). The supervisor (S95ssh) and every
dropbear process run chrooted there under qemu-arm-static and camera_kernel.py (no IPv6, no
timerfd/eventfd); WSL's OpenSSH client logs in over 127.0.0.1. Last, the image's onvifd (ARM, qemu) drives the same
supervisor through its API (/api/ssh); a turn-on there waits for someone at the camera, confirmed here with the
image's console helper cctv-ssh-confirm. Standard library only."""
import base64, http.client, json, os, re, select, signal, socket, stat, subprocess, sys, time, urllib.parse

T = sys.argv[1]
NATIVE = len(sys.argv) > 2 and sys.argv[2] == "native"   # x86-64 dropbear: real re-exec per connection
R = T + "/root"
PER = R + "/mnt/persist"
C = PER + "/cctv"
D = C + "/ssh"
KEYS = D + "/authorized_keys"
HK = D + "/hostkey_ed25519"
PIDF = R + "/var/run/dropbear.pid"
LOG = R + "/var/log/ssh/current"
KH = T + "/known_hosts"
K = T + "/keys"
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:600]), flush=True)
    return cond


def read(p):
    try:
        return open(p, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""


def write(p, s, mode=None):
    """atomic like onvifd (temp file + rename): S95ssh polls these files"""
    if mode is None:
        mode = stat.S_IMODE(os.stat(p).st_mode) if os.path.exists(p) else 0o600
    with open(p + ".tmp", "w") as f:
        f.write(s)
    os.chmod(p + ".tmp", mode)
    os.replace(p + ".tmp", p)


def session(key="a"):
    """an open login session: the ssh process, once the remote shell has answered"""
    h = ssh("echo started; exec sleep 120", key=key, bg=True)
    r, _, _ = select.select([h.stdout], [], [], 40)
    line = h.stdout.readline().decode(errors="replace").strip() if r else ""
    return h, line == "started"


def mode(p):
    try:
        return stat.S_IMODE(os.stat(p).st_mode)
    except OSError:
        return None


def port_open(port=22):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        return True
    except OSError:
        return False


def wait(cond, secs):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.5)
    return bool(cond())


def listener():
    try:
        return int(read(PIDF).strip())
    except ValueError:
        return 0


def ssh_argv(cmd, key="a", extra=(), port=22, strict="yes"):
    # extra first: for ssh the first value given for an option wins
    a = ["ssh", "-F", "/dev/null", *extra, "-p", str(port), "-i", f"{K}/{key}", "-o", "IdentitiesOnly=yes",
         "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={KH}", "-o", f"StrictHostKeyChecking={strict}",
         "-o", "ConnectTimeout=20", "-o", "LogLevel=ERROR", "root@127.0.0.1"]
    return a + ([cmd] if cmd is not None else [])


def ssh(cmd, key="a", extra=(), inp=None, timeout=90, port=22, strict="yes", bg=False):
    a = ssh_argv(cmd, key, extra, port, strict)
    if bg:
        return subprocess.Popen(a, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        p = subprocess.run(a, input=inp, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace")
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"


def pty(script, key="a", port=22, timeout=90):
    """ssh -tt with the commands typed in; stdin stays open until the remote shell exits (an EOF
    on a terminal session would end it before the commands ran)"""
    p = subprocess.Popen(ssh_argv(None, key, ("-tt",), port), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    p.stdin.write(script)
    p.stdin.flush()
    out, end = b"", time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([p.stdout], [], [], 1)
        if r:
            d = os.read(p.stdout.fileno(), 4096)
            if not d:
                break
            out += d
    p.stdin.close()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    return p.returncode, out.decode(errors="replace"), p.stderr.read().decode(errors="replace")


def keygen(name, typ, bits=None):
    a = ["ssh-keygen", "-q", "-t", typ, "-N", "", "-C", f"test-{name}", "-f", f"{K}/{name}"]
    if bits:
        a[4:4] = ["-b", str(bits)]
    subprocess.run(a, check=True)
    return read(f"{K}/{name}.pub").strip()


def fingerprint(path):
    out = subprocess.run(["ssh-keygen", "-lf", path], capture_output=True, text=True).stdout
    m = re.search(r"SHA256:[A-Za-z0-9+/]+", out)
    return m.group(0) if m else None


def procs_with(tag):
    """pids whose command line contains tag"""
    return [p for p in os.listdir("/proc") if p.isdigit() and tag in read(f"/proc/{p}/cmdline").replace("\0", " ")]


def dropbear_procs():
    return [p for p in os.listdir("/proc") if p.isdigit() and "/usr/sbin/dropbear\0" in read(f"/proc/{p}/cmdline")]


def camera_procs(tag):
    """processes inside the camera (not the test's own ssh clients) whose command line has tag"""
    return [p for p in procs_with(tag) if not read(f"/proc/{p}/cmdline").startswith("ssh\0")]


def supervisor_running():
    return bool(procs_with("S95ssh"))


def supervisors():
    """the S95ssh supervisor loops themselves (not their short-lived $(...) subshells)"""
    s = procs_with("S95ssh")
    ppid = lambda p: (read(f"/proc/{p}/stat").rsplit(")", 1)[-1].split() + ["", ""])[1]
    return sorted(p for p in s if ppid(p) not in s)


def start_supervisor():
    with open(T + "/s95ssh.out", "w") as f:             # not a pipe: the supervisor keeps it open
        subprocess.run(["python3", "-I", f"{T}/camera_kernel.py", "chroot", R, "/etc/init.d/S95ssh", "start"],
                       stdout=f, stderr=subprocess.STDOUT, timeout=60)
    return read(T + "/s95ssh.out")


def command_session(tag, key="b"):
    """an open session running a command WITHOUT a terminal (no SIGHUP when the connection
    closes): a shell loop that only the supervisor's process-group signal can end"""
    h = ssh(f"echo started; while :; do sleep 1; done # {tag}", key=key, bg=True)
    r, _, _ = select.select([h.stdout], [], [], 40)
    line = h.stdout.readline().decode(errors="replace").strip() if r else ""
    return h, line == "started" and bool(camera_procs(tag))


# ----------------------------------------------------------------------------- setup
os.makedirs(K)
pub = {n: keygen(n, t, b) for n, t, b in (("a", "ed25519", None), ("b", "rsa", 3072), ("c", "ecdsa", 256),
                                           ("u", "ed25519", None), ("short", "rsa", 1024))}
out = start_supervisor()
check("S95ssh start returns, supervisor keeps running", "ssh supervisor started" in out and wait(supervisor_running, 5), out)
sup = supervisors()
out = start_supervisor()
time.sleep(1)
check("a second 'S95ssh start' is refused while the supervisor runs (no second one)", "already running" in out
      and len(sup) == 1 and supervisors() == sup, (out, sup, supervisors()))

# ----------------------------------------------------------------------------- off by default
time.sleep(6)
check("off by default: nothing on :22 without camera.conf", not port_open() and read(R + "/tmp/ssh_state").strip() == "off",
      read(R + "/tmp/ssh_state"))
os.makedirs(C, exist_ok=True)
os.chmod(C, 0o777)                                       # deliberately sloppy: S95ssh must fix it
write(C + "/camera.conf", "name=cctv-test\nssh=1\n")
time.sleep(7)
check("ssh=1 but no authorized_keys: still off", not port_open())

# ----------------------------------------------------------------------------- start
os.makedirs(D)
os.chmod(D, 0o777)
write(KEYS, pub["a"] + "\n" + pub["b"] + "\n" + pub["c"] + "\n" + pub["short"] + "\n", 0o666)
t0 = time.time()
up = wait(port_open, 25)
check(f"ssh=1 + a key: dropbear listening on :22 ({time.time() - t0:.1f} s)", up, read(R + "/tmp/ssh_state"))
if not up:
    print(read(LOG)[-3000:])
    sys.exit(1)
check("state file says running", wait(lambda: read(R + "/tmp/ssh_state").strip() == "running on :22", 10),
      read(R + "/tmp/ssh_state"))
check("every directory on the authorized_keys path is go-w (/, /mnt, /mnt/persist, cctv)",
      all(mode(p) is not None and not mode(p) & 0o022 for p in (R, R + "/mnt", PER, C)),
      [(p, oct(mode(p) or 0)) for p in (R, R + "/mnt", PER, C)])
check("ssh dir 0700, authorized_keys 0600, host key 0600, host .pub 0644",
      (mode(D), mode(KEYS), mode(HK), mode(HK + ".pub")) == (0o700, 0o600, 0o600, 0o644),
      [oct(mode(p) or 0) for p in (D, KEYS, HK, HK + ".pub")])
hpub = read(HK + ".pub").strip()
check("hostkey_ed25519.pub is one 'ssh-ed25519 <base64>' line", re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+=*", hpub), hpub)
check("root keeps a locked password ('*' in /etc/shadow)", read(R + "/etc/shadow").startswith("root:*:"), read(R + "/etc/shadow"))

# ----------------------------------------------------------------------------- logins
rc, o, e = ssh("id; uname -m; echo ok", strict="accept-new")
check("key login (ed25519) runs 'id; uname -m; echo ok' as root on ARM",
      rc == 0 and "uid=0(root) gid=0(root)" in o and "armv7l" in o and o.strip().endswith("ok"), (rc, o, e))
kh = read(KH).split()
check("the host key the client saw is hostkey_ed25519.pub", len(kh) >= 3 and kh[1:3] == hpub.split()[:2], (kh, hpub))
check("host fingerprint: ssh-keygen -lf of .pub == known_hosts", fingerprint(HK + ".pub") and
      fingerprint(HK + ".pub") == fingerprint(KH), (fingerprint(HK + ".pub"), fingerprint(KH)))
for k, name in (("b", "rsa-3072"), ("c", "ecdsa-p256")):
    rc, o, e = ssh("echo key-ok", key=k)
    check(f"key login ({name})", rc == 0 and "key-ok" in o, (rc, o, e))
rc, o, e = ssh("echo key-ok", key="short")
check("RSA-1024 key in authorized_keys is still refused (dropbear MIN_RSA_KEYLEN 2048)",
      rc == 255 and "key-ok" not in o, (rc, o, e))
rc, o, e = pty(b"readlink /proc/self/fd/0\necho pty-$((6*7))\nexit\n")       # (no tty applet)
check("interactive PTY session (ssh -tt): the shell's stdin is /dev/pts/N", re.search(r"\n/dev/pts/\d+\r?\n", o)
      and "pty-42" in o and rc == 0, (rc, o[-400:], e))
rc, o, e = ssh('echo "$HOME $PATH"; sh -l -c \'echo "login $HOME $PATH"\'')
check("HOME=/root, PATH=/usr/sbin:/usr/bin:/sbin:/bin (command and login shell)",
      "/root /usr/sbin:/usr/bin:/sbin:/bin" in o and "login /root /usr/sbin:/usr/bin:/sbin:/bin" in o, (rc, o, e))

rc, o, e = ssh("echo in", extra=("-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password,keyboard-interactive",
                                 "-o", "NumberOfPasswordPrompts=1"))
check("password / keyboard-interactive login refused, only 'publickey' offered",
      rc == 255 and "Permission denied (publickey)" in e, (rc, o, e))
rc, o, e = ssh("echo in", key="u")
check("unknown key refused", rc == 255 and "Permission denied (publickey)" in e and "in" not in o, (rc, o, e))

# ----------------------------------------------------------------------------- no forwarding
rc, o, e = ssh(None, extra=("-W", "127.0.0.1:22"), inp=b"")
check("stdio forwarding (-W, direct-tcpip) refused", rc == 255 and "forwarding failed" in e, (rc, o, e))
fw = ssh(None, extra=("-N", "-o", "LogLevel=INFO", "-L", "127.0.0.1:2222:127.0.0.1:22"), bg=True)
time.sleep(4)
banner = b""
try:
    s = socket.create_connection(("127.0.0.1", 2222), timeout=5)
    s.settimeout(8)
    banner = s.recv(64)
    s.close()
except OSError as x:
    banner = str(x).encode()
fw.terminate()
_, fe = fw.communicate(timeout=10)
check("-L local forwarding refused (no SSH banner through the tunnel)", not banner.startswith(b"SSH-") and
      b"open failed" in fe, (banner, fe[-300:]))
rc, o, e = ssh("true", extra=("-o", "ExitOnForwardFailure=yes", "-R", "127.0.0.1:2223:127.0.0.1:22"))
check("-R remote forwarding refused", rc == 255 and "forwarding failed" in e and not port_open(2223), (rc, o, e))
rc, o, e = ssh("true", extra=("-o", "ExitOnForwardFailure=yes", "-R", "/tmp/fw.sock:127.0.0.1:22"))
check("-R unix-socket forwarding refused", rc == 255 and "forwarding failed" in e and not os.path.exists(R + "/tmp/fw.sock"), (rc, o, e))
agent = subprocess.run(["ssh-agent", "-a", T + "/agent.sock", "-s"], capture_output=True, text=True).stdout
env = dict(os.environ, **dict(re.findall(r"(SSH_AUTH_SOCK|SSH_AGENT_PID)=([^;]+);", agent)))
p = subprocess.run(["ssh", "-F", "/dev/null", "-A", "-i", f"{K}/a", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                    "-o", f"UserKnownHostsFile={KH}", "root@127.0.0.1", 'echo "agent=${SSH_AUTH_SOCK:-none}"'],
                   capture_output=True, text=True, env=env, timeout=90)
check("agent forwarding not available (-A)", "agent=none" in p.stdout, (p.stdout, p.stderr))
if env.get("SSH_AGENT_PID"):
    os.kill(int(env["SSH_AGENT_PID"]), signal.SIGTERM)

# ----------------------------------------------------------------------------- scp
blob = os.urandom(300 * 1024)
write(T + "/up.bin", "")
open(T + "/up.bin", "wb").write(blob)
base = ["scp", "-O", "-F", "/dev/null", "-P", "22", "-i", f"{K}/a", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        "-o", f"UserKnownHostsFile={KH}", "-q"]
p = subprocess.run(base + [T + "/up.bin", "root@127.0.0.1:/tmp/up.bin"], capture_output=True, timeout=120)
check("scp -O upload (300 KiB)", p.returncode == 0 and open(R + "/tmp/up.bin", "rb").read() == blob, p.stderr[-300:])
p = subprocess.run(base + ["root@127.0.0.1:/tmp/up.bin", T + "/down.bin"], capture_output=True, timeout=120)
check("scp -O download, identical bytes", p.returncode == 0 and open(T + "/down.bin", "rb").read() == blob, p.stderr[-300:])
p = subprocess.run(base + ["root@127.0.0.1:/etc/sd-image-version", T + "/v.txt"], capture_output=True, timeout=120)
check("scp -O of a file from the read-only image", p.returncode == 0 and read(T + "/v.txt").startswith("cctv-sd v0.8"), p.stderr)

# ----------------------------------------------------------------------------- syscalls (camera kernel)
# A second dropbear with qemu's syscall trace on (same seccomp filter: no IPv6/timerfd/eventfd),
# one command + one PTY session through it. (Native run: no qemu to trace with - the seccomp
# filter alone shows it; the ARM run of this test traces.)
if NATIVE:
    print("     note: native dropbear - syscall trace skipped (it is part of the ARM run)", flush=True)
else:
    trace = open(T + "/strace.log", "wb")
    aud = subprocess.Popen(["python3", "-I", f"{T}/camera_kernel.py", "env", "QEMU_STRACE=1", "chroot", R,
                            "/usr/sbin/dropbear", "-F", "-E", "-s", "-j", "-k", "-p", "2022", "-r",
                            "/mnt/persist/cctv/ssh/hostkey_ed25519", "-D", "/mnt/persist/cctv/ssh", "-P",
                            "/var/run/audit.pid", "-T", "3"], stdout=trace, stderr=trace)
    wait(lambda: port_open(2022), 30)
    rc1, o1, _ = ssh("echo traced", port=2022)
    rc2, o2, _ = pty(b"echo pty-$((5*5))\nexit\n", port=2022)
    aud.terminate()
    aud.wait(timeout=20)
    trace.close()
    tr = read(T + "/strace.log")
    names = sorted(set(re.findall(r"^\d+ ([a-z_0-9]+)\(", tr, re.M)))
    check("traced instance (no IPv6, no timerfd/eventfd): login + PTY work", rc1 == 0 and "traced" in o1 and "pty-25" in o2,
          (rc1, o1, o2))
    forbidden = {"timerfd_create", "timerfd_settime", "eventfd", "eventfd2", "signalfd", "signalfd4", "epoll_create",
                 "epoll_create1", "epoll_ctl", "epoll_wait", "epoll_pwait", "inotify_init", "inotify_init1"}
    check("no timerfd/eventfd/signalfd/epoll/inotify call at all", names and not forbidden & set(names), forbidden & set(names))
    v6 = re.findall(r"socket\((?:PF_INET6|10),.*", tr)               # qemu prints AF_INET6 as 10
    check("the IPv6 listen socket fails (EAFNOSUPPORT, as on the camera) and IPv4 is used",
          v6 and all("errno=97" in l for l in v6), re.findall(r"^\d+ socket\(.*", tr, re.M)[:6])
    print("     syscalls used by dropbear (server + session):", " ".join(names), flush=True)

# ----------------------------------------------------------------------------- revocation
lpid = listener()
held, ok = session("a")
check("background session (key a) is open", ok and held.poll() is None)
write(KEYS, pub["b"] + "\n" + pub["c"] + "\n")         # remove key a, keep b and c
gone = wait(lambda: held.poll() is not None, 20)
check("removing a key ends the open sessions", gone)
rc, o, e = ssh("echo in", key="a")
check("the removed key no longer logs in", rc == 255 and "Permission denied" in e, (rc, o, e))
rc, o, e = ssh("echo in-b", key="b")
check("the remaining key still logs in, listener unchanged", rc == 0 and "in-b" in o and listener() == lpid, (rc, o, e, lpid, listener()))
if NATIVE:                                               # dropbear re-ran itself for this connection
    h = ssh("echo started; exec sleep 4", key="b", bg=True)
    r, _, _ = select.select([h.stdout], [], [], 40)
    ok = bool(r) and h.stdout.readline().decode(errors="replace").strip() == "started"
    conn = [p for p in dropbear_procs() if int(p) != lpid]
    argv = [read(f"/proc/{p}/cmdline").split("\0") for p in conn]
    check("re-exec: each connection runs a fresh dropbear image ('-2 <fd>' appended, argv[0] kept)", ok and argv
          and all(a[0] == "/usr/sbin/dropbear" and "-2" in a for a in argv) and "fexecve failed" not in read(LOG),
          (argv, read(LOG)[-500:]))
    h.wait(timeout=30)                                   # (ends by itself: nothing left behind)
held, ok = command_session("mark-revoke", key="b")
check("a session running a command without a terminal is open (key b)", ok and held.poll() is None)
write(KEYS, pub["c"] + "\n")                             # remove key b
check("removing a key also ends what its sessions run without a terminal (process group)",
      wait(lambda: held.poll() is not None and not camera_procs("mark-revoke"), 20), camera_procs("mark-revoke"))
write(KEYS, pub["b"] + "\n" + pub["c"] + "\n")           # key b back for the rest
time.sleep(6)

# ----------------------------------------------------------------------------- restart after a crash
os.kill(lpid, signal.SIGKILL)
back = wait(lambda: listener() not in (0, lpid) and port_open(), 25)
check("dropbear killed -> restarted by the supervisor", back, (lpid, listener()))
rc, o, e = ssh("echo again", key="b")
check("same host key after the restart (strict known_hosts)", rc == 0 and "again" in o, (rc, o, e))

# ----------------------------------------------------------------------------- dropbear's own path checks
os.chmod(D, 0o770)
rc, o, e = ssh("echo in", key="b")
# the refusal reaches the log through S95ssh's log pipe, which can lag behind the client's exit under qemu
# (a v0.8 review run read the log too early): wait for the line, a few seconds at most
check("a group-writable key folder makes dropbear refuse the keys", rc == 255 and
      wait(lambda: "must be owned by user or root, and not writable by group or others" in read(LOG), 10), (rc, e))
os.chmod(D, 0o700)
rc, o, e = ssh("echo in", key="b")
check("...and logins work again once it is 0700", rc == 0 and "in" in o, (rc, o, e))

# ----------------------------------------------------------------------------- stop / disable
write(KEYS, "")
down = wait(lambda: not port_open() and read(R + "/tmp/ssh_state").startswith("off"), 20)
check("last key removed -> dropbear stopped", down and "no key" in read(R + "/tmp/ssh_state"), read(R + "/tmp/ssh_state"))
write(KEYS, pub["a"] + "\n")
check("key added again -> running again", wait(port_open, 25))
check("host key kept (same fingerprint) until a factory reset", fingerprint(HK + ".pub") == fingerprint(KH))
held, ok = session("a")
held2, ok2 = command_session("mark-disable", key="a")
check("background sessions open before disabling (one with a command, no terminal)", ok and ok2)
write(C + "/camera.conf", "name=cctv-test\nssh=0\n")
check("ssh=0 -> dropbear and the open session stopped", wait(lambda: not port_open() and held.poll() is not None
      and "disabled" in read(R + "/tmp/ssh_state"), 20), (read(R + "/tmp/ssh_state"), held.poll()))
check("no dropbear process left", not dropbear_procs())
check("...and nothing the sessions ran is left (no 'sleep 120', no command loop)",
      wait(lambda: held2.poll() is not None and not camera_procs("mark-disable") and not camera_procs("sleep 120"), 10),
      (camera_procs("mark-disable"), camera_procs("sleep 120")))

# camera.conf is read exactly like onvifd reads it ("enabled" in /api/ssh): the last ssh= line, value 1
for conf, name in (("ssh=1\nssh=yes\n", "a later line 'ssh=yes'"), ("ssh=1 \n", "'ssh=1 ' (trailing space)"),
                   ("ssh=1\r\n", "'ssh=1' with CRLF")):
    write(C + "/camera.conf", "name=cctv-test\nssh=1\n")
    up_ = wait(port_open, 25)
    write(C + "/camera.conf", "name=cctv-test\n" + conf)
    check(f"S95ssh reads camera.conf like onvifd: {name} means off", up_ and wait(lambda: not port_open()
          and "disabled" in read(R + "/tmp/ssh_state"), 20), read(R + "/tmp/ssh_state"))

# the open setup hotspot is up (S99network, only after a factory reset): no SSH, whatever camera.conf says
write(C + "/camera.conf", "name=cctv-test\nssh=1\n")
up_ = wait(port_open, 25)
write(R + "/tmp/net_mode", "setup\n")
check("setup hotspot up -> dropbear stopped, although ssh=1 and a key is installed", up_ and
      wait(lambda: not port_open() and "setup hotspot" in read(R + "/tmp/ssh_state"), 20), read(R + "/tmp/ssh_state"))
write(R + "/tmp/net_mode", "station\n")
check("...and back on the home network it runs again", wait(port_open, 25), read(R + "/tmp/ssh_state"))

# a restarted supervisor takes over the running dropbear (and stops it when SSH is turned off)
write(C + "/camera.conf", "name=cctv-test\nssh=1\n")
check("enabled again", wait(port_open, 25))
for p in procs_with("S95ssh"):
    try:
        os.kill(int(p), signal.SIGKILL)
    except ProcessLookupError:                           # a subshell that just ended
        pass
wait(lambda: not supervisor_running(), 5)
out = start_supervisor()
time.sleep(6)
write(C + "/camera.conf", "name=cctv-test\nssh=0\n")
check("supervisor killed + started again: it adopts the running dropbear and stops it on ssh=0",
      "supervisor started" in out and wait(lambda: not port_open() and not dropbear_procs(), 20),
      (out, read(R + "/tmp/ssh_state")))

# an unreadable host key is replaced - but only after 3 failed reads - and kept as .bad
old_hfp = fingerprint(HK + ".pub")
write(HK, "garbage, not a key\n", 0o600)
write(C + "/camera.conf", "name=cctv-test\nssh=1\n")
check("an unreadable host key is replaced by a new one, the old file kept as hostkey_ed25519.bad",
      wait(port_open, 30) and read(HK + ".bad") == "garbage, not a key\n" and mode(HK) == 0o600
      and fingerprint(HK + ".pub") not in (None, old_hfp), (read(HK + ".bad"), fingerprint(HK + ".pub"), old_hfp))

# S95ssh checks the switch again after prepare(), right before it starts dropbear: a start decided just
# before SSH was turned off never brings dropbear up (onvifd stops a running dropbear itself; a start
# already under way would undo that). An unreadable host key makes prepare() take over 2 s (3 reads,
# 1 s apart): SSH is turned off as soon as prepare() is seen reading it.
write(C + "/camera.conf", "name=cctv-test\nssh=0\n")
off_ok = wait(lambda: not port_open() and "disabled" in read(R + "/tmp/ssh_state"), 20)
write(HK, "garbage again\n", 0o600)
write(C + "/camera.conf", "name=cctv-test\nssh=1\n")
seen, end = False, time.time() + 30
while not seen and time.time() < end:
    seen = bool(procs_with("dropbearkey")) or read(HK + ".bad") == "garbage again\n"
    if not seen:
        time.sleep(0.01)
write(C + "/camera.conf", "name=cctv-test\nssh=0\n")
opened, end = False, time.time() + 12
while not opened and time.time() < end:
    opened = port_open()
    time.sleep(0.1)
check("a start under way when SSH is turned off does not bring dropbear up (S95ssh re-checks after prepare)",
      off_ok and seen and not opened and not dropbear_procs() and read(R + "/tmp/ssh_state").startswith("off"),
      (off_ok, seen, opened, read(R + "/tmp/ssh_state")))
write(C + "/camera.conf", "name=cctv-test\nssh=1\n")

# ----------------------------------------------------------------------------- factory reset
check("enabled again", wait(port_open, 25))
p = subprocess.run(["chroot", R, "/usr/sbin/cctv-factory-reset"], capture_output=True, timeout=60)
check("factory reset -> dropbear stopped", wait(lambda: not port_open(), 20), p.stderr)
check("factory reset deleted keys + host key (all SSH access revoked)", not os.path.exists(D) and os.path.isdir(C))
rc, o, e = ssh("echo in", key="a", extra=("-o", "ConnectTimeout=5"))
check("no login possible after the reset", rc == 255, (rc, o, e))

# ----------------------------------------------------------------------------- end to end with onvifd
# The image's own onvifd manages SSH through its API (as the web page will): S95ssh must start
# dropbear with exactly the key line onvifd wrote, and stop / revoke as the API says. Turning it on
# needs a confirmation at the camera (the button, or cctv-ssh-confirm on the console: used here).
old_fp = fingerprint(KH)
KH = T + "/known_hosts.e2e"                              # the reset made a new host key
write(R + "/tmp/net_mode", "station\n")
olog = open(T + "/onvifd.log", "wb")
onv = subprocess.Popen(["chroot", R, "/usr/libexec/qemu-arm-static", "/usr/sbin/onvifd", "8080"],
                       env=dict(os.environ, ONVIF_IFACE="wlan0"), stdout=olog, stderr=olog)
AUTH = "Basic " + base64.b64encode(b"admin:e2e-secret-1").decode()


def api(method, path, data=None, auth=AUTH):
    c = http.client.HTTPConnection("127.0.0.1", 8080, timeout=30)
    h = {"X-CCTV-Request": "1", "Content-Type": "application/x-www-form-urlencoded"}
    if auth:
        h["Authorization"] = auth
    c.request(method, path, urllib.parse.urlencode(data) if data is not None else None, h)
    r = c.getresponse()
    body = r.read()
    c.close()
    try:
        return r.status, json.loads(body)
    except ValueError:
        return r.status, {"raw": body[:200]}


check("onvifd (from the image) answers", wait(lambda: port_open(8080), 30))
st, j = api("POST", "/api/ssh", {"add_key": pub["a"]}, auth=None)
check("e2e: without a camera password the API refuses SSH keys (403)", st == 403, (st, j))
st, j = api("POST", "/api/config", {"admin_user": "admin", "admin_pass": "e2e-secret-1"}, auth=None)
check("e2e: camera password set", st == 200, (st, j))
st, j = api("POST", "/api/ssh", {"add_key": pub["a"] + "\n"})
st2, j2 = api("POST", "/api/ssh", {"enabled": "1"})
check("e2e: POST add_key + enabled=1 -> only a 2-minute turn-on window, SSH still off", st == 200 and st2 == 200
      and j2.get("enabled") is False and 100 <= (j2.get("confirm_s") or 0) <= 120, (st, j, st2, j2))
time.sleep(6)                                            # more than one supervisor pass (5 s)
check("e2e: ...dropbear does not start before someone at the camera confirms it", not port_open()
      and api("GET", "/api/ssh")[1].get("running") is False, read(R + "/tmp/ssh_state"))


def confirm_helper():
    """the image's console helper, run inside the image like on the camera's serial console"""
    p = subprocess.run(["chroot", R, "/usr/sbin/cctv-ssh-confirm"], capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


write(R + "/tmp/victim", "keep me\n", 0o644)             # a symlink planted at the flag path is never followed
os.symlink("/tmp/victim", R + "/tmp/cctv-ssh-confirm")
rc, out = confirm_helper()
check("e2e: cctv-ssh-confirm confirms it (a symlink planted at its flag path is replaced, its target untouched)",
      rc == 0 and "SSH turned on" in out and read(R + "/tmp/victim") == "keep me\n"
      and not os.path.lexists(R + "/tmp/cctv-ssh-confirm"), (rc, out, read(R + "/tmp/victim")))
check("e2e: S95ssh starts dropbear -> /api/ssh running: true", wait(lambda: api("GET", "/api/ssh")[1].get("running") is True, 30))
rc, out = confirm_helper()
check("e2e: cctv-ssh-confirm while SSH is on: 'already on', nothing else", rc == 0 and "already on" in out
      and not os.path.lexists(R + "/tmp/cctv-ssh-confirm"), (rc, out))
rc, o, e = ssh("id; uname -m; echo ok", strict="accept-new")
check("e2e: login with the key added through the API", rc == 0 and "uid=0(root)" in o and o.strip().endswith("ok"), (rc, o, e))
st, j = api("GET", "/api/ssh")
check("e2e: host_fingerprint = the key the client saw (ssh-keygen -lf), a new one after the reset",
      j.get("host_fingerprint") == fingerprint(KH) and j.get("host_fingerprint") != old_fp, (j.get("host_fingerprint"), fingerprint(KH), old_fp))
fpa = [k["fingerprint"] for k in j.get("keys", [])]
check("e2e: /api/ssh lists the key with ssh-keygen's fingerprint", fpa == [fingerprint(f"{K}/a.pub")], (fpa, fingerprint(f"{K}/a.pub")))
st, d = api("GET", "/api/debug")
check("e2e: /api/debug ssh = 'running on :22, 1 key'", d.get("ssh") == "running on :22, 1 key", d.get("ssh"))
held, ok = session("a")
st, j = api("POST", "/api/ssh", {"add_key": pub["b"]})
st, j = api("POST", "/api/ssh", {"remove_key": fpa[0]})
# S95ssh ends the sessions at its next pass (every 5 s); under qemu on a busy host a pass can take
# much longer (one v0.8 integration run, with other suites in parallel, missed 20 s). 45 s still
# proves the removal ended it: the session itself would run 120 s.
check("e2e: remove_key through the API ends the open session", st == 200 and ok and wait(lambda: held.poll() is not None, 45), (st, j))
rc, o, e = ssh("echo in", key="a")
rc2, o2, e2 = ssh("echo in-b", key="b")
check("e2e: removed key refused, the other key logs in", rc == 255 and rc2 == 0 and "in-b" in o2, (rc, e, rc2, e2))
# a hand-made file with old-Mac line ends (CR only): dropbear reads two keys - the page must list both
saved = read(KEYS)
write(KEYS, pub["b"] + "\r" + pub["c"])
st, j = api("GET", "/api/ssh")
rc, o, e = ssh("echo in-c", key="c")
check("e2e: CR-separated authorized_keys: dropbear accepts the 2nd key and /api/ssh lists both",
      rc == 0 and "in-c" in o and [k["fingerprint"] for k in j.get("keys", [])] ==
      [fingerprint(f"{K}/b.pub"), fingerprint(f"{K}/c.pub")], (rc, e, j.get("keys")))
write(KEYS, saved)
# Turning SSH off through the API stops dropbear at once (onvifd ends it before the reply), not at
# S95ssh's next pass up to 5 s later. Checked within 0.3 s of the reply.
held, ok = session("b")
st, j = api("POST", "/api/ssh", {"enabled": "0"})
gone = wait(lambda: not port_open(), 0.3)
check("e2e: enabled=0 through the API stops dropbear at once (the listener and the open session)", st == 200 and ok
      and gone and wait(lambda: held.poll() is not None, 5) and not dropbear_procs()
      and api("GET", "/api/ssh")[1].get("running") is False, (st, j, ok, gone, dropbear_procs()))
time.sleep(6)                                            # a supervisor pass: it must not start it again
check("e2e: ...and S95ssh leaves it off", not port_open() and read(R + "/tmp/ssh_state").startswith("off"),
      read(R + "/tmp/ssh_state"))
st, j = api("POST", "/api/ssh", {"enabled": "1"})
rc, out = confirm_helper()
check("e2e: enabled=1 again + cctv-ssh-confirm -> running", st == 200 and (j.get("confirm_s") or 0) > 0 and rc == 0
      and wait(lambda: api("GET", "/api/ssh")[1].get("running") is True, 30), (st, j, rc, out))
# Removing the password opens the API to the whole LAN with that very reply. Dropbear must be gone
# before it - also a connection that has not logged in yet - or a stranger could set a password of
# their own, add a key and log in during the seconds until S95ssh's next pass.
pre = socket.create_connection(("127.0.0.1", 22), timeout=20)
banner = pre.recv(64)                                    # a connection process, not logged in yet
held, ok = session("b")
st, j = api("POST", "/api/config", {"clear_auth": "1"})
gone = wait(lambda: not port_open(), 0.3)
pre.settimeout(2)
eof = False
try:
    while not eof:                                       # the rest of the server's KEXINIT, then EOF
        eof = pre.recv(4096) == b""
except socket.timeout:
    pass
except OSError:
    eof = True                                           # reset: closed as well
pre.close()
check("e2e: removing the camera password stops dropbear at once: listener, a connection not logged in yet, the "
      "open session", st == 200 and "SSH was turned off" in j.get("msg", "") and banner.startswith(b"SSH-2.0-")
      and gone and eof and ok and wait(lambda: held.poll() is not None, 5) and not dropbear_procs(),
      (st, j, banner, gone, eof, ok, dropbear_procs()))
STRANGER = "Basic " + base64.b64encode(b"admin:stranger-pw-1").decode()
st2, j2 = api("POST", "/api/config", {"admin_user": "admin", "admin_pass": "stranger-pw-1"}, auth=None)
st3, j3 = api("POST", "/api/ssh", {"add_key": pub["u"]}, auth=STRANGER)
rc, o, e = ssh("echo in", key="u", extra=("-o", "ConnectTimeout=5"))
check("e2e: ...so a stranger who then sets a password of their own and adds a key gets no login", st2 == 200
      and st3 == 200 and rc == 255 and "in" not in o and api("GET", "/api/ssh", auth=STRANGER)[1].get("enabled") is False,
      (st2, st3, j3.get("msg"), rc, e))
rc, out = confirm_helper()
check("e2e: cctv-ssh-confirm with no request waiting: says so, changes nothing, leaves no flag", rc == 1
      and "No SSH turn-on request is waiting" in out and not os.path.lexists(R + "/tmp/cctv-ssh-confirm")
      and "ssh=1" not in read(C + "/camera.conf"), (rc, out))
onv.terminate()
onv.wait(timeout=20)

info = read(LOG)
print("     note:", "re-exec fell back to fork (no binfmt_misc under qemu; native exec on the camera)"
      if "fexecve failed" in info else "re-exec active")
bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
