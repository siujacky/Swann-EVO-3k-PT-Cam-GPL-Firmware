"""Shared helpers for the run3-lit trace analysis (sdimage/vf/spec/run3/trace).

Standard library only.  Inputs are the JSON files written by xmtrace_decode.py --json
(the decoder snapshot in ../decoder/ decodes the 1.1 logs byte-identically to the
decoded.json files of run1/run2).
"""
import json, os, re, struct, datetime

CAP = r"C:\cctv-1\sdimage\xmtrace\captures"
HERE = os.path.dirname(os.path.abspath(__file__))
TRACE = os.path.dirname(HERE)                     # sdimage/vf/spec/run3/trace
SCRATCH_JSON = r"C:\Users\<user>\AppData\Local\Temp\claude\3953f465f8920c58\04f582e2-7a09-4a1c-a210-38eb8dd175ae\scratchpad\r3trace"

def json_path(run):
    if run == "run3":
        return os.path.join(TRACE, "decoded_run3.json")
    p = os.path.join(SCRATCH_JSON, run + "_decoded.json")
    if os.path.exists(p):
        return p
    return os.path.join(CAP, run, "decoded.json")      # byte-identical (checked)

def load(run):
    with open(json_path(run), encoding="utf-8") as f:
        return json.load(f)

def cap_dir(run):
    return os.path.join(CAP, "run3-lit" if run == "run3" else run)

# ---------------------------------------------------------------- roles
def role_map(d):
    """tid -> role, from what each thread does first (run3 has no PT calibration thread,
    so the order-of-appearance map of BRINGUP_SPEC does not apply)."""
    first = {}
    for x in d["records"]:
        first.setdefault(x["tid"], x)
    main = d["records"][0]["tid"]
    media_t0 = min(x["t"] for x in d["records"] if x.get("path") == "/dev/i2c-0")
    m = {}
    for tid, x in first.items():
        p = x.get("path") or ""
        n = x.get("name") or ""
        if tid == main:
            r = "main"
        elif p.startswith("/dev/stepper"):
            r = "ptz_calibration"
        elif p == "/dev/i2c-0":
            r = "media"
        elif n == "XM_IOCTL_ISP_WAIT_FRAME_START":
            r = "isp"
        elif p == "/dev/npu.0":
            r = "npu_person"
        elif n == "XM_IOCTL_VPSS_ACQUIRE_OCHN_FRAME":
            r = "sd_feeder"
        elif p == "/dev/rgn":
            r = "osd"
        elif "yamnet" in p:
            r = "sound_ai"
        elif p == "/mnt/config/media_packer":
            r = "media_packer"
        elif p == "/dev/gpio" and n == "GPIO_SET_VALUE":
            r = "led_blink"
        elif p == "/dev/gpio" and n == "GPIO_SETUP" and x["t"] - media_t0 < 15:
            r = "prompt_playback"
        elif p == "/dev/gpio" and n == "GPIO_SETUP":
            r = "rtsp_backchannel"
        else:
            r = "thread_%d" % tid
        m[tid] = r
    return m

# ---------------------------------------------------------------- wall clock
def hdr(d):
    return d["records"][0]

def realtime0(d):
    """UTC datetime of trace t = 0 (HDR CLOCK_REALTIME)."""
    ns = hdr(d)["realtime_ns"]
    return datetime.datetime(1970, 1, 1) + datetime.timedelta(microseconds=ns // 1000)

TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d)_(\d\d):(\d\d):(\d\d)\.(\d+)")

def svlog_utc(line):
    m = TS_RE.match(line)
    if not m:
        return None
    y, mo, dd = map(int, m.group(1).split("-"))
    frac = m.group(5)
    us = int((frac + "000000")[:6])
    return datetime.datetime(y, mo, dd, int(m.group(2)), int(m.group(3)), int(m.group(4)), us)

def trace_t(d, utc):
    return (utc - realtime0(d)).total_seconds()

# ---------------------------------------------------------------- normalisation
def words(h):
    if not h:
        return []
    b = bytes.fromhex(h)
    n = len(b) // 4
    return list(struct.unpack("<%dI" % n, b[:n * 4]))

