"""Unit tests for fmp4, g711, rtsp_bridge, onvif_client, and tls_cert (no network, no camera)."""

from __future__ import annotations

import math
import os
import random
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import List

from gwtest import PPS, RECORDINGS, SPS, SPS_HD, Packetizer, access_units, split_annexb

from fmp4 import LiveFmp4Session, annexb_from_nals, build_init_segment, build_media_segment, nals_to_avcc_sample, parse_sps
from g711 import ULAW_SILENCE, generate_chime_ulaw, generate_silence_ulaw, pcm16_to_ulaw, ulaw_rms_dbfs, ulaw_to_pcm16
from onvif_client import _build_wsse_header
from rtsp_bridge import (
    H264AccessUnit,
    H264RtpDepacketizer,
    ViewerQueue,
    build_digest_header,
    parse_digest_challenge,
    parse_sdp,
    resolve_track_url,
    rtp_payload,
)
from tls_cert import ensure_self_signed_cert, private_dir

try:
    import cv2
except ImportError:
    cv2 = None


def walk_boxes(buf: bytes) -> list[tuple[bytes, int, int]]:
    out = []
    pos = 0
    while pos + 8 <= len(buf):
        sz, typ = struct.unpack(">I4s", buf[pos : pos + 8])
        assert sz >= 8 and pos + sz <= len(buf), f"corrupt box {typ!r} size={sz}"
        out.append((typ, pos, sz))
        pos += sz
    assert pos == len(buf), f"trailing bytes: {len(buf) - pos}"
    return out


def recording(name: str) -> List[List[bytes]]:
    return access_units(split_annexb((RECORDINGS / name).read_bytes()))


def timing(seg: bytes) -> tuple[int, int]:
    i, j = seg.index(b"tfdt"), seg.index(b"trun")
    return struct.unpack(">Q", seg[i + 8 : i + 16])[0], struct.unpack(">I", seg[j + 16 : j + 20])[0]


