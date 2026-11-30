#!/usr/bin/env python3
"""End-to-end tests for dhcpd_min: a DHCP client crafted with struct talks UDP to the
sanitizer-built harness (dhcpd_min in test_mode, replies come back to the sender) and
drives its clock through the control socket.

Usage: test_dhcpd_min.py <harness> [fuzz_packets]     env FUZZ_SEED overrides the seed
"""
import json
import os
import random
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import traceback

HARNESS = sys.argv[1]
FUZZ_PACKETS = int(sys.argv[2]) if len(sys.argv) > 2 else 25000
SERVER = socket.inet_aton('192.168.4.1')
MASK = socket.inet_aton('255.255.255.0')
URL = b'http://192.168.4.1/setup'
DOMAIN = b'cam.setup'
LEASE = 3600
MAGIC = b'\x63\x82\x53\x63'
ZERO = bytes(4)
DISCOVER, OFFER, REQUEST, DECLINE, ACK, NAK, RELEASE, INFORM = range(1, 9)
# WSL2 (mirrored networking) routes UDP for 127.0.0.1 through a 1500-MTU path that loses
# fragmented datagrams, so everything sent here stays within one unfragmented packet
MAX_DGRAM = 1472


def ip(s):
    return socket.inet_aton(s)


def pool_ip(i):                          # 192.168.4.2 + i
    return ip('192.168.4.%d' % (2 + i))


def mac(n):
    return bytes([0x02, 0x00, 0x5e, 0x00, (n >> 8) & 255, n & 255])


def mac_txt(m):
    return ':'.join('%02x' % b for b in m)


def packet(mtype, chaddr, xid=0x12345678, ciaddr=ZERO, opts=(), op=1, htype=1, hlen=6,
           giaddr=ZERO, flags=0x8000, cookie=MAGIC, end=True):
    p = struct.pack('!BBBBIHH4s4s4s4s16s64s128s', op, htype, hlen, 0, xid, 0, flags, ciaddr,
                    ZERO, ZERO, giaddr, chaddr, b'', b'') + cookie
    if mtype is not None:
        p += bytes([53, 1, mtype])
    for code, val in opts:
        p += bytes([code, len(val)]) + val
    return p + (b'\xff' if end else b'')


class Reply:
    """strict parse of a server reply: raises AssertionError on anything malformed"""

    def __init__(self, b):
        assert 300 <= len(b) <= 548, 'reply length %d' % len(b)
        (op, htype, hlen, hops, self.xid, _secs, self.flags, self.ciaddr, self.yiaddr,
         siaddr, giaddr, self.chaddr) = struct.unpack('!BBBBIHH4s4s4s4s16s', b[:44])
        assert (op, htype, hlen, hops) == (2, 1, 6, 0), 'bad header'
        assert siaddr == ZERO and giaddr == ZERO and not any(b[44:236]), 'siaddr/giaddr/sname/file'
        assert b[236:240] == MAGIC, 'bad cookie'
        self.opts, self.order, i = {}, [], 240
        while True:
            assert i < len(b), 'no end option'
            code = b[i]
            i += 1
            if code == 255:
                break
            assert code != 0 and i < len(b), 'pad or truncated option'
            n = b[i]
            i += 1
            assert i + n <= len(b), 'option past the end'
            assert code not in self.opts, 'duplicate option %d' % code
            self.opts[code] = b[i:i + n]
            self.order.append(code)
            i += n
        assert not any(b[i:]), 'non-zero padding'
        assert self.order[:2] == [53, 54] and len(self.opts[53]) == 1, self.order
        assert self.opts[54] == SERVER, 'server id'
        if 1 in self.opts and 3 in self.opts:                 # RFC 2132 3.3
            assert self.order.index(1) < self.order.index(3), 'router before subnet mask'
        self.type = self.opts[53][0]

    def u32(self, code):
        return struct.unpack('!I', self.opts[code])[0]


