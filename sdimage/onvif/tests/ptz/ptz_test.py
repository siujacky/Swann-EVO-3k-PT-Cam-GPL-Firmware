#!/usr/bin/env python3
"""cctv-sd onvifd: pan/tilt end-stop calibration, tested end to end against a fake motor.ko.

run.sh starts this inside a private namespace with its own /dev. This script mounts the fake
(fake_stepper.py: FUSE files /dev/fakemotor/stepper0 + stepper1, linked as /dev/stepper0 and
/dev/stepper1), starts the ARM onvifd under qemu-arm-static for each scenario and checks what
reaches the motor: the exact command sequence, that no move starts before the last one ended,
the physical result (axis in its mechanical middle, zero there, limits +-T/2), how PTZ requests
are refused or queued meanwhile, abort, a stuck motor (deadline), another writer interfering,
a missing motor, the API's login + CSRF rules, that the main loop stays responsive and idle,
and the bounds on runs: at most 2 by itself per boot (also when onvifd keeps dying during them),
a pause between requested runs, and a status that stays true across onvifd restarts.

This process is the FUSE daemon: it must never open the fake files itself (a file of its own
left open when it exits would hang the exit), it only looks at the Motor model.
Standard library only.  usage: ptz_test.py <workdir> [scenario ...]
"""
import base64, json, os, re, signal, socket, subprocess, sys, threading, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_stepper as fs                                       # noqa: E402

T = sys.argv[1]
ONLY = sys.argv[2:]
H, P = "127.0.0.1", 8080
PERSIST = "/mnt/persist/cctv"
CONF = PERSIST + "/camera.conf"
STATE, BOOTED = "/tmp/cctv_ptz_cal", "/tmp/booted"              # onvifd's state of this boot's last run
OLD_FLAG = "/tmp/cctv_ptz_calibrated"                            # (the first version's flag: removed too, so
                                                                 # that version can be run for comparison)
LOG = T + "/onvifd.log"
FAST = 8.0                                                      # time scale of the fake for most scenarios
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:600]), flush=True)
    return cond


def note(text):
    print("     " + text, flush=True)


# ------------------------------------------------------------------ HTTP / ONVIF helpers
def http(method, path, body=None, headers=None, timeout=15):
    s = socket.create_connection((H, P), timeout=timeout)
    hd = {"Host": f"{H}:{P}", "Connection": "close"}
    hd.update(headers or {})
    data = b""
    if body is not None:
        data = body.encode() if isinstance(body, str) else body
        hd.setdefault("Content-Type", "application/x-www-form-urlencoded")
        hd["Content-Length"] = str(len(data))
    s.sendall((f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hd.items()) + "\r\n").encode() + data)
    resp = b""
    while True:
        try:
            d = s.recv(65536)
        except socket.timeout:
            break
        if not d:
            break
        resp += d
    s.close()
    head, _, b = resp.partition(b"\r\n\r\n")
    try:
        status = int(head.split(b"\r\n")[0].split()[1])
    except Exception:
        status = 0
    return status, b


def post(path, data, auth=None, csrf=True):
    hd = {"X-CCTV-Request": "1"} if csrf else {}
    if auth:
        hd["Authorization"] = auth
    st, b = http("POST", path, urllib.parse.urlencode(data), hd)
    try:
        return st, json.loads(b)
    except Exception:
        return st, {"raw": b[:200]}


def jget(path, auth=None):
    st, b = http("GET", path, headers={"Authorization": auth} if auth else None)
    try:
        return st, json.loads(b)
    except Exception:
        return st, None


def basic(u, p):
    return "Basic " + base64.b64encode(f"{u}:{p}".encode()).decode()


def soap_ptz(body, auth=None):
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
           ' xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
           f'<s:Body>{body}</s:Body></s:Envelope>')
    hd = {"Content-Type": "application/soap+xml; charset=utf-8"}
    if auth:
        hd["Authorization"] = auth
    return http("POST", "/onvif/ptz_service", env, hd)


PT = '<tt:PanTilt x="{x}" y="{y}"/>'
CMOVE = '<tptz:ContinuousMove><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:Velocity>' + PT.format(x="0.5", y="0") + \
        '</tptz:Velocity></tptz:ContinuousMove>'
RMOVE = '<tptz:RelativeMove><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:Translation>' + PT.format(x="0.1", y="0") + \
        '</tptz:Translation></tptz:RelativeMove>'
SETPRESET = ('<tptz:SetPreset><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:PresetToken>2</tptz:PresetToken>'
             '</tptz:SetPreset>')
STOP = '<tptz:Stop><tptz:ProfileToken>Profile_1</tptz:ProfileToken></tptz:Stop>'
HOME = '<tptz:GotoHomePosition><tptz:ProfileToken>Profile_1</tptz:ProfileToken></tptz:GotoHomePosition>'
SETHOME = '<tptz:SetHomePosition><tptz:ProfileToken>Profile_1</tptz:ProfileToken></tptz:SetHomePosition>'
PRESET1 = '<tptz:GotoPreset><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:PresetToken>1</tptz:PresetToken></tptz:GotoPreset>'
STATUS = '<tptz:GetStatus><tptz:ProfileToken>Profile_1</tptz:ProfileToken></tptz:GetStatus>'


def amove(x, y):
    return ('<tptz:AbsoluteMove><tptz:ProfileToken>Profile_1</tptz:ProfileToken><tptz:Position>' + PT.format(x=x, y=y) +
            '</tptz:Position></tptz:AbsoluteMove>')


# ------------------------------------------------------------------ the fake motor + onvifd
FUSE_DIR = "/dev/fakemotor"
os.makedirs(FUSE_DIR, exist_ok=True)
motor = fs.Motor(speed=FAST)
srv = fs.FuseServer(FUSE_DIR, motor)
with open(T + "/fuse_conn", "w") as f:                          # run.sh aborts this connection if we die
    f.write(str(os.minor(os.stat(FUSE_DIR).st_dev)))


