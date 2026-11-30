#!/usr/bin/env python3
"""Differential test of onvifd's SSH key parser (ssh_key_parse, via harness.c) against OpenSSH's
ssh-keygen -lf. Standard library only.

usage: python3 -I fuzz_sshkeys.py HARNESS WORKDIR [SEED] [ROUNDS]

Safety property (any violation fails the run): whenever onvifd ACCEPTS a line under the add_key
rules (strict), the line it would store
  - is exactly "type base64[ comment]": a known type, canonical base64, one space each, printable
    ASCII, comment <= 64 characters without tabs - no options, no second line, nothing dropbear
    could read differently;
  - is read by ssh-keygen -lf as exactly one key with onvifd's fingerprint and bit count;
  - and the pasted line itself names the same key for ssh-keygen (or ssh-keygen refuses it).
Also checked: every refusal changes nothing, a valid key is never refused because of harmless
whitespace, and listing (lenient) mode agrees with strict mode on every accepted line.
Divergences that are allowed by design are counted and printed (e.g. onvifd does not check that
an ECDSA point is on its curve - dropbear does, when the key is used).
"""
import base64, os, random, re, struct, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

HARNESS, W = sys.argv[1], sys.argv[2]
SEED = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else random.randrange(1 << 30)
ROUNDS = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else 40
rnd = random.Random(SEED)
TYPES = ["ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa",
         "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com"]
os.makedirs(W, exist_ok=True)
fails, notes = [], {}


def fail(msg, line):
    fails.append(f"{msg}: {line[:160]!r}")


examples = {}


def note(kind, line=""):
    notes[kind] = notes.get(kind, 0) + 1
    examples.setdefault(kind, [])
    if len(examples[kind]) < 3:
        examples[kind].append(line if len(line) < 200 else line[:90] + ' ... ' + line[-90:])