class TestFmp4(unittest.TestCase):
    def test_real_camera_sps_dimensions(self) -> None:
        sd = parse_sps(SPS)
        self.assertEqual((sd.width, sd.height), (960, 720))
        self.assertEqual(sd.codec_string, "avc1.64001f")

        hd = parse_sps(SPS_HD)
        self.assertEqual((hd.width, hd.height), (2560, 1920))
        self.assertEqual(hd.codec_string, "avc1.640032")

    def test_hostile_sps(self) -> None:
        rnd = random.Random(1)
        for _ in range(20000):
            b = bytearray(SPS)
            for _ in range(rnd.randint(1, 6)):
                b[rnd.randrange(1, len(b))] = rnd.randrange(256)
            try:
                parse_sps(bytes(b[: rnd.randint(4, len(b))]))
            except ValueError:
                pass

    def test_init_and_media_boxes(self) -> None:
        init, info = build_init_segment(SPS, PPS)
        top = walk_boxes(init)
        self.assertEqual([t[0] for t in top], [b"ftyp", b"moov"])
        self.assertEqual(info.width, 960)
        moov_pos, moov_sz = top[1][1], top[1][2]
        moov_children = [t[0] for t in walk_boxes(init[moov_pos + 8 : moov_pos + moov_sz])]
        self.assertEqual(moov_children, [b"mvhd", b"trak", b"mvex"])

        sample, is_key = nals_to_avcc_sample([SPS, PPS, b"\x65\x88\x84\x21"])
        self.assertTrue(is_key)
        self.assertEqual(sample, struct.pack(">I", 4) + b"\x65\x88\x84\x21")

        seg = build_media_segment(sample, seq_num=1, base_decode_time=0, duration=4500, is_keyframe=True)
        seg_boxes = walk_boxes(seg)
        self.assertEqual([t[0] for t in seg_boxes], [b"moof", b"mdat"])
        moof_sz = seg_boxes[0][2]
        # Verify trun data_offset points exactly to mdat payload (moof_sz + 8)
        trun_idx = seg.find(b"trun")
        self.assertGreater(trun_idx, 0)
        sample_cnt, data_off, dur, ssz, flags = struct.unpack(">IiIII", seg[trun_idx + 8 : trun_idx + 28])
        self.assertEqual(sample_cnt, 1)
        self.assertEqual(data_off, moof_sz + 8)
        self.assertEqual(dur, 4500)
        self.assertEqual(ssz, len(sample))
        self.assertEqual(flags, 0x02000000)

    def test_live_session(self) -> None:
        s = LiveFmp4Session()
        idr, p = b"\x65\x88\x84\x21", b"\x41\x9a\x01"
        self.assertEqual(s.feed_au([p], 90000, SPS, PPS), [])  # nothing before the first IDR
        c = s.feed_au([idr], 94500, SPS, PPS)
        self.assertEqual([b[0] for b in walk_boxes(c[0])], [b"ftyp", b"moov"])
        self.assertEqual(len(c), 1)  # the picture itself follows when its duration is known
        # durations are the real gaps, also when they vary and when the RTP clock wraps
        ts, want, got = 94500, [], []
        for gap in (4500, 4320, 9000, 4500, 54000, 90000 * 3):
            ts += gap
            got += s.feed_au([p], ts, SPS, PPS)
            want.append(gap)
        self.assertEqual([timing(g)[1] for g in got], want)
        self.assertEqual([timing(g)[0] for g in got], [sum(want[:k]) for k in range(len(want))])
        # new parameters: the last picture, then the new init, nothing else until the next one
        c = s.feed_au([idr], ts + 4500, SPS_HD, PPS)
        self.assertEqual([x[4:8] for x in c], [b"moof", b"ftyp"])
        self.assertEqual((s.info.width, s.info.height), (2560, 1920))
        # a new upstream session (its clock starts anywhere): the timeline goes on
        c = s.feed_au([p], 12345, SPS_HD, PPS)
        self.assertEqual(timing(c[0])[1], 4500)

    @unittest.skipUnless(cv2, "OpenCV is not installed")
    def test_every_picture_decodes(self) -> None:
        """Recording -> RTP (FU-A) -> depacketizer -> fMP4 -> FFmpeg: the same number of pictures as the recording."""
        for name in ("p1_6s.h264", "qp_6s.h264", "dir_center.h264"):
            aus = recording(name)
            pk, dep, mux, buf = Packetizer(), H264RtpDepacketizer(), LiveFmp4Session(), bytearray()
            for k, nals in enumerate(aus + [aus[0]]):
                for pkt in pk.au(nals, 1000 + k * 4500):
                    for au in dep.feed_rtp(pkt):
                        for c in mux.feed_au(au.nals, au.rtp_ts, au.sps, au.pps):
                            buf += c
            with tempfile.TemporaryDirectory() as td:
                path = os.path.join(td, "x.mp4")
                Path(path).write_bytes(buf)
                cap, n = cv2.VideoCapture(path, cv2.CAP_FFMPEG), 0
                while cap.read()[0]:
                    n += 1
                cap.release()
            self.assertEqual(n, len(aus), name)


class TestG711(unittest.TestCase):
    def test_roundtrip_snr_and_dbfs(self) -> None:
        # AES-17 997 Hz sine at -6 dBFS (non-submultiple of 8000 Hz)
        n = 800
        pcm_in = [int(16384 * math.sin(2 * math.pi * 997 * i / 8000)) for i in range(n)]
        pcm_bytes = struct.pack(f"<{n}h", *pcm_in)
        ulaw = pcm16_to_ulaw(pcm_bytes)
        pcm_out = struct.unpack(f"<{n}h", ulaw_to_pcm16(ulaw))
        sig_p = sum(x * x for x in pcm_in)
        err_p = sum((a - b) ** 2 for a, b in zip(pcm_in, pcm_out))
        snr = 10 * math.log10(sig_p / max(1, err_p))
        self.assertGreater(snr, 36.0)
        # Exact ITU-T G.711 boundary vectors (matching sdimage/vf/include/vf_audio.h)
        self.assertEqual(struct.unpack("<3h", ulaw_to_pcm16(bytes([0xFF, 0x80, 0x00]))), (0, 32124, -32124))
        # Verify encode->decode monotonicity across full 16-bit range
        ramp = struct.pack("<65h", *[max(-32768, min(32767, i * 1024)) for i in range(-32, 33)])
        dec = struct.unpack("<65h", ulaw_to_pcm16(pcm16_to_ulaw(ramp)))
        self.assertEqual(list(dec), sorted(dec))

        # -6 dBFS peak sine has RMS ~ -9.0 dBFS
        db = ulaw_rms_dbfs(ulaw)
        self.assertAlmostEqual(db, -9.0, delta=0.6)

        # Silence
        sil = generate_silence_ulaw(20)
        self.assertEqual(len(sil), 160)
        self.assertEqual(set(sil), {ULAW_SILENCE})
        self.assertEqual(ulaw_rms_dbfs(sil), -96.0)

        # Chime
        chime = generate_chime_ulaw()
        self.assertEqual(len(chime), 3600)
        self.assertGreater(ulaw_rms_dbfs(chime), -30.0)


