#!/usr/bin/env python3
"""onvifd_e2e.py - driver for onvifd_e2e.sh (runs inside its namespace, standard library only).

Fake /sys/class/gpio: gpio16 = reset button (input, active LOW: "0" while pressed), gpio19 = red
and gpio21 = blue LED (active HIGH). The driver starts the ARM onvifd under qemu-arm-static,
presses the button by rewriting gpio16/value in place (onvifd keeps that fd open and re-reads
it), samples the LED value files every 2 ms and checks what onvifd + gpio_min make of it:
HELD progress lights, the 10 s factory reset, a press held since boot, the 4 Hz blink timing
while the loop is woken at random times, and that the button's direction is never written.
Then the SSH turn-on confirmation (POST /api/ssh enabled=1 opens a 2-minute window): a short press
begun after the request confirms it; a press already under way, a hold to the red light (which
still resets), a release noticed late by a busy loop and a press after the deadline do not, and a
press right after a restore of settings without a password is taken but leaves SSH off."""
import base64, json, os, random, re, socket, statistics, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request

T = sys.argv[1]
G = "/sys/class/gpio"
PERSIST = "/mnt/persist/cctv"
LOG = os.path.join(T, "onvifd.log")
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:400]), flush=True)
    return cond


def put(p, s):
    with open(p, "w") as f:
        f.write(s)


def get(p):
    try:
        with open(p) as f:
            return f.read()
    except OSError:
        return ""


def poke(p, data):
    """same inode, same length, no truncation: a cached fd re-read with pread sees it"""
    fd = os.open(p, os.O_WRONLY)
    try:
        os.pwrite(fd, data, 0)
    finally:
        os.close(fd)


def mkpin(n, direction, value):
    os.makedirs(f"{G}/gpio{n}", exist_ok=True)
    put(f"{G}/gpio{n}/direction", direction)
    put(f"{G}/gpio{n}/value", value)


def press(down):
    poke(f"{G}/gpio16/value", b"0\n" if down else b"1\n")


def lit(n):
    return get(f"{G}/gpio{n}/value")[:1] == "1"


def log_size():
    return os.path.getsize(LOG) if os.path.exists(LOG) else 0


def log_since(off):
    with open(LOG, "rb") as f:
        f.seek(off)
        return f.read().decode(errors="replace")


proc = None


def start(**env):
    global proc
    log = open(LOG, "ab")
    proc = subprocess.Popen(["qemu-arm-static", os.path.join(T, "onvifd"), "8080"], stdout=log, stderr=log,
                            env=dict(os.environ, ONVIF_IFACE="wlan0", **env))
    for _ in range(200):
        try:
            urllib.request.urlopen("http://127.0.0.1:8080/api/status", timeout=1).read()
        except urllib.error.HTTPError:
            pass                                        # 401: a camera password is set - it answers
        except Exception:
            time.sleep(0.1)
            continue
        time.sleep(0.6)                                 # a few loop turns: lights set up
        return True
    return False


def stop():
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def sample(secs, step=0.002):
    """[(t, red lit, blue lit)] every ~step s"""
    out, end = [], time.monotonic() + secs
    while time.monotonic() < end:
        out.append((time.monotonic(), lit(19), lit(21)))
        time.sleep(step)
    return out


def edges(s, i):
    """times (s, relative to the first sample) at which column i (1 red, 2 blue) changed"""
    return [b[0] - s[0][0] for a, b in zip(s, s[1:]) if a[i] != b[i]]


class Traffic:
    """GET /api/status at random intervals (like the web page polling): random loop wake-ups"""
    def __init__(self):
        self.stop_ev = threading.Event()
        self.n = 0
        self.th = threading.Thread(target=self.run, daemon=True)

    def run(self):
        rnd = random.Random(1)
        while not self.stop_ev.is_set():
            try:
                urllib.request.urlopen("http://127.0.0.1:8080/api/status", timeout=3).read()
                self.n += 1
            except Exception:
                pass
            self.stop_ev.wait(rnd.uniform(0.01, 0.3))

    def __enter__(self):
        self.th.start()
        return self

    def __exit__(self, *a):
        self.stop_ev.set()
        self.th.join()


