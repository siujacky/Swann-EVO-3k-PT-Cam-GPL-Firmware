#!/usr/bin/env python3
"""host_tests.py - driver for host_tests.sh (runs inside its namespace; standard library only).

usage: host_tests.py WORKDIR BINARY [--not-shipped]

1. artifact   static ARM EABI5 hard-float Cortex-A7 executable, no interpreter, no build paths, none
              of audit.sh's backdoor markers, no wolfSSL/OpenSSL; SHA-256 + size as in build-info.txt
2. cli        -v, -h (drivers exactly nl80211 + wext; the options S99network uses), -L, a bad option
3. s99network the real S99network functions (wpa_start, ap_start, ap_alive, scan_networks) run under
              the camera's BusyBox ash; a wrapper records every wpa_supplicant call (argv, the config
              file, output, exit status) and runs the real binary (as a process named wpa_supplicant,
              like on the camera, so S99network's `killall wpa_supplicant` and onvifd's process check
              see it). Here nl80211 cannot work (stock qemu-user refuses generic netlink; WSL has no
              cfg80211 loaded): it must fail at the driver, never at the command line or the config,
              and wpa_start must fall back to wext exactly as on the camera. The wext driver starts on
              the dummy wlan0 (its ioctls fail, the daemon still runs), which gives a real daemon:
4. ctrl       onvifd's own client (wpactl_min.c, unchanged, ARM) against that daemon's control socket
              /var/run/wpa_supplicant/wlan0: PING, STATUS, SCAN, SCAN_RESULTS, SIGNAL_POLL, the reply
              formats and onvifd's parsers on them; then S99network's killall stops it (SIGTERM, socket
              removed), and -B / -P behave (daemon pid in the pid file)
5. parse      2.12's check mode (-c without -i) with -dd -K on the files S99network wrote and on the
              network blocks onvifd writes (setup page, web UI, restore): every field as intended
              (SSID bytes, scan_ssid, key_mgmt, the PSK passed through unchanged = PBKDF2 of the
              passphrase, mode=2, frequency=2437); the filter switch drop_unicast_ip_in_l2_multicast;
              the vendor app's own templates (what this build accepts / rejects); broken files must
              be rejected
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time

T, BIN = sys.argv[1], sys.argv[2]
SHIPPED = "--not-shipped" not in sys.argv[3:]
HERE = os.path.dirname(os.path.abspath(__file__))
SD = os.path.abspath(os.path.join(HERE, "..", ".."))
CK = os.path.join(HERE, "camera_kernel.py")
BB = os.path.join(SD, "busybox", "busybox")
S99 = os.path.join(SD, "overlay", "etc", "init.d", "S99network")
PROBE = os.path.join(T, "wpactl_probe")
QEMU = shutil.which("qemu-arm-static")
VER = "2.12"
CTRL = b"ctrl_interface=/var/run/wpa_supplicant\n"
SOCK = "/var/run/wpa_supplicant/wlan0"
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:900]), flush=True)
    return cond


def run(cmd, timeout=60, **kw):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, **kw)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def wpas(*args):
    """the binary under qemu-arm-static + the camera-kernel seccomp filter"""
    return run([sys.executable, "-I", CK, QEMU, BIN] + list(args))


def pbkdf2_psk(passphrase, ssid):
    return hashlib.pbkdf2_hmac("sha1", passphrase.encode(), ssid, 4096, 32).hex()


def onvifd_block(ssid_b, psk_hex=None):
    """write_wpa_try() / import_settings() output, byte for byte, as S99network hands it over
    (ctrl_interface first). The #ssid= comment is the raw SSID with bytes < 0x20 and 0x7f as '?'."""
    shown = bytes(b if b >= 0x20 and b != 0x7f else 0x3f for b in ssid_b)
    body = b"#ssid=" + shown + b"\nnetwork={\n\tssid=" + ssid_b.hex().encode() + b"\n\tscan_ssid=1\n"
    body += (b"\tkey_mgmt=WPA-PSK\n\tpsk=" + psk_hex.encode() + b"\n") if psk_hex else b"\tkey_mgmt=NONE\n"
    return CTRL + body + b"}\n"