class Harness:
    def __init__(self, *args):
        self.err = tempfile.TemporaryFile()
        self.proc = subprocess.Popen([HARNESS, *args], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=self.err)
        line = self.proc.stdout.readline().decode().split()
        if line[:1] != ['READY']:
            self.proc.wait(timeout=20)
            raise AssertionError('harness did not start (exit %s): %s'
                                 % (self.proc.returncode, self.log()))
        self.port, ctl = int(line[1]), int(line[2])
        self.ctl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.ctl.connect(('127.0.0.1', ctl))
        self.ctl.settimeout(20)
        self.cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.cli.bind(('127.0.0.1', 0))

    def __enter__(self):
        return self

    def __exit__(self, et, ev, tb):
        if et is None:
            self.stop()
        else:
            self.proc.kill()
            self.proc.wait()
            log = self.log()
            if 'Sanitizer' in log or 'runtime error' in log:
                print(log)

    def cmd(self, s):
        self.ctl.send(s.encode())
        return self.ctl.recv(65536).decode()

    def at(self, ms):
        assert self.cmd('t %d' % ms) == 'ok'

    def leases(self):
        return json.loads(self.cmd('leases'))

    def log(self):
        self.err.seek(0)
        return self.err.read().decode(errors='replace')

    def send(self, pkt):
        self.cli.sendto(pkt, ('127.0.0.1', self.port))

    def replies(self, grace=0.0):
        out = []
        while select.select([self.cli], [], [], grace if not out else 0)[0]:
            out.append(self.cli.recv(65536))
        return out

    def ask(self, pkt, wait=0.15):
        """one request -> parsed reply, or None if the server stayed silent. Loopback
        delivery is not synchronous everywhere (WSL2: up to ms), so silence is only
        concluded after `wait` seconds; a late reply still fails the next ask()."""
        assert not self.replies(), 'stray reply'
        self.send(pkt)
        assert self.cmd('sync') == 'ok'       # the harness has handled its queue
        got = self.replies(grace=wait)
        assert len(got) <= 1, '%d replies' % len(got)
        return Reply(got[0]) if got else None

    def stop(self):
        assert self.cmd('quit') == 'bye'
        rc = self.proc.wait(timeout=30)
        self.ctl.close()
        self.cli.close()
        log = self.log()
        assert rc == 0, 'harness exit %s\n%s' % (rc, log)
        assert 'Sanitizer' not in log and 'runtime error' not in log, log


def lease_reply(r, typ, chaddr, xid, yiaddr):
    assert r is not None, 'no reply'
    assert r.type == typ, 'type %d' % r.type
    assert r.xid == xid and r.chaddr == chaddr.ljust(16, b'\0'), 'xid/chaddr'
    assert r.yiaddr == yiaddr, 'yiaddr %s' % socket.inet_ntoa(r.yiaddr)
    assert r.u32(51) == LEASE and r.u32(58) == LEASE // 2 and r.u32(59) == LEASE * 7 // 8
    assert r.opts[1] == MASK and r.opts[3] == SERVER and r.opts[6] == SERVER
    assert r.opts[15] == DOMAIN and r.opts[114] == URL


def dora(h, chaddr, expect, xid=0x2000):
    r = h.ask(packet(DISCOVER, chaddr, xid=xid))
    assert r and r.type == OFFER and r.yiaddr == expect, 'offer'
    r = h.ask(packet(REQUEST, chaddr, xid=xid + 1, opts=[(54, SERVER), (50, expect)]))
    assert r and r.type == ACK and r.yiaddr == expect, 'ack'


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


@test
def full_exchange_and_options():
    with Harness() as h:
        a = mac(1)
        prl = bytes([1, 3, 6, 15, 114, 51, 58, 59, 28, 33, 121])
        r = h.ask(packet(DISCOVER, a, xid=0x1001, opts=[(55, prl), (12, b'phone'),
                                                         (61, b'\x01' + a), (57, b'\x05\xdc')]))
        lease_reply(r, OFFER, a, 0x1001, pool_ip(0))
        assert r.ciaddr == ZERO and r.flags == 0x8000
        assert r.order[2:] == [1, 3, 6, 15, 114, 51, 58, 59], r.order   # option 55 order
        r = h.ask(packet(REQUEST, a, xid=0x1002, opts=[(54, SERVER), (50, pool_ip(0)), (55, prl)]))
        lease_reply(r, ACK, a, 0x1002, pool_ip(0))
        assert h.leases() == [{'mac': '02:00:5e:00:00:01', 'ip': '192.168.4.2', 'expires_s': 3600}]
        h.at(100000)
        assert h.leases()[0]['expires_s'] == 3500
        assert h.log().count('leased to 02:00:5e:00:00:01') == 1


