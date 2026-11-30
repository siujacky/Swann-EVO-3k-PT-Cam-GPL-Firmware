#!/usr/bin/env python3
"""cctv_auth test client. Credentials are built independently with hashlib / base64 /
calendar, and the C verdicts are checked through `test_auth --serve` (protocol: test_auth.c).

usage: test_auth.py path/to/test_auth [seed]
"""
import base64
import calendar
import hashlib
import random
import subprocess
import sys
import time

WSSE_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU_NS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
PROFILE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
B64BIN = ("http://docs.oasis-open.org/wss/2004/01/"
          "oasis-200401-wss-soap-message-security-1.0#Base64Binary")
NOW = calendar.timegm((2026, 11, 28, 10, 0, 0, 0, 0, 0))
ANY = "any"                     # fuzz input: any verdict, it just has to survive the sanitizers
SPECIAL = "<>&\"'\\:;,= \t"
UNICODE = "äöüßéñж中文€😀"
PREFIXES = [("wsse:", "wsu:"), ("a:", "b:"), ("", ""), ("ns0:", "ns1:"), ("SOAP-SEC:", "u:")]


def arg(v) -> str:
    if v is None:
        return "~"
    if isinstance(v, str):
        v = v.encode()
    return v.hex() if v else "-"


def b64(v) -> str:
    return base64.b64encode(v.encode() if isinstance(v, str) else v).decode()


def rbytes(rng, n) -> bytes:
    return bytes(rng.randrange(256) for _ in range(n))


def rand_text(rng, lo, hi, avoid=""):
    out = []
    for _ in range(rng.randint(lo, hi)):
        r = rng.random()
        ch = (chr(rng.randrange(0x21, 0x7F)) if r < 0.7 else
              rng.choice(SPECIAL) if r < 0.85 else rng.choice(UNICODE))
        out.append("x" if ch in avoid else ch)
    return "".join(out)


class Cases:
    def __init__(self):
        self.items = []         # (group, label, expected answer, request bytes)

    def add(self, group, label, want, req: bytes):
        self.items.append((group, label, want, req))

    def basic(self, label, want, authz, user, pw):
        self.add("basic", label, want, f"basic {arg(authz)} {arg(user)} {arg(pw)}\n".encode())

    def digest(self, label, want, authz, method, user, pw, realm, nonce):
        self.add("digest", label, want, (f"digest {arg(authz)} {arg(method)} {arg(user)} "
                                         f"{arg(pw)} {arg(realm)} {arg(nonce)}\n").encode())

    def wsse(self, label, want, soap, user, pw, now=NOW, skew=300):
        soap = soap.encode() if isinstance(soap, str) else soap
        self.add("wsse", label, want,
                 f"wsse {arg(user)} {arg(pw)} {now} {skew} {len(soap)}\n".encode() + soap)

    def chal(self, label, want, realm, nonce, size):
        self.add("chal", label, want.encode().hex() if want else "-",
                 f"chal {arg(realm)} {arg(nonce)} {size}\n".encode())


TOKENS = [b"<", b">", b"/", b'"', b"'", b"=", b"&", b"&#", b";", b":", b" ", b"<!--", b"-->",
          b"<![CDATA[", b"]]>", b"</", b"/>", b"UsernameToken", b"Password", b"Nonce",
          b"Created", b"\\", b",", b"username=", b'realm="', b"qop=auth", b'"\\"',
          b"&#x1F600;", b"\xff"]


def mutate(rng, s: bytes) -> bytes:
    s = bytearray(s)
    for _ in range(rng.randint(1, 4)):
        at = rng.randrange(len(s) + 1)
        op = rng.randrange(5)
        if op == 0 and at < len(s):
            s[at] = rng.randrange(1, 256)
        elif op == 1:
            s[at:at] = rng.choice(TOKENS)
        elif op == 2:
            del s[at:at + rng.randrange(1, 64)]
        elif op == 3:
            s[at:at] = s[at:at + rng.randrange(1, 64)]
        else:
            del s[at:]
    return bytes(s)


