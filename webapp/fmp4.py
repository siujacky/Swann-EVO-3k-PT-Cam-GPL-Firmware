"""Pure-Python H.264 SPS parser and live ISO BMFF (fMP4) muxer for browser MSE."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple


class BitReader:
    """MSB-first bitstream reader with Exp-Golomb decoding for H.264 RBSP."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.bitpos = 0
        self.nbits = len(data) * 8

    def read_bits(self, n: int) -> int:
        if n == 0:
            return 0
        if self.bitpos + n > self.nbits:
            raise ValueError("SPS bitstream truncated")
        val = 0
        for _ in range(n):
            byte_idx = self.bitpos >> 3
            bit_idx = 7 - (self.bitpos & 7)
            val = (val << 1) | ((self.data[byte_idx] >> bit_idx) & 1)
            self.bitpos += 1
        return val

    def read_ue(self) -> int:
        zeros = 0
        while self.bitpos < self.nbits and self.read_bits(1) == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("Invalid Exp-Golomb code")
        if zeros == 0:
            return 0
        return ((1 << zeros) - 1) + self.read_bits(zeros)

    def read_se(self) -> int:
        v = self.read_ue()
        if v & 1:
            return (v + 1) >> 1
        return -(v >> 1)


def rbsp_from_nal(nal: bytes) -> bytes:
    """Strip H.264 emulation prevention bytes (00 00 03 -> 00 00) from NAL payload."""
    out = bytearray()
    i = 0
    n = len(nal)
    while i < n:
        if i + 2 < n and nal[i] == 0 and nal[i + 1] == 0 and nal[i + 2] == 3:
            out.append(0)
            out.append(0)
            i += 3
        else:
            out.append(nal[i])
            i += 1
    return bytes(out)


@dataclass(frozen=True)
class SpsInfo:
    profile_idc: int
    constraint_flags: int
    level_idc: int
    width: int
    height: int
    codec_string: str


_HIGH_PROFILES = {100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135}