def wpa_pids():
    """live processes named wpa_supplicant (what BusyBox killall matches). Zombies are skipped: musl's
    daemon() forks twice, and this namespace's pid 1 (bash) does not reap the orphaned middle process
    the way the camera's init does."""
    pids = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                st = open("/proc/%s/stat" % d).read()
                if st[st.index("(") + 1:st.rindex(")")] == "wpa_supplicant" and st[st.rindex(")") + 2] != "Z":
                    pids.append(int(d))
            except (OSError, ValueError):
                pass
    return pids


def probe(*cmds, timeout_ms=1500):
    rc, out = run([QEMU, PROBE, "/var/run/wpa_supplicant", "wlan0", "/tmp", str(timeout_ms)] + list(cmds), timeout=60)
    lines = [l for l in out.splitlines() if l.startswith("{")]
    try:
        return [json.loads(l) for l in lines], out
    except ValueError:
        return [], out


# ------------------------------------------------------------------------------- 1. artifact
print("== artifact")
rc, hdr = run(["readelf", "-hlW", BIN])
check("ELF32 ARM executable (EXEC, not PIE)", "ELF32" in hdr and "Machine:                           ARM" in hdr
      and "EXEC (Executable file)" in hdr, hdr[:400])
check("static: no program interpreter, no dynamic section", "INTERP" not in hdr and "DYNAMIC" not in hdr, hdr)
rc, attrs = run(["readelf", "-A", BIN])
check("hard-float ABI (VFP registers) for Cortex-A7", "Tag_ABI_VFP_args: VFP registers" in attrs
      and re.search(r'Tag_CPU_name: "cortex-a7"', attrs, re.I), attrs)
data = open(BIN, "rb").read()
check("no build paths inside (/home/, /mnt/c, /tmp/)", not re.search(rb"/home/|/mnt/c/|/tmp/cctv", data))
markers = [b"godmode", b"passwd_god", b"enableGodMode", b"telnetd", b"remote_console", b"cmd_exe", b"SwannAgent",
           b"P2PTunnel", b"nc -l", b"tftpd", b"iperf3", b"8188_sta.sh", b"agent/config", b"dev.ini"]
found = [m.decode() for m in markers if m in data]
check("none of audit.sh's backdoor / cloud markers", not found, found)
check("no wolfSSL / OpenSSL inside (internal crypto only)", b"wolfSSL" not in data and b"OpenSSL" not in data)
if SHIPPED:
    info = open(os.path.join(HERE, "..", "build-info.txt")).read()
    m = re.search(r"^binary: (\d+) bytes, static, stripped, sha256 ([0-9a-f]{64})$", info, re.M)
    check("SHA-256 and size equal build-info.txt", m and m.group(2) == hashlib.sha256(data).hexdigest()
          and int(m.group(1)) == len(data), (m and m.groups(), hashlib.sha256(data).hexdigest(), len(data)))

# ------------------------------------------------------------------------------------ 2. cli
print("== command line")
rc, out = wpas("-v")
check("-v: wpa_supplicant v%s, exit 0" % VER, rc == 0 and out.splitlines()[:1] == ["wpa_supplicant v" + VER], out)
rc, out = wpas("-h")
sect = out.split("\ndrivers:\n", 1)[1].split("\noptions:\n", 1)[0] if "\ndrivers:\n" in out else ""
drivers = re.findall(r"^  (\S+) = ", sect, re.M)
check("-h: drivers are exactly nl80211 and wext", drivers == ["nl80211", "wext"], out[:900])
for opt in ("-B = run daemon in the background", "-c = Configuration file", "-D = driver name",
            "-i = interface name", "-P = PID file", "-f = log output to debug file instead of stdout",
            "-d = increase debugging verbosity"):
    check("-h lists " + opt.split(" =")[0] + " (" + opt.split("= ")[1] + ")", opt in out, out[-900:])
check("-h: no D-Bus (-u), syslog (-s) or P2P (-m) options", not re.search(r"^  -[usm] = ", out, re.M), out)
rc, out = wpas("-L")
check("-L: BSD licence text", rc == 0 and "Redistribution and use in source and binary forms" in out, out[:300])
rc, out = wpas("-Z", "-i", "wlan0", "-c", "/nonexistent")
# upstream behaviour (same in the stock 2.11): an unknown option prints the usage and exits 0 without
# starting anything; S99network passes only options that exist (checked above)
check("unknown option: 'unrecognized option' + usage, nothing started", "unrecognized option" in out
      and "usage:" in out and "Successfully initialized" not in out, (rc, out[:300]))

