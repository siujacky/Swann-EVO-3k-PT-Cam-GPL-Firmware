#!/usr/bin/env python3
"""onvifd_e2e.py - driver for onvifd_e2e.sh (runs inside its namespace, standard library only).

onvifd's Wi-Fi scan as the web page uses it: GET /api/wifi/scan starts a SCAN through
wpa_supplicant's control socket, SCAN_RESULTS follows 4 s later, the next GET lists the
networks. fake_wpas.py plays wpa_supplicant: with neighbours broadcasting hostile SSIDs, then
silent (the 1500 ms timeout), then gone. Socket files must never be left in /tmp."""
import glob, json, os, subprocess, sys, time, urllib.request

T = sys.argv[1]
CTRL = "/var/run/wpa_supplicant"
LOG = os.path.join(T, "onvifd.log")
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:500]), flush=True)
    return cond


def log():
    try:
        with open(LOG, "rb") as f:
            return f.read().decode(errors="replace")
    except OSError:
        return ""


def fake(**env):
    p = subprocess.Popen(["python3", os.path.join(T, "fake_wpas.py"), CTRL, "wlan0"], env=dict(os.environ, **env))
    for _ in range(100):
        if os.path.exists(CTRL + "/wlan0"):
            break
        time.sleep(0.05)
    return p


def kill(p):
    p.terminate()                                       # no cleanup: its socket file stays behind
    p.wait(5)


proc = None


def start():
    global proc
    out = open(LOG, "ab")
    proc = subprocess.Popen(["qemu-arm-static", os.path.join(T, "onvifd"), "8080"], stdout=out, stderr=out,
                            env=dict(os.environ, ONVIF_IFACE="wlan0"))
    for _ in range(200):
        try:
            urllib.request.urlopen("http://127.0.0.1:8080/api/status", timeout=1).read()
            return True
        except Exception:
            time.sleep(0.1)
    return False


def stop():
    proc.terminate()
    proc.wait(5)


def scan():
    t0 = time.monotonic()
    with urllib.request.urlopen("http://127.0.0.1:8080/api/wifi/scan", timeout=15) as r:
        body = r.read()
    return time.monotonic() - t0, body


def leftovers():
    return glob.glob("/tmp/wpactl-*")


# ------------------------------------------------------------ neighbours with hostile SSIDs
fk = fake(FAKE_WPAS_HOSTILE="1")
check("onvifd starts", start(), log()[-300:])
dt, body = scan()
check("GET /api/wifi/scan starts a scan (SCAN -> OK)", json.loads(body).get("scanning") is True and dt < 1.5,
      (dt, body[:200]))
time.sleep(4.8)
dt, body = scan()
j = json.loads(body)
aps = j.get("aps") or []
want = [  # (ssid, signal, security, wpa3_only): one per SSID, strongest first
    ("HomeNet", -44, 1, False), ("<script>alert(1)</script>", -47, 1, False), ('"},{"ssid":"x', -48, 0, False),
    ("\u00ff\u00fe\u00fd", -49, 0, False), ("tab\there", -50, 1, False), ("a\u2028b", -51, 0, False),
    ('say "hi" \\o/', -52, 1, False), ("\x01\x1b\x7f", -53, 0, False), ("\u00ff" * 32, -54, 0, False),
    ("Caf\u00e9", -55, 1, True), ("Corp", -66, 2, False), ("ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", -67, 1, True),
    ("OldRouter", -73, 1, False), ("Open Lounge", -80, 0, False),
]
got = [(a.get("ssid"), a.get("signal"), a.get("security"), a.get("wpa3_only")) for a in aps]
check("SCAN_RESULTS 4 s later: all networks, SSIDs decoded exactly", j.get("scanning") is False and got == want,
      [g for g in got if g not in want] or got)
try:
    text = body.decode("utf-8")
except UnicodeDecodeError as e:
    text = None
check("JSON is valid UTF-8 (invalid SSID bytes escaped)", text is not None, body[:200])
check("JSON has no raw < > & U+2028 U+2029 (safe inside HTML and scripts)",
      text is not None and not any(c in text for c in "<>&\u2028\u2029"), text and text[:300])
check("onvifd logged the scan", "Wi-Fi scan: 14 networks" in log(), log()[-300:])
check("no wpactl socket files left in /tmp", not leftovers(), leftovers())
kill(fk)
stop()

# ------------------------------------------- a wpa_supplicant that never answers: timeout
fk = fake(FAKE_WPAS_SILENT="1")
check("onvifd restarts (forgets the old results)", start())
dt, body = scan()
check("silent wpa_supplicant: SCAN gives up after ~1.5 s and onvifd still answers",
      1.3 <= dt <= 4.0 and json.loads(body).get("scanning") is False, (dt, body[:200]))
check("the timeout is logged without arguments", "wpactl: SCAN: no reply in 1500 ms" in log(), log()[-300:])
check("no wpactl socket files left in /tmp after the timeout", not leftovers(), leftovers())

# ---------------------------------------------------------------- wpa_supplicant gone
kill(fk)                                                # stale socket file: ECONNREFUSED
dt, body = scan()
check("wpa_supplicant gone (stale socket): answered at once", dt < 1.0 and json.loads(body).get("scanning") is False,
      (dt, body[:200]))
os.unlink(CTRL + "/wlan0")                              # no socket file: ENOENT
dt, body = scan()
check("no control socket at all: answered at once", dt < 1.0 and json.loads(body).get("scanning") is False,
      (dt, body[:200]))
check("no wpactl socket files left in /tmp", not leftovers(), leftovers())
stop()

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