def link_devs(tilt=True, pan=True):
    for i, on in ((0, tilt), (1, pan)):
        p = "/dev/stepper%d" % i
        if os.path.lexists(p):
            os.unlink(p)
        if on:
            os.symlink(FUSE_DIR + "/stepper%d" % i, p)


link_devs()
proc = None


def olog():
    try:
        return open(LOG, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""


def stop_onvifd():
    global proc
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
    proc = None


GAP = "1000"                    # CCTV_PTZ_CAL_GAP_MS in the tests: 1 s between runs (camera: 60 s)
STATE_OK = "ok 1 auto 2026-11-28T00:00:00Z\ncalibrated in 13.7 s (pan -2048..2048, tilt -448..448 steps) - now to home\n"


def respawn(gap=GAP):
    """start onvifd again as S99onvif does after it exited: same /tmp, camera.conf and motor; returns the
    log offset once it answers"""
    global proc
    off = len(olog())
    env = dict(os.environ, ONVIF_IFACE="wlan0")
    env.pop("CCTV_PTZ_CAL_GAP_MS", None)
    if gap:
        env["CCTV_PTZ_CAL_GAP_MS"] = gap
    proc = subprocess.Popen(["qemu-arm-static", T + "/onvifd", str(P)], stderr=open(LOG, "a"), env=env)
    end = time.time() + 15
    while time.time() < end:
        try:
            socket.create_connection((H, P), timeout=1).close()
            return off
        except OSError:
            time.sleep(0.1)
    return off


def kill_onvifd():
    """onvifd dies at once (SIGKILL: a crash, the OOM killer)"""
    global proc
    if proc and proc.poll() is None:
        proc.send_signal(signal.SIGKILL)
        proc.wait(5)
    proc = None


def start_onvifd(conf="", booted=True, state=None, speed=FAST, io_sleep=0.010, tilt=(896, -150), pan=(4096, 700),
                 keep_motor=False, gap=GAP):
    """fresh camera.conf, /tmp/booted, onvifd state file and (unless keep_motor) a fresh motor; returns the
    log offset"""
    global motor
    stop_onvifd()
    if not keep_motor:
        motor.stop()
        motor = fs.Motor(speed=speed, io_sleep=io_sleep, tilt=tilt, pan=pan)
        srv.motor = motor
    with open(CONF, "w") as f:
        f.write(conf)
    for p, content in ((BOOTED, "123\n" if booted else None), (STATE, state), (OLD_FLAG, None)):
        if content is not None:
            with open(p, "w") as f:
                f.write(content)
        elif os.path.exists(p):
            os.unlink(p)
    return respawn(gap)


def cpu_s(pid):
    """user + system CPU seconds of a process (here: qemu running onvifd)"""
    f = open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()
    return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")


def wait_kthread(dev, prefix, since_ev=0, secs=20):
    """wait until the stepping thread logs '<prefix>...' for dev (among the events from index since_ev)"""
    end = time.time() + secs
    while time.time() < end:
        if any(w == "kthread" and d == dev and x.startswith(prefix) for (_, w, d, x, _) in motor.events()[since_ev:]):
            return True
        time.sleep(0.02)
    return False


def state_file():
    try:
        return open(STATE).read()
    except OSError:
        return ""


def status():
    st, s = jget("/api/status")
    return s or {}


def wait_state(want, secs, auth=None):
    """poll /api/status until ptz_cal.state is in want; returns (state dict, max latency s, polls)"""
    end, worst, n, s = time.time() + secs, 0.0, 0, {}
    while time.time() < end:
        t0 = time.time()
        st, s = jget("/api/status", auth)
        worst = max(worst, time.time() - t0)
        n += 1
        if s and s.get("ptz_cal", {}).get("state") in want:
            return s, worst, n
        time.sleep(0.2)
    return s or {}, worst, n


def cmds(since=0.0):
    """onvifd's commands to the motor: [(dev, text)] after t=since (fake's clock)"""
    return [(d, c) for (t, d, c, rc) in motor.commands() if t >= since]


def now_fake():
    return time.monotonic() - motor.t0


SEQ = [(1, "3"), (0, "3"),
       (0, "5 0"), (0, "2 896,1500"), (0, "2 -448,1500"), (0, "4"), (0, "5 896"),
       (1, "5 0"), (1, "2 4096,1500"), (1, "2 -2048,1500"), (1, "4"), (1, "5 4096")]


def no_command_while_moving():
    """every non-stop command to an axis came while that axis was idle (moves never overlap)"""
    ev = motor.events()
    bad = []
    for dev in (0, 1):
        spans, cur = [], None
        for (t, who, d, text, rc) in ev:
            if who == "kthread" and d == dev and text.startswith("start"):
                cur = t
            elif who == "kthread" and d == dev and text.startswith("end") and cur is not None:
                spans.append((cur, t))
                cur = None
        if cur is not None:
            spans.append((cur, 1e9))
        for (t, who, d, text, rc) in ev:
            if who == "onvifd" and d == dev and text != "3" and any(a < t < b for a, b in spans):
                bad.append((dev, text, round(t, 3)))
    return bad


def settle_gaps():
    """for each '2 -T/2' (back to the middle): seconds between the end of the move before and it"""
    ev = motor.events()
    gaps = []
    for i, (t, who, d, text, rc) in enumerate(ev):
        if who == "onvifd" and text in ("2 -448,1500", "2 -2048,1500"):
            ends = [te for (te, w2, d2, x2, _) in ev[:i] if w2 == "kthread" and d2 == d and x2.startswith("end")]
            gaps.append(round(t - ends[-1], 3) if ends else None)
    return gaps


# ====================================================================== scenarios
def sc_boot():
    """boot with the vendor app's calibration off (/tmp/booted): onvifd calibrates on its own, at
    REAL speed (the move deadlines must hold with motor.ko's actual timing)"""
    off = start_onvifd(speed=1.0)
    t_start = time.time()
    s, _, _ = wait_state(("running",), 3)
    check("boot: calibration runs at start when /tmp/booted exists (ptz_calibrate default auto)",
          s.get("calibrating") is True and s["ptz_cal"]["state"] == "running" and s["ptz_cal"]["mode"] == "auto", s.get("ptz_cal"))
    check("boot: the state file says running (counted before the first motor command: 1 run by itself)",
          state_file().startswith("running 1 auto "), state_file())
    # while it runs: moves refused / queued, the API stays quick
    time.sleep(0.5)
    st, j = post("/api/ptz", {"move": "left"})
    check("boot: POST /api/ptz move=left while calibrating -> 409, says why", st == 409 and "calibrating" in j.get("error", ""), (st, j))
    st, b = soap_ptz(CMOVE)
    check("boot: ONVIF ContinuousMove while calibrating -> SOAP fault", st == 500 and b"calibrating" in b and b"Fault" in b, (st, b[:300]))
    st, b = soap_ptz(RMOVE)
    check("boot: ONVIF RelativeMove while calibrating -> SOAP fault", st == 500 and b"calibrating" in b, (st, b[:200]))
    st, b = soap_ptz(SETHOME)
    check("boot: ONVIF SetHomePosition while calibrating -> fault (position unknown)", st == 500 and b"calibrating" in b, (st, b[:200]))
    st, b = soap_ptz(SETPRESET)
    check("boot: ONVIF SetPreset while calibrating -> fault, no preset stored (position unknown)",
          st == 500 and b"calibrating" in b and "preset2=" not in open(CONF).read(), (st, b[:200], open(CONF).read()))
    st, j = post("/api/ptz", {"move": "stop"})
    st2, b2 = soap_ptz(STOP)
    check("boot: Stop (API + ONVIF) while calibrating answers OK", st == 200 and j.get("ok") and st2 == 200 and b"StopResponse" in b2, (st, j, st2))
    st, b = soap_ptz(STATUS)
    check("boot: ONVIF GetStatus while calibrating -> MOVING", st == 200 and b"MOVING" in b, b[:400])
    st, d = jget("/api/debug")
    check("boot: /api/debug shows the running calibration", st == 200 and d and d.get("ptz_cal", {}).get("state") == "running"
          and d["ptz_cal"].get("axis") in ("tilt", "pan"), d and d.get("ptz_cal"))
    # 2 quiet seconds (no HTTP) while pan runs into its end stop: onvifd reads only that motor, every
    # 250 ms, and otherwise sleeps in poll() - a busy loop would starve the vendor app on the 1-core SoC
    started = wait_kthread(1, "start +4096", 0, 15)
    time.sleep(0.3)
    t0f, c0 = now_fake(), cpu_s(proc.pid)
    time.sleep(2.0)
    t1f, c1 = now_fake(), cpu_s(proc.pid)
    r1, r0 = motor.read_count(1, t0f, t1f), motor.read_count(0, t0f, t1f)
    cpu = (c1 - c0) / (t1f - t0f)
    in_move = started and not any(w == "kthread" and d == 1 and x.startswith("end") and t0f <= t <= t1f
                                  for (t, w, d, x, _) in motor.events())
    note("quiet 2 s while pan runs into its end stop: %d pan reads, %d tilt reads, onvifd (qemu) CPU %.1f %%"
         % (r1, r0, 100 * cpu))
    check("boot: during a move onvifd polls only that motor, about every 250 ms (5-12 pan reads in 2 s, no tilt read)",
          in_move and 5 <= r1 <= 12 and r0 == 0, (in_move, r1, r0))
    check("boot: the main loop sleeps meanwhile (onvifd under qemu < 20 % of a CPU)", in_move and cpu < 0.20, (in_move, cpu))
    s, worst, n = wait_state(("ok", "failed", "aborted"), 40)
    took = time.time() - t_start
    note("measured: %.1f s in all (onvifd says %.1f s), worst /api/status %.0f ms over %d polls, settle gaps %s s"
         % (took, s.get("ptz_cal", {}).get("last_s", -1), worst * 1000, n, settle_gaps()))
    check("boot: calibration ends ok", s.get("ptz_cal", {}).get("state") == "ok" and s.get("calibrating") is False
          and s.get("ptz_calibrated") is True, s.get("ptz_cal"))
    check("boot: real-speed run takes 10-20 s (vendor timing: 1500 us/step, 7488 steps)", 10 <= took <= 20, took)
    check("boot: the main loop stayed responsive (worst /api/status during it < 1.5 s)", worst < 1.5, (worst, n))
    got = cmds()
    check("boot: exact vendor command sequence (tilt then pan: 5 0, into the + stop, back T/2, 4, 5 T) and nothing else",
          got == SEQ, got)
    bad = no_command_while_moving()
    check("boot: no command was sent while that axis was still moving (each move awaited)", not bad, bad)
    gaps = settle_gaps()
    check("boot: back-to-middle starts 0.25-1.5 s after the end-stop move ended (vendor: 0-0.5 s)",
          len(gaps) == 2 and all(g is not None and 0.25 <= g <= 1.5 for g in gaps), gaps)
    a0, a1 = motor.axes
    check("boot: driver state after: pos 0, limits tilt [-448, 448], pan [-2048, 2048]",
          (a0.pos, a0.min, a0.max, a1.pos, a1.min, a1.max) == (0, -448, 448, 0, -2048, 2048),
          (a0.pos, a0.min, a0.max, a1.pos, a1.min, a1.max))
    check("boot: both axes physically in their mechanical middle (zero = middle)", a0.phys == 0 and a1.phys == 0, (a0.phys, a1.phys))
    check("boot: end-stop grinding only on the + stop, as expected from the power-on position (tilt 298, pan 2748 steps)",
          (a0.grind_hi, a0.grind_lo, a1.grind_hi, a1.grind_lo) == (298, 0, 2748, 0), (a0.grind_hi, a0.grind_lo, a1.grind_hi, a1.grind_lo))
    check("boot: no coil left on, motors idle", motor.idle() and not a0.coils_on and not a1.coils_on)
    check("boot: state file: ok, 1 run by itself", state_file().startswith("ok 1 auto ") and "calibrated in" in state_file(), state_file())
    lg = olog()[off:]
    check("boot: logged (start, each axis, done)", "ptz: calibrating (at start" in lg and "ptz: tilt calibrated: limits [-448, 448]" in lg
          and "ptz: pan calibrated: limits [-2048, 2048]" in lg and "ptz: calibrated in" in lg, lg[-800:])
    st, j = post("/api/ptz", {"move": "right"})
    time.sleep(0.4)
    got = cmds()[len(SEQ):]
    check("boot: moves work again after it (right -> 2 <to +2048>,1900)", st == 200 and got[:1] == [(1, "2 2048,1900")], (st, got))
    post("/api/ptz", {"move": "stop"})


def sc_respawn():
    """onvifd restarted later in the same boot (its state file says ok): no second calibration; an
    unreadable state file: none by itself either"""
    off = start_onvifd(state=STATE_OK)
    time.sleep(2.5)
    s = status()
    check("respawn: no calibration again in this boot (state file: ok)", cmds() == [] and s.get("ptz_cal", {}).get("state") == "ok"
          and "earlier in this boot" in s["ptz_cal"].get("msg", ""), (cmds(), s.get("ptz_cal")))
    check("respawn: logged", "calibrated earlier in this boot" in olog()[off:])
    start_onvifd(state="garbage\n")
    time.sleep(2.5)
    s = status()
    check("respawn: unreadable state file -> no run by itself (it cannot tell how many ran), says why",
          cmds() == [] and s.get("ptz_cal", {}).get("state") == "failed" and "unreadable" in s["ptz_cal"].get("msg", ""),
          (cmds(), s.get("ptz_cal")))


def sc_crashloop():
    """onvifd dies during its run at start, again and again (S99onvif respawns it; each new onvifd feeds
    the watchdog, so nothing else would end this): at most 2 runs by itself in a boot, then only a stop"""
    start_onvifd()
    a0 = motor.axes[0]
    since = 0
    for k in (1, 2):
        ok = wait_kthread(0, "start +896", since, 20)
        time.sleep(0.05)
        kill_onvifd()
        note("killed onvifd #%d while tilt ran into its end stop (found: %s): tilt counter %d, grinding %d steps"
             % (k, ok, a0.pos, a0.grind_hi))
        time.sleep(0.3)
        since = len(motor.events())
        n_cmd = len(cmds())
        respawn()
        if k == 1:
            wait_kthread(0, "start +896", since, 20)
            got = cmds()[n_cmd:]
            check("crashloop: onvifd #2 runs it once more (the run before did not finish)",
                  got[:4] == [(1, "3"), (0, "3"), (0, "5 0"), (0, "2 896,1500")], got)
    time.sleep(3.0)
    got = cmds()[n_cmd:]                                        # (counted before onvifd #3 began)
    s = status()
    pc = s.get("ptz_cal", {})
    check("crashloop: onvifd #3 starts no 3rd run - it only stops what #2 left moving", got == [(1, "3"), (0, "3")], got)
    check("crashloop: in all, tilt was sent into its end stop twice (two runs)", cmds().count((0, "5 0")) == 2, cmds())
    check("crashloop: status: failed, 'did not finish', 2 runs by itself, the way out shown",
          pc.get("state") == "failed" and "did not finish" in pc.get("msg", "") and pc.get("auto_runs") == 2
          and "2 runs by itself in this boot did not succeed" in pc.get("msg", "") and "/api/ptz/calibrate" in pc.get("msg", ""), pc)
    note("tilt grinding after the 2 cut-short runs: %d steps" % a0.grind_hi)
    respawn_n0 = len(cmds())
    kill_onvifd()
    respawn()
    time.sleep(2.0)
    check("crashloop: onvifd #4 neither (only the stop again)", cmds()[respawn_n0:] == [(1, "3"), (0, "3")], cmds()[respawn_n0:])
    st, j = post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 30)
    check("crashloop: a run asked for still works and ends ok", st == 200 and s.get("ptz_cal", {}).get("state") == "ok"
          and motor.axes[0].phys == 0 and motor.axes[1].phys == 0, (st, j, s.get("ptz_cal")))