# --------------------------------------------------------------------- 3. S99network's calls
print("== S99network (real functions, camera BusyBox ash)")
bbdir, stub, calls, named = (os.path.join(T, d) for d in ("bb", "stub", "calls", "named"))
for d in (bbdir, stub, calls, named):
    os.makedirs(d, exist_ok=True)
applets = [os.path.basename(l.strip()) for l in open(os.path.join(SD, "busybox", "applets.txt")) if l.strip()]
for a in applets:                                      # every applet: the camera's BusyBox under qemu
    with open(os.path.join(bbdir, a), "w") as f:
        f.write('#!/bin/sh\nexec %s %s %s "$@"\n' % (QEMU, BB, a))
    os.chmod(os.path.join(bbdir, a), 0o755)
os.symlink(QEMU, os.path.join(named, "wpa_supplicant"))   # qemu started by this name: comm "wpa_supplicant"
stubs = {
    # the real binary, recorded: argv, the -c file, its output and exit status
    "wpa_supplicant": '#!/bin/sh\nn=$(ls %(c)s | wc -l); d=%(c)s/$n; mkdir -p $d\n'
                      'printf "%%s\\n" "$@" > $d/argv\n'
                      'prev=; for a in "$@"; do [ "$prev" = -c ] && cp "$a" $d/conf; prev=$a; done\n'
                      '%(py)s -I %(ck)s %(q)s %(bin)s "$@" > $d/out 2>&1; rc=$?; echo $rc > $d/rc; exit $rc\n'
                      % {"c": calls, "py": sys.executable, "ck": CK, "q": os.path.join(named, "wpa_supplicant"),
                         "bin": BIN},
    "sleep": "#!/bin/sh\nexec /bin/sleep 0.05\n",       # S99network's waits, shortened
}
CCTV_WPA = os.path.join(SD, "tools-c", "build", "cctv-wpa")   # S99network's STATUS reader (tools-c, read-only)
if os.path.exists(CCTV_WPA):
    stubs["cctv-wpa"] = '#!/bin/sh\nexec %s %s "$@"\n' % (QEMU, CCTV_WPA)
for name, body in stubs.items():
    with open(os.path.join(stub, name), "w") as f:
        f.write(body)
    os.chmod(os.path.join(stub, name), 0o755)
lib = os.path.join(T, "s99lib.sh")                     # S99network minus its `case "$1"` entry point
src = open(S99, "rb").read().decode().replace("\r\n", "\n")
check("S99network has the expected entry point", '\ncase "$1" in\n' in src)
with open(lib, "w") as f:
    f.write(src.split('\ncase "$1" in\n')[0] + "\n")
# a home network as onvifd's write_wpa_try() writes it (the setup page / web UI)
ssid, passphrase = "Café Net".encode(), "correct horse battery"
psk = pbkdf2_psk(passphrase, ssid)
home = os.path.join(T, "wpa.conf")
home_bytes = onvifd_block(ssid, psk)[len(CTRL):]
with open(home, "wb") as f:
    f.write(home_bytes)
env = dict(os.environ, PATH=stub + ":" + bbdir + ":/usr/bin:/bin")


def ash(script, timeout=180):
    return run([QEMU, BB, "sh", "-c", ". %s\n%s" % (lib, script)], timeout=timeout, env=env)


def call(n):
    d = os.path.join(calls, str(n))
    rd = lambda f: open(os.path.join(d, f), "rb").read() if os.path.exists(os.path.join(d, f)) else b""
    txt = lambda f: rd(f).decode("utf-8", "replace")
    return {"argv": txt("argv").splitlines(), "conf": rd("conf"), "out": txt("out"), "rc": txt("rc").strip()}


def accepted(c, drv):        # command line + config accepted: the driver was tried
    return (not re.search(r"^Line \d+:|Failed to read or parse configuration|usage:|unrecognized option", c["out"], re.M)
            and "Successfully initialized wpa_supplicant" in c["out"])


rc, out = ash("wpa_start %s" % home)
c0, c1 = call(0), call(1)
check("station: wpa_start runs `-B -D nl80211 -i wlan0 -c /tmp/wpa.conf`",
      c0["argv"] == ["-B", "-D", "nl80211", "-i", "wlan0", "-c", "/tmp/wpa.conf"], c0["argv"])
