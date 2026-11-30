#!/usr/bin/env python3
"""
Tests for mdns_min through its harness (harness.c, built with ASan/UBSan).

  test_mdns.py <harness> [fuzz_count [seed]]   test mode: functional tests + UDP fuzz
  test_mdns.py --netns <harness>               normal mode on dummy interfaces; only
                                               inside `unshare -rn` (own network namespace)
  test_mdns.py --netns-qemu <armhf harness>    the same harness built for armhf, run under
                                               qemu-arm-static (no IP_MULTICAST_IF there)

Test mode: the module's socket is 127.0.0.1:<port>; its "multicast" answers arrive at
127.0.0.1:<port+1>. Queries come from 127.0.0.1:5353 (an mDNS querier) or from an
ephemeral port (a legacy resolver). The harness is paused and "once" runs mdns_handle()
a single time; loopback delivery is synchronous, so when "once" returns every answer is
already queued here - no sleeps, no races. Each fuzz datagram is checked byte for byte
against model(), a re-implementation of the module's rules.
"""
import os
import random
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback

HOST = 'cctv-1a2b'
IP = '192.168.4.1'
LO = '127.0.0.1'
SANITIZER_MARKS = ('AddressSanitizer', 'LeakSanitizer', 'runtime error', 'UndefinedBehaviorSanitizer')
LONG247 = '.'.join(['a' * 63, 'b' * 63, 'c' * 63, 'd' * 55])   # longest usable: 255 bytes on the wire
LONG248 = LONG247 + 'd'


# ================================================================== packets
def wire(name):
    """dotted name -> wire form, no compression ("" is the root)"""
    out = b''
    for label in name.split('.'):
        if label:
            out += bytes([len(label)]) + label.encode()
    return out + b'\0'


OURS = wire(HOST + '.local')
IPB = socket.inet_aton(IP)
A_GROUP = (OURS, 1, 0x8001, 120, IPB)          # our A record as sent to port 5353


def header(qid=0, flags=0, qd=0, an=0, ns=0, ar=0):
    return struct.pack('!6H', qid, flags, qd, an, ns, ar)


def question(name=OURS, qtype=1, qclass=1):
    return name + struct.pack('!HH', qtype, qclass)


def rr(name=OURS, rtype=1, rclass=1, ttl=120, rdata=IPB):
    return name + struct.pack('!HHIH', rtype, rclass, ttl, len(rdata)) + rdata


def query(*questions, qid=0, flags=0, answers=()):
    return header(qid, flags, len(questions), len(answers)) + b''.join(questions) + b''.join(answers)


def chain(depth, all_a=False):
    """our name (AAAA), then `depth` questions, each a pointer to the previous one's name,
    so the last is `depth` jumps deep; only the last asks for A unless all_a"""
    body, prev = question(qtype=28), 12
    for k in range(depth):
        at = 12 + len(body)
        body += struct.pack('!HHH', 0xC000 | prev, 1 if all_a or k == depth - 1 else 28, 1)
        prev = at
    return header(qd=depth + 1) + body


# ==================================================================== model
def read_name(pkt, off):
    """the module's name rules: (wire name, offset after it), or None if malformed"""
    pos, nxt, jumps, out = off, None, 0, b''
    while True:
        if pos >= len(pkt):
            return None
        c = pkt[pos]
        if (c & 0xC0) == 0xC0:
            if pos + 1 >= len(pkt):
                return None
            to = ((c & 0x3F) << 8) | pkt[pos + 1]
            jumps += 1
            if to < 12 or to >= pos or jumps > 16:
                return None
            if nxt is None:
                nxt = pos + 2
            pos = to
            continue
        if c & 0xC0:
            return None
        if len(out) + 1 + c > 255 or pos + 1 + c > len(pkt):
            return None
        out += pkt[pos:pos + 1 + c]
        if c == 0:
            return out, (pos + 1 if nxt is None else nxt)
        pos += 1 + c


def model(pkt, legacy, name=OURS, ip=IPB):
    """what the module must send for one datagram: (reply, to_group), or None"""
    if not 12 <= len(pkt) <= 1500:
        return None
    qid, flags, qd, an = struct.unpack_from('!4H', pkt)
    if flags & 0xF80F:
        return None
    off, match, all_qu = 12, None, True
    for _ in range(qd):
        r = read_name(pkt, off)
        if r is None or len(pkt) - r[1] < 4:
            return None
        nm, off = r
        t, c = struct.unpack_from('!HH', pkt, off)
        off += 4
        if t in (1, 255) and (c & 0x7FFF) == 1 and nm.lower() == name.lower():
            match = match or (nm, t, c)
            all_qu = all_qu and bool(c & 0x8000)
    if match is None:
        return None
    for _ in range(an):
        r = read_name(pkt, off)
        if r is None or len(pkt) - r[1] < 10:
            return None
        nm, off = r
        t, c, ttl, rdlen = struct.unpack_from('!HHIH', pkt, off)
        off += 10
        if rdlen > len(pkt) - off:
            return None
        if (t == 1 and (c & 0x7FFF) == 1 and pkt[off:off + rdlen] == ip and 60 <= ttl < 0x80000000
                and nm.lower() == name.lower()):
            return None
        off += rdlen
    a = struct.pack('!HHIH', 1, 1 if legacy else 0x8001, 10 if legacy else 120, 4) + ip
    if legacy:
        nm, t, c = match
        return header(qid, 0x8400 | (flags & 0x0100), 1, 1) + nm + struct.pack('!HHH', t, c, 0xC00C) + a, False
    group = not all_qu
    return header(0 if group else qid, 0x8400, 0, 1) + name + a, group