# ===================================================================== Basic
def basic_cases(c, rng):
    U, P = "admin", "secret"
    c.basic("spec example", 1, "Basic YWRtaW46eA==", "admin", "x")
    c.basic("good", 1, "Basic " + b64("admin:secret"), U, P)
    c.basic("wrong password", 0, "Basic " + b64("admin:secreT"), U, P)
    c.basic("wrong user", 0, "Basic " + b64("admim:secret"), U, P)
    c.basic("':' inside the password", 1, "Basic " + b64("admin:a:b:c"), U, "a:b:c")
    c.basic("UTF-8 password", 1, "Basic " + b64("admin:pässwörd€"), U, "pässwörd€")
    c.basic("scheme case", 1, "bAsIc " + b64("admin:secret"), U, P)
    c.basic("tabs and CRLF", 1, "\tBasic\t" + b64("admin:secret") + "\r\n", U, P)
    c.basic("unpadded Base64", 0, "Basic " + b64("admin:secre").rstrip("="), U, "secre")
    raw = b"admin:\xff\xff\xff"
    c.basic("URL-safe alphabet", 0, "Basic " + base64.urlsafe_b64encode(raw).decode(), U,
            b"\xff\xff\xff")
    c.basic("standard alphabet", 1, "Basic " + b64(raw), U, b"\xff\xff\xff")
    c.basic("no colon", 0, "Basic " + b64("adminsecret"), U, P)
    c.basic("not Base64", 0, "Basic %%%%", U, P)
    c.basic("junk after token", 0, "Basic " + b64("admin:secret") + " x", U, P)
    c.basic("Bearer", -1, "Bearer abc.def", U, P)
    c.basic("Digest header", -1, 'Digest username="admin"', U, P)
    c.basic("empty header", -1, "", U, P)
    c.basic("NULL header", -1, None, U, P)
    c.basic("oversized", 0, "Basic " + b64("admin:" + "x" * 1000), U, "x" * 1000)
    c.basic("largest accepted", 1, "Basic " + b64("u:" + "x" * 510), "u", "x" * 510)
    for i in range(300):
        user, pw = rand_text(rng, 0, 40, avoid=":"), rand_text(rng, 0, 60)
        good = i % 3 != 0
        c.basic("random", 1 if good else 0, "Basic " + b64(f"{user}:{pw if good else pw + 'x'}"),
                user, pw)


