#!/usr/bin/env python3
"""Wire tests for dnscap_min against `test_dnscap serve` (an ASan/UBSan build).

    python3 test_dnscap.py <test_dnscap binary> [seed] [fuzz_count]

Named cases compare replies with hand-computed bytes (and check that model() agrees);
the fuzz sends random and mutated datagrams and compares every reply, or its absence,
with model(), an independent Python reading of the spec. Every datagram carries a
unique ID and replies are matched by ID, because loopback delivery may be asynchronous;
a final audit catches late, duplicate or unknown replies. Exit status 1 on any failure.
"""
import collections
import random
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

ANSWER = '192.168.4.1'
ANSWER_B = socket.inet_aton(ANSWER)
A_RR = b'\xc0\x0c' + struct.pack('>HHIH', 1, 1, 10, 4) + ANSWER_B   # ptr, A, IN, TTL 10, 4
OPT = b'\x00' + struct.pack('>HHIH', 41, 1232, 0x8000, 0)            # EDNS0, DO bit


# ------------------------------------------------------------------ the model
def first_question(p):
    """('ok', end) | ('ptr', 0) | ('bad', 0) for the question at offset 12."""
    i, wire = 12, 0
    while True:
        if i >= len(p):
            return 'bad', 0
        b = p[i]
        if b >= 0xC0:
            return 'ptr', 0
        if b >= 0x40:                          # extended / reserved label types
            return 'bad', 0
        wire += 1 + b
        if b == 0:
            end = i + 1 + 4                    # root byte, QTYPE, QCLASS
            return ('ok', end) if end <= len(p) else ('bad', 0)
        if wire + 1 > 255 or i + 1 + b > len(p):   # root byte cannot fit / label past end
            return 'bad', 0
        i += 1 + b


def model(pkt, ip=ANSWER_B):
    """The reply the spec demands for one datagram, or None for silence."""
    p = pkt[:512]                              # the responder reads 512 bytes at most
    if len(p) < 12 or p[2] & 0x80:
        return None
    opcode, rd = (p[2] >> 3) & 0xF, p[2] & 1
    qd = (p[4] << 8) | p[5]
    kind, end = first_question(p) if qd else ('bad', 0)

    def hdr(rcode, qdc, anc):
        return p[:2] + bytes([0x80 | opcode << 3 | 0x04 | rd, rcode]) + \
            struct.pack('>HHHH', qdc, anc, 0, 0)

    if opcode:
        return hdr(4, 1, 0) + p[12:end] if kind == 'ok' else hdr(4, 0, 0)
    if kind == 'ptr':
        return hdr(1, 0, 0)
    if kind == 'bad':
        return None
    qtype, qclass = struct.unpack_from('>HH', p, end - 4)
    if (qclass & 0x7FFF) not in (1, 255):
        return None
    if qtype in (1, 255):
        return hdr(0, 1, 1) + p[12:end] + b'\xc0\x0c' + struct.pack('>HHIH', 1, 1, 10, 4) + ip
    return hdr(0, 1, 0) + p[12:end]


def outcome(r):
    if r is None:
        return 'drop'
    return {1: 'FORMERR', 4: 'NOTIMP+q' if r[5] else 'NOTIMP'}.get(r[3], 'A' if r[7] else 'NODATA')


# ------------------------------------------------------------------ packets
def wire_name(name):
    out = b''
    for label in [x for x in name.split('.') if x]:
        out += bytes([len(label)]) + label.encode()
    return out + b'\x00'


def long_name(lens, root=True):
    out = b''
    for i, n in enumerate(lens):
        out += bytes([n]) + bytes((b'aBcD'[i % 4],)) * n
    return out + (b'\x00' if root else b'')


# 63 + 63 + 63 + 61 label bytes, 4 length bytes and the root: 255 bytes, case alternating
LONG_MIXED = b''.join(bytes([n]) + (b'xY' * 32)[:n] for n in (63, 63, 63, 61)) + b'\x00'
assert len(LONG_MIXED) == 255