# ------------------------------------------------------------------ fake GPIO tree, start
put(G + "/export", "")
put(G + "/unexport", "")
mkpin(16, "in\n", "1\n")                                # released
mkpin(19, "out\n", "0\n")
mkpin(21, "out\n", "0\n")
os.utime(G + "/gpio16/direction", ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
put(PERSIST + "/camera.conf", "name=e2ecam\nled=1\n")
check("onvifd starts", start(), get(LOG)[-300:])
check("LEDs made outputs, off first (direction \"low\")",
      get(G + "/gpio19/direction") == "low" and get(G + "/gpio21/direction") == "low",
      (get(G + "/gpio19/direction"), get(G + "/gpio21/direction")))
check("normal mode, led=1: blue on, red off", lit(21) and not lit(19), (lit(19), lit(21)))
check("pins that exist are not exported again", get(G + "/export") == "", repr(get(G + "/export")))

# ------------------------------------------------------------------ 3 s press: no reset
off = log_size()
press(True)
s = sample(3.0)
press(False)
s2 = sample(1.5)
b, r = edges(s, 2), edges(s, 1)
check("3 s press: blue steady until ~2 s, then the 4 Hz blink", not [t for t in b if t < 1.9] and
      len([t for t in b if 2.0 <= t <= 3.0]) >= 5, b)
check("3 s press: red stays off", not r and not any(x[1] for x in s), r)
check("3 s press released: blue on again, red off", s2[-1][2] and not s2[-1][1], s2[-1])
lg = log_since(off)
m = re.search(r"released after (-?\d+) ms", lg)
check("3 s press: DOWN/UP logged, held about 3000 ms", "reset button pressed" in lg and m and
      2700 <= int(m.group(1)) <= 3500, lg[-300:])
check("3 s press: no factory reset", "FACTORY RESET" not in lg and os.path.exists(PERSIST + "/camera.conf"), lg[-300:])

# ------------------------------------------------- 11 s press: reset, with HELD progress
off = log_size()
with Traffic() as tr:
    press(True)
    s = sample(11.0)
    press(False)
    s2 = sample(2.0)
b, r = edges(s, 2), edges(s, 1)
# 4 Hz phases while the loop also wakes at random. A sanity check of the timing in the real
# loop only: the led_next_ms() defect (an edge between led_tick(now) and led_next_ms(fresher
# now) skipped) needs a wake-up within the loop's few-ms work window before an edge, too rare
# in an 8 s run to catch reliably; test_gpio_min.c (led-loop) reproduces it deterministically.
ph = [y - x for x, y in zip(b, b[1:]) if x >= 2.4 and y <= 9.8]
check("11 s press: blue blinks at 4 Hz from ~2 s to ~10 s", len(ph) >= 50 and 0.11 <= statistics.median(ph) <= 0.14,
      (len(ph), ph[:12]))
check("11 s press: 4 Hz phases all < 0.2 s while the loop wakes at random",
      ph and max(ph) < 0.2, (max(ph) if ph else None, tr.n))
check("11 s press: red off until ~10 s, then blinks fast ('release now')", not [t for t in r if t < 9.9] and
      len([t for t in r if 10.0 <= t <= 11.0]) >= 4, r)
check("11 s press: blue off while red blinks", not any(x[2] for x in s if x[0] - s[0][0] > 10.6), "")
check("11 s press released: red on, blue off", s2[-1][1] and not s2[-1][2], s2[-1])
lg = log_since(off)
m = re.search(r"released after (-?\d+) ms", lg)
check("11 s press: held about 11000 ms", m and 10700 <= int(m.group(1)) <= 11500, lg[-300:])
check("11 s press: FACTORY RESET, settings erased, reboot requested",
      "FACTORY RESET from the button" in lg and not os.path.exists(PERSIST + "/camera.conf") and
      os.path.isdir(PERSIST) and "[fake] reboot" in lg, lg[-500:])
check("random wake-ups happened during the press", tr.n >= 30, tr.n)

# ------------------------------------------------ held since boot: ignored until released
stop()
put(PERSIST + "/camera.conf", "name=e2ecam\nled=1\n")
press(True)
off = log_size()
check("onvifd starts with the button held", start())
s = sample(12.0)
press(False)
s2 = sample(1.5)
lg = log_since(off)
check("held since boot: no press reported, lights unchanged", "reset button pressed" not in lg and
      not edges(s, 1) and not edges(s, 2) and s[0][2], (edges(s, 1), edges(s, 2)))
check("held since boot for 12 s, released: no factory reset", "FACTORY RESET" not in lg and
      os.path.exists(PERSIST + "/camera.conf"), lg[-300:])
press(True)                                             # armed by that release
time.sleep(10.8)
press(False)
time.sleep(2.0)
lg = log_since(off)
check("after that release a 10.8 s press resets", "reset button pressed" in lg and "FACTORY RESET" in lg and
      not os.path.exists(PERSIST + "/camera.conf"), lg[-400:])
stop()

# ----------------------- released while the loop was busy: no reset unless the red light showed
# A client that connects and sends nothing holds onvifd's single loop in recv() for up to 2 s.
# Pressed, stalled from 9.4 s, released at 10.2 s, noticed at ~11.4 s: the measured hold is over
# 10 s although the red "release now" light never came on - that must not erase the camera.
put(PERSIST + "/camera.conf", "name=e2ecam\nled=1\n")
off = log_size()
check("onvifd starts (busy-loop test)", start())
press(True)
time.sleep(9.4)
idle = socket.create_connection(("127.0.0.1", 8080))   # sends nothing
time.sleep(0.8)
press(False)
time.sleep(3.0)
idle.close()
lg = log_since(off)
m = re.search(r"released after (-?\d+) ms", lg)
check("release noticed late: measured hold >= 10 s", m and int(m.group(1)) >= 10000, lg[-300:])
check("...but the red light never came on: no factory reset", "no reset" in lg and "FACTORY RESET" not in lg and
      os.path.exists(PERSIST + "/camera.conf"), lg[-400:])
stop()

# ------------------------------------------------- SSH turn-on: confirmed by a press made for it
# POST /api/ssh enabled=1 (needs the camera password) only opens a window; a short press begun after
# the request turns SSH on (ssh=1 in camera.conf; S95ssh is not part of this test).
AUTH = "Basic " + base64.b64encode(b"admin:e2e-pass-123").decode()
CONF = "name=e2ecam\nled=1\nadmin_user=admin\nadmin_pass=e2e-pass-123\n"
PRESS_MSG = "Press the camera's button once within 2 minutes to turn SSH on"


def api(method, path, data=None):
    req = urllib.request.Request("http://127.0.0.1:8080" + path, method=method,
                                 data=urllib.parse.urlencode(data).encode() if data is not None else None,
                                 headers={"Authorization": AUTH, "X-CCTV-Request": "1"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (OSError, ValueError) as e:
        return 0, {"error": str(e)}


def ssh_on():
    return "ssh=1" in get(PERSIST + "/camera.conf")


def tap(secs):
    press(True)
    time.sleep(secs)
    press(False)


def log_wait(off, text, secs=3.0):
    """the log since off, once it contains text (or after secs)"""
    end = time.monotonic() + secs
    while text not in log_since(off) and time.monotonic() < end:
        time.sleep(0.05)
    time.sleep(0.3)                                     # whatever onvifd logs right after it
    return log_since(off)


# Without a window the loop samples the button every 250 ms (as before), so a press shorter than that
# can be missed: the no-window presses here last 0.6 s. While a request waits it samples every 50 ms,
# so quick presses count: 0.15 s ones below.
put(PERSIST + "/camera.conf", CONF)
off = log_size()
check("onvifd starts (SSH turn-on tests, camera password set)", start())
tap(0.6)
lg = log_wait(off, "reset button released")
check("no window: a short press changes nothing (no SSH line, camera.conf unchanged)",
      "reset button released" in lg and "SSH" not in lg and get(PERSIST + "/camera.conf") == CONF, lg[-300:])

press(True)                                             # a press already under way when the request comes
time.sleep(0.5)
st, j = api("POST", "/api/ssh", {"enabled": "1"})
check("enabled=1: window open (confirm_s 1..120, the press message), SSH still off", st == 200 and j.get("enabled") is False
      and 1 <= (j.get("confirm_s") or 0) <= 120 and j.get("msg") == PRESS_MSG and not ssh_on(), (st, j))
time.sleep(0.4)
off = log_size()
press(False)
lg = log_wait(off, "reset button released")
st, j = api("GET", "/api/ssh")
check("a press begun before the request, released after it: no confirmation (logged), window still open",
      "pressed before the SSH turn-on request: not a confirmation" in lg and "SSH turned on" not in lg and not ssh_on()
      and j.get("enabled") is False and (j.get("confirm_s") or 0) > 0, (lg[-300:], j))

off = log_size()
tap(0.15)
ok = any(ssh_on() or time.sleep(0.1) for _ in range(30))
lg = log_wait(off, "SSH turned on")                     # (camera.conf gets ssh=1 just before that line)
st, j = api("GET", "/api/ssh")
check("a quick press (0.15 s) after the request confirms: ssh=1, enabled true, window closed (confirm_s 0)",
      ok and j.get("enabled") is True and j.get("confirm_s") == 0, (lg[-300:], j))
check("...the release line says so, then 'SSH turned on: confirmed with the camera button (requested N s ago)'",
      re.search(r"released after \d+ ms - confirms the SSH turn-on request\n.*SSH turned on: confirmed with the camera "
                r"button \(requested \d+ s ago\)", lg), lg[-400:])
check("...lights as after any short press (blue on, red off), no factory reset", lit(21) and not lit(19)
      and "FACTORY RESET" not in lg, (lit(19), lit(21)))

# busy loop with a window open: the late-seen release measures >= 10 s - neither a reset nor a confirmation
api("POST", "/api/ssh", {"enabled": "0"})
st, j = api("POST", "/api/ssh", {"enabled": "1"})
off = log_size()
press(True)
time.sleep(9.4)
idle = socket.create_connection(("127.0.0.1", 8080))   # sends nothing: onvifd's loop waits up to 2 s
time.sleep(0.8)
press(False)
time.sleep(3.0)
idle.close()
lg = log_since(off)
m = re.search(r"released after (-?\d+) ms", lg)
st2, j2 = api("GET", "/api/ssh")
check("busy loop, window open: release noticed late (>= 10 s) -> no factory reset and no SSH confirmation",
      st == 200 and (j.get("confirm_s") or 0) > 0 and m and int(m.group(1)) >= 10000 and "no reset" in lg
      and "too long to confirm the SSH turn-on request" in lg and "FACTORY RESET" not in lg and "SSH turned on" not in lg
      and not ssh_on() and os.path.exists(PERSIST + "/camera.conf") and j2.get("enabled") is False
      and (j2.get("confirm_s") or 0) > 0, (lg[-400:], j2))
stop()

# the deadline (a 3 s test window): a press released after it, or made later, changes nothing
put(PERSIST + "/camera.conf", CONF)
off = log_size()
check("onvifd starts with CCTV_SSH_CONFIRM_MS=3000 (a 3 s test window)", start(CCTV_SSH_CONFIRM_MS="3000")
      and "SSH turn-on window 3000 ms (test setting)" in log_since(off), log_since(off)[-300:])
st, j = api("POST", "/api/ssh", {"enabled": "1"})
time.sleep(2.0)
press(True)                                             # begun inside the window ...
time.sleep(1.8)
press(False)                                            # ... released after its end
lg = log_wait(off, "reset button released")
st2, j2 = api("GET", "/api/ssh")
check("deadline: the window ends unconfirmed (logged), SSH stays off; a press released after it does not count",
      st == 200 and 1 <= (j.get("confirm_s") or 0) <= 3 and j2.get("confirm_s") == 0 and j2.get("enabled") is False
      and not ssh_on() and "SSH turn-on was not confirmed within 2 minutes - SSH stays off" in lg
      and "SSH turned on" not in lg and re.search(r"reset button released after \d+ ms\n", lg), (j, j2, lg[-400:]))
off = log_size()
tap(0.6)
lg = log_wait(off, "reset button released")
check("deadline: ...and a short press later changes nothing", "reset button released" in lg and "SSH" not in lg
      and not ssh_on(), lg[-300:])
stop()

# a hold to the red light (factory reset) never confirms - and the reset happens as always
put(PERSIST + "/camera.conf", CONF)
check("onvifd starts (factory reset with a window open)", start())
st, j = api("POST", "/api/ssh", {"enabled": "1"})
off = log_size()
press(True)
s = sample(11.0)
press(False)
time.sleep(2.0)
lg = log_since(off)
r = edges(s, 1)
check("window open, 11 s hold: the red 'release now' light as always", st == 200 and (j.get("confirm_s") or 0) > 0
      and not [t for t in r if t < 9.9] and len([t for t in r if 10.0 <= t <= 11.0]) >= 4, (st, j, r))
check("...FACTORY RESET as always, the request cancelled, SSH not turned on",
      "FACTORY RESET from the button" in lg and "factory reset - SSH turn-on request cancelled" in lg
      and "SSH turned on" not in lg and not os.path.exists(PERSIST + "/camera.conf") and "[fake] reboot" in lg, lg[-500:])
# until the reboot (a fake one here: onvifd keeps running) nothing may turn SSH on in the erased settings
off = log_size()
st, j = api("POST", "/api/ssh", {"enabled": "1"})          # still the old login in memory
put("/tmp/cctv-ssh-confirm", "")                       # as cctv-ssh-confirm on the console would
lg = log_wait(off, "SSH turn-on confirmed")
check("after a factory reset a new request + console confirmation is refused until the reboot", st == 200
      and "SSH turn-on confirmed from the serial console, but a factory reset is under way - SSH stays off" in lg
      and "SSH turned on" not in lg and "ssh=1" not in get(PERSIST + "/camera.conf"), (st, j, lg[-300:]))
stop()

# a restore (the camera restarts 2 s later; the old login works until then): a turn-on confirmed by
# the button in those seconds must not put ssh=1 into restored settings without a password - after
# the reboot SSH would be on with the login off
put(PERSIST + "/camera.conf", CONF)
check("onvifd starts (a restore, then a turn-on confirmed by the button)", start())
st, j = api("POST", "/api/import", {"data": "[camera.conf]\nname=e2ecam\nled=1\nssh=1\n"})
st2, j2 = api("POST", "/api/ssh", {"enabled": "1"})
off = log_size()
tap(0.3)
lg = log_wait(off, "SSH turn-on confirmed")
check("after a restore without a password: the press is taken, but SSH stays off (ssh=1 never written)",
      st == 200 and st2 == 200 and (j2.get("confirm_s") or 0) > 0 and "confirms the SSH turn-on request" in lg
      and "SSH turn-on confirmed with the camera button, but the saved settings have no camera password - SSH stays off"
      in lg and "SSH turned on" not in lg and not ssh_on(), (st, j, st2, j2, lg[-400:], get(PERSIST + "/camera.conf")))
stop()

# ------------------------------------------------------------------------ the button pin
st = os.stat(G + "/gpio16/direction")
check("GPIO 16 direction never written (content and mtime as set up)",
      get(G + "/gpio16/direction") == "in\n" and st.st_mtime_ns == 1_000_000_000_000_000_000,
      (get(G + "/gpio16/direction"), st.st_mtime_ns))
check("GPIO 16 value never written by onvifd", get(G + "/gpio16/value") == "1\n", repr(get(G + "/gpio16/value")))

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