check("station: /tmp/wpa.conf = ctrl_interface line + wpa.conf, byte for byte", c0["conf"] == CTRL + home_bytes, c0["conf"])
check("station: nl80211 took the command line + config and failed only at the driver (exit 255)",
      c0["rc"] == "255" and accepted(c0, "nl80211") and "Failed to initialize driver 'nl80211'" in c0["out"], c0)
check("station: then `-B -D wext -i wlan0 -c /tmp/wpa.conf` (S99network's fallback)",
      c1["argv"] == ["-B", "-D", "wext", "-i", "wlan0", "-c", "/tmp/wpa.conf"], c1["argv"])
check("station: wext took it and started (exit 0 after -B detached)", c1["rc"] == "0" and accepted(c1, "wext"), c1)
check("station: /tmp/wpa.conf is mode 600 (holds the PSK)", oct(os.stat("/tmp/wpa.conf").st_mode & 0o777) == "0o600",
      oct(os.stat("/tmp/wpa.conf").st_mode))
time.sleep(1)
pids = wpa_pids()
check("a daemon named wpa_supplicant runs (as S99network / onvifd / bindlocal.so look for it)", len(pids) == 1, pids)
cmdline = open("/proc/%d/cmdline" % pids[0], "rb").read() if pids else b""
check("its command line contains 'wpa_supplicant' (onvifd proc_running, bindlocal.so protected_pid)",
      b"wpa_supplicant" in cmdline, cmdline)
st = os.stat(SOCK) if os.path.exists(SOCK) else None
check("control socket %s exists (unix socket)" % SOCK, st and stat.S_ISSOCK(st.st_mode), st)
dst = os.stat(os.path.dirname(SOCK))
check("control directory is not world-accessible", dst.st_mode & 0o007 == 0, oct(dst.st_mode))

# ------------------------------------------------------------------------ 4. control socket
print("== control socket: onvifd's client (wpactl_min.c, ARM) against the real daemon")
res, raw = probe("PING", "STATUS", "SCAN", "SCAN_RESULTS", "SIGNAL_POLL", "NOSUCHCOMMAND")
by = {r["cmd"]: r for r in res}
check("all 6 requests answered within 1.5 s each", len(res) == 6 and all(r["rc"] >= 0 for r in res), raw[-600:])
check("PING -> PONG", by.get("PING", {}).get("reply") == "PONG\n", by.get("PING"))
s = by.get("STATUS", {})
check("STATUS: key=value lines incl. wpa_state + address", re.search(r"^wpa_state=[A-Z_0-9]+$", s.get("reply", ""), re.M)
      and "address=94:ba:06:aa:7d:21\n" in s.get("reply", ""), s)
check("STATUS: onvifd's parser reads wpa_state (rc 0), no BSS yet",
      s.get("parsed", {}).get("rc") == 0 and s["parsed"]["wpa_state"] in ("DISCONNECTED", "INACTIVE", "SCANNING")
      and s["parsed"]["bssid"] == "" and s["parsed"]["freq"] == 0, s.get("parsed"))
sc = by.get("SCAN", {}).get("reply")
check("SCAN -> OK / FAIL-BUSY (what onvifd's scan_start() accepts)", sc in ("OK\n", "FAIL-BUSY\n"), sc)
r = by.get("SCAN_RESULTS", {})
check("SCAN_RESULTS: header line, nothing parsed (no radio)",
      r.get("reply", "").startswith("bssid / frequency / signal level / flags / ssid\n") and r.get("parsed") == [], r)
g = by.get("SIGNAL_POLL", {})
check("SIGNAL_POLL when not associated: FAIL, onvifd's parser returns -1", g.get("reply") == "FAIL\n"
      and g.get("parsed", {}).get("rc") == -1, g)
check("unknown command -> UNKNOWN COMMAND", by.get("NOSUCHCOMMAND", {}).get("reply") == "UNKNOWN COMMAND\n",
      by.get("NOSUCHCOMMAND"))
check("onvifd's client left no socket files in /tmp", not [f for f in os.listdir("/tmp") if f.startswith("wpactl-")],
      os.listdir("/tmp"))