def header(flags=0x0100, qd=1, an=0, ns=0, ar=0, qid=0):
    return struct.pack('>HHHHHH', qid, flags, qd, an, ns, ar)


def query(name='example.com', qtype=1, qclass=1, flags=0x0100, qd=1, an=0, ns=0, ar=0,
          tail=b'', raw=None):
    qn = raw if raw is not None else wire_name(name)
    return header(flags, qd, an, ns, ar) + qn + struct.pack('>HH', qtype, qclass) + tail


def pid(p):
    return struct.unpack_from('>H', p)[0]


def reply(p, b2, rcode=0, qlen=None, answer=False):
    """Hand-built expectation: header with byte 2 = b2, then p's question bytes."""
    q = p[12:12 + qlen] if qlen is not None else p[12:]
    return p[:2] + bytes([b2, rcode]) + struct.pack('>HHHH', 1 if q else 0, int(answer), 0, 0) + \
        q + (A_RR if answer else b'')


# ------------------------------------------------------------------ plumbing
class Server:
    def __init__(self, binary):
        self.log = tempfile.TemporaryFile(mode='w+')
        self.p = subprocess.Popen([binary, 'serve', '127.0.0.1', '0', ANSWER],
                                  stdout=subprocess.PIPE, stderr=self.log, text=True)
        line = self.p.stdout.readline()
        if not line.startswith('PORT '):
            self.stop()
            raise SystemExit('serve did not start: ' + self.text())
        self.port = int(line.split()[1])

    def text(self):
        self.log.seek(0)
        return self.log.read()

    def stop(self):
        self.p.send_signal(signal.SIGTERM)
        try:
            return self.p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.p.kill()
            return -9


class Wire:
    """Client socket. Remembers what every ID must get; replies are matched by ID."""

    def __init__(self, port):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.s.bind(('127.0.0.1', 0))
        self.dst = ('127.0.0.1', port)
        self.next_id = 1
        self.want = {}                         # ID -> expected reply, None = silence
        self.inbox = collections.defaultdict(list)
        self.stray = []                        # replies with an unknown ID

    def stamp(self, pkt, qid=None):
        """pkt with a fresh unique ID (a datagram under 2 bytes cannot carry one)."""
        if len(pkt) < 2:
            return pkt
        if qid is None:
            qid = self.next_id
            self.next_id += 1
            assert self.next_id < 0xFFFF, 'out of IDs'
        return struct.pack('>H', qid) + pkt[2:]

    def send(self, pkt, want):
        if len(pkt) >= 2:
            assert pid(pkt) not in self.want, 'ID reused'
            self.want[pid(pkt)] = want
        self.s.sendto(pkt, self.dst)

    def pull(self, timeout):
        self.s.settimeout(max(timeout, 0.001))
        try:
            data = self.s.recv(4096)
        except socket.timeout:
            return False
        if len(data) >= 2 and pid(data) in self.want:
            self.inbox[pid(data)].append(data)
        else:
            self.stray.append(data)
        return True

    def wait(self, ids, timeout=2.0):
        deadline = time.monotonic() + timeout
        pending = [i for i in ids if not self.inbox[i]]
        while pending:
            left = deadline - time.monotonic()
            if left <= 0 or not self.pull(left):
                return False
            pending = [i for i in pending if not self.inbox[i]]
        return True

    def ask(self, pkt, want):
        """Send one datagram; return the first reply with its ID, or None. When silence
        is expected a sentinel query follows it and its answer is awaited."""
        self.send(pkt, want)
        qid = pid(pkt) if len(pkt) >= 2 else None
        if want is not None:
            self.wait([qid])
        else:
            s = self.stamp(query('sentinel.test'))
            self.send(s, model(s))
            self.wait([pid(s)])
        got = self.inbox[qid] if qid is not None else []
        return got[0] if got else None

    def audit(self, quiet=0.5):
        """Collect stragglers, then: every ID got exactly its reply or nothing."""
        while self.pull(quiet):
            pass
        bad = []
        for qid, want in self.want.items():
            got = self.inbox.get(qid, [])
            if (want is None and got) or (want is not None and got != [want]):
                bad.append('ID %d: want %s, got %d replies' % (qid, 'silence' if want is None
                                                               else 'one reply', len(got)))
        bad += ['reply with unknown ID: %s' % d.hex() for d in self.stray]
        return bad