@test
def option_order_and_optional_options():
    with Harness() as h:
        r = h.ask(packet(DISCOVER, mac(1), opts=[(55, bytes([6, 114, 3]))]))
        assert r.order == [53, 54, 6, 114, 1, 3, 51, 58, 59, 15], r.order   # 1 pulled before 3
        r = h.ask(packet(DISCOVER, mac(5), opts=[(55, bytes([3, 1, 6]))]))
        assert r.order == [53, 54, 1, 3, 6, 51, 58, 59, 15, 114], r.order
        r = h.ask(packet(DISCOVER, mac(2)))                   # no option 55: core set
        assert r.order == [53, 54, 51, 58, 59, 1, 3, 6, 15, 114], r.order
        r = h.ask(packet(DISCOVER, mac(3), opts=[(55, bytes([3, 3, 0, 255, 53, 54, 200, 3]))]))
        assert r.order[:4] == [53, 54, 1, 3] and len(r.order) == 10, r.order
        r = h.ask(packet(DISCOVER, mac(4), flags=0))
        assert r.flags == 0
    with Harness('url=', 'domain=') as h:                     # unset: 15 and 114 omitted
        r = h.ask(packet(DISCOVER, mac(1), opts=[(55, bytes([15, 114, 1]))]))
        assert r.order == [53, 54, 1, 51, 58, 59, 3, 6], r.order
    with Harness('lease=10') as h:                            # clamped to 60 s
        r = h.ask(packet(DISCOVER, mac(1)))
        assert (r.u32(51), r.u32(58), r.u32(59)) == (60, 30, 52)


@test
def second_client_and_rediscover():
    with Harness() as h:
        a, b = mac(1), mac(2)
        dora(h, a, pool_ip(0))
        dora(h, b, pool_ip(1))
        assert h.ask(packet(DISCOVER, a, xid=7)).yiaddr == pool_ip(0)    # same client, same IP
        r = h.ask(packet(DISCOVER, b, xid=8, opts=[(50, pool_ip(5))]))
        assert r.yiaddr == pool_ip(1)                         # its lease beats option 50
        assert len(h.leases()) == 2                           # re-DISCOVER kept the leases


@test
def requested_address():
    with Harness() as h:
        assert h.ask(packet(DISCOVER, mac(1), opts=[(50, pool_ip(5))])).yiaddr == pool_ip(5)
        assert h.ask(packet(DISCOVER, mac(2), opts=[(50, pool_ip(5))])).yiaddr == pool_ip(0)
        assert h.ask(packet(DISCOVER, mac(3), opts=[(50, ip('192.168.1.50'))])).yiaddr == pool_ip(1)
        assert h.ask(packet(DISCOVER, mac(4), opts=[(50, SERVER)])).yiaddr == pool_ip(2)


@test
def request_wrong_ip_gets_nak():
    with Harness() as h:
        a = mac(1)
        dora(h, a, pool_ip(0))
        r = h.ask(packet(REQUEST, a, xid=0x3001, ciaddr=pool_ip(0),
                         opts=[(54, SERVER), (50, pool_ip(4))]))
        assert r.type == NAK and r.xid == 0x3001 and r.order == [53, 54]
        assert r.yiaddr == ZERO and r.ciaddr == ZERO and r.chaddr[:6] == a
        r = h.ask(packet(REQUEST, mac(9), opts=[(50, ip('192.168.1.50'))]))   # INIT-REBOOT, unknown
        assert r.type == NAK
        assert h.ask(packet(REQUEST, mac(9))).type == NAK    # neither option 50 nor ciaddr
        assert [x['ip'] for x in h.leases()] == ['192.168.4.2']     # a NAK keeps the lease
        r = h.ask(packet(REQUEST, a, opts=[(50, pool_ip(0))]))       # INIT-REBOOT, right IP
        assert r.type == ACK and r.yiaddr == pool_ip(0)