res, raw = probe("STATUS", timeout_ms=1500)
check("a second client (new socket) still gets answers", res and res[0]["rc"] > 0, raw[-300:])

# ------------------------------------------------------- 3b. hotspot + scan-only (S99network)
rc, out = ash("ap_start; ap_alive && echo ALIVE || echo DEAD")
c2 = call(2)
check("ap_start's killall stopped the station daemon (SIGTERM)", not [p for p in pids if p in wpa_pids()], pids)
check("the stopped daemon removed its control socket", not os.path.exists(SOCK), os.path.exists(SOCK))
check("hotspot: ap_start runs `-B -D nl80211 -i wlan0 -c /tmp/wpa-ap.conf -P /var/run/wpa_ap.pid`",
      c2["argv"] == ["-B", "-D", "nl80211", "-i", "wlan0", "-c", "/tmp/wpa-ap.conf", "-P", "/var/run/wpa_ap.pid"],
      c2["argv"])
check("hotspot: config is the open CCTV-Setup-7D21 network on 2437 MHz",
      c2["conf"] == CTRL + b'network={\n\tssid="CCTV-Setup-7D21"\n\tmode=2\n\tfrequency=2437\n\tkey_mgmt=NONE\n}\n',
      c2["conf"])
check("hotspot: took the command line + config, failed only at the driver",
      c2["rc"] == "255" and accepted(c2, "nl80211") and "Failed to initialize driver 'nl80211'" in c2["out"], c2)
check("hotspot: no daemon -> no pid file, ap_alive false (S99network restarts it every 20 s)",
      "DEAD" in out and not os.path.exists("/var/run/wpa_ap.pid"), out[-300:])
rc, out = ash("scan_networks")
c3 = call(3)
check("scan-only: scan_networks runs `-B -D nl80211 -i wlan0 -c /tmp/wpa-scan.conf`",
      c3["argv"] == ["-B", "-D", "nl80211", "-i", "wlan0", "-c", "/tmp/wpa-scan.conf"], c3["argv"])
check("scan-only: config is just the control socket", c3["conf"] == CTRL, c3["conf"])
check("scan-only: took it, failed only at the driver", c3["rc"] == "255" and accepted(c3, "nl80211"), c3)
check("no other wpa_supplicant calls", not os.path.exists(os.path.join(calls, "4")))

# -B / -P with a daemon that starts (the wext driver on the dummy wlan0)
for f in ("/var/run/wpa_ap.pid",):
    if os.path.exists(f):
        os.unlink(f)
rc, out = run([sys.executable, "-I", CK, os.path.join(named, "wpa_supplicant"), BIN, "-B", "-D", "wext", "-i", "wlan0",
               "-c", "/tmp/wpa-ap.conf", "-P", "/var/run/wpa_ap.pid"])
time.sleep(1)
pid = open("/var/run/wpa_ap.pid").read().strip() if os.path.exists("/var/run/wpa_ap.pid") else ""
check("-B -P: parent exits 0, pid file names the running daemon", rc == 0 and pid.isdigit() and int(pid) in wpa_pids(),
      (rc, pid, wpa_pids(), out[-300:]))
rc, out = ash("ap_alive && echo ALIVE || echo DEAD; ap_stop; sleep 1; ap_alive && echo ALIVE2 || echo DEAD2")
time.sleep(1)
check("S99network ap_alive sees it, ap_stop stops it", "ALIVE" in out and "DEAD2" in out and not wpa_pids()
      and not os.path.exists(SOCK), (out[-200:], wpa_pids()))

# ------------------------------------------------------------------------- 5. config parsing
print("== config parsing (check mode: -c without -i, -dd -K)")


def parse(text, name):
    p = os.path.join(T, name)
    with open(p, "wb") as f:
        f.write(text if isinstance(text, bytes) else text.encode())
    return wpas("-dd", "-K", "-c", p)


