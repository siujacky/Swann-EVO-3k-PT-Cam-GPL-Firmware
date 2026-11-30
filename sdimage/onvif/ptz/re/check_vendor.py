#!/usr/bin/env python3
"""Re-derive, from the stock binaries, every vendor fact the onvifd pan/tilt calibration relies on,
and check each one automatically (exit 1 if any does not hold - e.g. a different app version).

  python3 -I check_vendor.py <swann_2505ac> <motor.ko> [--dump DIR]
needs: arm-linux-gnueabihf-objdump (Ubuntu binutils-arm-linux-gnueabihf). Offline, read-only.
--dump DIR writes the annotated listings used (calibration functions, main, init_normal_mode,
the cmd_exe client, motor.ko) for reading along.

The app is a stripped ARM-mode executable: strings are loaded PC-relatively
(ldr rX, [pc, #n] ; ... ; add rX, pc, rX), which this script resolves (target = pool word +
address of the add + 8) to annotate the listing with the C strings.
"""
import hashlib, re, struct, subprocess, sys

APP_SHA = "56319964f460a0d28f47326dd73168ff48d0f1589316043023d7112a65b3dceb"
KO_SHA = "096b2d823f1838cf4f3a7b549113342c6bffcef7f2ffd393dd02aae04e82f4b6"
OBJDUMP = "arm-linux-gnueabihf-objdump"
fails = []


def ok(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "   -> " + str(info)[:300]))
    if not cond:
        fails.append(name)
    return cond


app_path, ko_path = sys.argv[1], sys.argv[2]
dump = sys.argv[sys.argv.index("--dump") + 1] if "--dump" in sys.argv else None
app = open(app_path, "rb").read()
ko = open(ko_path, "rb").read()
ok("input: swann_2505ac is the stock v2.3.76 file (sha256 %s...)" % APP_SHA[:16], hashlib.sha256(app).hexdigest() == APP_SHA)
ok("input: motor.ko is the stock file (sha256 %s...)" % KO_SHA[:16], hashlib.sha256(ko).hexdigest() == KO_SHA)


def va2off(va):                                   # the two LOAD segments of the app
    if 0x10000 <= va < 0x10000 + 0x77D02C:
        return va - 0x10000
    if 0x79D790 <= va < 0x79D790 + 0x19764:
        return va - 0x79D790 + 0x77D790
    return None


def word(va, signed=False):
    o = va2off(va)
    return struct.unpack_from("<i" if signed else "<I", app, o)[0] if o is not None else None


def cstr(va):
    o = va2off(va)
    if o is None:
        return None
    e = app.find(b"\0", o, o + 200)
    s = app[o:e if e >= 0 else o + 200]
    return s.decode() if s and all(32 <= c < 127 or c in (9, 10) for c in s) else None


def disasm(lo, hi):
    """annotated ARM listing [(addr, mnemonic+operands, resolved target or None)] of lo..hi"""
    out = subprocess.run([OBJDUMP, "-d", "--no-show-raw-insn", "--start-address=0x%x" % lo,
                          "--stop-address=0x%x" % hi, app_path], capture_output=True, text=True, check=True).stdout
    rows, last = [], {}
    for line in out.splitlines():
        m = re.match(r"^\s*([0-9a-f]+):\s+(\S.*?)\s*$", line)
        if not m:
            continue
        a, ins = int(m.group(1), 16), m.group(2)
        tgt = None
        mm = re.match(r"ldr\s+(\w+), \[pc, #-?\d+\]\s+@ ([0-9a-f]+)", ins)
        if mm:
            last[mm.group(1)] = word(int(mm.group(2), 16))
        mm = re.match(r"add\s+(\w+), pc, (\w+)$", ins)
        if mm and last.get(mm.group(2)) is not None:
            tgt = (last[mm.group(2)] + a + 8) & 0xFFFFFFFF
        rows.append((a, ins, tgt))
    return rows


