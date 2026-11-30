"""r3d_lib.py - shared helpers of the RUN3_DELTA spot checks (standard library only).

Reads the run3-lit recording read-only (files opened "rb"); never writes next to it.
Record format: sdimage/mmzdump/mmzdump.c header comment (40-byte "MMZ1" header + bytes).
"""
import os
import re
import struct

CAP = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "..", "..", "..", "..", "..", "xmtrace", "captures", "run3-lit"))
SPEC = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
HDR = struct.Struct("<4sIIIQQQ")
BE_PHYS, BE_SLOT = 0x3DEBE000, 0x2400
ST_PHYS, ST_HALF = 0x3DECD000, 0x17C8
PROC_PHYS = 0x3DED1000
FE_PHYS = 0x3DECA000
ISP_FILES = {"A1": "isp_A1_litday.mmz", "A2": "isp_A2_litday.mmz", "B1": "isp_B1_night_lit.mmz",
             "B2": "isp_B2_night_lit.mmz", "C1": "isp_C1_auto_after_night.mmz",
             "C2": "isp_C2_auto_after_night.mmz"}


def records(path):
    """yield (sample, range_index, phys, length, t_ns, bytes); bounded, raises on a bad file"""
    with open(path, "rb") as f:
        data = f.read()
    p = 0
    while p + HDR.size <= len(data):
        magic, ver, sample, idx, phys, ln, t_ns = HDR.unpack_from(data, p)
        if magic != b"MMZ1" or ver != 1 or ln > (8 << 20) or p + HDR.size + ln > len(data):
            raise ValueError("%s: bad record at %d" % (path, p))
        p += HDR.size
        yield sample, idx, phys, ln, t_ns, data[p:p + ln]
        p += ln
    if p != len(data):
        raise ValueError("%s: trailing bytes" % path)


def isp_samples(tag):
    """list of dicts per sample: be (bytes 0xb400), st (0x2f90), proc (str), fe, t_ns"""
    out = {}
    for sample, idx, phys, ln, t_ns, b in records(os.path.join(CAP, ISP_FILES[tag])):
        d = out.setdefault(sample, {"t_ns": t_ns})
        if phys == BE_PHYS:
            d["be"] = b
        elif phys == ST_PHYS:
            d["st"] = b
        elif phys == PROC_PHYS:
            d["proc"] = b.split(b"\0", 1)[0].decode("latin-1")
        elif phys == FE_PHYS:
            d["fe"] = b
    return [out[k] for k in sorted(out)]


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def slots(be):
    return [be[k * BE_SLOT:(k + 1) * BE_SLOT] for k in range(5)]


def newest_slot(be):
    s = slots(be)
    return max(s, key=lambda x: u32(x, 0x1858))


def proc_sections(text):
    """the ISP library text: '----ISP PIPE[1] NAME INFO----' sections of '|'-separated tables
    (a header row, then one or more value rows). Returns {NAME: [{col: str}, ...] rows}."""
    secs = {}
    cur = None
    hdr = None
    for line in text.splitlines():
        m = re.match(r"^-+ISP PIPE\[\d\] (.+?) INFO-+$", line.strip())
        if m:
            cur = secs.setdefault(m.group(1), [])
            hdr = None
            continue
        if cur is None or "|" not in line:
            if not line.strip():
                hdr = None
            continue
        cells = [c.strip() for c in line.split("|")]
        if cells and cells[-1] == "":
            cells = cells[:-1]
        if hdr is None:
            hdr = cells
            continue
        if len(cells) == len(hdr):
            cur.append(dict(zip(hdr, cells)))
    return secs


def proc_get(secs, section, col, row=0):
    rows = [r for r in secs.get(section, []) if col in r]
    return rows[row][col] if len(rows) > row else None


def s12(v):
    v &= 0xFFF
    return v - 0x1000 if v & 0x800 else v