# ==================================================================== Digest
def md5h(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def digest_response(user, realm, pw, method, uri, nonce, qop=None, nc="", cnonce=""):
    ha1, ha2 = md5h(f"{user}:{realm}:{pw}"), md5h(f"{method}:{uri}")
    return md5h(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}" if qop else f"{ha1}:{nonce}:{ha2}")


def quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def digest_header(params, rng=None):
    """params: [(name, value, quoted)]. With rng: shuffled order, random name case, BWS around
    '=', odd separators / empty list items, scheme spelling and surrounding whitespace."""
    params = list(params)
    if rng is None:
        return "Digest " + ", ".join(f"{n}={quote(v) if q else v}" for n, v, q in params)
    rng.shuffle(params)
    parts = [rng.choice([n, n.upper(), n.capitalize()]) + rng.choice(["=", " = ", "= ", "\t=\t"])
             + (quote(v) if q else v) for n, v, q in params]
    s = parts[0]
    for p in parts[1:]:
        s += rng.choice([", ", ",", " , ", ",\t", ", ,", " ,, "]) + p
    return (rng.choice(["", " ", "\t"]) + rng.choice(["Digest", "digest", "DIGEST"]) +
            rng.choice([" ", "  ", "\t"]) + s + rng.choice(["", " ", ",", "\r\n", " , "]))


def dparams(user, realm, nonce, uri, resp, qop="auth", nc="00000001", cnonce="0a4f113b",
            algorithm=None, extra=(), rng=None):
    maybe = (lambda: rng.random() < 0.3) if rng else (lambda: False)
    p = [("username", user, True), ("realm", realm, True), ("nonce", nonce, True),
         ("uri", uri, True), ("response", resp, True)]
    if qop:
        p += [("qop", qop, maybe()), ("nc", nc, maybe()), ("cnonce", cnonce, True)]
    if algorithm:
        p.append(("algorithm", algorithm, maybe()))
    return p + list(extra)


def flip_hex(h: str, rng) -> str:
    i = rng.randrange(len(h))
    return h[:i] + rng.choice([d for d in "0123456789abcdef" if d != h[i].lower()]) + h[i + 1:]


def digest_cases(c, rng):
    nonce0 = "dcd98b7102dd2f0e8b11d0f600bfb0c093"
    rfc = ('Digest username="Mufasa", realm="testrealm@host.com", nonce="' + nonce0 + '", '
           'uri="/dir/index.html", qop=auth, nc=00000001, cnonce="0a4f113b", '
           'response="6629fae49393a05397450978507c4ef1", opaque="5ccc069c403ebaf9f0171e9517f40e41"')
    assert digest_response("Mufasa", "testrealm@host.com", "Circle Of Life", "GET",
                           "/dir/index.html", nonce0, "auth", "00000001", "0a4f113b") == \
        "6629fae49393a05397450978507c4ef1"
    args = ("Mufasa", "Circle Of Life", "testrealm@host.com", nonce0)
    c.digest("RFC 2617 3.5 example", 1, rfc, "GET", *args)
    c.digest("RFC example, upper-case response", 1,
             rfc.replace("6629fae49393a05397450978507c4ef1", "6629FAE49393A05397450978507C4EF1"),
             "GET", *args)
    c.digest("RFC example, wrong expected nonce", 0, rfc, "GET", *args[:3], nonce0[:-2] + "00")
    c.digest("RFC example, wrong password", 0, rfc, "GET", "Mufasa", "Circle of Life", *args[2:])
    c.digest("RFC example, wrong method", 0, rfc, "PUT", *args)
    c.digest("Basic header", -1, "Basic TXVmYXNhOkNpcmNsZSBPZiBMaWZl", "GET", *args)
    c.digest("empty header", -1, "", "GET", *args)
    c.digest("NULL header", -1, None, "GET", *args)
    c.digest("other scheme", -1, "DigestX" + rfc[6:], "GET", *args)
    c.digest("scheme only", 0, "Digest", "GET", *args)
    c.digest("scheme and blanks", 0, "Digest  \t ", "GET", *args)
    c.digest("unterminated quote", 0, rfc[:-1], "GET", *args)
    c.digest("garbage after value", 0, rfc.replace("qop=auth,", "qop=auth x,"), "GET", *args)

    # realm / username parameters must match even when the response uses the configured values
    resp = digest_response("admin", "cam", "pw", "GET", "/x", "N", "auth", "00000001", "c")
    for label, want, user, realm in [("control: matching parameters", 1, "admin", "cam"),
                                     ("realm parameter must match", 0, "admin", "other"),
                                     ("username parameter must match", 0, "mallory", "cam")]:
        c.digest(label, want, digest_header(dparams(user, realm, "N", "/x", resp, cnonce="c")),
                 "GET", "admin", "pw", "cam", "N")

    for n_user, n_uri, want in [(255, 100, 1), (256, 100, 0), (10, 1023, 1), (10, 1024, 0)]:
        user, uri = "u" * n_user, "/" + "a" * (n_uri - 1)
        resp = digest_response(user, "r", "p", "GET", uri, "n", "auth", "00000001", "c")
        c.digest(f"username {n_user} B, uri {n_uri} B", want,
                 digest_header(dparams(user, "r", "n", uri, resp, cnonce="c")), "GET", user, "p",
                 "r", "n")

    for i in range(500):
        user, realm, pw = rand_text(rng, 1, 40), rand_text(rng, 0, 40), rand_text(rng, 0, 40)
        method = rng.choice(["GET", "POST", "DESCRIBE", "SETUP", "PLAY", "OPTIONS"])
        uri = rng.choice(["/", "/onvif/device_service", "/api/status?x=1&y=2",
                          "rtsp://192.168.4.1:554/stream1", "/" + rand_text(rng, 1, 80)])
        nonce = rng.choice([rbytes(rng, 16).hex(), rand_text(rng, 1, 60)])
        qop = rng.choice(["auth", "auth", "AUTH", None])
        nc, cnonce = f"{rng.randrange(1, 1 << 32):08x}", rand_text(rng, 1, 40)
        alg = rng.choice([None, None, "MD5", "md5"])
        extra = rng.choice([(), (("opaque", rbytes(rng, 8).hex(), True),),
                            (("userhash", "false", False),), (("x-foo", 'a,b="c"', True),)])
        resp = digest_response(user, realm, pw, method, uri, nonce, qop, nc, cnonce)
        if rng.random() < 0.1:
            resp = resp.upper()
        p = dparams(user, realm, nonce, uri, resp, qop, nc, cnonce, alg, extra, rng)
        a = (method, user, pw, realm, nonce)
        c.digest("random valid", 1, digest_header(p, rng), *a)

        def without(*names):
            return [x for x in p if x[0] not in names]

        def replaced(name, value):
            return [(n, value if n == name else v, q) for n, v, q in p]

        variants = [
            ("wrong password", p, (method, user, pw + "x", realm, nonce)),
            ("expected nonce differs", p, (method, user, pw, realm, nonce + "0")),
            ("other realm configured", p, (method, user, pw, realm + "x", nonce)),
            ("other user configured", p, (method, user + "x", pw, realm, nonce)),
            ("other method", p, ("HEAD", user, pw, realm, nonce)),
            ("response off by one digit", replaced("response", flip_hex(resp, rng)), a),
            ("uri changed", replaced("uri", uri + "x"), a),
            ("missing username", without("username"), a),
            ("missing realm", without("realm"), a),
            ("missing nonce", without("nonce"), a),
            ("missing uri", without("uri"), a),
            ("empty uri", replaced("uri", ""), a),
            ("missing response", without("response"), a),
            ("repeated parameter", p + [("username", user, True)], a),
            ("algorithm MD5-sess", without("algorithm") + [("algorithm", "MD5-sess", False)], a),
            ("algorithm SHA-256", without("algorithm") + [("algorithm", "SHA-256", True)], a),
            ("response too short", replaced("response", resp[:31]), a),
            ("response too long", replaced("response", resp + "0"), a),
            ("response not hex", replaced("response", "g" + resp[1:]), a),
        ]
        if qop:
            variants += [("qop without nc", without("nc"), a),
                         ("qop without cnonce", without("cnonce"), a),
                         ("empty cnonce", replaced("cnonce", ""), a),
                         ("qop dropped", without("qop"), a),
                         ("qop=auth-int", replaced("qop", "auth-int"), a),
                         ("nc changed", replaced("nc", f"{int(nc, 16) ^ 1:08x}"), a)]
        else:
            variants += [("qop added", p + [("qop", "auth", False), ("nc", nc, False),
                                            ("cnonce", cnonce, True)], a)]
        label, params, args2 = variants[i % len(variants)]
        c.digest(label, 0, digest_header(params, rng), *args2)

    # challenge string
    w = 'Digest realm="a\\"b\\\\c", qop="auth", nonce="n", algorithm=MD5'
    c.chal("challenge", 'Digest realm="cctv-sd", qop="auth", nonce="abc", algorithm=MD5',
           "cctv-sd", "abc", 200)
    c.chal("challenge escaping", w, 'a"b\\c', "n", 200)
    c.chal("challenge exact fit", w, 'a"b\\c', "n", len(w) + 1)
    c.chal("challenge one byte short", "", 'a"b\\c', "n", len(w))
    c.chal("challenge size 0", "", "r", "n", 0)
    c.chal("challenge NULL realm", 'Digest realm="", qop="auth", nonce="n", algorithm=MD5',
           None, "n", 200)
    c.chal("challenge drops CR/LF", 'Digest realm="rSet-Cookie: x", qop="auth", nonce="n", '
           'algorithm=MD5', "r\r\nSet-Cookie: x", "n", 200)


# =============================================================== WS-Security
def xml_escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def iso(t, frac="", zone="Z"):
    """xsd:dateTime naming epoch t; a +hh:mm / -hh:mm zone shifts the wall-clock part"""
    off = 0
    if zone not in ("Z", ""):
        off = (-1 if zone[0] == "-" else 1) * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t + off)) + frac + zone