def ann(rows):
    return "\n".join("%6x: %-44s%s" % (a, ins, "" if t is None else ";; -> %x %r" % (t, cstr(t))) for a, ins, t in rows)


dumps = {}


def fn(name, lo, hi):
    rows = disasm(lo, hi)
    dumps[name] = ann(rows)
    return rows


def strs(rows):
    return [cstr(t) for a, i, t in rows if t is not None and cstr(t)]


def find(rows, pattern, start=0):
    for k in range(start, len(rows)):
        if re.search(pattern, rows[k][1]):
            return k
    return -1


# --------------------------------------------------------------- the calibration of one axis
cal = fn("calibrate_axis_0x17b4c", 0x17B4C, 0x17CA0)
seq = []
for k, (a, ins, t) in enumerate(cal):
    s = cstr(t) if t is not None else None
    if s and s.startswith("%c"):
        # the command code is the r2 immediate set near the sprintf
        code = None
        for j in range(max(0, k - 6), min(len(cal), k + 6)):
            m = re.match(r"mov\s+r2, #(\d+)", cal[j][1])
            if m:
                code = chr(int(m.group(1)))
                if j > k:
                    break
        seq.append((s, code))
    if re.match(r"bl\s+17ac4\b", ins):
        seq.append(("wait", None))
want = [("%c 0", "5"), ("%c %d,%d", "0"), ("wait", None), ("%c -%d,%d", "0"), ("wait", None), ("%c", "4"), ("%c %d", "5")]
ok("0x17b4c per axis: '5 0', '0 T,us', wait, '0 -T/2,us', wait, '4', '5 T' (in this order)", seq == want, seq)
ok("0x17b4c: the way back is T/2 (asr #1 of the table's total)", find(cal, r"asr\s+r3, r3, #1") > 0)
ok("0x17b4c: per-axis entry = table + 20 * axis; T at +12, period at +8",
   find(cal, r"mov\s+r7, #20") > 0 and find(cal, r"ldr\s+r3, \[r0, #12\]") > 0 and find(cal, r"ldr\s+r0, \[r0, #8\]") > 0)

both = fn("calibrate_both_0x17cbc", 0x17CBC, 0x17DB0)
k0 = find(both, r"bl\s+17b4c")
k1 = find(both, r"bl\s+17b4c", k0 + 1)
ok("0x17cbc: axis 0 (tilt, /dev/stepper0) first, then axis 1 (pan)", k0 > 0 and k1 > k0 and
   re.match(r"mov\s+r0, #0", both[k0 - 1][1]) and re.match(r"mov\s+r0, r7", both[k1 - 1][1])
   and find(both, r"mov\s+r7, #1") >= 0, both[max(0, k0 - 2):k1 + 1])
ok("0x17cbc: busy flag (state+96) set around it: the app refuses its own moves meanwhile",
   find(both, r"strb\s+r7, \[r6, #96\]") > 0 and find(both, r"strb\s+r5, \[r6, #96\]") > 0)

wait = fn("wait_idle_0x17ac4", 0x17AC4, 0x17B4C)
ok("0x17ac4 (wait): msleep(500) via ops[72], read the status (0x178d8), again while 'moving'",
   find(wait, r"mov\s+r0, #500") > 0 and find(wait, r"ldr\s+r3, \[r5, #72\]") > 0 and find(wait, r"bl\s+178d8") > 0
   and find(wait, r"bne\s+17af4") > 0)
rd = fn("read_status_0x178d8", 0x178D8, 0x17A1C)
ok("0x178d8: lseek 0 + read 128 + sscanf 'pos: %d, status: %s,' + strstr 'moving'",
   "pos: %d, status: %s," in strs(rd) and "moving" in strs(rd) and find(rd, r"bl\s+\w+ <lseek@plt>") > 0)

tab = [[word(0x7AA51C + 20 * ax + 4 * i, True) for i in range(5)] for ax in (0, 1)]
ok("table 0x7aa51c: tilt 1500 us/step, 896 steps; pan 1500 us/step, 4096 steps (half: 448 / 2048)",
   tab[0][2:] == [1500, 896, 448] and tab[1][2:] == [1500, 4096, 2048], tab)