def sc_truth():
    """after an onvifd restart the status still tells what the last run of this boot did (not 'ok' from
    an older one), and a run asked for is never repeated by itself"""
    start_onvifd()
    s, _, _ = wait_state(("ok", "failed", "aborted"), 30)
    check("truth: run at start ok", s.get("ptz_cal", {}).get("state") == "ok", s.get("ptz_cal"))
    time.sleep(1.3)                                             # (the pause between runs: 1 s in the tests)
    n_ev = len(motor.events())
    st, j = post("/api/ptz/calibrate", {})
    wait_kthread(1, "start +4096", n_ev, 20)
    time.sleep(0.05)
    st2, j2 = post("/api/ptz/calibrate", {"action": "abort"})
    check("truth: a requested run, aborted while pan runs into its end stop", st == 200 and st2 == 200
          and j2.get("ptz_cal", {}).get("state") == "aborted", (st, j, st2, j2))
    stop_onvifd()
    n0 = len(cmds())
    respawn()
    time.sleep(2.0)
    s = status()
    pc = s.get("ptz_cal", {})
    check("truth: after an onvifd restart: 'aborted' (not 'ok' from the run at start), pan not calibrated, no run by itself",
          pc.get("state") == "aborted" and "earlier in this boot" in pc.get("msg", "") and "stopped by request" in pc.get("msg", "")
          and s.get("ptz_calibrated") is False and cmds()[n0:] == [], (pc, s.get("ptz_calibrated"), cmds()[n0:]))
    n_ev = len(motor.events())
    st, j = post("/api/ptz/calibrate", {})
    wait_kthread(0, "start +896", n_ev, 20)
    time.sleep(0.05)
    kill_onvifd()
    time.sleep(0.3)
    n0 = len(cmds())
    respawn()
    time.sleep(2.0)
    s = status()
    pc = s.get("ptz_cal", {})
    check("truth: a requested run cut short by an onvifd restart -> 'failed: did not finish', motors stopped, not repeated",
          st == 200 and pc.get("state") == "failed" and "did not finish" in pc.get("msg", "") and "asked for" in pc.get("msg", "")
          and cmds()[n0:] == [(1, "3"), (0, "3")], (st, pc, cmds()[n0:]))