def parse(msg):
    """strict parse of a datagram the module sent"""
    qid, flags, qd, an, ns, ar = struct.unpack_from('!6H', msg)
    off, qs, ans = 12, [], []
    for _ in range(qd):
        nm, off = read_name(msg, off)
        qs.append((nm,) + struct.unpack_from('!HH', msg, off))
        off += 4
    for _ in range(an):
        nm, off = read_name(msg, off)
        t, c, ttl, rdlen = struct.unpack_from('!HHIH', msg, off)
        ans.append((nm, t, c, ttl, msg[off + 10:off + 10 + rdlen]))
        off += 10 + rdlen
    assert off == len(msg), 'trailing bytes in a reply'
    return {'id': qid, 'flags': flags, 'q': qs, 'an': ans, 'ns': ns, 'ar': ar}


# ============================================================ test plumbing
def udp(port=0, addr=LO):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    s.bind((addr, port))
    s.setblocking(False)
    return s


def pending(sock):
    """everything queued on a non-blocking socket: [(data, addr)]"""
    out = []
    while True:
        try:
            out.append(sock.recvfrom(65536))
        except BlockingIOError:
            return out


def send(sock, pkt, addr):
    for _ in range(100):
        try:
            return sock.sendto(pkt, addr)
        except BlockingIOError:
            select.select([], [sock], [], 0.05)
    raise TimeoutError('socket stays full')


def loopback_is_synchronous():
    """the pause/once protocol needs 127.0.0.1 datagrams queued at the receiver when
    sendto() returns; WSL "mirrored" networking routes them through Windows instead"""
    a, b = udp(0), udp(0)
    try:
        for _ in range(200):
            a.sendto(b'x', b.getsockname())
            if not pending(b):
                return False
        return True
    finally:
        a.close()
        b.close()


class Harness:
    """the harness process; commands over stdin, one answer line each"""

    def __init__(self, exe, host=HOST, ip=IP, ifname=None, port=None, prefix=(), env=None):
        """prefix: e.g. a qemu-user command line to run exe under; env: its environment"""
        self.err = tempfile.TemporaryFile()
        for _ in range(30):
            self.port, self.group = port or random.randrange(20000, 60000), None
            if ifname is None:                  # test mode: group answers come to port + 1
                try:
                    self.group = udp(self.port + 1)
                except OSError:
                    continue
            args = list(prefix) + [exe, str(self.port), host, ip] + ([ifname] if ifname else [])
            self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err,
                                      bufsize=0, env=env)
            self.buf = b''
            try:
                if self.readline() == 'READY':
                    return
            except (RuntimeError, TimeoutError):
                pass
            self.p.kill()
            self.p.wait()
            if self.group:
                self.group.close()
            if port:
                break
        raise RuntimeError('harness did not start: ' + self.stderr())

    def readline(self, timeout=10.0):
        deadline = time.monotonic() + timeout
        while b'\n' not in self.buf:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([self.p.stdout], [], [], left)[0]:
                raise TimeoutError('no answer from the harness')
            chunk = os.read(self.p.stdout.fileno(), 4096)
            if not chunk:
                raise RuntimeError('harness exited, rc=%s' % self.p.wait())
            self.buf += chunk
        line, self.buf = self.buf.split(b'\n', 1)
        return line.decode()

    def cmd(self, line, timeout=10.0):
        self.p.stdin.write(line.encode() + b'\n')
        return self.readline(timeout)

    def stderr(self):
        self.err.seek(0)
        return self.err.read().decode(errors='replace')

    def finish(self):
        """quit: (exit code, stderr)"""
        try:
            self.p.stdin.write(b'quit\n')
            self.p.stdin.close()
        except OSError:
            pass
        try:
            rc = self.p.wait(30)
        except subprocess.TimeoutExpired:
            self.p.kill()
            rc = self.p.wait()
        if self.group:
            self.group.close()
        return rc, self.stderr()


class TestMode:
    """a paused test-mode harness and the two querier sockets"""

    def __init__(self, exe):
        self.mdns = udp(5353)                   # an mDNS querier (source port 5353)
        self.legacy = udp(0)                    # a legacy resolver (ephemeral port)
        self.h = Harness(exe)
        assert self.h.cmd('pause') == 'OK'

    def send(self, pkt, src='mdns'):
        send(self.mdns if src == 'mdns' else self.legacy, pkt, (LO, self.h.port))

    def collect(self):
        """answers queued at the querier sockets and at the group port; all must come
        from the module's socket"""
        r = {'mdns': pending(self.mdns), 'legacy': pending(self.legacy), 'group': pending(self.h.group)}
        for v in r.values():
            for _, addr in v:
                assert addr == (LO, self.h.port), 'datagram from %s' % (addr,)
        return {k: [d for d, _ in v] for k, v in r.items()}

    def exchange(self, pkt, src='mdns'):
        self.send(pkt, src)
        assert self.h.cmd('once') == 'drained'
        return self.collect()

    def reset(self):
        for c in ('host ' + HOST, 'ip ' + IP, 'pause'):
            assert self.h.cmd(c) == 'OK'
        assert self.h.cmd('once') == 'drained'
        self.collect()

    def finish(self):
        self.mdns.close()
        self.legacy.close()
        return self.h.finish()


def silent(r):
    return not any(r.values())


def one(r, where):
    """exactly one answer, at `where`, nothing elsewhere; returns it parsed"""
    counts = {k: len(v) for k, v in r.items()}
    assert counts[where] == 1 and sum(counts.values()) == 1, 'expected one at %s, got %s' % (where, counts)
    return parse(r[where][0])


def sanitizer_clean(rc, err, allowed_logs):
    assert rc == 0, 'harness exit code %d\n%s' % (rc, err[-3000:])
    assert not any(m in err for m in SANITIZER_MARKS), err[-3000:]
    for line in err.splitlines():
        assert line.startswith('LOG: mdns: ') and any(a in line for a in allowed_logs), 'unexpected: ' + line


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