def pw_digest(nonce: bytes, created: str, pw: str) -> str:
    return b64(hashlib.sha1(nonce + created.encode() + pw.encode()).digest())


def username_token(rng, user, pw, p="wsse:", u="wsu:", mode="digest", nonce="random",
                   created="now", ptype="standard", digest_pw=None, q='"', sep="",
                   user_xml=None, pw_xml=None, value_ws=False, attrs=False, value=None,
                   nonce_text=None, created_ws=False, enc_type=None):
    if nonce == "random":
        nonce = rbytes(rng, rng.choice([16, 16, 20, 32, 8]))
    if created == "now":
        created = iso(NOW)
    if mode == "digest":
        v = pw_digest(nonce or b"", created or "", pw if digest_pw is None else digest_pw)
        v = "\n   " + v + "\n  " if value_ws else v
        kind = "PasswordDigest"
    else:
        v = xml_escape(pw) if pw_xml is None else pw_xml
        kind = "PasswordText"
    v = v if value is None else value
    ptype = f"{PROFILE}#{kind}" if ptype == "standard" else ptype
    type_attr = "" if ptype is None else f" Type={q}{ptype}{q}"
    id_attr = f" {u}Id={q}UsernameToken-{rng.randrange(1000)}{q}" if attrs else ""
    els = [f"<{p}Username>{xml_escape(user) if user_xml is None else user_xml}</{p}Username>",
           f"<{p}Password{type_attr}{id_attr}>{v}</{p}Password>"]
    if nonce is not None:
        if enc_type is None:
            enc = f" EncodingType={q}{B64BIN}{q}" if rng.random() < 0.7 else ""
        else:
            enc = f" EncodingType={q}{enc_type}{q}"
        nt = b64(nonce) if nonce_text is None else nonce_text
        els.append(f"<{p}Nonce{enc}>{' ' + nt + chr(10) if value_ws else nt}</{p}Nonce>")
    if created is not None:
        xmlns = (f' xmlns:{u[:-1]}="{WSU_NS}"' if u else f' xmlns="{WSU_NS}"')
        ct = f"\n  {created} \t" if created_ws else created  # dateTime: whitespace collapses
        els.append(f"<{u}Created{xmlns if rng.random() < 0.5 else ''}>{ct}</{u}Created>")
    if rng.random() < 0.3:
        rng.shuffle(els)                                  # child order is free
    return f"<{p}UsernameToken{id_attr}>{sep}{sep.join(els)}{sep}</{p}UsernameToken>"


HEXBIN = B64BIN.replace("#Base64Binary", "#HexBinary")