def parse_sps(sps_nal: bytes) -> SpsInfo:
    """Parse an H.264 SPS NAL unit (without start code) for dimensions and codec string."""
    if len(sps_nal) < 4 or (sps_nal[0] & 0x1F) != 7:
        raise ValueError("Not a valid H.264 SPS NAL unit")
    rbsp = rbsp_from_nal(sps_nal[1:])
    br = BitReader(rbsp)

    profile_idc = br.read_bits(8)
    constraint_flags = br.read_bits(8)
    level_idc = br.read_bits(8)
    _sps_id = br.read_ue()

    chroma_format_idc = 1
    separate_colour_plane_flag = 0
    if profile_idc in _HIGH_PROFILES:
        chroma_format_idc = br.read_ue()
        if chroma_format_idc == 3:
            separate_colour_plane_flag = br.read_bits(1)
        _bit_depth_luma = br.read_ue()
        _bit_depth_chroma = br.read_ue()
        _qpprime_y_zero = br.read_bits(1)
        seq_scaling_matrix_present = br.read_bits(1)
        if seq_scaling_matrix_present:
            cnt = 8 if chroma_format_idc != 3 else 12
            for idx in range(cnt):
                if br.read_bits(1):
                    size = 16 if idx < 6 else 64
                    last_scale = 8
                    next_scale = 8
                    for _ in range(size):
                        if next_scale != 0:
                            delta = br.read_se()
                            if not -128 <= delta <= 127:
                                raise ValueError("Invalid SPS scaling list")
                            next_scale = (last_scale + delta + 256) % 256
                        last_scale = last_scale if next_scale == 0 else next_scale

    _log2_max_frame_num = br.read_ue()
    poc_type = br.read_ue()
    if poc_type == 0:
        _log2_max_poc = br.read_ue()
    elif poc_type == 1:
        _delta_pic_order = br.read_bits(1)
        _offset_non_ref = br.read_se()
        _offset_top_bottom = br.read_se()
        num_ref_poc = br.read_ue()
        if num_ref_poc > 255:
            raise ValueError("Invalid SPS")
        for _ in range(num_ref_poc):
            br.read_se()

    _max_num_ref_frames = br.read_ue()
    _gaps = br.read_bits(1)
    pic_width_in_mbs = br.read_ue() + 1
    pic_height_in_map_units = br.read_ue() + 1
    frame_mbs_only_flag = br.read_bits(1)
    if not frame_mbs_only_flag:
        _mb_adaptive = br.read_bits(1)
    _direct_8x8 = br.read_bits(1)

    crop_left = crop_right = crop_top = crop_bottom = 0
    if br.read_bits(1):  # frame_cropping_flag
        crop_left = br.read_ue()
        crop_right = br.read_ue()
        crop_top = br.read_ue()
        crop_bottom = br.read_ue()

    chroma_array_type = 0 if separate_colour_plane_flag else chroma_format_idc
    if chroma_array_type == 0:
        crop_unit_x = 1
        crop_unit_y = 2 - frame_mbs_only_flag
    else:
        sub_w = 2 if chroma_format_idc in (1, 2) else 1
        sub_h = 2 if chroma_format_idc == 1 else 1
        crop_unit_x = sub_w
        crop_unit_y = sub_h * (2 - frame_mbs_only_flag)

    width = pic_width_in_mbs * 16 - (crop_left + crop_right) * crop_unit_x
    height = (2 - frame_mbs_only_flag) * pic_height_in_map_units * 16 - (crop_top + crop_bottom) * crop_unit_y
    if not (1 <= width <= 65535 and 1 <= height <= 65535):
        raise ValueError(f"Invalid SPS dimensions: {width}x{height}")
    codec = f"avc1.{profile_idc:02x}{constraint_flags:02x}{level_idc:02x}"
    return SpsInfo(
        profile_idc=profile_idc,
        constraint_flags=constraint_flags,
        level_idc=level_idc,
        width=width,
        height=height,
        codec_string=codec,
    )


def _box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _fullbox(box_type: bytes, version: int, flags: int, payload: bytes) -> bytes:
    vf = ((version & 0xFF) << 24) | (flags & 0xFFFFFF)
    return _box(box_type, struct.pack(">I", vf) + payload)


def build_avcc(sps: bytes, pps: bytes) -> bytes:
    """Build ISO/IEC 14496-15 AVCDecoderConfigurationRecord."""
    if len(sps) < 4 or len(sps) > 65535 or not (0 < len(pps) <= 65535):
        raise ValueError("Invalid SPS/PPS length")
    profile_idc = sps[1]
    profile_compat = sps[2]
    level_idc = sps[3]
    body = bytearray()
    body.extend(bytes([1, profile_idc, profile_compat, level_idc, 0xFF, 0xE1]))
    body.extend(struct.pack(">H", len(sps)))
    body.extend(sps)
    body.append(1)
    body.extend(struct.pack(">H", len(pps)))
    body.extend(pps)
    if profile_idc in _HIGH_PROFILES:
        # chroma_format (4:2:0 = 1), bit_depth_luma_minus8 (0), bit_depth_chroma_minus8 (0), numOfSequenceParameterSetExt (0)
        body.extend(bytes([0xFD, 0xF8, 0xF8, 0x00]))
    return _box(b"avcC", bytes(body))