# ======================================================= functional tests
@test
def multicast_answer(t):
    m = one(t.exchange(query(question())), 'group')
    assert (m['id'], m['flags'], m['q'], m['ns'], m['ar']) == (0, 0x8400, [], 0, 0) and m['an'] == [A_GROUP]
    m = one(t.exchange(query(question(qtype=255), qid=0x77)), 'group')     # ANY; multicast ID is 0
    assert m['id'] == 0 and m['an'] == [A_GROUP]


@test
def name_case_insensitive(t):
    for name in ('CCTV-1A2B.LOCAL', 'CcTv-1A2b.LoCaL', 'cctv-1a2b.LOCAL'):
        assert one(t.exchange(query(question(wire(name)))), 'group')['an'] == [A_GROUP], name


@test
def qu_bit_unicast(t):
    for qid in (0, 0x1234):
        m = one(t.exchange(query(question(qclass=0x8001), qid=qid)), 'mdns')
        assert (m['id'], m['flags'], m['q']) == (qid, 0x8400, []) and m['an'] == [A_GROUP]


@test
def legacy_unicast(t):
    qname = wire('Cctv-1A2b.Local')
    r = t.exchange(query(question(qname), qid=0xBEEF, flags=0x0100), 'legacy')
    m = one(r, 'legacy')
    assert (m['id'], m['flags']) == (0xBEEF, 0x8500)        # ID echoed; QR, AA, RD copied
    assert m['q'] == [(qname, 1, 1)]                        # the question echoed, case kept
    assert m['an'] == [(qname, 1, 1, 10, IPB)]              # TTL 10, no cache-flush bit
    assert r['legacy'][0][12 + len(qname) + 4:][:2] == b'\xc0\x0c'   # answer name: a pointer
    m = one(t.exchange(query(question(qtype=255, qclass=0x8001), qid=7), 'legacy'), 'legacy')
    assert (m['id'], m['flags'], m['q']) == (7, 0x8400, [(OURS, 255, 0x8001)])   # QU bit: still legacy
    assert m['an'] == [(OURS, 1, 1, 10, IPB)]


@test
def compression_pointers(t):
    q1 = question(wire('_http._tcp.local'), 12)             # "\5local" of it is at offset 23
    pkt = header(qd=2) + q1 + b'\x09cctv-1a2b' + struct.pack('!HHH', 0xC000 | 23, 1, 1)
    assert one(t.exchange(pkt), 'group')['an'] == [A_GROUP]
    q1 = question(qtype=28)                                 # our name, AAAA: not answered
    one(t.exchange(header(qd=2) + q1 + struct.pack('!HHH', 0xC00C, 1, 1)), 'group')
    pkt = header(qd=3) + q1 + struct.pack('!HHH', 0xC00C, 28, 1) + struct.pack('!HHH', 0xC000 | (12 + len(q1)), 1, 1)
    one(t.exchange(pkt), 'group')                           # pointer -> pointer -> name
    q1 = question(wire('_x._udp.LOCAL'), 12)                # "\5LOCAL" at offset 20
    pkt = header(qid=3, qd=2) + q1 + b'\x09CCTV-1a2b' + struct.pack('!HHH', 0xC000 | 20, 1, 1)
    m = one(t.exchange(pkt, 'legacy'), 'legacy')            # legacy echo: expanded, case kept
    assert m['id'] == 3 and m['q'] == [(b'\x09CCTV-1a2b\x05LOCAL\x00', 1, 1)]


@test
def jump_limit(t):
    one(t.exchange(chain(16)), 'group')                     # the last name is 16 jumps deep
    assert silent(t.exchange(chain(17, all_a=True)))         # 17: the whole datagram is dropped


@test
def multiple_questions(t):
    m = one(t.exchange(query(question(wire('other.local')), question(), question(qtype=255))), 'group')
    assert m['an'] == [A_GROUP]                             # one record for both matching questions
    one(t.exchange(query(question(qclass=0x8001), question(qtype=255))), 'group')    # QU + QM: multicast
    one(t.exchange(query(question(wire('other.local')), question(qclass=0x8001))), 'mdns')  # only ours count
    pkt = query(*([question(wire('host%d.local' % i)) for i in range(40)] + [question()]))
    one(t.exchange(pkt), 'group')


@test
def other_names_and_types_ignored(t):
    for name in ('cctv-1a2c.local', 'cctv-1a2b.lan', 'cctv-1a2b', 'cctv-1a2b.local.local', 'xcctv-1a2b.local',
                 'cctv-1a2.local', 'local', '', 'www.cctv-1a2b.local', 'cctv-1a2b.locals', 'cctv-1a2b-.local'):
        assert silent(t.exchange(query(question(wire(name))))), name
    for qtype, qclass in ((28, 1), (12, 1), (16, 1), (33, 1), (47, 1), (0, 1), (1, 3), (1, 255), (1, 0x8003),
                          (255, 4), (1, 0)):
        assert silent(t.exchange(query(question(qtype=qtype, qclass=qclass)))), (qtype, qclass)
    assert silent(t.exchange(query(question(qtype=28), qid=5), 'legacy'))
    assert silent(t.exchange(query(question(wire('other.local')), qid=6), 'legacy'))