def sc_retry():
    """the run at start fails (here the vendor app's tracking stops pan on each of 3 tries): onvifd tries
    once more by itself after the pause (3 s here, 60 s on the camera); an abort cancels that"""
    start_onvifd(gap="3000")
    for k in (1, 2, 3):
        motor.inject(1, 500 * k, "3")
    s, _, _ = wait_state(("failed", "ok"), 30)
    pc = s.get("ptz_cal", {})
    check("retry: the run at start fails (pan stopped by another program 3 times), a second try is announced",
          pc.get("state") == "failed" and "tries once more" in pc.get("msg", "") and pc.get("retry_in_s") is not None, pc)
    s, _, _ = wait_state(("ok",), 30)
    pc = s.get("ptz_cal", {})
    check("retry: the second run by itself ends ok (2 runs by itself), pan centred",
          pc.get("state") == "ok" and pc.get("auto_runs") == 2 and cmds().count((0, "5 0")) == 2 and motor.axes[1].phys == 0
          and (motor.axes[1].min, motor.axes[1].max) == (-2048, 2048), (pc, cmds()))
    # an abort while the second try waits: cancelled, also for a respawned onvifd
    link_devs(tilt=True, pan=False)
    try:
        start_onvifd(gap="4000")
        s, _, _ = wait_state(("failed",), 20)
        st, j = post("/api/ptz/calibrate", {"action": "abort"})
        check("retry: abort while the second try waits -> 'The second try is cancelled'",
              st == 200 and j.get("msg") == "The second try is cancelled" and "retry_in_s" not in j.get("ptz_cal", {}), (st, j))
        n0 = len(cmds())
        time.sleep(5.0)
        check("retry: ...and it does not come", cmds()[n0:] == [] and cmds().count((0, "5 0")) == 1, cmds())
        stop_onvifd()
        respawn(gap="4000")
        time.sleep(2.0)
        check("retry: ...nor after an onvifd restart", cmds()[n0:] == [] and status().get("ptz_cal", {}).get("state") == "failed",
              (cmds()[n0:], status().get("ptz_cal")))
    finally:
        link_devs()