def fields(out):
    """parsed values from -dd -K output of one network block"""
    f = {}
    m = re.search(r"^ssid - hexdump_ascii\(len=(\d+)\):\n((?:     .*\n)+)", out, re.M)
    if m:
        hexes = "".join(l[5:5 + 48] for l in m.group(2).splitlines())
        f["ssid"] = bytes.fromhex(hexes.replace(" ", ""))
    for k in ("scan_ssid", "mode", "frequency"):
        m = re.search(r"^%s=(-?\d+) \(0x[0-9a-f]+\)$" % k, out, re.M)
        if m:
            f[k] = int(m.group(1))
    m = re.search(r"^key_mgmt: (0x[0-9a-f]+)$", out, re.M)
    if m:
        f["key_mgmt"] = int(m.group(1), 16)
    m = re.search(r"^PSK - hexdump\(len=32\): ((?:[0-9a-f]{2} ?){32})$", out, re.M)
    if m:
        f["psk"] = m.group(1).replace(" ", "")
    m = re.search(r"^ctrl_interface='(.*)'$", out, re.M)
    if m:
        f["ctrl_interface"] = m.group(1)
    return f


PSK_ = 0x2        # WPA_KEY_MGMT_PSK
NONE_ = 0x4       # WPA_KEY_MGMT_NONE
rc, out = parse(c0["conf"], "c-station.conf")
f = fields(out)
check("S99network station file parses (exit 0, 'Parsing succeeded')", rc == 0 and "Parsing succeeded" in out, out)
check("  ctrl_interface=/var/run/wpa_supplicant", f.get("ctrl_interface") == "/var/run/wpa_supplicant", f)
check("  ssid = the raw UTF-8 bytes of 'Café Net' (from hex)", f.get("ssid") == ssid, f)
check("  scan_ssid=1, key_mgmt=WPA-PSK", f.get("scan_ssid") == 1 and f.get("key_mgmt") == PSK_, f)
check("  PSK used verbatim = PBKDF2-SHA1(passphrase, SSID) computed by Python", f.get("psk") == psk, (f.get("psk"), psk))
rc, out = parse(c2["conf"], "c-ap.conf")
f = fields(out)
check("S99network hotspot file parses", rc == 0 and "Parsing succeeded" in out, out)
check("  ssid CCTV-Setup-7D21, mode=2 (AP), frequency=2437, key_mgmt=NONE",
      f.get("ssid") == b"CCTV-Setup-7D21" and f.get("mode") == 2 and f.get("frequency") == 2437
      and f.get("key_mgmt") == NONE_, f)
rc, out = parse(c3["conf"], "c-scan.conf")
check("S99network scan-only file parses (no network block)", rc == 0 and "Parsing succeeded" in out
      and "start of a new network block" not in out, out)

cases = [
    ("plain ASCII SSID", b"HomeNet", "hunter2hunter2"),
    ("32-byte SSID, every byte 0xff", b"\xff" * 32, "12345678"),
    ("SSID with braces, quotes, backslash, '#'", b'a}b{c"d\\e#f', "p@ss w0rd!"),
    ("SSID with control bytes (\\n \\t \\x00)", b"x\ny\tz\x00", "x" * 63),
    ("1-byte SSID", b"Z", "abcdefgh"),
]
for name, s, pw in cases:
    want = pbkdf2_psk(pw, s)
    rc, out = parse(onvifd_block(s, want), "case.conf")
    f = fields(out)
    check("onvifd block, %s: parses, SSID bytes + PSK exact" % name,
          rc == 0 and f.get("ssid") == s and f.get("psk") == want and f.get("key_mgmt") == PSK_ and f.get("scan_ssid") == 1,
          (rc, f, out[-400:]))
rc, out = parse(onvifd_block(b"Open Lounge"), "open.conf")
f = fields(out)
check("onvifd block, open network: key_mgmt=NONE, no PSK", rc == 0 and f.get("key_mgmt") == NONE_ and "psk" not in f, f)
hexpw = "0123456789abcdefABCDEF0123456789abcdef0123456789abcdef0123456789"
rc, out = parse(onvifd_block(b"Typed64", hexpw.lower()), "hex.conf")
check("onvifd block, 64-hex-digit password passed through", rc == 0 and fields(out).get("psk") == hexpw.lower(), out[-300:])
# the per-network switch for 2.12's "hole 196" filter (off by default in this build: build_wpa.sh)
rc, out = parse(onvifd_block(b"HomeNet", "ab" * 32).replace(b"\tscan_ssid=1\n",
                b"\tscan_ssid=1\n\tdrop_unicast_ip_in_l2_multicast=1\n"), "filter.conf")
check("drop_unicast_ip_in_l2_multicast=1 accepted in a network block (the filter's per-network switch)",
      rc == 0 and "Parsing succeeded" in out, out[-300:])