@test
def known_answer_suppression(t):
    def ka(*answers, src='mdns', **kw):
        return t.exchange(query(question(**kw), answers=answers), src)
    assert silent(ka(rr(ttl=120)))
    assert silent(ka(rr(ttl=60)))                           # half our TTL still counts
    assert silent(ka(rr(ttl=4500)))
    assert silent(ka(rr(rclass=0x8001)))                    # the cache-flush bit does not matter
    assert silent(ka(rr(name=wire('CCTV-1A2B.local'))))
    assert silent(ka(rr(wire('other.local')), rr()))        # ours second
    assert silent(ka(rr(), src='legacy'))
    assert silent(ka(rr(), qclass=0x8001))                  # QU too
    pkt = header(qd=1, an=1) + question() + struct.pack('!HHHIH', 0xC00C, 1, 1, 120, 4) + IPB
    assert silent(t.exchange(pkt))                          # compressed known answer
    for a in (rr(ttl=59), rr(ttl=0), rr(ttl=0x80000000), rr(ttl=0xFFFFFFFF), rr(rdata=socket.inet_aton('192.168.4.2')),
              rr(wire('other.local')), rr(rtype=28), rr(rclass=3), rr(rdata=IPB + b'\0')):
        one(ka(a), 'group')


@test
def malformed_ignored(t):
    q = question()
    long255 = wire('.'.join(['a' * 63] * 3 + ['b' * 61]))
    long256 = wire('.'.join(['a' * 63] * 3 + ['b' * 62]))
    assert (len(long255), len(long256)) == (255, 256)
    cases = [
        ('empty', b''),
        ('11 bytes', header(qd=1)[:11]),
        ('header only', header(qd=1)),
        ('pointer to itself', header(qd=1) + b'\xc0\x0c' + q[-4:]),
        ('pointer loop', header(qd=1) + b'\x01a\xc0\x0c' + q[-4:]),
        ('forward pointer', header(qd=1, an=1) + b'\xc0\x12' + q[-4:] + rr()),
        ('pointer into the header', header(qd=1) + b'\xc0\x05' + q[-4:]),
        ('pointer into a label', header(qd=1) + b'\x09cctv-1a2b\xc0\x0d' + q[-4:]),
        ('truncated pointer', header(qd=1) + b'\x09cctv-1a2b\xc0'),
        ('truncated label', header(qd=1) + OURS[:8]),
        ('no root byte', header(qd=1) + OURS[:-1]),
        ('no type/class', header(qd=1) + OURS),
        ('half type/class', header(qd=1) + OURS + b'\x00\x01'),
        ('QDCOUNT too big', header(qd=2) + q),
        ('label type 0x40', header(qd=1) + b'\x40' + b'a' * 64 + OURS + q[-4:]),
        ('label type 0x80', header(qd=1) + b'\x80' + OURS + q[-4:]),
        ('label past the end', header(qd=1) + b'\x3fabc'),
        ('name over 255 bytes', header(qd=2) + question(long256) + q),
        ('ANCOUNT too big', header(qd=1, an=1) + q),
        ('answer cut short', header(qd=1, an=1) + q + OURS + struct.pack('!HHI', 1, 1, 120)),
        ('rdlength past the end', header(qd=1, an=1) + q + OURS + struct.pack('!HHIH', 1, 1, 120, 40) + IPB),
        ('bad answer name', header(qd=1, an=1) + q + b'\xc0\xff' + struct.pack('!HHIH', 1, 1, 120, 4) + IPB),
        ('a response', query(q, flags=0x8000)),
        ('a response with AA', query(q, flags=0x8400)),
        ('opcode 1', query(q, flags=0x0800)),
        ('opcode 15', query(q, flags=0x7800)),
        ('rcode 3', query(q, flags=0x0003)),
        ('1501 bytes', query(q) + bytes(1501 - len(query(q)))),
        ('64 KB', query(q) + bytes(65000)),
    ]
    for what, pkt in cases:
        for src in ('mdns', 'legacy'):
            assert silent(t.exchange(pkt, src)), what + ' from ' + src
    one(t.exchange(query(q) + bytes(1500 - len(query(q)))), 'group')   # 1500 bytes: still read
    one(t.exchange(header(qd=2) + question(long255) + q), 'group')    # a 255-byte name before ours
    one(t.exchange(query(q) + b'trailing garbage'), 'group')


@test
def announce(t):
    for _ in range(2):                                      # the caller sends it twice, 1 s apart
        assert t.h.cmd('announce') == 'OK'
        m = one(t.collect(), 'group')
        assert (m['id'], m['flags'], m['q'], m['ns'], m['ar']) == (0, 0x8400, [], 0, 0) and m['an'] == [A_GROUP]


@test
def address_change(t):
    new = socket.inet_aton('10.1.2.3')
    assert t.h.cmd('ip 10.1.2.3') == 'OK'
    assert one(t.exchange(query(question())), 'group')['an'] == [(OURS, 1, 0x8001, 120, new)]
    assert t.h.cmd('announce') == 'OK' and one(t.collect(), 'group')['an'][0][4] == new
    one(t.exchange(query(question(), answers=[rr()])), 'group')       # the old address does not suppress
    assert silent(t.exchange(query(question(), answers=[rr(rdata=new)])))
    assert t.h.cmd('ip 0.0.0.0') == 'OK'                    # no address: silent, no announcement
    assert silent(t.exchange(query(question())))
    assert t.h.cmd('announce') == 'OK' and silent(t.collect())


@test
def hostname_change(t):
    assert t.h.cmd('host kitchen-cam') == 'OK'
    name = wire('kitchen-cam.local')
    assert one(t.exchange(query(question(name))), 'group')['an'][0][0] == name
    assert silent(t.exchange(query(question())))
    assert t.h.cmd('host cctv-1a2b.local') == 'OK'          # a ".local" suffix is accepted
    assert one(t.exchange(query(question())), 'group')['an'] == [A_GROUP]
    assert t.h.cmd('host Cam.Two') == 'OK'                  # several labels; answers keep its case
    assert one(t.exchange(query(question(wire('cam.two.local')))), 'group')['an'][0][0] == wire('Cam.Two.local')