ops = fn("ops_init_0x43a44", 0x43A44, 0x43BFC)
k = find(ops, r"str\s+r0, \[r3, #72\]")
ok("ops[72] = 0x4295c (sleep in ms: nanosleep(ms / 1000 s, ms % 1000 * 1e6 ns))",
   k > 0 and any(t == 0x4295C for a, i, t in ops[max(0, k - 4):k]))
k = find(ops, r"str\s+ip, \[r3, #44\]")
ok("ops[44] ('system') = 0x429a8", k > 0 and any(t == 0x429A8 for a, i, t in ops[max(0, k - 4):k]))
ex = fn("exe_cmd_client_0x429a8", 0x429A8, 0x42AD4)
ok("0x429a8 sends the command line to cmd_exe on 127.0.0.1:9958, returns -1 without it (no local fallback)",
   find(ex, r"movw\s+r0, #9958") > 0 and "127.0.0.1" in strs(ex) and find(ex, r"mvn\s+r0, #0") > 0
   and find(ex, r"<(system|popen|execl|execv|fork)") < 0)

# --------------------------------------------------------------- when the app calibrates
mn = fn("main_0x15420", 0x15420, 0x15580)
ka = find(mn, r"bl\s+\w+ <access@plt>")
kb = find(mn, r"blt\s+154e0")
kc = find(mn, r"bl\s+188bc")
ok("main 0x15420: access('/tmp/booted', F_OK) < 0 -> wait for start_led, motor_init, calibrate (0x188bc, sync)",
   "/tmp/booted" in strs(mn[:ka + 1]) and kb == ka + 3 and find(mn, r"bl\s+1842c") > kb and kc > kb
   and re.match(r"mov\s+r0, #1", mn[kc - 1][1]), (ka, kb, kc))
sy = fn("calibrate_start_0x188bc", 0x188BC, 0x18938)
ok("0x188bc: thread 0x17cbc, joined when called with 1 (main: the video starts after the calibration)",
   any(t == 0x17CBC for a, i, t in sy) and find(sy, r"pthread_join") > 0)
nm = fn("init_normal_mode_0x3ea00", 0x3EA00, 0x3EBF8)
ke = [k for k, r in enumerate(nm) if r[2] is not None and cstr(r[2]) == "echo 123 > /tmp/booted"]
ok("init_normal_mode: 'Device is cold booted.' -> 'echo 123 > /tmp/booted' through ops[44] (= cmd_exe)",
   ke and find(nm, r"ldr\s+r3, \[r5, #44\]") > 0 and find(nm, r"blx\s+r3", ke[0]) > 0 and "Device is cold booted.\n" in strs(nm))

# every reference to the "/tmp/booted" strings in the whole program
full = subprocess.run([OBJDUMP, "-d", "--no-show-raw-insn", app_path], capture_output=True, text=True, check=True).stdout
refs, last = {}, {}
for line in full.splitlines():
    m = re.match(r"^\s*([0-9a-f]+):\s+(\S.*?)\s*$", line)
    if not m:
        continue
    a, ins = int(m.group(1), 16), m.group(2)
    mm = re.match(r"ldr\s+(\w+), \[pc, #-?\d+\]\s+@ ([0-9a-f]+)", ins)
    if mm:
        last[mm.group(1)] = word(int(mm.group(2), 16))
        continue
    mm = re.match(r"add\s+(\w+), pc, (\w+)$", ins)
    if mm and last.get(mm.group(2)) is not None:
        s = cstr((last[mm.group(2)] + a + 8) & 0xFFFFFFFF)
        if s and "/tmp/booted" in s:
            refs.setdefault(s, []).append(a)
ok("'/tmp/booted' is used only by main (access), init_normal_mode (access + echo) and a factory reset (rm)",
   refs == {"/tmp/booted": [0x15450, 0x3EA08], "echo 123 > /tmp/booted": [0x3EBEC], "rm -rf /tmp/booted": [0x444E4]}, refs)