print("== the vendor app's own network templates (it never starts wpa_supplicant in cctv-sd: audit 2.4)")
# swann_2505ac's strings: network={ %s="%s" scan_ssid=1, then per security: WEP -> wep_key0,
# WPA3 -> key_mgmt=SAE + ieee80211w=2, WPA/WPA2 -> WPA-PSK, WPA -> WPA-PSK SAE + ieee80211w=1,
# open AP -> mode=2 key_mgmt=NONE. This build (no SAE, no WEP) rejects the two SAE files outright
# and keeps a WEP file but disables that network; the stock 2.11 (with SAE + WEP) took all of them.
vtmpl = 'ctrl_interface=/var/run/wpa_supplicant\nnetwork={\n\tssid="Fac"\n\tscan_ssid=1\n%s}\n'
for name, body, want_ok in [
    ("WPA/WPA2 (key_mgmt=WPA-PSK)", '\tkey_mgmt=WPA-PSK\n\tpsk="12345678"\n', True),
    ("open AP (mode=2, key_mgmt=NONE)", '\tmode=2\n\tkey_mgmt=NONE\n', True),
    ("WPA3 (key_mgmt=SAE, ieee80211w=2)", '\tkey_mgmt=SAE\n\tieee80211w=2\n\tpsk="12345678"\n', False),
    ("WPA (key_mgmt=WPA-PSK SAE, ieee80211w=1)", '\tkey_mgmt=WPA-PSK SAE\n\tieee80211w=1\n\tpsk="12345678"\n', False),
]:
    rc, out = parse(vtmpl % body, "vendor.conf")
    if want_ok:
        check("vendor template %s: parses" % name, rc == 0 and "Parsing succeeded" in out, out[-300:])
    else:
        check("vendor template %s: the whole file is rejected (no SAE in this build)" % name,
              rc != 0 and "invalid key_mgmt 'SAE'" in out and "Parsing failed" in out, (rc, out[-300:]))
rc, out = parse(vtmpl % '\tkey_mgmt=NONE\n\twep_key0="12345"\n', "vendor.conf")
check("vendor template WEP (wep_key0): file accepted, 'unsupported WEP parameter' (hostap disables that network)",
      rc == 0 and "unsupported WEP parameter" in out and "Parsing succeeded" in out, (rc, out[-300:]))

print("== broken files must be rejected")
good = onvifd_block(b"HomeNet", "ab" * 32).decode()
check("the reference block itself parses", parse(good, "good.conf")[0] == 0)
bad = [
    ("PSK of 63 hex digits", good.replace("ab" * 32, "ab" * 31 + "a")),
    ("PSK with a non-hex digit", good.replace("ab" * 32, "ab" * 31 + "ag")),
    ("SSID hex of odd length", good.replace(b"HomeNet".hex(), b"HomeNet".hex() + "1")),
    ("SSID of 33 bytes", good.replace(b"HomeNet".hex(), ("41" * 33))),
    ("unknown network field", good.replace("\tscan_ssid=1\n", "\tscan_ssid=1\n\tfoo=1\n")),
    ("unknown global field", "bogus_option=1\n" + good),
    ("network block without '}'", good.rstrip("}\n") + "\n"),
    ("key_mgmt=SAE (WPA3 is not compiled in)", good.replace("WPA-PSK", "SAE")),
    ("mode=7 (out of range)", good.replace("\tscan_ssid=1\n", "\tscan_ssid=1\n\tmode=7\n")),
    ("drop_unicast_ip_in_l2_multicast=2 (a 0/1 switch)",
     good.replace("\tscan_ssid=1\n", "\tscan_ssid=1\n\tdrop_unicast_ip_in_l2_multicast=2\n")),
]
for name, text in bad:
    rc, out = parse(text, "bad.conf")
    check("rejected: " + name, rc != 0 and "Parsing failed" in out, (rc, out[-300:]))
rc, out = wpas("-c", os.path.join(T, "does-not-exist.conf"))
check("rejected: missing file", rc != 0 and "Parsing failed" in out, out)

bad_n = [n for n, ok in results if not ok]
print("\n%d/%d passed" % (len(results) - len(bad_n), len(results)))
sys.exit(1 if bad_n else 0)