def build_init_segment(sps: bytes, pps: bytes, timescale: int = 90000, default_dur: int = 4500) -> Tuple[bytes, SpsInfo]:
    """Build an ISO BMFF ftyp + moov initialization segment for MSE."""
    info = parse_sps(sps)
    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso5iso6avc1mp41")

    # mvhd v0
    matrix = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
    mvhd = _fullbox(
        b"mvhd",
        0,
        0,
        struct.pack(">IIII", 0, 0, timescale, 0)
        + struct.pack(">IH2s8s", 0x00010000, 0x0100, b"\x00\x00", b"\x00" * 8)
        + matrix
        + (b"\x00" * 24)
        + struct.pack(">I", 2),
    )

    # tkhd v0, flags=3 (track_enabled | track_in_movie)
    tkhd = _fullbox(
        b"tkhd",
        0,
        3,
        struct.pack(">IIIII8sHHHH", 0, 0, 1, 0, 0, b"\x00" * 8, 0, 0, 0, 0)
        + matrix
        + struct.pack(">II", info.width << 16, info.height << 16),
    )

    # mdhd v0
    mdhd = _fullbox(b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, timescale, 0, 0x55C4, 0))
    hdlr = _fullbox(b"hdlr", 0, 0, struct.pack(">I4s12s", 0, b"vide", b"\x00" * 12) + b"VideoHandler\x00")
    vmhd = _fullbox(b"vmhd", 0, 1, struct.pack(">HHHH", 0, 0, 0, 0))
    url_box = _fullbox(b"url ", 0, 1, b"")
    dref = _fullbox(b"dref", 0, 0, struct.pack(">I", 1) + url_box)
    dinf = _box(b"dinf", dref)

    avcc = build_avcc(sps, pps)
    compressor = b"\x00" * 32
    avc1_payload = (
        b"\x00" * 6
        + struct.pack(">H", 1)
        + b"\x00" * 16
        + struct.pack(">HHII", info.width, info.height, 0x00480000, 0x00480000)
        + struct.pack(">I", 0)
        + struct.pack(">H", 1)
        + compressor
        + struct.pack(">Hh", 0x0018, -1)
        + avcc
    )
    avc1 = _box(b"avc1", avc1_payload)
    stsd = _fullbox(b"stsd", 0, 0, struct.pack(">I", 1) + avc1)
    stts = _fullbox(b"stts", 0, 0, struct.pack(">I", 0))
    stsc = _fullbox(b"stsc", 0, 0, struct.pack(">I", 0))
    stsz = _fullbox(b"stsz", 0, 0, struct.pack(">II", 0, 0))
    stco = _fullbox(b"stco", 0, 0, struct.pack(">I", 0))
    stbl = _box(b"stbl", stsd + stts + stsc + stsz + stco)
    minf = _box(b"minf", vmhd + dinf + stbl)
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    trak = _box(b"trak", tkhd + mdia)

    trex = _fullbox(b"trex", 0, 0, struct.pack(">IIIII", 1, 1, default_dur, 0, 0x01010000))
    mvex = _box(b"mvex", trex)
    moov = _box(b"moov", mvhd + trak + mvex)
    return ftyp + moov, info


def nals_to_avcc_sample(nals: Iterable[bytes]) -> Tuple[bytes, bool]:
    """Convert raw H.264 NAL units (no start codes) into a 4-byte length-prefixed AVCC sample."""
    out = bytearray()
    is_key = False
    for nal in nals:
        if not nal:
            continue
        ntype = nal[0] & 0x1F
        # Skip SPS (7), PPS (8), AUD (9) — they belong in avcC/init segment
        if ntype in (7, 8, 9):
            continue
        if ntype == 5:
            is_key = True
        out.extend(struct.pack(">I", len(nal)))
        out.extend(nal)
    return bytes(out), is_key