# --------------------------------------------------------------- what MotorActive and dev.ini do
uses = []
lines = full.splitlines()
for k, line in enumerate(lines):
    m = re.match(r"^\s*([0-9a-f]+):\s+mov\w*\s+(r\d+), #66\b", line)
    if m:
        win = " ".join(lines[k:k + 40])
        if re.search(r"bl\s+(4e0e8|4e3a4|4e220|4e428|4e8b0|4e7b0)\b", win):
            uses.append((m.group(1), m.group(2)))
gpt = fn("rest_getPTInfo_0x210ec", 0x210EC, 0x211B0)
ok("swann_config 'MotorActive' (key 66): only the REST getPTInfo reply (0x210ec), = 'pan moving' from 0x178d8",
   [u[0] for u in uses] == ["21100"] and find(gpt, r"bl\s+178d8") > 0 and find(gpt, r"bl\s+4e3a4") > 0, uses)
calls244 = []
for k, line in enumerate(lines):
    m = re.match(r"^\s*([0-9a-f]+):\s+mov\s+r0, #(23|26|27|28|29|31|32|33|34)\b", line)
    if m and any("#244]" in x for x in lines[k:k + 6]) and any("blx" in x for x in lines[k:k + 6]):
        calls244.append((int(m.group(1), 16), int(m.group(2))))
ok("dev.ini motor keys (motorTest, motorVertical/HorizontalSpeed/Step) only feed the motor test threads",
   calls244 and all(0x17DB4 <= a < 0x183A0 for a, _ in calls244), calls244)

# --------------------------------------------------------------- motor.ko
kd = subprocess.run([OBJDUMP, "-d", "-r", "--no-show-raw-insn", ko_path], capture_output=True, text=True, check=True).stdout
dumps["motor_ko"] = kd
rod = ko[ko.find(b"moving\0idle\0"):]
ok("motor.ko read format 'pos: %ld, status: %s, limits: [%ld, %ld]'", b"pos: %ld, status: %s, limits: [%ld, %ld]" in rod[:80])
sr = kd[kd.find("<stepper_read>:"):kd.find("<stepper_write>:")]
ok("motor.ko stepper_read: args pos(+24), status, min(+32), max(+28): 'limits: [min, max]'",
   re.search(r"ldr\s+r2, \[r4, #28\]\s*\n\s*\w+:\s+str\s+r2, \[sp, #8\]", sr) is not None
   and re.search(r"ldr\s+r2, \[r4, #32\]\s*\n\s*\w+:\s+str\s+r2, \[sp, #4\]", sr) is not None and "msleep" in sr)
sw = kd[kd.find("<stepper_write>:"):kd.find("Disassembly of section .text.unlikely")]
ok("motor.ko '5 0': max = INT_MAX, min = INT_MIN (no limits)",
   re.search(r"mvn.w\s+r3, #2147483648.*?str\s+r3, \[r4, #28\].*?mov.w\s+r3, #2147483648.*?str\s+r3, \[r4, #32\]", sw, re.S) is not None)
ok("motor.ko '0' busy test compares the command byte with 0 (never true): '0' and '2' move alike",
   re.search(r"ldrb.w\s+r3, \[sp, #16\]\s*\n\s*\w+:\s+cbnz\s+r3", sw) is not None)
ok("motor.ko '1' (absolute) returns -EBUSY while moving", re.search(r"mvn.w\s+r0, #15", sw) is not None)

if dump:
    import os
    os.makedirs(dump, exist_ok=True)
    for name, text in dumps.items():
        with open(os.path.join(dump, name + ".txt"), "w") as f:
            f.write(text + "\n")
    print("listings written to", dump)
print("\n%s (%d failed)" % ("all vendor facts hold" if not fails else "VENDOR FACTS DIFFER", len(fails)))
sys.exit(1 if fails else 0)