@test
def unusable_hostnames(t):
    for c in ('host', 'nohost', 'host a..b', 'host .a', 'host a.', 'host .local', 'host ' + 'x' * 64,
              'host ' + LONG248):
        assert t.h.cmd(c) == 'OK'
        for i in range(3):
            t.send(query(question()))
            t.send(query(question(), qid=i), 'legacy')
        assert t.h.cmd('once') == 'drained', c              # read and dropped all the same
        assert silent(t.collect()), c
        assert t.h.cmd('announce') == 'OK' and silent(t.collect()), c
    assert t.h.cmd('host ' + LONG247) == 'OK'
    name = wire(LONG247 + '.local')
    r = t.exchange(query(question(name), qid=9), 'legacy')
    assert one(r, 'legacy')['an'][0][4] == IPB and len(r['legacy'][0]) == 12 + 255 + 4 + 2 + 14
    r = t.exchange(query(question(name)))
    assert one(r, 'group')['an'][0][0] == name and len(r['group'][0]) == 12 + 255 + 14


@test
def drain_and_group_limit(t):
    for i in range(64):
        t.send(query(question(), qid=1000 + i), 'legacy')
    assert t.h.cmd('once') == 'drained'                     # one call empties the queue
    assert sorted(parse(m)['id'] for m in t.collect()['legacy']) == list(range(1000, 1064))
    for i in range(5):
        t.send(query(question(), qid=i))
    for i in range(3):
        t.send(query(question(qclass=0x8001), qid=100 + i))
    assert t.h.cmd('once') == 'drained'
    r = t.collect()
    assert len(r['group']) == 1                             # one multicast answer per call
    assert sorted(parse(m)['id'] for m in r['mdns']) == [100, 101, 102]


@test
def batch_limit(t):
    size = int(t.h.cmd('rcvbuf 1048576'))
    assert size >= 300 * 1024, size
    for i in range(300):
        t.send(query(question(), qid=i), 'legacy')
    assert t.h.cmd('once') == 'pending'                     # 256 per call, the rest stays queued
    first = t.collect()['legacy']
    assert t.h.cmd('once') == 'drained'
    second = t.collect()['legacy']
    assert (len(first), len(second)) == (256, 44), (len(first), len(second))


@test
def live_poll_loop(t):
    assert t.h.cmd('resume') == 'OK'
    try:
        for i in range(20):
            t.send(query(question(), qid=2000 + i), 'legacy')
        t.send(query(question()))
        got, group, deadline = set(), 0, time.monotonic() + 5
        while (len(got) < 20 or not group) and time.monotonic() < deadline:
            select.select([t.legacy, t.h.group], [], [], 0.05)
            got |= {parse(d)['id'] for d, _ in pending(t.legacy)}
            group += len(pending(t.h.group))
        assert got == set(range(2000, 2020)) and group == 1, (len(got), group)
    finally:
        assert t.h.cmd('pause') == 'OK'


@test
def bad_fd_is_harmless(t):
    assert t.h.cmd('badfd') == 'OK'
    one(t.exchange(query(question())), 'group')


# ===================================================================== fuzz
INTERESTING = (0, 1, 4, 5, 9, 12, 28, 63, 64, 127, 128, 0xC0, 0xCC, 0xFF)


def fuzz_corpus():
    up = wire('CCTV-1A2B.LOCAL')
    return [
        query(question()),
        query(question(up, 255, 0x8001), qid=7),
        query(question(), qid=0xBEEF, flags=0x0100),
        header(qd=2) + question(wire('_http._tcp.local'), 12) + b'\x09cctv-1a2b' + struct.pack('!HHH', 0xC017, 1, 1),
        header(qd=2) + question(qtype=28) + struct.pack('!HHH', 0xC00C, 1, 1),
        query(question(), answers=[rr()]),
        query(question(), answers=[rr(ttl=30, rclass=0x8001)]),
        header(qd=1, an=1) + question() + struct.pack('!HHHIH', 0xC00C, 1, 1, 120, 4) + IPB,
        query(question(), answers=[rr(wire('other.local')), rr(rdata=socket.inet_aton('192.168.4.2'))]),
        query(question(wire('other.local')), question(qclass=0x8001), question(up, 255)),
        chain(16),
        query(question()) + bytes(20),
    ]


def mutate(rng, pkt):
    b = bytearray(pkt)
    for _ in range(rng.randint(1, 6)):
        i, op = (rng.randrange(len(b)) if b else 0), rng.randrange(9)
        if op == 0 and b:
            b[i] ^= 1 << rng.randrange(8)
        elif op == 1 and b:
            b[i] = rng.choice(INTERESTING)
        elif op == 2 and b:
            b[i] = rng.randrange(256)
        elif op == 3:
            b[i:i] = rng.randbytes(rng.randint(1, 8))
        elif op == 4:
            del b[i:i + rng.randint(1, 16)]
        elif op == 5:
            del b[rng.randrange(len(b) + 1):]
        elif op == 6 and len(b) >= 12:                      # a section count
            j = 4 + 2 * rng.randrange(4)
            b[j:j + 2] = struct.pack('!H', rng.randrange(4) if rng.random() < 0.5 else rng.randrange(65536))
        elif op == 7 and len(b) >= 2:                       # a compression pointer anywhere
            j = rng.randrange(len(b) - 1)
            b[j:j + 2] = struct.pack('!H', 0xC000 | rng.randrange(len(b) + 4))
        elif op == 8 and b:                                 # duplicate a slice
            b[i:i] = b[i:i + rng.randint(1, 32)]
    return bytes(b)