@test
def renew_and_rebind():
    with Harness() as h:
        a = mac(1)
        dora(h, a, pool_ip(0))
        h.at(1800 * 1000)
        assert h.leases()[0]['expires_s'] == 1800
        r = h.ask(packet(REQUEST, a, xid=0x4001, ciaddr=pool_ip(0), flags=0))   # RENEWING
        assert r.type == ACK and r.yiaddr == pool_ip(0) and r.ciaddr == pool_ip(0) and r.flags == 0
        assert h.leases()[0]['expires_s'] == 3600
        h.at((1800 + 3600) * 1000)                            # ran out, nobody took it
        assert h.leases() == []
        assert h.ask(packet(REQUEST, a, ciaddr=pool_ip(0))).type == ACK
        assert len(h.leases()) == 1


@test
def request_for_other_server_is_silent():
    with Harness() as h:
        c, d = mac(3), mac(4)
        assert h.ask(packet(DISCOVER, c)).yiaddr == pool_ip(0)
        assert h.ask(packet(REQUEST, c, opts=[(54, ip('192.168.4.99')), (50, pool_ip(0))])) is None
        assert h.leases() == []
        assert h.ask(packet(DISCOVER, d)).yiaddr == pool_ip(0)    # forgotten offer is free


@test
def inform():
    with Harness() as h:
        r = h.ask(packet(INFORM, mac(5), xid=0x5001, ciaddr=ip('192.168.4.50'), flags=0,
                         opts=[(55, bytes([1, 3, 6, 15, 114]))]))
        assert r.type == ACK and r.xid == 0x5001 and r.order[2:] == [1, 3, 6, 15, 114]
        assert r.yiaddr == ZERO and r.ciaddr == ip('192.168.4.50')
        assert not {51, 58, 59} & set(r.opts), r.order
        assert r.opts[1] == MASK and r.opts[3] == SERVER and r.opts[6] == SERVER
        assert h.leases() == []


@test
def release_then_reuse():
    with Harness() as h:
        a, b = mac(1), mac(2)
        dora(h, a, pool_ip(0))
        assert h.ask(packet(RELEASE, a, ciaddr=pool_ip(3), opts=[(54, SERVER)])) is None
        assert h.ask(packet(RELEASE, a, ciaddr=pool_ip(0), opts=[(54, ip('10.0.0.1'))])) is None
        assert h.ask(packet(RELEASE, b, ciaddr=pool_ip(0), opts=[(54, SERVER)])) is None
        assert len(h.leases()) == 1                           # wrong IP / server / client
        assert h.ask(packet(RELEASE, a, ciaddr=pool_ip(0), opts=[(54, SERVER)])) is None
        assert h.leases() == [] and 'released by 02:00:5e:00:00:01' in h.log()
        dora(h, b, pool_ip(0))                                # released address reused


@test
def decline_blocks_address_10_min():
    with Harness() as h:
        a, b, c = mac(1), mac(2), mac(3)
        dora(h, a, pool_ip(0))
        assert h.ask(packet(DECLINE, b, opts=[(50, pool_ip(0)), (54, SERVER)])) is None
        assert len(h.leases()) == 1                           # not b's to decline
        assert h.ask(packet(DECLINE, a, opts=[(50, pool_ip(0)), (54, SERVER)])) is None
        assert h.leases() == [] and 'declined by 02:00:5e:00:00:01' in h.log()
        assert h.ask(packet(DISCOVER, b, opts=[(50, pool_ip(0))])).yiaddr == pool_ip(1)
        assert h.ask(packet(DISCOVER, a)).yiaddr == pool_ip(2)
        h.at(599 * 1000)
        assert h.ask(packet(DISCOVER, c)).yiaddr == pool_ip(3)
        h.at(600 * 1000)
        assert h.ask(packet(DISCOVER, mac(4))).yiaddr == pool_ip(0)   # usable again