def sc_cooldown():
    """a run asked for waits 60 s after the end of the one before (every run grinds the + end stops):
    429 with the time left; abort is always taken"""
    start_onvifd(conf="ptz_calibrate=off\n", gap=None)                 # the camera's real pause
    st, j = post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 30)
    st2, j2 = post("/api/ptz/calibrate", {})
    m = re.search(r"try again in (\d+) s", j2.get("error", ""))
    check("cooldown: a start right after a run -> 429 'try again in ~60 s', nothing sent",
          st == 200 and s.get("ptz_cal", {}).get("state") == "ok" and st2 == 429 and m and 55 <= int(m.group(1)) <= 60
          and cmds()[len(SEQ):] == [], (st, st2, j2, cmds()[len(SEQ):]))
    st, j = post("/api/ptz/calibrate", {"action": "abort"})
    st2, j2 = post("/api/ptz", {"move": "right"})
    check("cooldown: abort and moves still taken", st == 200 and j.get("msg") == "No calibration running" and st2 == 200, (j, j2))
    post("/api/ptz", {"move": "stop"})
    start_onvifd(conf="ptz_calibrate=off\n", gap="3000")
    post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 30)
    st, j = post("/api/ptz/calibrate", {})
    time.sleep(3.2)
    st2, j2 = post("/api/ptz/calibrate", {})
    check("cooldown: (pause 3 s) refused at once, taken after the pause", st == 429 and st2 == 200
          and j2.get("ptz_cal", {}).get("state") == "running", (st, j, st2, j2))
    wait_state(("ok", "failed", "aborted"), 30)


def sc_modes():
    """who calibrates at start: the vendor app unless /tmp/booted exists; ptz_calibrate=app / off"""
    for conf, booted, name, want in (("", False, "no /tmp/booted (S98tuning not updated)", "is missing"),
                                     ("ptz_calibrate=app\n", True, "ptz_calibrate=app", "ptz_calibrate=app"),
                                     ("ptz_calibrate=off\n", True, "ptz_calibrate=off", "ptz_calibrate=off")):
        off = start_onvifd(conf=conf, booted=booted)
        time.sleep(2.5)
        s = status()
        check(f"modes: {name}: no calibration at start, reason shown", cmds() == [] and s.get("ptz_cal", {}).get("state") == "none"
              and want in s["ptz_cal"].get("msg", "") and want in olog()[off:], (cmds(), s.get("ptz_cal")))
    check("modes: off says that pan/tilt have no soft limits then", "no soft limits" in status().get("ptz_cal", {}).get("msg", ""),
          status().get("ptz_cal"))
    st, c = jget("/api/config")
    check("modes: GET /api/config shows ptz_calibrate", c and c.get("ptz_calibrate") == "off", c and c.get("ptz_calibrate"))
    st, j = post("/api/config", {"ptz_calibrate": "bogus"})
    check("modes: POST /api/config ptz_calibrate=bogus -> 400", st == 400, (st, j))
    st, j = post("/api/config", {"ptz_calibrate": "app"})
    conf = open(CONF).read()
    check("modes: ptz_calibrate=app saved", st == 200 and "ptz_calibrate=app" in conf, (st, conf))
    st, j = post("/api/config", {"ptz_calibrate": "auto"})
    conf = open(CONF).read()
    check("modes: ptz_calibrate=auto (the default) removes the line", st == 200 and "ptz_calibrate" not in conf, (st, conf))