# ------------------------------------------------------------------ test runner
class Results:
    def __init__(self):
        self.passed = self.failed = 0

    def check(self, title, ok, detail=''):
        if ok:
            self.passed += 1
            print('  ok    ' + title)
        else:
            self.failed += 1
            print('  FAIL  ' + title + (('\n        ' + detail) if detail else ''))


def named_cases(w, res):
    def case(title, pkt, want_fn, qid=None):
        p = w.stamp(pkt, qid)
        want = want_fn(p)
        got = w.ask(p, want)
        mod = model(p)
        detail = 'query %s\n        want  %s\n        got   %s\n        model %s' % (
            p.hex(), want.hex() if want else None, got.hex() if got else None,
            mod.hex() if mod else None)
        res.check(title, got == want and mod == want, detail)
        return got

    A = lambda b2=0x85, qlen=None: (lambda p: reply(p, b2, 0, qlen, True))
    NODATA = lambda b2=0x85, qlen=None: (lambda p: reply(p, b2, 0, qlen))
    NOTIMP = lambda b2, qlen=None: (lambda p: reply(p, b2, 4, qlen))
    BARE = lambda b2, rcode: (lambda p: p[:2] + bytes([b2, rcode]) + bytes(8))
    DROP = lambda p: None

    print('A / ANY answers')
    case('A connectivitycheck.gstatic.com, RD=1', query('connectivitycheck.gstatic.com'), A())
    got = case('A mixed case CaPtIvE.ApPlE.cOm (0x20 bits kept)', query('CaPtIvE.ApPlE.cOm'), A())
    res.check('  ... reply carries the exact-case name', bool(got) and b'\x07CaPtIvE\x05ApPlE\x03cOm\x00' in got)
    case('A WWW.MSFTCONNECTTEST.COM, RD=0', query('WWW.MSFTCONNECTTEST.COM', flags=0), A(0x84))
    case('ANY detectportal.firefox.com', query('detectportal.firefox.com', 255), A())
    got = case('ANY mixed case DeTeCtPoRtAl.FiReFoX.cOm', query('DeTeCtPoRtAl.FiReFoX.cOm', 255), A())
    res.check('  ... reply carries the exact-case name',
              bool(got) and b'\x0cDeTeCtPoRtAl\x07FiReFoX\x03cOm\x00' in got)
    case('A, class ANY', query('class-any.test', 1, 255), A())
    case('A, class IN + mDNS QU bit (0x8001)', query('qu.test', 1, 0x8001), A())
    case('ANY, class 0x80FF', query('qu-any.test', 255, 0x80FF), A())
    case('A for the root name', query('.'), A())
    case('A, 63-byte label', query('a' * 63 + '.example'), A())
    got = case('A, 255-byte name (longest legal)', query(raw=long_name([63, 63, 63, 61])), A())
    res.check('  ... reply is 287 bytes (<= 512)', got is not None and len(got) == 287)
    got = case('A, 255-byte mixed-case name', query(raw=LONG_MIXED), A())
    res.check('  ... reply echoes the name byte for byte', bool(got) and got[12:12 + 255] == LONG_MIXED)
    got = case('ANY, 255-byte mixed-case name', query(raw=LONG_MIXED, qtype=255), A())
    res.check('  ... ANY reply is 287 bytes, one A record', got is not None and len(got) == 287 and
              got[6:8] == b'\x00\x01' and got[-16:] == A_RR)
    case('ANY, 63-byte mixed-case label', query('Ab' * 31 + 'C.ExAmPlE', 255), A())
    case('A, QDCOUNT 2: first question only, QDCOUNT 1 in reply',
         query('first.test', qd=2, tail=wire_name('second.test') + struct.pack('>HH', 1, 1)),
         A(qlen=len(wire_name('first.test')) + 4))
    case('A, QDCOUNT 65535 with one question', query('many.test', qd=0xFFFF), A())
    case('A, EDNS OPT stripped (ARCOUNT 0, no OPT echoed)', query('edns.test', ar=1, tail=OPT),
         A(qlen=len(wire_name('edns.test')) + 4))
    case('A, trailing garbage ignored', query('tail.test', tail=b'\xde\xad\xbe\xef' * 8),
         A(qlen=len(wire_name('tail.test')) + 4))
    case('A, TC/Z/AD/CD set, RD=0: cleared in reply', query('bits.test', flags=0x0270), A(0x84))
    case('A, RA + RCODE bits set in query: byte 3 = 0', query('rcode.test', flags=0x018F), A())
    case('A, AA set in query', query('aa.test', flags=0x0500), A())
    # 26 bytes of header + question, an OPT RR (11) carrying a Padding option (4 + 1359)
    pad = query('big.test', ar=1, tail=b'\x00' + struct.pack('>HHIH', 41, 4096, 0, 4 + 1359) +
                struct.pack('>HH', 12, 1359) + bytes(1359))
    got = case('A, 1400-byte datagram (EDNS padding) answered within 512',
               pad, A(qlen=len(wire_name('big.test')) + 4))
    res.check('  ... datagram really was %d bytes, reply %s bytes' % (len(pad), len(got) if got else None),
              len(pad) == 1400 and got is not None and len(got) <= 512)
    case('A, ID 0x0000 kept', query('id0.test'), A(), qid=0)
    case('A, ID 0xFFFF kept', query('idffff.test'), A(), qid=0xFFFF)

    print('NODATA (NOERROR, no answer) so clients fall back to IPv4')
    for t, name in [(28, 'AAAA'), (65, 'HTTPS'), (64, 'SVCB'), (15, 'MX'), (16, 'TXT'), (2, 'NS'),
                    (6, 'SOA'), (5, 'CNAME'), (33, 'SRV'), (257, 'CAA'), (0, 'type 0'),
                    (0xFFFF, 'type 65535'), (252, 'AXFR')]:
        case('%s captive.apple.com' % name, query('captive.apple.com', t), NODATA())
    case('PTR 1.4.168.192.in-addr.arpa', query('1.4.168.192.in-addr.arpa', 12), NODATA())
    case('AAAA with EDNS OPT, RD=0', query('v6.test', 28, flags=0, ar=1, tail=OPT),
         NODATA(0x84, len(wire_name('v6.test')) + 4))

    print('opcode != 0 -> NOTIMP')
    case('opcode 2 (STATUS): question echoed', query('status.test', flags=0x1100), NOTIMP(0x95))
    case('opcode 1 (IQUERY)', query('iquery.test', flags=0x0800), NOTIMP(0x8C))
    case('opcode 4 (NOTIFY), RD=0', query('notify.test', 6, flags=0x2000), NOTIMP(0xA4))
    case('opcode 5 (UPDATE)', query('update.test', 6, flags=0x2900), NOTIMP(0xAD))
    case('opcode 15', query('op15.test', flags=0x7900), NOTIMP(0xFD))
    case('opcode 4, class CH question still echoed', query('ch.test', 16, 3, flags=0x2000), NOTIMP(0xA4))
    case('opcode 1, label past the end: bare NOTIMP', header(0x0900) + b'\x0aabc', BARE(0x8D, 4))
    case('opcode 6 (DSO), QDCOUNT 0: bare NOTIMP', header(0x3000, qd=0), BARE(0xB4, 4))
    case('opcode 2, pointer question: bare NOTIMP', header(0x1100) + b'\xc0\x0c\x00\x01\x00\x01',
         BARE(0x95, 4))

    print('compression pointer in the question -> FORMERR')
    case('pointer as the QNAME', header() + b'\xc0\x0c\x00\x01\x00\x01', BARE(0x85, 1))
    case('label then pointer', header() + b'\x03www\xc0\x0c\x00\x01\x00\x01', BARE(0x85, 1))
    case('pointer byte last in the datagram, RD=0', header(0) + b'\x03www\xc0', BARE(0x84, 1))
    case('pointer 0xFFFF', header() + b'\x01x\xff\xff\x00\x01\x00\x01', BARE(0x85, 1))
    case('254 label bytes then a pointer', header() + long_name([63, 63, 63, 61], False) +
         b'\xc0\x0c\x00\x01\x00\x01', BARE(0x85, 1))

    print('malformed / not for us -> silence')
    for n in range(12):
        case('truncated header, %d bytes' % n, query('runt.test')[:n], DROP)
    case('empty datagram', b'', DROP)
    case('label length past the end', header() + b'\x0aabc', DROP)
    case('name without its root byte', header() + b'\x03www\x07example', DROP)
    for n in range(4):
        case('QTYPE/QCLASS cut to %d bytes' % n, header() + wire_name('cut.test') + b'\x00\x01\x00'[:n], DROP)
    case('name of 256 bytes', query(raw=long_name([63, 63, 63, 62])), DROP)
    case('255 label bytes then a pointer (too long first)', header() + long_name([63, 63, 63, 62], False) +
         b'\xc0\x0c\x00\x01\x00\x01', DROP)
    for b in (0x40, 0x80, 0xBF):
        case('label type 0x%02X' % b, header() + bytes([b]) + b'a' * 8 + b'\x00\x00\x01\x00\x01', DROP)
    case('QDCOUNT 0', query('qd0.test', qd=0), DROP)
    case('response (QR=1) ignored', query('resp.test', flags=0x8180), DROP)
    case('response with an answer ignored', query('resp2.test', flags=0x8580, an=1, tail=A_RR), DROP)
    for c, name in [(3, 'CH'), (4, 'HS'), (254, 'NONE'), (0, '0'), (2, '2'), (0x8003, 'CH + QU')]:
        case('class %s' % name, query('class.test', 16 if c == 3 else 1, c), DROP)

    # a reply fed back to the responder must not start a ping-pong
    p = w.stamp(query('loop.test'))
    first = w.ask(p, model(p))
    res.check('loop: first reply received', first is not None)
    if first:
        case('loop: our own reply sent back is ignored', first, DROP)

    print('burst')
    pkts = [w.stamp(query('burst%d.test' % i)) for i in range(200)]
    for p in pkts:
        w.send(p, model(p))
    ok = w.wait([pid(p) for p in pkts], 5.0)
    res.check('200 back-to-back queries all answered correctly',
              ok and all(w.inbox[pid(p)] == [reply(p, 0x85, 0, None, True)] for p in pkts))