@test
def pool_exhaustion_and_lease_expiry():
    with Harness('pool=2') as h:
        a, b, c = mac(1), mac(2), mac(3)
        h.at(1000)
        dora(h, a, pool_ip(0))
        h.at(2000)
        dora(h, b, pool_ip(1))
        for i in range(3):
            assert h.ask(packet(DISCOVER, c, xid=0x6000 + i)) is None
        assert h.log().count('exhausted') == 1                # logged once, not per packet
        assert len(h.leases()) == 2
        h.at(1000 + LEASE * 1000)                             # a's lease ends
        assert [x['mac'] for x in h.leases()] == ['02:00:5e:00:00:02']
        assert h.ask(packet(DISCOVER, c)).yiaddr == pool_ip(0)
        assert h.ask(packet(REQUEST, c, opts=[(54, SERVER), (50, pool_ip(0))])).type == ACK
        assert h.ask(packet(DISCOVER, a)) is None             # b's lease still runs
        h.at(2000 + LEASE * 1000)
        assert h.ask(packet(DISCOVER, a)).yiaddr == pool_ip(1)


@test
def oldest_expired_is_reused_first():
    with Harness('pool=2') as h:
        a, b, c = mac(1), mac(2), mac(3)
        h.at(1000)
        dora(h, a, pool_ip(0))
        h.at(2000)
        dora(h, b, pool_ip(1))
        h.at(500000)
        assert h.ask(packet(REQUEST, a, ciaddr=pool_ip(0))).type == ACK   # b is older now
        h.at(500000 + LEASE * 1000)
        assert h.leases() == []
        assert h.ask(packet(DISCOVER, c)).yiaddr == pool_ip(1)


@test
def offer_is_held_60_s():
    with Harness('pool=1') as h:
        assert h.ask(packet(DISCOVER, mac(1))).yiaddr == pool_ip(0)
        h.at(59999)
        assert h.ask(packet(DISCOVER, mac(2))) is None
        h.at(60000)
        assert h.ask(packet(DISCOVER, mac(2))).yiaddr == pool_ip(0)
        r = h.ask(packet(REQUEST, mac(1), opts=[(54, SERVER), (50, pool_ip(0))]))
        assert r.type == NAK                                  # too late, it moved on


@test
def malformed_packets_are_ignored():
    with Harness() as h:
        good = packet(DISCOVER, mac(1))
        bad = {
            'empty': b'',
            'one byte': b'\x01',
            'truncated header': good[:100],
            'no cookie': good[:236],
            'cookie, no options': good[:240],
            'bad cookie': good[:236] + b'\x63\x82\x53\x64' + good[240:],
            'option past the end': packet(None, mac(1), opts=[(53, b'\x01')], end=False)
            + bytes([55, 200, 1, 3, 6]),
            'missing length byte': packet(DISCOVER, mac(1), end=False) + bytes([55]),
            'no message type': packet(None, mac(1)),
            'type length 2': packet(None, mac(1), opts=[(53, b'\x01\x01')]),
            'type 0': packet(0, mac(1)),
            'type OFFER': packet(OFFER, mac(1)),
            'type 99': packet(99, mac(1)),
            'option 50 length 3': packet(DISCOVER, mac(1), opts=[(50, b'\xc0\xa8\x04')]),
            'option 54 length 5': packet(REQUEST, mac(1), opts=[(54, SERVER + b'\0')]),
            'hlen 16': packet(DISCOVER, mac(1), hlen=16),
            'hlen 0': packet(DISCOVER, mac(1), hlen=0),
            'htype 6': packet(DISCOVER, mac(1), htype=6),
            'op 2': packet(DISCOVER, mac(1), op=2),
            'relayed (giaddr)': packet(DISCOVER, mac(1), giaddr=ip('10.0.0.1')),
            'multicast chaddr': packet(DISCOVER, bytes([0x01, 0, 0x5e, 0, 0, 1])),
            'zero chaddr': packet(DISCOVER, bytes(6)),
            'only pads': packet(None, mac(1), end=False) + bytes(60),
        }
        for name, pkt in bad.items():
            assert h.ask(pkt) is None, 'answered: ' + name
        assert h.leases() == []
        # (oversized datagrams and the 1500-byte limit are checked by the unit test on lo)
        big = good[:-1] + bytes(MAX_DGRAM - len(good)) + b'\xff'
        assert len(big) == MAX_DGRAM and h.ask(big).yiaddr == pool_ip(0)
        assert h.ask(good).yiaddr == pool_ip(0)
        # option overload (52) is ignored, and so is anything after the end option
        r = h.ask(packet(DISCOVER, mac(2), opts=[(52, b'\x03')]) + bytes([53, 1, 7]))
        assert r.type == OFFER and r.yiaddr == pool_ip(1)