def build_media_segment(
    avcc_sample: bytes,
    seq_num: int,
    base_decode_time: int,
    duration: int,
    is_keyframe: bool,
) -> bytes:
    """Build a single-frame ISO BMFF moof + mdat segment for ultra-low-latency MSE."""
    mfhd = _fullbox(b"mfhd", 0, 0, struct.pack(">I", seq_num & 0xFFFFFFFF))
    # tfhd: default-base-is-moof (0x020000)
    tfhd = _fullbox(b"tfhd", 0, 0x020000, struct.pack(">I", 1))
    # tfdt v1: 64-bit baseMediaDecodeTime
    tfdt = _fullbox(b"tfdt", 1, 0, struct.pack(">Q", max(0, base_decode_time)))
    # trun flags: data-offset (0x1) | sample-duration (0x100) | sample-size (0x200) | sample-flags (0x400)
    sample_flags = 0x02000000 if is_keyframe else 0x01010000
    trun_placeholder = _fullbox(
        b"trun",
        0,
        0x000701,
        struct.pack(">IiIII", 1, 0, max(1, duration), len(avcc_sample), sample_flags),
    )
    moof_size = 8 + len(mfhd) + 8 + len(tfhd) + len(tfdt) + len(trun_placeholder)
    data_offset = moof_size + 8  # mdat header is 8 bytes
    trun = _fullbox(
        b"trun",
        0,
        0x000701,
        struct.pack(">IiIII", 1, data_offset, max(1, duration), len(avcc_sample), sample_flags),
    )
    traf = _box(b"traf", tfhd + tfdt + trun)
    moof = _box(b"moof", mfhd + traf)
    mdat = _box(b"mdat", avcc_sample)
    return moof + mdat


def annexb_from_nals(sps: Optional[bytes], pps: Optional[bytes], nals: Iterable[bytes], include_params: bool = False) -> bytes:
    """Build an Annex-B byte stream (useful for OpenCV/snapshot decoding)."""
    out = bytearray()
    if include_params:
        if sps:
            out.extend(b"\x00\x00\x00\x01")
            out.extend(sps)
        if pps:
            out.extend(b"\x00\x00\x00\x01")
            out.extend(pps)
    for nal in nals:
        if not nal:
            continue
        out.extend(b"\x00\x00\x00\x01")
        out.extend(nal)
    return bytes(out)


class LiveFmp4Session:
    """Per-viewer fMP4 state: waits for a keyframe, then emits init + one moof/mdat per access unit.

    One access unit is held back until the next one is there: only then is its duration known. (MSE discards
    everything up to the next keyframe after a gap of more than twice the previous sample's duration.)
    A chunk that starts with 'ftyp' is an init segment: first, and again whenever the SPS or PPS changes.
    """

    MAX_DUR = 10 * 90000

    def __init__(self, timescale: int = 90000, default_dur: int = 4500) -> None:
        self.timescale = timescale
        self.default_dur = default_dur
        self.sps: Optional[bytes] = None
        self.pps: Optional[bytes] = None
        self.info: Optional[SpsInfo] = None
        self.started = False
        self.seq_num = 0
        self.base_dts = 0
        self._held: Optional[Tuple[bytes, bool, int]] = None

    def feed_au(self, nals: List[bytes], rtp_ts: int, sps: Optional[bytes], pps: Optional[bytes]) -> List[bytes]:
        """Feed one complete access unit; returns the chunks that are ready (0..2)."""
        out: List[bytes] = []
        sample, is_key = nals_to_avcc_sample(nals)
        if not sample or not sps or not pps:
            return out
        if not self.started or (is_key and (sps != self.sps or pps != self.pps)):
            if not is_key:
                return out
            if self._held is not None:
                out.append(self._segment(rtp_ts))
            init_seg, self.info = build_init_segment(sps, pps, self.timescale, self.default_dur)
            self.sps, self.pps, self.started = sps, pps, True
            out.append(init_seg)
        elif self._held is not None:
            out.append(self._segment(rtp_ts))
        self._held = (sample, is_key, rtp_ts)
        return out

    def _segment(self, next_ts: int) -> bytes:
        assert self._held is not None
        sample, is_key, ts = self._held
        dur = (next_ts - ts) & 0xFFFFFFFF
        if not 0 < dur <= self.MAX_DUR:  # a new upstream session: its clock starts anywhere
            dur = self.default_dur
        self.seq_num += 1
        seg = build_media_segment(sample, self.seq_num, self.base_dts, dur, is_key)
        self.base_dts += dur
        return seg