def wrap_b64(rng, data: bytes) -> str:
    """Base64 the way real encoders lay it out: xsd:base64Binary allows whitespace inside"""
    s = b64(data)
    style = rng.randrange(4)
    if style == 0:
        return base64.encodebytes(data).decode()              # MIME: "\n" every 76 columns
    if style == 1:                                            # PEM / OpenSSL BIO: 64 columns
        return "\r\n".join(s[i:i + 64] for i in range(0, len(s), 64)) + "\r\n"
    if style == 2:
        return " ".join(s[i:i + 4] for i in range(0, len(s), 4))
    return "\n\t" + s + "\n"


def wrap_hex(rng, data: bytes) -> str:
    h = data.hex().upper() if rng.random() < 0.3 else data.hex()
    return " ".join(h[i:i + 8] for i in range(0, len(h), 8)) if rng.random() < 0.5 else h


def envelope(token, p="wsse:", env="s", header_extra="", body="<tds:GetDeviceInformation/>",
             sep="", security=True):
    ns = f'xmlns:{p[:-1]}="{WSSE_NS}"' if p else f'xmlns="{WSSE_NS}"'
    sec = (f'<{p}Security {ns} {env}:mustUnderstand="1">{sep}{token}{sep}</{p}Security>'
           if security else token)
    return (f'<?xml version="1.0" encoding="UTF-8"?>{sep}'
            f'<{env}:Envelope xmlns:{env}="http://www.w3.org/2003/05/soap-envelope" '
            f'xmlns:tds="http://www.onvif.org/ver10/device/wsdl">{sep}'
            f'<{env}:Header>{sep}{header_extra}{sec}{sep}</{env}:Header>{sep}'
            f'<{env}:Body>{body}</{env}:Body>{sep}</{env}:Envelope>')