def structured(rng):
    """a plausible query: known names, pointers to earlier names, random labels, answers"""
    names = (OURS, wire('CCTV-1A2B.local'), wire('other.local'), wire('_http._tcp.local'), b'\x09cctv-1a2b\x00',
             wire('local'))
    qd, an = rng.randrange(6), rng.randrange(4)
    flags = 0 if rng.random() < 0.6 else (0x0100 if rng.random() < 0.5 else rng.randrange(65536))
    b, starts = bytearray(header(rng.randrange(65536), flags, qd, an)), []
    for i in range(qd + an):
        at, pick = len(b), rng.randrange(10)
        if pick < 5:
            b += rng.choice(names)
        elif pick < 7 and starts:
            b += struct.pack('!H', 0xC000 | rng.choice(starts))
        elif pick < 8 and starts:
            b += b'\x09cctv-1a2b' + struct.pack('!H', 0xC000 | (rng.choice(starts) + rng.randrange(8)))
        else:
            for _ in range(rng.randrange(4)):
                n = 1 + rng.randrange(12 if rng.random() < 0.9 else 70)
                b += bytes([n]) + bytes(rng.randrange(97, 123) for _ in range(n))
            b += b'\0'
        starts.append(at)
        t = rng.choice((1, 1, 255, 28, 12, 16, 33, 47)) if rng.random() < 0.9 else rng.randrange(65536)
        c = rng.choice((1, 1, 0x8001, 3, 255)) if rng.random() < 0.9 else rng.randrange(65536)
        b += struct.pack('!HH', t, c)
        if i >= qd:
            ttl = rng.choice((0, 59, 60, 120, 4500, 0x80000000)) if rng.random() < 0.8 else rng.randrange(1 << 32)
            rdata = rng.choice((IPB, IPB, socket.inet_aton('192.168.4.2'), rng.randbytes(rng.randrange(20))))
            rdlen = len(rdata) if rng.random() < 0.95 else rng.randrange(65536)
            b += struct.pack('!IH', ttl, rdlen) + rdata
    if rng.random() < 0.1:
        b += rng.randbytes(rng.randrange(40))
    return bytes(b)


def fuzz_packet(rng, corpus):
    k = rng.randrange(10)
    if k < 2:                                               # random bytes, header often sane
        b = bytearray(rng.randbytes(rng.randrange(80) if rng.random() < 0.8 else rng.randrange(1600)))
        if len(b) >= 12 and rng.random() < 0.5:
            b[2:8] = struct.pack('!HHH', 0, rng.randint(1, 3), rng.randrange(2))
        pkt = bytes(b)
    elif k < 5:
        pkt = mutate(rng, rng.choice(corpus))
    elif k < 8:
        pkt = structured(rng)
    else:
        pkt = mutate(rng, structured(rng))
    if rng.random() < 0.01:                                 # around the 1500-byte limit
        pkt = pkt.ljust(rng.randint(1495, 1505), b'\0')
    return pkt


def fuzz(exe, count, seed):
    rng, t = random.Random(seed), TestMode(exe)
    corpus, stats, bad = fuzz_corpus(), {'silent': 0, 'legacy': 0, 'mdns': 0, 'group': 0}, []
    started = time.monotonic()
    for i in range(count):
        pkt = fuzz_packet(rng, corpus)
        src = 'legacy' if rng.random() < 0.5 else 'mdns'
        exp = model(pkt, src == 'legacy')
        r = t.exchange(pkt, src)
        if exp is None:
            where, ok = 'silent', silent(r)
        else:
            where = 'group' if exp[1] else src
            ok = r[where] == [exp[0]] and sum(len(v) for v in r.values()) == 1
        stats[where] += 1
        if not ok and len(bad) < 5:
            bad.append('#%d from %s: expected %s %s, got %s; query %s' % (
                i, src, where, exp[0].hex() if exp else '', {k: [d.hex() for d in v] for k, v in r.items()},
                pkt.hex()))
    rc, err = t.finish()
    print('  %d datagrams in %.1f s, seed %d: %s' % (count, time.monotonic() - started, seed, stats))
    assert not bad, 'differs from the model:\n  ' + '\n  '.join(bad)
    assert min(stats.values()) >= count // 400, 'fuzz did not reach every outcome: %s' % stats
    sanitizer_clean(rc, err, ('test mode',))


# =========================================== normal mode (network namespace)
IP_RECVTTL = getattr(socket, 'IP_RECVTTL', 12)              # Linux values; Python lacks the first
IP_TTL = getattr(socket, 'IP_TTL', 2)