@test
def bad_config_is_rejected():
    for args in (['pool=0'], ['pool=33'], ['first=192.168.4.1'], ['first=192.168.4.250', 'pool=8'],
                 ['first=192.168.5.2']):
        p = subprocess.run([HARNESS, *args], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=30)
        assert p.returncode == 3 and b'READY' not in p.stdout, (args, p.returncode)
        assert b'invalid configuration' in p.stderr and b'Sanitizer' not in p.stderr, p.stderr


# ------------------------------------------------------------------------- fuzz
def valid_request(rng, macs):
    def some_ip():
        return pool_ip(rng.randrange(10)) if rng.random() < .8 else rng.randbytes(4)
    opts = []
    if rng.random() < .6:
        opts.append((50, some_ip()))
    if rng.random() < .6:
        opts.append((54, SERVER if rng.random() < .8 else rng.randbytes(4)))
    if rng.random() < .5:
        opts.append((55, rng.randbytes(rng.randrange(30))))
    if rng.random() < .3:
        opts.append((12, rng.randbytes(rng.randrange(1, 40))))
    if rng.random() < .2:
        opts.append((rng.randrange(1, 255), rng.randbytes(rng.randrange(20))))
    if rng.random() < .1:
        opts.append((52, bytes([rng.randrange(1, 4)])))
    rng.shuffle(opts)
    mtype = rng.choice([DISCOVER, DISCOVER, REQUEST, REQUEST, REQUEST, DECLINE, RELEASE, INFORM])
    return packet(mtype, rng.choice(macs), xid=rng.getrandbits(32), flags=rng.choice([0, 0x8000]),
                  ciaddr=rng.choice([ZERO, ZERO, some_ip()]), opts=opts)


def fuzz_packet(rng, macs):
    k = rng.random()
    if k < .15:                                               # pure garbage
        n = rng.choice([0, 1, 7, 235, 236, 239, 240, 241, 243, 300, 548, 576, 1000, MAX_DGRAM,
                        rng.randrange(MAX_DGRAM + 1)])
        return rng.randbytes(n)
    p = bytearray(valid_request(rng, macs))
    if k < .45:
        return bytes(p)
    for _ in range(rng.randrange(1, 6)):                      # mutate
        m = rng.randrange(9)
        if m == 0 and len(p) > 240:
            p[rng.randrange(240, len(p))] = rng.randrange(256)          # option byte
        elif m == 1 and p:
            p[rng.randrange(len(p))] ^= 1 << rng.randrange(8)           # bit flip
        elif m == 2:
            del p[rng.randrange(len(p) + 1):]                           # truncate
        elif m == 3:
            p += rng.randbytes(rng.randrange(64))                       # trailing junk
        elif m == 4 and len(p) > 242:
            p[rng.randrange(241, len(p))] = rng.choice([0, 1, 4, 200, 255])  # lengths
        elif m == 5:
            p[240:] = rng.randbytes(rng.randrange(300))                 # random options
        elif m == 6 and len(p) >= 4:
            p[rng.randrange(4)] = rng.randrange(256)                    # op/htype/hlen/hops
        elif m == 7 and len(p) >= 28:
            p[24:28] = rng.randbytes(4) if rng.random() < .5 else ZERO  # giaddr
        elif m == 8 and len(p) >= 240:
            p[236 + rng.randrange(4)] = rng.randrange(256)              # cookie
    return bytes(p[:MAX_DGRAM])