def wsse_cases(c, rng):
    U, P = "admin", "secret"
    for p, u in PREFIXES:
        for sep in ("", "\n    ", "\r\n\t"):
            for q in ('"', "'"):
                tok = username_token(rng, U, P, p=p, u=u, sep=sep, q=q, attrs=rng.random() < 0.5)
                c.wsse(f"digest, prefix {p or '(none)'}", 1, envelope(tok, p=p, sep=sep), U, P)
        c.wsse(f"text, prefix {p or '(none)'}", 1,
               envelope(username_token(rng, U, P, p=p, u=u, mode="text"), p=p), U, P)

    def doc(header_extra="", body="<tds:GetDeviceInformation/>", **kw):
        return envelope(username_token(rng, U, P, **kw), header_extra=header_extra, body=body)

    c.wsse("digest: wrong password", 0, doc(digest_pw="Secret"), U, P)
    c.wsse("digest: other password configured", 0, doc(), U, "secret2")
    c.wsse("digest: other user configured", 0, doc(), "admin2", P)
    c.wsse("digest: user name is case-sensitive", 0, doc(), "Admin", P)
    c.wsse("replay: Created 301 s old", 0, doc(created=iso(NOW - 301)), U, P)
    c.wsse("Created 300 s old", 1, doc(created=iso(NOW - 300)), U, P)
    c.wsse("Created 301 s ahead", 0, doc(created=iso(NOW + 301)), U, P)
    c.wsse("a year old, skew check off", 1, doc(created=iso(NOW - 86400 * 365)), U, P, skew=0)
    c.wsse("Created with fraction", 1, doc(created=iso(NOW, ".123")), U, P, skew=5)
    c.wsse("Created with long fraction", 1, doc(created=iso(NOW, ".1234567")), U, P, skew=5)
    c.wsse("Created +05:30", 1, doc(created=iso(NOW, zone="+05:30")), U, P, skew=5)
    c.wsse("Created -08:00", 1, doc(created=iso(NOW, zone="-08:00")), U, P, skew=5)
    c.wsse("Created +00:00", 1, doc(created=iso(NOW, zone="+00:00")), U, P, skew=5)
    c.wsse("zone offset is applied", 0, doc(created=iso(NOW)[:-1] + "+05:30"), U, P, skew=5)
    c.wsse("no zone = UTC", 1, doc(created=iso(NOW, zone="")), U, P, skew=5)
    c.wsse("unparseable Created: no skew check", 1, doc(created="yesterday"), U, P)
    c.wsse("impossible date: no skew check", 1, doc(created="2026-02-30T10:00:00Z"), U, P)
    c.wsse("no Created", 1, doc(created=None), U, P)
    c.wsse("no Nonce", 1, doc(nonce=None), U, P)
    c.wsse("neither Nonce nor Created", 1, doc(nonce=None, created=None), U, P)
    c.wsse("whitespace around Base64 values", 1, doc(value_ws=True), U, P)
    c.wsse("whitespace around Created (digest uses the trimmed value)", 1,
           doc(created_ws=True), U, P, skew=5)
    c.wsse("whitespace around Created, replayed", 0, doc(created=iso(NOW - 10), created_ws=True),
           U, P, skew=5)
    ts = "<wsu:Timestamp><wsu:Created>2001-01-01T00:00:00Z</wsu:Created></wsu:Timestamp>"
    c.wsse("Timestamp's Created is not the token's", 1, doc(header_extra=ts), U, P)
    fake = ("<wsse:UsernameToken><wsse:Username>evil</wsse:Username>"
            "<wsse:Password>x</wsse:Password></wsse:UsernameToken>")
    c.wsse("fake token in a comment", 1, doc(header_extra=f"<!-- {fake} -->"), U, P)
    c.wsse("fake token in CDATA", 1, doc(header_extra=f"<x><![CDATA[{fake}]]></x>"), U, P)
    c.wsse("fake token in a PI", 1, doc(header_extra=f"<?pi {fake} ?>"), U, P)
    c.wsse("two tokens: the first one counts", 0,
           envelope(fake + username_token(rng, U, P)), U, P)
    c.wsse("text: no Type attribute", 1, doc(mode="text", ptype=None), U, P)
    c.wsse("text: QName Type", 1, doc(mode="text", ptype="wsse:PasswordText"), U, P)
    c.wsse("text: wrong password", 0, doc(mode="text", pw_xml="secreT"), U, P)
    c.wsse("text: whitespace is significant", 0, doc(mode="text", pw_xml=" secret"), U, P)
    c.wsse("text: password with spaces", 1,
           envelope(username_token(rng, U, " sec ret\t", mode="text")), U, " sec ret\t")
    c.wsse("unknown Type", 0, doc(mode="text", ptype=PROFILE + "#PasswordFoo"), U, P)
    c.wsse("Type suffix must be whole", 0, doc(mode="text", ptype=PROFILE + "#XPasswordText"), U, P)
    c.wsse("digest value sent as text", 0, doc(ptype=PROFILE + "#PasswordText"), U, P)
    special = "a<b>&\"c'd]]>"
    c.wsse("text: predefined entities", 1,
           envelope(username_token(rng, U, special, mode="text")), U, special)
    c.wsse("text: character references", 1, doc(mode="text", pw_xml="&#115;&#x65;&#x63;ret"), U, P)
    c.wsse("text: non-BMP reference", 1, doc(mode="text", pw_xml="&#x1F600;x"), U, "😀x")
    c.wsse("text: raw UTF-8", 1,
           envelope(username_token(rng, U, "pässwörd€😀", mode="text")), U, "pässwörd€😀")
    c.wsse("text: bad reference", 0, doc(mode="text", pw_xml="&#xZZ;"), U, P)
    c.wsse("text: unterminated reference", 0, doc(mode="text", pw_xml="sec&amp"), U, "sec&amp")
    c.wsse("text: &#0; is not a character", 0, doc(mode="text", pw_xml="&#0;"), U, "")
    c.wsse("text: '&#X' is not XML", 0, doc(mode="text", pw_xml="&#X41;"), U, "A")
    c.wsse("text: reference above U+10FFFF", 0, doc(mode="text", pw_xml="&#x110000;"), U, "?")
    c.wsse("user name with entities", 1,
           envelope(username_token(rng, "o'neil & <co>", P)), "o'neil & <co>", P)
    c.wsse("user name with a reference", 1, doc(user_xml="&#97;dmin"), U, P)
    c.wsse("no Security header", -1, envelope("", security=False), U, P)
    c.wsse("Security without a token", -1, envelope("<wsu:Timestamp/>"), U, P)
    c.wsse("empty document", -1, "", U, P)
    tok = username_token(rng, U, P)
    c.wsse("element names are case-sensitive", -1,
           envelope(tok.replace("UsernameToken", "usernametoken")), U, P)
    c.wsse("local name must match exactly", -1,
           envelope(tok.replace("UsernameToken", "UsernameTokenX")), U, P)
    c.wsse("self-closing token", 0, envelope("<wsse:UsernameToken/>"), U, P)
    c.wsse("token never closed", 0, envelope(tok.replace("</wsse:UsernameToken>", "")), U, P)
    c.wsse("no Password", 0, envelope(
        f"<wsse:UsernameToken><wsse:Username>{U}</wsse:Username></wsse:UsernameToken>"), U, P)
    c.wsse("no Username", 0, envelope(
        f"<wsse:UsernameToken><wsse:Password>{P}</wsse:Password></wsse:UsernameToken>"), U, P)
    c.wsse("digest of 19 bytes", 0, doc(value=b64(bytes(19))), U, P)
    c.wsse("digest of 21 bytes", 0, doc(value=b64(bytes(21))), U, P)
    c.wsse("digest not Base64", 0, doc(value="!!!!"), U, P)
    c.wsse("nonce not Base64", 0, doc(nonce_text="***"), U, P)
    c.wsse("60 KiB body after the header", 1,
           doc(body="<tds:Data>" + "x" * 60000 + "</tds:Data>"), U, P)
    junk = "".join(f'<j:e{i} a="{i}">t</j:e{i}>' for i in range(3000))
    c.wsse("token after 60 KiB of header elements", 1, doc(header_extra=junk), U, P)
    c.wsse("token beyond the 256 KiB scan limit", -1,
           doc(header_extra="<!--" + "z" * 300000 + "-->"), U, P)

    # Nonce EncodingType variants, line-wrapped Base64, CDATA, and PasswordText's unused Nonce
    n16, n64, t0 = rbytes(rng, 16), rbytes(rng, 64), iso(NOW)
    c.wsse("64-byte Nonce, MIME line-wrapped", 1,
           doc(nonce=n64, nonce_text=base64.encodebytes(n64).decode()), U, P)
    c.wsse("64-byte Nonce, PEM line-wrapped", 1, doc(nonce=n64, nonce_text="\n".join(
        [b64(n64)[:64], b64(n64)[64:]])), U, P)
    c.wsse("Base64 Nonce in groups of 4", 1, doc(nonce=n16, nonce_text=" ".join(
        b64(n16)[i:i + 4] for i in range(0, 24, 4))), U, P)
    c.wsse("PasswordDigest value with a line break", 1, doc(
        nonce=n16, created=t0, value=pw_digest(n16, t0, P)[:14] + "\r\n" + pw_digest(n16, t0, P)[14:]),
        U, P)
    c.wsse("HexBinary Nonce", 1, doc(nonce=n16, nonce_text=n16.hex(), enc_type=HEXBIN), U, P)
    c.wsse("wsse:HexBinary Nonce, upper case", 1,
           doc(nonce=n16, nonce_text=n16.hex().upper(), enc_type="wsse:HexBinary"), U, P)
    c.wsse("wsse:Base64Binary Nonce", 1, doc(nonce=n16, enc_type="wsse:Base64Binary"), U, P)
    c.wsse("Base64 text under a HexBinary label is still read as Base64", 1,
           doc(nonce=n16, nonce_text=b64(n16), enc_type=HEXBIN), U, P)
    c.wsse("hex text without a HexBinary label", 0, doc(nonce=n16, nonce_text=n16.hex()), U, P)
    c.wsse("digest: Nonce and value in CDATA", 1, doc(
        nonce=n16, created=t0, nonce_text=f"<![CDATA[{b64(n16)}]]>",
        value=f"<![CDATA[{pw_digest(n16, t0, P)}]]>"), U, P)
    c.wsse("text: Nonce that is not Base64 is not used", 1,
           doc(mode="text", nonce_text="550e8400-e29b-41d4-a716-446655440000"), U, P)
    c.wsse("text: malformed HexBinary Nonce is not used", 1,
           doc(mode="text", nonce_text="xyz", enc_type=HEXBIN), U, P)
    c.wsse("text: CDATA section", 1, doc(mode="text", pw_xml="<![CDATA[secret]]>"), U, P)
    raw = "a<b>&\"c'd"
    c.wsse("text: CDATA keeps markup characters", 1,
           envelope(username_token(rng, U, raw, mode="text", pw_xml=f"<![CDATA[{raw}]]>")), U, raw)
    c.wsse("text: comment inside the value", 1, doc(mode="text", pw_xml="sec<!-- x -->ret"), U, P)
    c.wsse("user name split by a comment", 1, doc(user_xml="ad<!-- x -->min"), U, P)
    for i in range(200):                                  # random encodings of the same token
        nonce = rbytes(rng, rng.choice([8, 16, 20, 32, 57, 58, 64, 96]))
        hexenc = rng.random() < 0.3
        text = wrap_hex(rng, nonce) if hexenc else wrap_b64(rng, nonce)
        if rng.random() < 0.2:
            text = f"<![CDATA[{text}]]>"
        enc = (rng.choice([HEXBIN, "wsse:HexBinary", "HexBinary"]) if hexenc else
               rng.choice([B64BIN, "wsse:Base64Binary", None]))
        p, u = rng.choice(PREFIXES)
        tok = username_token(rng, U, P, p=p, u=u, nonce=nonce, nonce_text=text, enc_type=enc,
                             q=rng.choice(['"', "'"]), sep=rng.choice(["", "\n  "]))
        c.wsse("random Nonce encoding", 1, envelope(tok, p=p), U, P)
        c.wsse("random Nonce encoding, wrong password", 0, envelope(tok, p=p), U, P + "x")

    for i in range(600):                                  # random tokens, Python-built digests
        user, pw = rand_text(rng, 1, 30), rand_text(rng, 0, 30)
        p, u = rng.choice(PREFIXES)
        mode = rng.choice(["digest", "digest", "text"])
        d = rng.randint(-600, 600)
        created = iso(NOW + d, rng.choice(["", "", ".5", ".123", ".000001"]),
                      rng.choice(["Z", "Z", "+00:00", "+05:30", "-08:00", "+14:00", "-12:00", ""]))
        skew = rng.choice([300, 300, 60, 0])
        ok = skew == 0 or abs(d) <= skew
        tok = username_token(rng, user, pw, p=p, u=u, mode=mode, created=created,
                             sep=rng.choice(["", "\n  "]), q=rng.choice(['"', "'"]),
                             attrs=rng.random() < 0.3)
        c.wsse(f"random {mode} token", 1 if ok else 0, envelope(tok, p=p), user, pw, skew=skew)
        if ok:
            c.wsse(f"random {mode} token, wrong password", 0, envelope(tok, p=p), user, pw + "x",
                   skew=skew)

    for _ in range(300):                                  # calendar arithmetic, 1970..2100
        t = rng.randrange(0, 4102444800)
        created = iso(t, zone=rng.choice(["Z", "+03:00", "-04:30"]))
        dt = rng.choice([0, 3, -3, 10, -10, 11, -11, 100000])
        c.wsse("date arithmetic", 1 if abs(dt) <= 10 else 0, doc(created=created), U, P,
               now=t + dt, skew=10)
    for y, m, d in [(2000, 2, 29), (2024, 2, 29), (2100, 2, 28), (2100, 3, 1), (1972, 12, 31),
                    (2038, 1, 19), (2106, 2, 7), (1970, 1, 1)]:
        t = calendar.timegm((y, m, d, 12, 34, 56, 0, 0, 0))
        c.wsse(f"date {y}-{m:02}-{d:02}", 1, doc(created=iso(t)), U, P, now=t, skew=1)
        c.wsse(f"date {y}-{m:02}-{d:02} + 2 s", 0, doc(created=iso(t)), U, P, now=t + 2, skew=1)
    for bad in ["2100-02-29T00:00:00Z", "2023-02-29T00:00:00Z", "2026-04-31T00:00:00Z",
                "2026-11-28T24:00:00Z", "2026-11-28T10:60:00Z", "2026-11-28 10:00:00Z",
                "2026-11-28T10:00:00+5:30", "2026-11-28T10:00:00+15:00", "2026-11-28T10:00:00.Z"]:
        c.wsse(f"not a dateTime: {bad}", 1, doc(created=bad), U, P, now=0, skew=1)