def sc_api():
    """POST /api/ptz/calibrate: CSRF + login, start / already running / bad action; queued moves"""
    pw = "admin_user=admin\nadmin_pass=s3cret-pass\n"
    start_onvifd(conf="ptz_calibrate=off\nhome=0.25,0.25\npreset1=0.500,-0.500\n" + pw)
    A = basic("admin", "s3cret-pass")
    st, j = post("/api/ptz/calibrate", {}, auth=None)
    check("api: without login -> 401", st == 401, st)
    st, j = post("/api/ptz/calibrate", {}, auth=A, csrf=False)
    check("api: login but no X-CCTV-Request header -> 403 (CSRF)", st == 403, (st, j))
    st, _ = http("GET", "/api/ptz/calibrate", headers={"Authorization": A})
    check("api: GET /api/ptz/calibrate does nothing (404)", st == 404, st)
    st, j = post("/api/ptz/calibrate", {"action": "bogus"}, auth=A)
    st2, j2 = post("/api/ptz/calibrate", {"action": "x" * 40}, auth=A)
    check("api: bad / too long action -> 400", st == 400 and st2 == 400, (st, j, st2, j2))
    time.sleep(0.3)
    check("api: none of these reached the motor", cmds() == [], cmds())
    st, j = post("/api/ptz/calibrate", {}, auth=A)
    check("api: login + header -> 200, calibration running", st == 200 and j.get("ok") and j.get("ptz_cal", {}).get("state") == "running",
          (st, j))
    st, j = post("/api/ptz/calibrate", {"action": "start"}, auth=A)
    check("api: a second start while running -> 200 'already running', not a second run",
          st == 200 and "already" in j.get("msg", ""), (st, j))
    s, _, _ = wait_state(("ok", "failed", "aborted"), 30, auth=A)
    check("api: ends ok", s.get("ptz_cal", {}).get("state") == "ok", s.get("ptz_cal"))
    time.sleep(0.6)
    # not calibrated before -> afterwards to home (0.25, 0.25): pan -2048 + 0.625 * 4096 = 512, tilt 112
    got = cmds()
    check("api: the vendor sequence, then home (pan 512, tilt 112; never calibrated before)",
          got[:len(SEQ)] == SEQ and got[len(SEQ):] == [(1, "2 512,500"), (0, "2 112,500")], got)
    # 2nd run from a known view: queued moves, the last one wins (preset 1, home, then AbsoluteMove)
    time.sleep(0.8)                                             # (the pause between runs: 1 s in the tests)
    n0 = len(cmds())
    st0, j0 = post("/api/ptz/calibrate", {}, auth=A)
    time.sleep(0.3)
    st, b = soap_ptz(PRESET1, auth=A)
    check("api: ONVIF GotoPreset while calibrating -> OK (waits for the end)", st0 == 200 and st == 200
          and b"GotoPresetResponse" in b, (st0, j0, st, b[:200]))
    st, j = post("/api/ptz", {"move": "home"}, auth=A)
    check("api: POST /api/ptz move=home while calibrating -> queued", st == 200 and j.get("queued") is True, (st, j))
    st, b = soap_ptz(amove("-0.5", "0.5"), auth=A)
    check("api: ONVIF AbsoluteMove while calibrating -> OK (waits; replaces the earlier ones)", st == 200 and b"AbsoluteMoveResponse" in b, st)
    st, j = post("/api/ptz", {"move": "left"}, auth=A)
    check("api: POST /api/ptz move=left while calibrating -> 409", st == 409, (st, j))
    s = status_auth(A)
    check("api: status shows a queued move", s.get("ptz_cal", {}).get("queued") is True, s.get("ptz_cal"))
    s, _, _ = wait_state(("ok", "failed", "aborted"), 30, auth=A)
    time.sleep(0.6)
    got = cmds()[n0:]
    # (-0.5, 0.5): pan -2048 + 0.25 * 4096 = -1024, tilt -448 + 0.75 * 896 = 224
    check("api: after the 2nd run: only the last request (AbsoluteMove -> pan -1024, tilt 224) is done",
          got[:len(SEQ)] == SEQ and got[len(SEQ):] == [(1, "2 -1024,500"), (0, "2 224,500")], got)
    # 3rd run: a queued preset, then Stop drops it -> back to the view from before (-1024 / 224)
    time.sleep(0.8)
    n0 = len(cmds())
    st0, j0 = post("/api/ptz/calibrate", {}, auth=A)
    time.sleep(0.3)
    soap_ptz(PRESET1, auth=A)
    st, b = soap_ptz(STOP, auth=A)
    s, _, _ = wait_state(("ok", "failed", "aborted"), 30, auth=A)
    time.sleep(0.6)
    got = cmds()[n0:]
    check("api: Stop drops the queued preset; afterwards back to the view from before (-1024, 224)",
          st0 == 200 and st == 200 and got[len(SEQ):] == [(1, "2 -1024,500"), (0, "2 224,500")], (st0, j0, got))


def status_auth(auth):
    st, s = jget("/api/status", auth)
    return s or {}