def mcast_socket(port, if_ip, groups=(), bind_ip='0.0.0.0'):
    """a socket bound to port, sending via if_ip with loopback on, member of groups' interfaces"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.IPPROTO_IP, IP_RECVTTL, 1)
    s.bind((bind_ip, port))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(if_ip))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
    for g in groups:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton('224.0.0.251') + socket.inet_aton(g))
    return s


def wait_for(sock, want, timeout):
    """datagrams for which want(data) holds, until one arrives or timeout: [(data, addr, ip_ttl)]"""
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([sock], [], [], left)[0]:
            return []
        data, anc, _, addr = sock.recvmsg(65536, socket.CMSG_SPACE(4))
        if want(data):
            ttl = [int.from_bytes(d[:4], sys.byteorder) for lvl, typ, d in anc
                   if lvl == socket.IPPROTO_IP and typ == IP_TTL]
            return [(data, addr, ttl[0] if ttl else None)]


def is_answer(data):
    return len(data) >= 12 and data[2] & 0x80


def netns_tests(exe):
    for c in ('ip link set lo up', 'ip link add d0 type dummy', 'ip link set d0 multicast on up',
              'ip addr add 10.99.0.1/24 dev d0', 'ip link add d1 type dummy', 'ip link set d1 multicast on up',
              'ip addr add 10.98.0.1/24 dev d1'):
        subprocess.run(c.split(), check=True)
    h = Harness(exe, ip='10.99.0.1', ifname='d0', port=5353)
    results = []

    def check(name, fn):
        try:
            fn()
            results.append(True)
            print('PASS netns_' + name)
        except Exception:
            results.append(False)
            print('FAIL netns_' + name)
            traceback.print_exc(file=sys.stdout)

    q = mcast_socket(5353, '10.99.0.1', ('10.99.0.1', '10.98.0.1'))   # an mDNS querier, member on d0 and d1
    e0 = mcast_socket(0, '10.99.0.1')                                   # legacy resolvers on d0 / d1
    e1 = mcast_socket(0, '10.98.0.1')
    grp = ('224.0.0.251', 5353)
    ip0 = socket.inet_aton('10.99.0.1')

    def socket_options():
        opts = dict(kv.split('=', 1) for kv in h.cmd('sockopts').split())
        assert opts == {'reuseaddr': '1', 'reuseport': '1', 'ttl': '255', 'mttl': '255', 'mloop': '0', 'mall': '0',
                        'dev': 'd0', 'mif': '0.0.0.0', 'addr': '0.0.0.0:5353', 'nonblock': '1', 'cloexec': '1'}, opts

    def legacy_via_group():
        e0.sendto(query(question(), qid=0x4321), grp)
        got = wait_for(e0, is_answer, 2)
        assert got, 'no answer'
        data, addr, ttl = got[0]
        m = parse(data)
        assert addr == ('10.99.0.1', 5353) and ttl == 255, (addr, ttl)
        assert m['id'] == 0x4321 and m['an'] == [(OURS, 1, 1, 10, ip0)]

    def qu_unicast():
        # the reply to 10.99.0.1:5353 is routed with the module's device (d0), so among
        # wildcard sockets on 5353 the module's own (bound to d0) would win the lookup on
        # this one host; a querier bound to the exact address is found first
        qx = mcast_socket(5353, '10.99.0.1', bind_ip='10.99.0.1')
        try:
            qx.sendto(query(question(qclass=0x8001), qid=0x55), grp)
            got = wait_for(qx, is_answer, 2)
        finally:
            qx.close()
        assert got, 'no answer'
        data, addr, ttl = got[0]
        m = parse(data)
        assert addr == ('10.99.0.1', 5353) and ttl == 255 and m['id'] == 0x55, (addr, ttl, m['id'])
        assert m['an'] == [(OURS, 1, 0x8001, 120, ip0)]

    def multicast_answer():
        assert h.cmd('loop 1') == 'OK'          # only so that this host sees the group answer
        q.sendto(query(question()), grp)
        got = wait_for(q, is_answer, 2)
        assert got, 'no group answer'
        data, addr, ttl = got[0]
        m = parse(data)
        assert addr == ('10.99.0.1', 5353) and ttl == 255 and m['id'] == 0, (addr, ttl)
        assert m['an'] == [(OURS, 1, 0x8001, 120, ip0)]
        assert not wait_for(q, is_answer, 0.3), 'more than one answer'

    def other_interface_ignored():
        e1.sendto(query(question(), qid=0x6666), grp)  # arrives on d1: the module is bound to d0
        assert wait_for(q, lambda d: d[:2] == b'\x66\x66' and not is_answer(d), 2), 'query not delivered on d1'
        assert not wait_for(e1, is_answer, 0.5), 'answered a query from another interface'

    def address_change():
        subprocess.run('ip addr del 10.99.0.1/24 dev d0'.split(), check=True)
        subprocess.run('ip addr add 10.99.0.2/24 dev d0'.split(), check=True)
        ip1 = socket.inet_aton('10.99.0.2')
        assert h.cmd('ip 10.99.0.2') == 'OK' and h.cmd('announce') == 'OK'
        got = wait_for(q, is_answer, 2)         # same socket: membership and sends follow the interface
        assert got and got[0][1] == ('10.99.0.2', 5353), got
        assert parse(got[0][0])['an'] == [(OURS, 1, 0x8001, 120, ip1)]
        for s in (q, e0):
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, ip1)
        e0.sendto(query(question(), qid=0x77), grp)
        got = wait_for(e0, is_answer, 2)
        assert got and parse(got[0][0])['an'] == [(OURS, 1, 1, 10, ip1)], got

    for name, fn in (('socket_options', socket_options), ('legacy_via_group', legacy_via_group),
                     ('qu_unicast', qu_unicast), ('multicast_answer', multicast_answer),
                     ('other_interface_ignored', other_interface_ignored), ('address_change', address_change)):
        check(name, fn)
    rc, err = h.finish()
    check('sanitizers', lambda: sanitizer_clean(rc, err, ('listening on d0', 'announcing')))
    for s in (q, e0, e1):
        s.close()
    return results


QEMU = ('qemu-arm-static', '-L', '/usr/arm-linux-gnueabihf')


def degraded_tests(exe, dev, addr, fail=(), prefix=(), extra_env=None, label='netns_degraded'):
    """Regression: mdns_open() when IP_MULTICAST_IF fails. qemu-user does not implement it
    (ENOPROTOOPT), and mdns_open() used to give up then, so onvifd had no mDNS at all under
    qemu (the mDNS check of tests/integration). The option is redundant: queries arrive
    through the group membership, legacy and QU answers are unicast, and group answers
    leave by the bound device. fail: options the harness's wrapped setsockopt() makes fail
    (none under qemu, where the failure is real). Only inside `unshare -rn`."""
    for c in ('ip link set lo up', 'ip link add %s type dummy' % dev, 'ip link set %s multicast on up' % dev,
              'ip addr add %s/24 dev %s' % (addr, dev)):
        subprocess.run(c.split(), check=True)
    env = dict(os.environ, **(extra_env or {}))
    if fail:
        env['MDNS_HARNESS_FAIL'] = ','.join(fail)
    me, grp, results = socket.inet_aton(addr), ('224.0.0.251', 5353), []
    tag = '%s_%s' % (label, '_'.join(fail).lower() or 'real')

    def check(name, fn):
        try:
            fn()
            results.append(True)
            print('PASS %s_%s' % (tag, name))
        except Exception:
            results.append(False)
            print('FAIL %s_%s' % (tag, name))
            traceback.print_exc(file=sys.stdout)

    try:
        h = Harness(exe, ip=addr, ifname=dev, port=5353, prefix=prefix, env=env)
    except RuntimeError as ex:                              # mdns_open() returned -1
        why = str(ex)
        check('opens', lambda: assert_(False, why))
        return results
    check('opens', lambda: None)
    e = mcast_socket(0, addr)                               # a legacy resolver on dev

    def legacy(dst, qid):
        e.sendto(query(question(), qid=qid), dst)
        got = wait_for(e, is_answer, 3)
        assert got, 'no answer to a legacy query sent to %s' % (dst,)
        data, src, ttl = got[0]
        m = parse(data)
        assert src == (addr, 5353) and m['id'] == qid and m['an'] == [(OURS, 1, 1, 10, me)], (src, m)

    def group_answer():
        member = mcast_socket(5353, addr, (addr,))         # a querier on 5353, member on dev only
        try:
            assert h.cmd('loop 1') == 'OK'
            member.sendto(query(question()), grp)
            got = wait_for(member, is_answer, 3)
        finally:
            member.close()
        assert got, 'no group answer: it did not leave by %s' % dev
        data, src, ttl = got[0]
        m = parse(data)
        assert src == (addr, 5353) and ttl == 255 and m['id'] == 0, (src, ttl, m['id'])
        assert m['an'] == [(OURS, 1, 0x8001, 120, me)], m['an']

    check('legacy_unicast_direct', lambda: legacy((addr, 5353), 0x2468))   # as tests/integration
    check('legacy_unicast_via_group', lambda: legacy(grp, 0x1357))
    if 'SO_BINDTODEVICE' not in fail:                       # else: by the routing table (none here)
        check('group_answer_leaves_by_the_bound_device', group_answer)
    e.close()
    rc, err = h.finish()
    if 'IP_MULTICAST_IF' in fail or 'IP_MULTICAST_IF' in err:
        how = 'routing table' if 'SO_BINDTODEVICE' in fail else 'bound device'
        check('failure_logged', lambda: assert_(
            'LOG: mdns: IP_MULTICAST_IF %s: ' % dev in err and 'group answers leave by the ' + how in err, err))
    else:
        print('note: %s: IP_MULTICAST_IF did not fail here, so its failure path was not exercised' % tag)
    check('sanitizers', lambda: sanitizer_clean(rc, err, ('listening on ' + dev, 'IP_MULTICAST_IF', 'SO_BINDTODEVICE')))
    return results


def assert_(cond, info=''):
    assert cond, str(info)[-3000:]


# ===================================================================== main
def main():
    if len(sys.argv) >= 3 and sys.argv[1] == '--netns':
        results = netns_tests(sys.argv[2])
        results += degraded_tests(sys.argv[2], 'd2', '10.97.0.1', fail=('IP_MULTICAST_IF',))
        results += degraded_tests(sys.argv[2], 'd3', '10.96.0.1', fail=('IP_MULTICAST_IF', 'SO_BINDTODEVICE'))
        print('mdns_min normal mode: %d passed, %d failed' % (results.count(True), results.count(False)))
        return 0 if all(results) else 1
    if len(sys.argv) >= 3 and sys.argv[1] == '--netns-qemu':  # an armhf harness, IP_MULTICAST_IF really fails
        results = degraded_tests(sys.argv[2], 'd2', '10.97.0.1', prefix=QEMU, label='qemu',
                                 extra_env={'ASAN_OPTIONS': 'detect_leaks=0:strict_string_checks=1'})
        print('mdns_min under qemu-arm: %d passed, %d failed' % (results.count(True), results.count(False)))
        return 0 if all(results) else 1
    exe = sys.argv[1]
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 24000
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else random.randrange(1 << 31)
    if not loopback_is_synchronous():
        print('loopback UDP is asynchronous here (WSL mirrored networking?): run inside '
              '`unshare -rn sh -c "ip link set lo up && python3 test_mdns.py ..."` (run.sh does)')
        return 2
    passed = failed = 0
    t = TestMode(exe)
    for fn in TESTS:
        try:
            fn(t)
            t.reset()
            passed += 1
            print('PASS ' + fn.__name__)
        except Exception:
            failed += 1
            print('FAIL ' + fn.__name__)
            traceback.print_exc(file=sys.stdout)
            try:
                t.reset()
            except Exception:
                print('harness lost (rc=%s):\n%s' % (t.h.p.poll(), t.h.stderr()[-3000:]))
                break
    for name, fn in (('sanitizers_and_logging', lambda: sanitizer_clean(
            *t.finish(), ('test mode', 'announcing', 'unusable hostname'))),
                     ('udp_fuzz', lambda: fuzz(exe, count, seed))):
        try:
            fn()
            passed += 1
            print('PASS ' + name)
        except Exception:
            failed += 1
            print('FAIL ' + name)
            traceback.print_exc(file=sys.stdout)
    print('mdns_min test mode: %d passed, %d failed' % (passed, failed))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