def norm_words(h):
    """argument bytes -> comparable text: user pointers (0xb0000000..0xbfffffff) -> UPTR,
    kernel pointers (0xc0000000..0xdfffffff) -> KPTR (as in BRINGUP_SPEC's cmp.py)."""
    if not h:
        return ""
    b = bytes.fromhex(h)
    n = len(b) // 4
    out = []
    for v in struct.unpack("<%dI" % n, b[:n * 4]):
        if 0xB0000000 <= v <= 0xBFFFFFFF:
            out.append("UPTR")
        elif 0xC0000000 <= v <= 0xDFFFFFFF:
            out.append("KPTR")
        else:
            out.append("%x" % v)
    tail = b[n * 4:].hex()
    return ",".join(out) + ("|" + tail if tail else "")

def ioc_dir(req):
    return (req >> 30) & 3          # 0 none, 1 write (in), 2 read (out), 3 both

TS_REQS = {0x80085904}              # SYS_GET_CUR_PTS: out = time

def rec_key(x, keep_garbage=False):
    """Comparable key of one record, or None for records that are not device calls."""
    t = x["type"]
    p = x.get("path") or ""
    if t == "IOCTL":
        req = x["req"] & 0xFFFFFFFF
        dr = ioc_dir(req)
        bi = norm_words(x.get("before")) if (dr & 1 or keep_garbage) else "-"
        ao = norm_words(x.get("after")) if dr & 2 else "-"
        if req in TS_REQS:
            ao = "TS"
        if req in (0x00000706, 0x00000703):          # I2C_SLAVE(_FORCE): arg = address
            bi = "addr=%x" % x.get("arg", 0)
        return ("IOCTL", p, "%08x" % req, bi, ao, x.get("ret"), x.get("err"))
    if t == "I2C":
        return ("I2C", p, tuple((m["addr"], m["flags"], m["len"], m["data"]) for m in x["msgs"]), x.get("ret"))
    if t == "RW":
        data = x.get("data", "")
        return ("RW", p, x.get("op"), data, x.get("ret"))
    if t == "OPEN":
        return ("OPEN", p, x.get("op"), x.get("fmode", ""), x.get("err"))
    if t == "CLOSE":
        return ("CLOSE", p, x.get("ret"))
    if t == "MMAP":
        return ("MMAP", p, x.get("len"), x.get("off"))
    if t == "MUNMAP":
        return ("MUNMAP", x.get("len"))
    return None

# Fields that differ between run1 and run2 for reasons that are not hardware programming
# (BRINGUP_SPEC section 10): masked by hw_key().  Offsets in bytes.
GARBAGE_IN = {0xC0684531, 0xC1104503}                 # VENC GET_CHN_ATTR / GET_RC_PARAM: input = stack
LOOP_REQS = {0x80584508, 0xC1884506, 0x41804507}      # VENC QUERY_STATUS / GET_STREAM / RELEASE_STREAM
MASKS_IN = {
    0x40D04527: [(4, 48), (48 + 96, 48 + 104)],       # VENC_SEND_FRAME: +4..+47 app words, frame PTS
    0x40A05016: [(96, 104)],                          # VPSS_RELEASE_OCHN_FRAME: PTS
    0xC040591E: [(4, 64)],                            # SYS_CREATE_USER_PROC: after the name prefix
    0x00000005: [(8, 12)],                            # GPIO_REGISTER_PID: pid
}
MASKS_OUT = {
    0x80204509: [(28, 32)],                           # VENC_GET_BUF_INFO: global buffer id
    0xC0085015: [],
}

def _mask(h, spans):
    if not h:
        return h
    b = bytearray(bytes.fromhex(h))
    for a, z in spans:
        for i in range(a, min(z, len(b))):
            b[i] = 0xEE
    return b.hex()

def hw_key(x):
    """like rec_key, with the run-to-run noise of BRINGUP_SPEC section 10 masked."""
    t = x["type"]
    if t == "IOCTL":
        req = x["req"] & 0xFFFFFFFF
        if req in LOOP_REQS:
            return ("IOCTL", x.get("path"), "%08x" % req, "LOOP", x.get("ret"))
        y = dict(x)
        if req in GARBAGE_IN:
            y["before"] = ""
        if req in MASKS_IN:
            y["before"] = _mask(x.get("before"), MASKS_IN[req])
            if req == 0xC040591E:            # keep the name without its pid digits
                nm = bytes.fromhex(x.get("before", "")[:32]).split(b"\0")[0].decode("ascii", "replace")
                return ("IOCTL", x.get("path"), "%08x" % req, re.sub(r"\d+", "<pid>", nm), x.get("ret"))
        if req in MASKS_OUT:
            y["after"] = _mask(x.get("after"), MASKS_OUT[req])
        return rec_key(y)
    if t == "RW" and "stepper" in (x.get("path") or "") and x.get("op") == "read":
        txt = bytes.fromhex(x.get("data", "")).decode("ascii", "replace")
        return ("RW", x.get("path"), "read", re.sub(r"pos: -?\d+", "pos: N", txt), "-")
    if t == "OPEN":
        p = x.get("path") or ""
        return ("OPEN", p, x.get("op"), x.get("fmode", ""), x.get("err"), x.get("flags") if p.startswith("/dev/") else "-")
    return rec_key(x)