def sc_abort():
    """abort while pan runs into its end stop; abort in the pause between the axes"""
    start_onvifd(conf="ptz_calibrate=off\n")
    post("/api/ptz/calibrate", {})
    end = time.time() + 20
    while time.time() < end and not any(w == "kthread" and d == 1 and x.startswith("start +4096") for (_, w, d, x, _) in motor.events()):
        time.sleep(0.05)
    time.sleep(0.1)
    st, j = post("/api/ptz/calibrate", {"action": "abort"})
    time.sleep(0.5)
    s = status()
    got = cmds()
    a0, a1 = motor.axes
    check("abort: action=abort -> 200, state aborted, not calibrated", st == 200 and j.get("ptz_cal", {}).get("state") == "aborted"
          and s.get("ptz_calibrated") is False and s.get("calibrating") is False, (st, j, s.get("ptz_cal")))
    check("abort: pan stopped at once ('3'), nothing after it", got[-1] == (1, "3") and got[-2] == (1, "2 4096,1500") and motor.idle(), got)
    check("abort: tilt kept its calibration, pan has no limits (its zero is lost)",
          (a0.min, a0.max) == (-448, 448) and (a1.min, a1.max) == (fs.INT_MIN, fs.INT_MAX), (a0.min, a0.max, a1.min, a1.max))
    check("abort: says pan has no limits until calibrated again", "no limits until it is calibrated again" in s["ptz_cal"]["msg"], s["ptz_cal"])
    check("abort: the Live page line would say 'not calibrated' (ptz_calibrated false)", s.get("ptz_calibrated") is False, s)
    st, j = post("/api/ptz/calibrate", {"action": "abort"})
    check("abort: abort with nothing running -> 200 'No calibration running'", st == 200 and "No calibration" in j.get("msg", ""), j)
    n0, p_before = len(cmds()), a1.pos
    st, j = post("/api/ptz", {"move": "right"})
    time.sleep(0.4)
    got = cmds()[n0:]
    m = re.match(r"2 (-?\d+),1900$", got[0][1]) if got and got[0][0] == 1 else None
    check("abort: moves allowed again; pan (no limits) stays within the conservative +-1000 window",
          st == 200 and m and p_before + int(m.group(1)) == 1000, (st, got, p_before))
    post("/api/ptz", {"move": "stop"})
    # abort in the pause between the axes (tilt done, pan's turn not come): pan untouched, keeps its limits
    start_onvifd(conf="ptz_calibrate=off\n")
    with motor.cv:
        for a, h in ((motor.axes[0], 448), (motor.axes[1], 2048)):
            a.min, a.max = -h, h
    res = {}

    def hook(dev, text):                                        # (FUSE thread: answer first, abort from a thread)
        if (dev, text) == (0, "5 896") and "t" not in res:
            res["t"] = threading.Thread(target=lambda: res.update(r=post("/api/ptz/calibrate", {"action": "abort"})))
            res["t"].start()
    motor.on_write = hook
    post("/api/ptz/calibrate", {})
    end = time.time() + 20
    while time.time() < end and "r" not in res:
        time.sleep(0.02)
    motor.on_write = None
    time.sleep(0.5)
    s = status()
    pan_cmds = [c for c in cmds() if c[0] == 1]
    check("abort: in the pause after tilt -> 'pan was not touched'; pan keeps its limits, got nothing but the first stop",
          res.get("r", (0,))[0] == 200 and "pan was not touched" in s.get("ptz_cal", {}).get("msg", "")
          and (motor.axes[1].min, motor.axes[1].max) == (-2048, 2048) and pan_cmds == [(1, "3")],
          (res.get("r"), s.get("ptz_cal"), pan_cmds, motor.axes[1].min, motor.axes[1].max))


def sc_timeout():
    """a motor that never reports idle (tilt): deadline, stop, failed; pan never touched"""
    start_onvifd(conf="ptz_calibrate=off\n")
    motor.axes[0].stall = True
    t0 = time.time()
    post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 25)
    took = time.time() - t0
    note("measured: failed after %.1f s" % took)
    got = cmds()
    check("timeout: stuck tilt -> failed after its move deadline (896 x 1.5 ms x 2.2 + 3 s = 6 s)",
          s.get("ptz_cal", {}).get("state") == "failed" and "still moving" in s["ptz_cal"].get("msg", "") and 5.5 <= took <= 9,
          (took, s.get("ptz_cal")))
    check("timeout: tilt got its stop; pan got nothing but the initial stop",
          got == [(1, "3"), (0, "3"), (0, "5 0"), (0, "2 896,1500"), (0, "3")], got)
    motor.axes[0].stall = False


def sc_interfere():
    """another writer (the vendor app's tracking) moves pan mid-calibration: detected, pan redone"""
    start_onvifd(conf="ptz_calibrate=off\n")
    motor.inject(1, 1000, "3")                                  # stops pan's run into the end stop
    post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 40)
    got = cmds()
    a1 = motor.axes[1]
    check("interfere: a stop from another program -> pan redone, then ok", s.get("ptz_cal", {}).get("state") == "ok"
          and got.count((1, "5 0")) == 2 and got[-5:] == SEQ[-5:], (s.get("ptz_cal"), got))
    check("interfere: logged as a wrong end position, try 2 of 3", "ended at 1000, not 4096" in olog() and "try 2 of 3" in olog())
    check("interfere: pan still physically centred afterwards", a1.phys == 0 and a1.pos == 0 and (a1.min, a1.max) == (-2048, 2048),
          (a1.phys, a1.pos, a1.min, a1.max))
    # a tracking move ('2' override) in the way-back phase
    start_onvifd(conf="ptz_calibrate=off\n")
    motor.inject(0, 896 + 100, "2 -300,1000")                   # tilt, 100 steps into the way back
    post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 40)
    a0 = motor.axes[0]
    check("interfere: a foreign move on the way back -> tilt redone, ok, centred", s.get("ptz_cal", {}).get("state") == "ok"
          and cmds().count((0, "5 0")) == 2 and a0.phys == 0 and a0.pos == 0, (s.get("ptz_cal"), cmds(), a0.phys))
    # a zero ('4') that the driver answers but does not do: only the read-back can tell
    start_onvifd(conf="ptz_calibrate=off\n")
    motor.swallow.append((1, "4"))
    post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 40)
    a1 = motor.axes[1]
    check("interfere: a pan zero that did not take -> caught by the read-back, pan redone, ok, centred, zero 0",
          s.get("ptz_cal", {}).get("state") == "ok" and cmds().count((1, "5 0")) == 2 and "zero / limits did not take" in olog()
          and (a1.pos, a1.phys, a1.min, a1.max) == (0, 0, -2048, 2048), (s.get("ptz_cal"), cmds(), a1.pos, a1.phys))
    # three times in a row: give up, stop, say so (a requested run: no second try by itself)
    start_onvifd(conf="ptz_calibrate=off\n")
    for k in (1, 2, 3):
        motor.inject(1, 500 * k, "3")
    post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 40)
    msg = s.get("ptz_cal", {}).get("msg", "")
    check("interfere: interrupted on each of 3 tries -> failed, the whole reason shown", s.get("ptz_cal", {}).get("state") == "failed"
          and "on each of 3 tries" in msg and msg.endswith("pan has no limits until it is calibrated again")
          and cmds().count((1, "5 0")) == 3 and motor.idle(), (s.get("ptz_cal"), cmds()))
    time.sleep(2.0)
    check("interfere: a requested run that failed is not repeated by itself", cmds().count((1, "5 0")) == 3, cmds())