# ====================================================================== fuzz
def fuzz_cases(c, rng):
    U, P = "admin", "secret"
    for _ in range(3000):
        p, u = rng.choice(PREFIXES)
        base = envelope(username_token(rng, U, P, p=p, u=u, mode=rng.choice(["digest", "text"])),
                        p=p).encode()
        c.wsse("mutated SOAP", ANY, mutate(rng, base), U, P)
    for _ in range(200):
        c.wsse("random bytes", ANY, bytes(rng.randrange(1, 256) for _ in range(rng.randrange(4000))),
               U, P)
    for _ in range(3000):
        resp = digest_response(U, "cam", P, "GET", "/x", "N", "auth", "00000001", "c")
        hdr = digest_header(dparams(U, "cam", "N", "/x", resp, cnonce="c", rng=rng), rng)
        c.digest("mutated header", ANY, mutate(rng, hdr.encode()), "GET", U, P, "cam", "N")
        c.basic("mutated header", ANY, mutate(rng, ("Basic " + b64(f"{U}:{P}")).encode()), U, P)


def main() -> int:
    exe = sys.argv[1]
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else random.randrange(1 << 32)
    rng = random.Random(seed)
    c = Cases()
    basic_cases(c, rng)
    digest_cases(c, rng)
    wsse_cases(c, rng)
    fuzz_cases(c, rng)
    proc = subprocess.run([exe, "--serve"], input=b"".join(r for _, _, _, r in c.items),
                          capture_output=True, timeout=1200)
    answers = proc.stdout.decode(errors="replace").splitlines()
    if proc.returncode != 0 or len(answers) != len(c.items):
        print(f"test_auth.py: test_auth --serve exited {proc.returncode} after "
              f"{len(answers)}/{len(c.items)} answers")
        print(proc.stderr.decode(errors="replace")[-4000:])
        return 1
    bad, groups = 0, {}
    for (group, label, want, req), got in zip(c.items, answers):
        ok = got in ("-1", "0", "1") if want == ANY else got == str(want)
        n_ok, n = groups.get(group, (0, 0))
        groups[group] = (n_ok + ok, n + 1)
        if not ok:
            bad += 1
            if bad <= 15:
                print(f"FAIL [{group}] {label}: want {want}, got {got}\n     {req[:300]!r}")
    summary = ", ".join(f"{g} {k}/{n}" for g, (k, n) in groups.items())
    print(f"test_auth.py (seed {seed}): {len(c.items) - bad}/{len(c.items)} passed [{summary}]")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