class TestRtp(unittest.TestCase):
    def run_packets(self, packets: List[bytes]) -> List[H264AccessUnit]:
        dep, out = H264RtpDepacketizer(), []
        for p in packets:
            out += dep.feed_rtp(p)
        return out

    def test_recordings_in_fragments(self) -> None:
        """Every picture of real recordings, NALs over 1392 bytes in FU-A fragments, with and without SEI."""
        for name in ("qp_6s.h264", "p1_6s.h264", "final.h264", "dir_center.h264", "tz.h264", "hd_8s.h264"):
            for sei in (True, False):
                aus = [[n for n in a if sei or n[0] & 0x1F != 6] for a in recording(name)]
                pk = Packetizer()
                pkts = [p for k, a in enumerate(aus) for p in pk.au(a, 0xFFFFF000 + k * 4500)]
                first = next(k for k, a in enumerate(aus) if any(n[0] & 0x1F == 5 for n in a))
                got = self.run_packets(pkts)
                self.assertEqual([a.nals for a in got], aus, (name, sei))
                self.assertEqual(sum(a.is_keyframe for a in got), sum(any(n[0] & 0x1F == 5 for n in a) for a in aus))
                self.assertEqual(first, 0)

    def test_every_lost_packet(self) -> None:
        """One packet lost: the picture is dropped with everything that needs it; nothing damaged comes out."""
        aus = recording("qp_6s.h264")[:45]
        pk = Packetizer()
        pkts = [p for k, a in enumerate(aus) for p in pk.au(a, k * 4500)]
        keys = [k for k, a in enumerate(aus) if any(n[0] & 0x1F == 5 for n in a)]
        for lost in range(1, len(pkts) - 1):
            got = self.run_packets(pkts[:lost] + pkts[lost + 1 :])
            idx = [a.rtp_ts // 4500 for a in got]
            for a, k in zip(got, idx):
                self.assertEqual(a.nals, aus[k], lost)
            gap = [k for k in range(len(aus)) if k not in idx]
            self.assertTrue(gap, lost)
            after = [k for k in idx if k > gap[0]]
            if after:
                self.assertIn(after[0], keys, lost)
                self.assertEqual(gap, list(range(gap[0], after[0])), lost)

    def test_fuzz(self) -> None:
        rnd, pk = random.Random(2), Packetizer()
        pkts = [p for k, a in enumerate(recording("p1_6s.h264")) for p in pk.au(a, k * 4500)]
        dep = H264RtpDepacketizer()
        for _ in range(20000):
            p = bytearray(rnd.choice(pkts)[: rnd.choice((2000, 14, 30, rnd.randint(0, 40)))])
            for _ in range(rnd.randint(0, 3)):
                if p:
                    p[rnd.randrange(len(p))] = rnd.randrange(256)
            for au in dep.feed_rtp(bytes(p)):
                self.assertTrue(au.nals)
            self.assertLess(dep._cur_size, dep.MAX_AU + 70000)

    def test_stap_a(self) -> None:
        stap = bytes([24]) + struct.pack(">H", len(SPS)) + SPS + struct.pack(">H", len(PPS)) + PPS
        pk = Packetizer()
        out = self.run_packets([pk.rtp(1000, stap), pk.rtp(1000, b"\x65" + b"\x01" * 30, True)])
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0].sps, out[0].pps, out[0].is_keyframe), (SPS, PPS, True))

    def test_header_forms(self) -> None:
        h = struct.pack(">BHII", 0, 1, 2, 3)
        self.assertEqual(rtp_payload(b"\x80" + h + b"abc"), b"abc")
        self.assertEqual(rtp_payload(b"\xa0" + h + b"abc\x00\x00\x03"), b"abc")
        self.assertEqual(rtp_payload(b"\x81" + h + b"CSRCabc"), b"abc")
        self.assertEqual(rtp_payload(b"\x90" + h + b"\xbe\xde\x00\x01EXT1abc"), b"abc")
        for bad in (b"", b"\x80" + h, b"\x00" + h + b"abc", b"\x90" + h + b"\xbe\xde\xff\xffabc", b"\xa0" + h + b"\x01"):
            self.assertEqual(rtp_payload(bad), b"", bad)
        self.assertEqual(rtp_payload(b"\xa0" + h + b"ab\xff"), b"ab\xff")  # impossible padding: not stripped

    def test_slow_viewer(self) -> None:
        q = ViewerQueue(maxsize=10)
        au = lambda k: H264AccessUnit([b"x"], k, k % 20 == 0, SPS, PPS, 0.0)
        for k in range(10):
            q.offer(au(k))
        for k in range(10, 45):
            q.offer(au(k))
        got = [q.get_nowait().rtp_ts for _ in range(q.qsize())]
        self.assertEqual(got, [40, 41, 42, 43, 44])  # full at 10, restarted at 20, full at 30, restarted at 40