def sc_ir():
    """the vendor app switches IR (day/night) during the calibration: the stepping thread spends 400 ms
    on it, positions unchanged -> still ok"""
    start_onvifd(conf="ptz_calibrate=off\n", speed=4.0)
    motor.inject(1, 300, "6 1")
    post("/api/ptz/calibrate", {})
    s, _, _ = wait_state(("ok", "failed", "aborted"), 40)
    check("ir: IR switch during the calibration -> still ok", s.get("ptz_cal", {}).get("state") == "ok" and motor.ir is True, s.get("ptz_cal"))


def sc_slow_driver():
    """a slower driver (100 ms per read / write instead of 10): still ok, API still answers"""
    start_onvifd(conf="ptz_calibrate=off\n", io_sleep=0.1)
    post("/api/ptz/calibrate", {})
    s, worst, n = wait_state(("ok", "failed", "aborted"), 60)
    check("slow driver: ok, worst /api/status < 2 s", s.get("ptz_cal", {}).get("state") == "ok" and worst < 2.0, (s.get("ptz_cal"), worst))


def sc_missing():
    """no pan device (motor.ko half there): tilt done, pan fails cleanly, one more run by itself (the
    same), then none; onvifd keeps running"""
    link_devs(tilt=True, pan=False)
    try:
        off = start_onvifd()
        s, _, _ = wait_state(("ok", "failed", "aborted"), 20)
        check("missing: no /dev/stepper1 -> failed with the reason, tilt calibrated, pan not touched",
              s.get("ptz_cal", {}).get("state") == "failed" and "pan motor /dev/stepper1 not available" in s["ptz_cal"].get("msg", "")
              and "pan was not touched" in s["ptz_cal"]["msg"] and motor.axes[0].min == -448, s.get("ptz_cal"))
        end = time.time() + 20
        while time.time() < end and not (cmds().count((0, "5 0")) == 2 and status().get("ptz_cal", {}).get("state") == "failed"):
            time.sleep(0.2)
        time.sleep(3.0)                                         # 3 pauses: no third run
        pc = status().get("ptz_cal", {})
        check("missing: one more run by itself after the pause, then none (2 in all)", cmds().count((0, "5 0")) == 2
              and pc.get("state") == "failed" and pc.get("auto_runs") == 2 and "retry_in_s" not in pc
              and "2 runs by itself in this boot did not succeed" in pc.get("msg", ""), (pc, cmds()))
        check("missing: onvifd still serves the API", jget("/api/config")[0] == 200 and proc.poll() is None)
        check("missing: state file says failed (a respawned onvifd does not start a 3rd run)", state_file().startswith("failed 2 auto "),
              state_file())
    finally:
        link_devs()


def sc_nolimits():
    """regression: with no driver limits (fresh motor.ko) a move must stay in a conservative window - tilt
    +-448 (half its range), pan +-1000. The shipped v0.7 onvifd computed max - min in 32 bits:
    [INT_MIN, INT_MAX] overflowed and it sent '2 2147483647,...'"""
    start_onvifd(conf="ptz_calibrate=off\n")
    st, j = post("/api/ptz", {"move": "right"})
    time.sleep(0.4)
    got = cmds()
    check("nolimits: move=right with no limits -> '2 1000,1900' (bounded)", st == 200 and got[:1] == [(1, "2 1000,1900")], got)
    post("/api/ptz", {"move": "stop"})
    start_onvifd(conf="ptz_calibrate=off\n")                    # fresh motor: both axes at 0, no limits
    st, j = post("/api/ptz", {"move": "up"})
    time.sleep(0.4)
    got = cmds()
    check("nolimits: move=up with no limits -> tilt '2 448,1900' (half its range, not +-1000)",
          st == 200 and got[:2] == [(1, "3"), (0, "2 448,1900")], got)
    post("/api/ptz", {"move": "stop"})
    start_onvifd(conf="ptz_calibrate=off\n")
    st, b = soap_ptz(amove("1", "1"))
    time.sleep(0.4)
    got = cmds()
    check("nolimits: AbsoluteMove (1, 1) with no limits -> pan +1000, tilt +448",
          st == 200 and got[:2] == [(1, "2 1000,500"), (0, "2 448,500")], got)
    post("/api/ptz", {"move": "stop"})


SCENARIOS = [("boot", sc_boot), ("respawn", sc_respawn), ("crashloop", sc_crashloop), ("truth", sc_truth),
             ("retry", sc_retry), ("cooldown", sc_cooldown), ("modes", sc_modes), ("api", sc_api), ("abort", sc_abort),
             ("timeout", sc_timeout), ("interfere", sc_interfere), ("ir", sc_ir), ("slow", sc_slow_driver),
             ("missing", sc_missing), ("nolimits", sc_nolimits)]

try:
    for name, fn in SCENARIOS:
        if ONLY and name not in ONLY:
            continue
        print(f"--- {name}: {fn.__doc__.strip().splitlines()[0]}", flush=True)
        try:
            fn()
        except Exception as e:                                   # a broken scenario fails, the rest still runs
            check(f"{name}: scenario ran without an exception", False, repr(e))
finally:
    stop_onvifd()
    motor.stop()
    srv.close()

ok = sum(1 for _, c in results if c)
print(f"\n{ok}/{len(results)} passed")
sys.exit(0 if results and ok == len(results) else 1)