# ------------------------------------------------------------------ fuzz
TYPES = [1, 28, 65, 64, 255, 0, 2, 5, 6, 12, 15, 16, 33, 41, 251, 252, 0xFFFF]
CLASSES = [1, 255, 0x8001, 0x80FF, 3, 4, 254, 0, 0x7FFF, 0x8000, 0xFFFF, 2]
SPECIAL = [0, 1, 0x3F, 0x40, 0x41, 0x7F, 0x80, 0xBF, 0xC0, 0xC1, 0xFF]
ALNUM = b'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_'


def gen_name(rng):
    out = bytearray()
    target = rng.randint(200, 270) if rng.random() < 0.25 else rng.randint(1, 40)
    while len(out) < target:
        n = 63 if rng.random() < 0.33 else rng.randint(1, 20)
        if rng.random() < 0.035:
            n = rng.choice(SPECIAL)
            if n == 0:
                break
            if n > 63:                         # reserved label type or pointer: ends the name
                out.append(n)
                if n >= 0xC0 and rng.random() < 0.8:
                    out.append(rng.randrange(256))
                return bytes(out)
        out.append(n)
        out += bytes(rng.choice(ALNUM) if rng.random() < 0.95 else rng.randrange(256)
                     for _ in range(n))
    if rng.random() < 0.92:
        out.append(0)
    return bytes(out)