class TestRtspAndOnvif(unittest.TestCase):
    def test_sdp_and_digest(self) -> None:
        sdp = (
            "v=0\r\nm=video 0 RTP/AVP 98\r\na=rtpmap:98 H264/90000\r\n"
            "a=fmtp:98 packetization-mode=1;sprop-parameter-sets=Z2QAH6wa0B4C3TcFAQVAAAD6AAAnEAE=,aO4xshs=\r\n"
            "a=control:track1\r\n"
            "m=audio 0 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000/1\r\na=control:track2\r\n"
            "m=audio 0 RTP/AVP 0\r\na=rtpmap:0 PCMU/8000/1\r\na=sendonly\r\na=control:audioback\r\n"
        )
        tracks = parse_sdp(sdp)
        self.assertEqual(len(tracks), 3)
        self.assertEqual(tracks[0].control, "track1")
        self.assertEqual(tracks[0].sps, SPS)
        self.assertEqual(tracks[0].pps, PPS)
        self.assertEqual(tracks[1].direction, "recvonly")
        self.assertEqual(tracks[2].direction, "sendonly")
        self.assertEqual(tracks[2].control, "audioback")
        self.assertEqual(
            resolve_track_url("rtsp://camera:554/live/profile.0", "audioback"),
            "rtsp://camera:554/live/profile.0/audioback",
        )

        ch = parse_digest_challenge('Digest realm="cctv-sd", nonce="abc123", qop="auth"')
        hdr = build_digest_header("DESCRIBE", "rtsp://cam/live/HD", "admin", "secret123", ch, nc=1)
        self.assertIn('username="admin"', hdr)
        self.assertIn('realm="cctv-sd"', hdr)
        self.assertIn('nonce="abc123"', hdr)
        self.assertIn("qop=auth", hdr)

    def test_wsse(self) -> None:
        hdr = _build_wsse_header("ad<min", "pass1234")
        self.assertIn("PasswordDigest", hdr)
        self.assertIn("<wsse:Username>ad&lt;min</wsse:Username>", hdr)
        self.assertNotIn("pass1234", hdr)

    def test_annexb(self) -> None:
        self.assertEqual(annexb_from_nals(SPS, PPS, [b"\x65x"], True), b"\0\0\0\1" + SPS + b"\0\0\0\1" + PPS + b"\0\0\0\1\x65x")


class TestTls(unittest.TestCase):
    def test_key_is_private(self) -> None:
        webapp = Path(__file__).resolve().parents[1]
        self.assertNotIn(webapp, [private_dir(), *private_dir().parents])
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "tls"
            c, k = ensure_self_signed_cert(d, ["localhost", "127.0.0.1"])
            self.assertIn(b"BEGIN CERTIFICATE", c.read_bytes())
            self.assertIn(b"PRIVATE KEY", k.read_bytes())
            if os.name == "nt":
                for p in (d, k):
                    acl = subprocess.run(["icacls", str(p)], capture_output=True, text=True, check=True).stdout
                    who = {ln.split(":(")[0].strip().lower().rsplit("\\", 1)[-1] for ln in acl.replace(str(p), "").splitlines() if ":(" in ln}
                    me = os.environ["USERNAME"].lower()
                    self.assertIn(me, who, acl)
                    self.assertLessEqual(who, {me, "system", "administrators", "owner rights"}, acl)  # no other account
            else:
                self.assertEqual((d.stat().st_mode & 0o777, k.stat().st_mode & 0o777, c.stat().st_mode & 0o777), (0o700, 0o600, 0o600))
            first = k.read_bytes()
            ensure_self_signed_cert(d, ["localhost"])
            self.assertEqual(k.read_bytes(), first)  # kept
            ensure_self_signed_cert(d, ["localhost", "gw.lan"])
            self.assertNotEqual(k.read_bytes(), first)  # made anew for the new name


if __name__ == "__main__":
    unittest.main(verbosity=2)