def udp_drops(port):
    """datagrams the kernel dropped for the harness socket (None if unknown)"""
    try:
        with open('/proc/net/udp') as f:
            for line in f.readlines()[1:]:
                parts = line.split()
                if parts[1] == '0100007F:%04X' % port:
                    return int(parts[-1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def udp_in_datagrams():
    """system-wide count of delivered UDP datagrams (None if unknown)"""
    try:
        with open('/proc/net/snmp') as f:
            rows = [line.split() for line in f if line.startswith('Udp:')]
        return int(rows[1][rows[0].index('InDatagrams')])
    except (OSError, ValueError, IndexError):
        return None


@test
def fuzz_random_and_mutated_packets():
    seed = int(os.environ.get('FUZZ_SEED', '20261128'))
    rng = random.Random(seed)
    pool = {pool_ip(i) for i in range(8)}
    pool_txt = {socket.inet_ntoa(x) for x in pool}
    macs = [mac(i) for i in range(1, 25)]
    counts = {OFFER: 0, ACK: 0, NAK: 0}
    sent, now, xids = 0, 0, set()

    def check(raw):
        r = Reply(raw)                                        # strict format check
        assert raw[4:8] in xids, 'unknown xid'
        if r.type == NAK:
            assert r.order == [53, 54] and r.yiaddr == ZERO
        elif r.type == OFFER:
            assert r.yiaddr in pool and r.u32(51) == LEASE
        elif r.type == ACK:
            assert ((r.yiaddr in pool and r.u32(51) == LEASE) or
                    (r.yiaddr == ZERO and 51 not in r.opts)), 'bad ACK'
        else:
            raise AssertionError('reply type %d' % r.type)
        counts[r.type] += 1

    with Harness() as h:
        delivered0 = udp_in_datagrams()
        while sent < FUZZ_PACKETS:
            for _ in range(32):
                pkt = fuzz_packet(rng, macs)
                xids.add(pkt[4:8])
                h.send(pkt)
                sent += 1
            assert h.cmd('sync') == 'ok', 'harness stopped answering'
            for raw in h.replies():                           # late ones: next round
                check(raw)
            if rng.random() < .3:
                now += rng.choice([500, 5000, 61000, 600000, LEASE * 1000])
                h.at(now)
            if rng.random() < .1:
                leases = h.leases()
                ips, owners = [x['ip'] for x in leases], [x['mac'] for x in leases]
                assert len(set(ips)) == len(ips) and len(set(owners)) == len(owners), leases
                for x in leases:
                    assert x['ip'] in pool_txt and 0 <= x['expires_s'] <= LEASE, x
                    assert re.fullmatch(r'[0-9a-f]{2}(:[0-9a-f]{2}){5}', x['mac']), x
        for raw in h.replies(grace=0.3):
            check(raw)
        drops = udp_drops(h.port)
        assert drops in (0, None), '%d datagrams dropped before dhcpd_min saw them' % drops
        # every fuzz packet (plus control traffic and replies) was delivered somewhere:
        # nothing was lost on the way (system-wide counter, so this is a lower bound)
        delivered = udp_in_datagrams()
        if delivered0 is not None and delivered is not None:
            delivered -= delivered0
            assert delivered >= sent, 'only %d of %d datagrams delivered' % (delivered, sent)
    print('  fuzz: %d packets (seed %d), replies: %d OFFER, %d ACK, %d NAK; socket drops %s, '
          'UDP datagrams delivered %s' % (sent, seed, counts[OFFER], counts[ACK], counts[NAK],
                                          drops, delivered))
    assert sum(counts.values()) > 1000, 'fuzzer hardly reached the state machine'


def main():
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
            passed += 1
            print('PASS', fn.__name__)
        except Exception as e:                                # noqa: BLE001 - report all
            failed += 1
            print('FAIL %s: %s' % (fn.__name__, e))
            traceback.print_exc()
    print('e2e: %d passed, %d failed' % (passed, failed))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