def word_diff(ha, hb, maxn=40):
    """list of (offset, a, b) u32 words that differ."""
    a = bytes.fromhex(ha or "")
    b = bytes.fromhex(hb or "")
    n = max(len(a), len(b))
    a = a.ljust(n, b"\0")
    b = b.ljust(n, b"\0")
    out = []
    for o in range(0, n - n % 4, 4):
        wa = struct.unpack_from("<I", a, o)[0]
        wb = struct.unpack_from("<I", b, o)[0]
        if wa != wb:
            out.append((o, wa, wb))
            if len(out) >= maxn:
                break
    return out

def short(x):
    """one-line description of a record (for the difference listings)."""
    t = x["type"]
    p = x.get("path") or ""
    if t == "IOCTL":
        s = "%s %s 0x%08x" % (p, x.get("name", ""), x["req"] & 0xFFFFFFFF)
        if x.get("before"):
            s += " in=" + x["before"][:96]
        if x.get("after") and x.get("after") != x.get("before"):
            s += " out=" + x["after"][:96]
        s += " -> %s" % x.get("ret")
        return s
    if t == "I2C":
        return "%s I2C_RDWR %s -> %s" % (p, " ".join("%s@%x[%d]%s" % ("R" if m["read"] else "W", m["addr"], m["len"], m["data"]) for m in x["msgs"]), x.get("ret"))
    if t == "RW":
        return "%s %s %s -> %s" % (p, x.get("op"), x.get("data", ""), x.get("ret"))
    if t == "OPEN":
        return "%s(%s) -> fd %s%s" % (x.get("op"), p, x.get("fd"), (" err %d" % x["err"]) if x.get("err") else "")
    if t == "CLOSE":
        return "close(%s) %s" % (x.get("fd"), p)
    if t == "MMAP":
        return "mmap %s len 0x%x off 0x%x" % (p, x.get("len", 0), x.get("off", 0))
    return t

MMZ_HDR = struct.Struct("<4sIIIQQQ")      # mmzdump.c: magic, version, sample, range, phys, len, t_ns

def mmz_records(path):
    """records of an mmzdump file: (sample, range index, phys, bytes, CLOCK_MONOTONIC ns)."""
    data = open(path, "rb").read()
    p = 0
    out = []
    while p + MMZ_HDR.size <= len(data):
        magic, ver, sample, idx, phys, ln, t_ns = MMZ_HDR.unpack_from(data, p)
        if magic != b"MMZ1" or ver != 1 or ln > (8 << 20) or p + MMZ_HDR.size + ln > len(data):
            raise ValueError("%s: bad record at %d" % (path, p))
        p += MMZ_HDR.size
        out.append((sample, idx, phys, data[p:p + ln], t_ns))
        p += ln
    if p != len(data):
        raise ValueError("%s: trailing bytes" % path)
    return out

def trace_mono0_ns(run="run3"):
    """CLOCK_MONOTONIC (ns) of trace t = 0: the raw time field of the first HDR record."""
    with open(os.path.join(cap_dir(run), "xmtrace.bin"), "rb") as f:
        b = f.read(32)
    magic, typ, flags, ln, seq, t_ns, pid, tid = struct.unpack_from("<IHHIIQII", b, 0)
    assert magic == 0x31544D58 and typ == 1
    return t_ns

def parse_dn(path):
    """[DN] ticks of an app log (main-current): list of dicts with utc + all fields."""
    out = []
    num = re.compile(r"(\w+)=([-\w.]+)")
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln in f:
            if "[DN] R_mean=" not in ln:
                continue
            utc = svlog_utc(ln)
            body = ln[ln.index("[DN] R_mean="):]
            e = {"utc": utc}
            for k, v in num.findall(body):
                try:
                    if v.lstrip("-").isdigit():
                        e[k] = int(v)
                    elif "." in v:
                        e[k] = float(v)
                    else:
                        e[k] = v
                except ValueError:
                    e[k] = v
            out.append(e)
    return out