def gen_query(rng):
    flags = rng.randrange(0x800)               # AA TC RD RA Z AD CD RCODE
    if rng.random() < 0.1:
        flags |= 0x8000
    if rng.random() < 0.25:
        flags |= rng.randrange(16) << 11
    qd = 1 if rng.random() < 0.85 else rng.choice([0, 0, 2, 3, 0xFFFF, rng.randrange(65536)])
    an, ns, ar = (0 if rng.random() < 0.75 else rng.randrange(65536) for _ in range(3))
    p = header(flags, qd, an, ns, ar, rng.randrange(65536)) + gen_name(rng)
    if rng.random() < 0.92:
        qt = rng.randrange(65536) if rng.random() < 0.125 else 1 if rng.random() < 0.33 else rng.choice(TYPES)
        qc = rng.randrange(65536) if rng.random() < 0.125 else 1 if rng.random() < 0.5 else rng.choice(CLASSES)
        p += struct.pack('>HH', qt, qc)
    else:
        p += rng.randbytes(rng.randrange(4))
    if rng.random() < 0.25:
        p += OPT
    if rng.random() < 0.1:
        p += rng.randbytes(rng.randint(1, 300))
    return p


def mutate(rng, p):
    b = bytearray(p)
    for _ in range(rng.randint(1, 4)):
        op = rng.randrange(7)
        if op == 0 and b:
            b[rng.randrange(len(b))] ^= 1 << rng.randrange(8)
        elif op == 1 and b:
            b[rng.randrange(len(b))] = rng.choice(SPECIAL)
        elif op == 2 and b:
            b[rng.randrange(len(b))] = rng.randrange(256)
        elif op == 3:
            del b[rng.randint(0, len(b)):]
        elif op == 4:
            b += rng.randbytes(rng.randint(1, 16))
        elif op == 5 and len(b) > 1:
            i = rng.randrange(len(b))
            del b[i:i + rng.randint(1, 8)]
        elif op == 6 and len(b) >= 6:          # header: opcode, QR, QDCOUNT
            b[2] = (b[2] & 0x87) | ((rng.randrange(16) if rng.random() < 0.33 else 0) << 3)
            if rng.random() < 0.25:
                b[2] ^= 0x80
            b[4], b[5] = 0, rng.randrange(3)
    return bytes(b)


