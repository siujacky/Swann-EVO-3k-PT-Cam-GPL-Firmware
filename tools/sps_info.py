"""Decode width/height/profile/level from H.264 SPS (base64, as in SDP sprop-parameter-sets).

usage: python -I sps_info.py <base64-sps> [...]
"""
import base64
import sys


class Bits:
    def __init__(self, data):
        # strip emulation-prevention bytes (00 00 03 -> 00 00)
        out, zeros = bytearray(), 0
        for b in data:
            if zeros >= 2 and b == 3:
                zeros = 0
                continue
            out.append(b)
            zeros = zeros + 1 if b == 0 else 0
        self.d, self.p = bytes(out), 0

    def u(self, n):
        v = 0
        for _ in range(n):
            v = (v << 1) | ((self.d[self.p >> 3] >> (7 - (self.p & 7))) & 1)
            self.p += 1
        return v

    def ue(self):
        z = 0
        while self.u(1) == 0:
            z += 1
        return (1 << z) - 1 + (self.u(z) if z else 0)

    def se(self):
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def sps(b64):
    b = Bits(base64.b64decode(b64))
    b.u(8)                                   # NAL header
    profile, _constraints, level = b.u(8), b.u(8), b.u(8)
    b.ue()                                   # sps id
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = b.ue()
        if chroma == 3:
            b.u(1)
        b.ue(); b.ue(); b.u(1)               # bit depths, qpprime
        if b.u(1):                           # scaling matrices
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    last = nxt = 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + b.se() + 256) % 256
                        last = nxt or last
    b.ue()                                   # log2_max_frame_num
    poc = b.ue()
    if poc == 0:
        b.ue()
    elif poc == 1:
        b.u(1); b.se(); b.se()
        for _ in range(b.ue()):
            b.se()
    b.ue(); b.u(1)                           # max refs, gaps
    w_mbs, h_units = b.ue() + 1, b.ue() + 1
    frame_mbs_only = b.u(1)
    if not frame_mbs_only:
        b.u(1)
    b.u(1)                                   # direct_8x8
    w, h = w_mbs * 16, h_units * 16 * (2 - frame_mbs_only)
    if b.u(1):                               # cropping
        l, r, t, bt = b.ue(), b.ue(), b.ue(), b.ue()
        cx, cy = (2, 2 * (2 - frame_mbs_only)) if chroma == 1 else (1, 2 - frame_mbs_only)
        w -= (l + r) * cx
        h -= (t + bt) * cy
    return profile, level, w, h


for arg in sys.argv[1:]:
    p, lv, w, h = sps(arg)
    print(f"{arg[:24]}...  profile={p} level={lv / 10:.1f}  {w}x{h}")