class Harness:
    def __init__(self):
        self.p = subprocess.Popen([HARNESS], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def ask(self, mode, s):
        self.p.stdin.write(f"{mode} {s.encode('latin-1').hex()}\n")
        self.p.stdin.flush()
        out = self.p.stdout.readline().rstrip("\n").split("\t")
        if mode == "F":
            n = int(out[1])
            return [self.p.stdout.readline().rstrip("\n").split("\t")[1:] for _ in range(min(n, 16))]
        if out[0] == "OK":
            return {"type": out[1], "fp": out[2], "bits": int(out[3]), "options": out[4] == "1",
                    "norm": bytes.fromhex(out[5]).decode("latin-1")}
        return {"err": out[1] if len(out) > 1 else "?"}


H = Harness()


def keygen_l(line, tag):
    """[(bits, fp)] for every key ssh-keygen -lf reads from a file holding `line`"""
    p = f"{W}/l{tag}.pub"
    with open(p, "wb") as f:
        f.write(line.encode("latin-1") + b"\n")
    r = subprocess.run(["ssh-keygen", "-lf", p], capture_output=True, text=True)
    keys = []
    for l in r.stdout.splitlines():
        m = re.match(r"(\d+) (SHA256:[A-Za-z0-9+/]+) ", l)
        if m:
            keys.append((int(m.group(1)), m.group(2)))
    return keys


def sshstr(b):
    return struct.pack(">I", len(b)) + b


def mpint(v):
    """the content of an SSH mpint (minimal, a 0x00 in front of a high bit)"""
    b = v.to_bytes((v.bit_length() + 7) // 8, "big") if v else b""
    return b"\0" + b if b and b[0] & 0x80 else b


def mk(typ, fields, comment=""):
    blob = b"".join(sshstr(x) for x in [typ.encode()] + fields)
    return typ + " " + base64.b64encode(blob).decode() + (" " + comment if comment else "")


def rsa_line(bits, e=65537, comment="rsa"):
    n = rnd.getrandbits(bits) | (1 << (bits - 1)) | 1
    return mk("ssh-rsa", [mpint(e), mpint(n)], comment)


def gen(name, typ, bits=None):
    p = f"{W}/{name}"
    for x in (p, p + ".pub"):
        if os.path.exists(x):
            os.unlink(x)
    a = ["ssh-keygen", "-q", "-t", typ, "-N", "", "-C", f"{name}@fuzz", "-f", p] + (["-b", str(bits)] if bits else [])
    subprocess.run(a, check=True)
    return open(p + ".pub").read().strip()


def fields(line):
    raw, f = base64.b64decode(line.split()[1]), []
    while raw:
        n = struct.unpack(">I", raw[:4])[0]
        f.append(raw[4:4 + n])
        raw = raw[4 + n:]
    return f


# ------------------------------------------------------------------ base keys (all accepted)
base = [gen("ed", "ed25519"), gen("e256", "ecdsa", 256), gen("e384", "ecdsa", 384), gen("e521", "ecdsa", 521),
        gen("r2048", "rsa", 2048), gen("r3072", "rsa", 3072), gen("r4096", "rsa", 4096)]
sk = gen("sksrc", "ed25519"), gen("skec", "ecdsa", 256)
base += [mk("sk-ssh-ed25519@openssh.com", [fields(sk[0])[1], b"ssh:"], "token"),
         mk("sk-ecdsa-sha2-nistp256@openssh.com", [b"nistp256", fields(sk[1])[2], b"ssh:"], "token2"),
         rsa_line(2048), rsa_line(8192), rsa_line(2049, 3), rsa_line(6000, (1 << 31) + 11)]
must_refuse = [rsa_line(2047), rsa_line(8193), rsa_line(1024), rsa_line(2048, 65536), rsa_line(2048, 1)]

checked = 0


def check_line(line, expect=None):
    """run one input through onvifd (strict + lenient) and compare with ssh-keygen"""
    global checked
    checked += 1
    r = H.ask("S", line)
    if expect == "accept" and "err" in r:
        fail(f"valid key refused ({r['err']})", line)
    if expect == "refuse" and "err" not in r:
        fail("must be refused but was accepted", line)
    if "err" in r:
        return r
    n = r["norm"]
    m = re.fullmatch(r"([a-z0-9@.-]+) ([A-Za-z0-9+/]+={0,2})(?: ([ -~]{1,64}))?", n)
    if not m or m.group(1) not in TYPES or "\t" in n:
        fail(f"stored line is not 'type base64[ comment]': {n!r}", line)
        return r
    try:
        blob = base64.b64decode(m.group(2), validate=True)
    except Exception:
        fail("stored base64 does not decode", line)
        return r
    if base64.b64encode(blob).decode() != m.group(2):
        fail("stored base64 is not canonical", line)
    if r["options"]:
        fail("strict mode reported options", line)
    r["kg_norm"] = keygen_l(n, "n")
    if r["kg_norm"] != [(r["bits"], r["fp"])]:
        if r["type"].startswith("ecdsa") or r["type"].startswith("sk-ecdsa"):
            note("ECDSA point not on its curve: accepted by onvifd, refused by ssh-keygen (dropbear refuses it at login)", line)
        else:
            fail(f"ssh-keygen reads the stored line as {r['kg_norm']}, onvifd says {(r['bits'], r['fp'])}", line)
    if "\n" not in line and "\r" not in line:
        orig = keygen_l(line, "o")
        if orig and orig != [(r["bits"], r["fp"])]:
            fail(f"ssh-keygen reads the pasted line as another key {orig}", line)
        elif not orig:
            pb = (line.split() + ["", ""])[1]
            if r["type"].startswith(("ecdsa", "sk-ecdsa")) and r["kg_norm"] != [(r["bits"], r["fp"])]:
                pass                                        # counted above
            elif pb != m.group(2):
                note("non-canonical base64 (unused low bits set): ssh-keygen refuses the pasted line, "
                     "onvifd stores the canonical encoding of the same key", line)
            elif re.search(r"[	]|  ", line.strip()):
                note("tabs / several spaces between the fields: ssh-keygen refuses, onvifd normalizes", line)
            else:
                note("ssh-keygen refuses the pasted line, onvifd accepts it", line)
    le = H.ask("L", line)
    if "err" in le or (le["fp"], le["bits"], le["type"]) != (r["fp"], r["bits"], r["type"]):
        fail(f"lenient mode disagrees: {le}", line)
    return r


B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def mutate(line):
    t, b, c = (line.split(" ", 2) + [""])[:3]
    k = rnd.randrange(22)
    if k == 0:                                   # substitute one base64 character
        i = rnd.randrange(len(b.rstrip("=")))
        b = b[:i] + rnd.choice(B64) + b[i + 1:]
    elif k == 1:                                 # truncate the base64
        b = b[:rnd.randrange(1, len(b))]
    elif k == 2:                                 # insert a random byte anywhere
        s = f"{t} {b} {c}".rstrip()
        i = rnd.randrange(len(s) + 1)
        return s[:i] + chr(rnd.choice([0x01, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1b, 0x20, 0x22, 0x23, 0x2c, 0x3d, 0x5c,
                                        0x7f, 0x80, 0xa0, 0xe9, 0xff, rnd.randrange(1, 256)])) + s[i:]
    elif k == 3:                                 # padding games
        b = rnd.choice([b.rstrip("="), b + "=", b + "==", b.rstrip("=") + "A", b.replace("=", "A"), "=" + b,
                        b[:len(b) // 2] + "=" + b[len(b) // 2:]])
    elif k == 4:                                 # non-canonical last data character
        s = b.rstrip("=")
        pad = len(b) - len(s)
        if pad:
            v = B64.index(s[-1])
            keep = 0x3C if pad == 1 else 0x30
            s = s[:-1] + B64[(v & keep) | rnd.randrange(1, 4 if pad == 1 else 16)]
            b = s + "=" * pad
    elif k == 5:                                 # options prefix
        return rnd.choice(['command="id" ', "restrict ", 'from="1.2.3.4" ', "no-pty,no-agent-forwarding ",
                           'environment="A=B" ', "cert-authority ", 'permitopen="x:1" ', "x ", '"" ',
                           'command="a\\" b" ']) + line
    elif k == 6:                                 # another (known or unknown) type name
        t = rnd.choice(TYPES + ["ssh-dss", "ssh-ed25519-cert-v01@openssh.com", "ecdsa-sha2-nistp224", "rsa-sha2-256",
                                "SSH-ED25519", "ssh-ed25519 ", "", "ssh-rsa\t"])
    elif k == 7:                                 # comment length / content
        c = "".join(rnd.choice([chr(x) for x in range(0x20, 0x7f)]) for _ in range(rnd.choice([0, 1, 63, 64, 65, 80, 200])))
    elif k == 8:                                 # whitespace around and between
        ws = lambda: rnd.choice([" ", "  ", "\t", " \t ", "\r", "\r\n", "\n", ""])
        return ws() + t + ws() + b + (ws() + c if c else "") + ws()
    elif k == 9:                                 # a second key line glued on
        return line + rnd.choice(["\n", "\r", "\r\n", "\x0b", "\x0c", " "]) + rnd.choice(base)
    elif k == 10:                                # blob surgery: append / drop bytes
        raw = base64.b64decode(b)
        raw = rnd.choice([raw + os.urandom(rnd.randrange(1, 5)), raw[:-rnd.randrange(1, 5)], raw[:4] + raw[4:]])
        b = base64.b64encode(raw).decode()
    elif k == 11:                                # length field lies
        raw = bytearray(base64.b64decode(b))
        off = 0
        for _ in range(rnd.randrange(0, 3)):
            if off + 4 > len(raw):
                break
            off += 4 + struct.unpack(">I", raw[off:off + 4])[0]
        if off + 4 <= len(raw):
            raw[off:off + 4] = struct.pack(">I", rnd.choice([0, 1, 0x7FFFFFFF, 0xFFFFFFFF,
                                                             struct.unpack(">I", raw[off:off + 4])[0] + rnd.choice([-1, 1])]))
        b = base64.b64encode(bytes(raw)).decode()
    elif k == 12:                                # whole line very long
        c = c + " " + "y" * rnd.choice([1900, 2100, 3100, 5000])
    elif k == 13:                                # type inside the blob changed
        raw = base64.b64decode(b)
        f = fields(line)
        nt = rnd.choice(TYPES).encode()
        raw = sshstr(nt) + raw[4 + len(f[0]):]
        b = base64.b64encode(raw).decode()
    elif k == 14:                                # mpint encodings for RSA
        if t == "ssh-rsa":
            f = fields(line)
            e, n = f[1], f[2]
            ch = rnd.randrange(4)
            if ch == 0:
                n = b"\0" + n                    # non-minimal (extra zero)
            elif ch == 1:
                n = bytes([n[0] | 0x80]) + n[1:] if n[0] != 0 else n[1:]   # negative
            elif ch == 2:
                e = b"\0" + e
            else:
                e = b""
            b = base64.b64encode(sshstr(b"ssh-rsa") + sshstr(e) + sshstr(n)).decode()
    elif k == 15:                                # sk application string
        if t.startswith("sk-"):
            f = fields(line)
            app = rnd.choice([b"", b"ssh:\x01", b"a" * 256, b"a" * 255, "ssh:é".encode(), b"ssh:x y"])
            b = base64.b64encode(b"".join(sshstr(x) for x in f[:-1] + [app])).decode()
    elif k == 16:                                # ecdsa curve name / point prefix
        if "nistp" in t:
            f = fields(line)
            i = 1 if t.startswith("ecdsa") else 1
            f[i] = rnd.choice([b"nistp256", b"nistp384", b"nistp521", b"nistp224", b""])
            if rnd.random() < 0.5:
                f[i + 1] = bytes([rnd.choice([2, 3, 4, 5])]) + f[i + 1][1:]
            b = base64.b64encode(b"".join(sshstr(x) for x in f)).decode()
    elif k == 17:                                # quotes / backslashes / '#' in the comment
        c = rnd.choice(['"', '\\', '#', 'a"b', 'x\\"y', '# x', 'command="id"', '\\\\'])
    elif k == 18:                                # leading '#'
        return "#" + line
    elif k == 19:                                # base64 with whitespace inside
        i = rnd.randrange(1, len(b))
        b = b[:i] + rnd.choice([" ", "\t"]) + b[i:]
    elif k == 20:                                # lower/upper case of the base64
        b = b.swapcase()
    else:                                        # unchanged (with a fresh comment)
        c = rnd.choice(["", "a", "user@host", "x" * 64])
    return f"{t} {b}" + (f" {c}" if c else "")


for line in base:
    check_line(line, "accept")
for line in must_refuse:
    check_line(line, "refuse")
for line in base:                                 # harmless whitespace never refuses a valid key
    t, b, c = (line.split(" ", 2) + [""])[:3]
    for v in (f"  {line}  ", f"{line}\r\n", f"\t{t}\t{b}\t{c}".rstrip(), f"{t}   {b}" + (f"   {c}" if c else "")):
        check_line(v, "accept" if "\t" not in c else None)

work = []
for _ in range(ROUNDS):
    for line in base:
        s = line
        for _ in range(rnd.choice([1, 1, 1, 2, 3])):
            try:
                s = mutate(s)
            except (ValueError, IndexError, struct.error):   # a step that needs a well-formed line
                pass
        work.append(s)
for s in work:
    check_line(s)

# The listing (GET /api/ssh, also what an edit keeps) must show exactly the key lines dropbear reads
# from a file: dropbear ends a line at '\n' AND at '\r', skips lines with a NUL byte or over 3000
# bytes, and '#' comment lines. Files of stored lines + such junk, joined by random line ends:
stored = [(H.ask("S", l)["norm"], H.ask("S", l)["fp"]) for l in base]
junk = ["", "# comment", "   ", "#ssh-ed25519 AAAA", "garbage line", "\t# indented comment"]
for _ in range(ROUNDS * 3):
    parts, want = [], []
    for _ in range(rnd.randrange(1, 12)):
        c = rnd.random()
        if c < 0.45:
            n, fp = rnd.choice(stored)
            parts.append(n)
            want.append(fp)
        elif c < 0.55:                               # a key line that dropbear skips: NUL byte inside
            n, _ = rnd.choice(stored)
            i = rnd.randrange(len(n) + 1)
            parts.append(n[:i] + "\0" + n[i:])
        elif c < 0.62:                               # over dropbear's 3000-byte line limit
            n, _ = rnd.choice(stored)
            parts.append(n + " " + "z" * (3001 - len(n)))
        elif c < 0.66:                               # dropbear: '\"' still toggles the quote, so its
            n, _ = rnd.choice(stored)                # option token never ends - no key on this line
            parts.append('command="x\\"y" ' + n)
        elif c < 0.70:                               # a valid options prefix: dropbear reads the key
            n, fp = rnd.choice(stored)
            parts.append(rnd.choice(["no-pty ", 'command="echo \\"hi\\"" ', "restrict,no-pty "]) + n)
            want.append(fp)
        else:
            parts.append(rnd.choice(junk))
    seps = [rnd.choice(["\n", "\r", "\r\n", "\n\n", "\r\r\n"]) for _ in parts]
    text = "".join(p + s for p, s in zip(parts, seps))
    if rnd.random() < 0.3:
        text = text.rstrip("\r\n")                   # no line end after the last line
    got = [k[1] for k in H.ask("F", text)]
    checked += 1
    if got != want[:16]:
        fail(f"listing {got} != the keys dropbear reads {want[:16]}", repr(text[:300]))

print(f"seed {SEED}: {checked} inputs checked, {len(fails)} failures")
for k, v in sorted(notes.items()):
    print(f"   allowed divergence ({v}x): {k}")
    for e in examples.get(k, []):
        print(f"      e.g. {e!r}")
for f in fails[:40]:
    print("FAIL", f)
sys.exit(1 if fails else 0)