def gen_packet(rng, corpus):
    r = rng.random()
    if r < 0.25:                               # random bytes, half with a usable header
        n = rng.randrange(600) if rng.random() < 0.94 else rng.randint(600, 1400)
        b = bytearray(rng.randbytes(n))
        if n >= 6 and rng.random() < 0.5:
            b[2] &= 0x07
            b[4], b[5] = 0, 1
        return bytes(b)
    if r < 0.6:
        return gen_query(rng)
    if r < 0.85:
        return mutate(rng, gen_query(rng))
    return mutate(rng, rng.choice(corpus))


def fuzz(w, res, rng, count):
    corpus = [query('connectivitycheck.gstatic.com'), query('captive.apple.com', 28),
              query('www.example.org', 65, ar=1, tail=OPT), query('Mixed.CASE.tEsT', 255, 0x8001, 0),
              query(raw=long_name([63, 63, 63, 61])), query('status.test', flags=0x1100),
              header() + b'\xc0\x0c\x00\x01\x00\x01', query('.')]
    stats = collections.Counter()
    bad = []
    sent = 0
    t0 = time.monotonic()
    while sent < count:
        batch = []
        for _ in range(min(32, count - sent)):
            p = w.stamp(gen_packet(rng, corpus))
            e = model(p)
            stats[outcome(e)] += 1
            batch.append((p, e))
        for p, e in batch:
            w.send(p, e)
        due = [pid(p) for p, e in batch if e is not None]
        complete = w.wait(due, 2.0)
        for p, e in batch:
            if e is not None and w.inbox[pid(p)][:1] != [e]:
                bad.append('query %s\n        want %s\n        got  %s' % (
                    p.hex(), e.hex(), [g.hex() for g in w.inbox[pid(p)]]))
        sent += len(batch)
        if not complete or len(bad) > 20:      # fail fast instead of a timeout per batch
            print('  stopping early: %s' % ('replies missing' if not complete else 'too many mismatches'))
            break
    print('  %d datagrams in %.1f s, outcomes: %s' % (
        sent, time.monotonic() - t0, ', '.join('%s %d' % kv for kv in sorted(stats.items()))))
    res.check('fuzz: %d random/mutated datagrams match the model' % sent, not bad,
              '\n        '.join(bad[:3]) + ('\n        (%d mismatches)' % len(bad) if bad else ''))
    res.check('fuzz reached every outcome', len(stats) == 6, str(dict(stats)))


