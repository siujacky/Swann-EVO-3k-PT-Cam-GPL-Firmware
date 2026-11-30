#!/usr/bin/env python3
"""Randomised cross-check of cctv_crypto against Python's hashlib / hmac / binascii.

usage: crosscheck.py path/to/test_crypto [seed]

Requests go to `test_crypto --serve` on stdin, one per line (binary arguments as hex,
"-" = empty); every answer line is compared with what Python computes independently.
"""
import binascii
import hashlib
import hmac
import random
import re
import subprocess
import sys

WS = b" \t\r\n"
B64_SHAPE = re.compile(rb"[A-Za-z0-9+/]*={0,2}")


def hx(b: bytes) -> str:
    return b.hex() if b else "-"


def ref_b64decode(text: bytes, outsz: int):
    """base64_decode's contract: trim whitespace, then strict RFC 4648 (padding required).
    CPython's strict_mode accepts excess padding after a full quantum ("Zm9v="), so the
    shape is checked here and binascii only supplies the bytes."""
    core = text.strip(WS)
    if not B64_SHAPE.fullmatch(core) or len(core) % 4:
        return None
    data = binascii.a2b_base64(core)
    return data if len(data) <= outsz else None


def rlen(rng: random.Random, hi: int = 300) -> int:
    r = rng.random()
    if r < 0.3:  # padding / block boundaries
        return rng.choice([0, 1, 2, 3, 55, 56, 57, 63, 64, 65, 119, 120, 127, 128, 129])
    if r < 0.97:
        return rng.randrange(hi)
    return rng.randrange(1000, 70000)


def rbytes(rng: random.Random, n: int) -> bytes:
    return rng.getrandbits(8 * n).to_bytes(n, "little") if n else b""


def mutate_b64(rng: random.Random, s: bytes) -> bytes:
    s = bytearray(s)
    for _ in range(rng.randint(1, 3)):
        op = rng.randrange(5)
        at = rng.randrange(len(s) + 1)
        if op == 0 and s:
            s[min(at, len(s) - 1)] = rng.randrange(1, 256)
        elif op == 1:
            s.insert(at, rng.choice(b"= \t\r\nA/+-_"))
        elif op == 2:
            del s[at:]
        elif op == 3 and s:
            del s[min(at, len(s) - 1)]
        else:
            s[at:at] = rng.choice([b"==", b" ", b"\r\n", b"Zg==", b"="])
    return bytes(s)


def build_cases(rng: random.Random):
    cases = []  # (request, expected answer)
    for _ in range(1500):
        d = rbytes(rng, rlen(rng))
        cases.append((f"md5 {hx(d)}", hashlib.md5(d).hexdigest()))
        d = rbytes(rng, rlen(rng))
        cases.append((f"sha1 {hx(d)}", hashlib.sha1(d).hexdigest()))
        d = rbytes(rng, rlen(rng))
        cases.append((f"sha256 {hx(d)}", hashlib.sha256(d).hexdigest()))
    for _ in range(1500):
        k = rbytes(rng, rng.choice([0, 1, 20, 63, 64, 65, 100, rng.randrange(200)]))
        m = rbytes(rng, rlen(rng))
        cases.append((f"hmac {hx(k)} {hx(m)}", hmac.new(k, m, hashlib.sha1).hexdigest()))
    for _ in range(150):
        p = rbytes(rng, rng.randrange(100))
        s = rbytes(rng, rng.randrange(80))
        it = rng.randint(1, 40)
        dk = rng.randint(1, 90)
        cases.append((f"pbkdf2 {hx(p)} {hx(s)} {it} {dk}",
                      hashlib.pbkdf2_hmac("sha1", p, s, it, dk).hex()))
    printable = bytes(range(0x20, 0x7F))
    for i in range(40):
        n = rng.choice([8, 63, rng.randint(8, 63)])
        pw = bytes(rng.choice(printable) for _ in range(n))
        ssid = rbytes(rng, rng.choice([1, 32, rng.randint(1, 32)]))
        cases.append((f"wpa {hx(pw)} {hx(ssid)}",
                      hashlib.pbkdf2_hmac("sha1", pw, ssid, 4096, 32).hex()))
    for pw, ssid in [(b"1234567", b"x"), (b"a" * 64, b"x"), (b"pass\x1fword", b"x"),
                     (b"pass\x7fword", b"x"), (b"p\xc3\xa4ssword", b"x"), (b"password", b""),
                     (b"password", b"y" * 33)]:
        cases.append((f"wpa {hx(pw)} {hx(ssid)}", "invalid"))
    for _ in range(1500):
        d = rbytes(rng, rlen(rng))
        cases.append((f"b64e {hx(d)}", binascii.b2a_base64(d, newline=False).decode() or "-"))
    for i in range(6000):
        raw = rbytes(rng, rlen(rng, 120))
        text = binascii.b2a_base64(raw, newline=False)
        kind = i % 4
        if kind == 1:
            text = rng.choice([b"", b" ", b"\t", b"\r\n"]) + text + rng.choice([b"", b" \r\n", b"\n"])
        elif kind >= 2:
            text = mutate_b64(rng, text)
        text = text.replace(b"\0", b"")
        need = len(raw)
        outsz = rng.choice([need, need + 3, max(0, need - 1), rng.randrange(need + 5)])
        want = ref_b64decode(text, outsz)
        cases.append((f"b64d {hx(text)} {outsz}", "invalid" if want is None else hx(want)))
    for _ in range(500):
        a = rbytes(rng, rng.randrange(1, 80))
        b = bytearray(a)
        if rng.random() < 0.5:
            b[rng.randrange(len(b))] ^= 1 << rng.randrange(8)
        cases.append((f"ct {hx(a)} {hx(bytes(b))}", "1" if a == bytes(b) else "0"))
    return cases


def main() -> int:
    exe = sys.argv[1]
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else random.randrange(1 << 32)
    rng = random.Random(seed)
    cases = build_cases(rng)
    stdin = "".join(req + "\n" for req, _ in cases).encode()
    proc = subprocess.run([exe, "--serve"], input=stdin, capture_output=True, timeout=1200)
    answers = proc.stdout.decode(errors="replace").splitlines()
    if proc.returncode != 0 or len(answers) != len(cases):
        print(f"crosscheck: test_crypto --serve exited {proc.returncode} after "
              f"{len(answers)}/{len(cases)} answers")
        print(proc.stderr.decode(errors="replace")[-4000:])
        return 1
    bad = 0
    per_op = {}
    for (req, want), got in zip(cases, answers):
        op = req.split()[0]
        ok_n, total = per_op.get(op, (0, 0))
        ok = got == want
        per_op[op] = (ok_n + ok, total + 1)
        if not ok:
            bad += 1
            if bad <= 10:
                print(f"MISMATCH {req[:160]}\n   want {want[:120]}\n   got  {got[:120]}")
    summary = ", ".join(f"{op} {ok}/{total}" for op, (ok, total) in per_op.items())
    print(f"crosscheck (seed {seed}): {len(cases) - bad}/{len(cases)} passed [{summary}]")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