# ------------------------------------------------------------------ external clients
def external_clients(port, res):
    if shutil.which('dig'):
        def dig(*args):
            r = subprocess.run(['dig', '@127.0.0.1', '-p', str(port), '+time=2', '+tries=1'] + list(args),
                               capture_output=True, text=True, timeout=30)
            return r.returncode, r.stdout
        rc, out = dig('CaPtIvE.ApPlE.CoM', 'A')
        res.check('dig A', rc == 0 and 'status: NOERROR' in out and 'flags: qr aa rd;' in out and
                  re.search(r'IN\s+A\s+192\.168\.4\.1', out) is not None, out)
        rc, out = dig('captive.apple.com', 'AAAA')
        res.check('dig AAAA -> NODATA', rc == 0 and 'status: NOERROR' in out and 'ANSWER: 0,' in out, out)
        rc, out = dig('www.example.org', 'HTTPS')
        res.check('dig HTTPS -> NODATA', rc == 0 and 'status: NOERROR' in out and 'ANSWER: 0,' in out, out)
    elif shutil.which('nslookup'):
        r = subprocess.run(['nslookup', '-port=%d' % port, '-type=A', 'CaPtIvE.ApPlE.CoM', '127.0.0.1'],
                           capture_output=True, text=True, timeout=30)
        res.check('nslookup A', 'Name:' in r.stdout and ANSWER in r.stdout.split('Name:', 1)[1], r.stdout)
    else:
        print('  skip  dig / nslookup not installed (glibc_ns.sh covers a real resolver)')


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else random.randrange(1 << 32)
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 30000
    print('python wire tests: seed %d, %d fuzz datagrams' % (seed, count))
    srv = Server(sys.argv[1])
    w = Wire(srv.port)
    res = Results()
    try:
        named_cases(w, res)
        print('fuzz')
        fuzz(w, res, random.Random(seed), count)
        print('external clients')
        external_clients(srv.port, res)
        print('audit')
        problems = w.audit()
        res.check('every datagram got exactly its reply or silence (%d IDs)' % len(w.want),
                  not problems, '\n        '.join(problems[:10]))
    finally:
        rc = srv.stop()
        log = srv.text()
    sanitizer = re.search(r'Sanitizer|runtime error', log)
    res.check('server exited cleanly (rc %d), no sanitizer report' % rc, rc == 0 and not sanitizer, log)
    print('python: %d passed, %d failed' % (res.passed, res.failed))
    return 1 if res.failed else 0


if __name__ == '__main__':
    sys.exit(main())
