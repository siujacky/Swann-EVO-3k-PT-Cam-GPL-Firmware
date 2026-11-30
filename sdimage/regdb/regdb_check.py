#!/usr/bin/env python3
"""regdb_check.py - offline checks of regulatory.db / regulatory.db.p7s against the camera's kernel.

Usage (run with python3 -I; every input is treated as data):
  regdb_check.py --kernel KERNEL.bin --cert CERT.pem regulatory.db regulatory.db.p7s
  regdb_check.py --self-test            (negative cases: tampered db, foreign key, bad header ...)

What it checks, mirroring Linux 5.10 net/wireless/reg.c + crypto/asymmetric_keys/pkcs7_*.c:
  1. the kernel (stock zImage, LZMA payload unpacked here) embeds CERT byte for byte: that is the
     only regulatory key a 5.10.130 kernel built with CFG80211_USE_KERNEL_REGDB_KEYS trusts
     (boot log: "cfg80211: Loaded X.509 cert 'sforshee: 00b28ddf47aef9cea7'");
  2. the detached PKCS#7 signature verifies over regulatory.db with the public key of CERT only
     (openssl -nointern: the certificate inside the .p7s is ignored);
  3. the PKCS#7 properties the kernel enforces for VERIFYING_UNSPECIFIED_SIGNATURE: content type
     pkcs7-data, SignedData / SignerInfo version 1 or 3, an RSA signer whose issuer and serial are
     CERT's, a digest the kernel has (sha256 here), signingTime (if present) inside CERT's validity;
  4. valid_regdb(): magic "RGDB", version 20, and every country / collection / rule / WMM pointer
     inside the file with the mandatory fields present.
Exit status 0 = all checks passed.
"""
import argparse
import datetime
import hashlib
import lzma
import os
import re
import struct
import subprocess
import sys
import tempfile

FWDB_MAGIC = 0x52474442
FWDB_VERSION = 20


def die(msg):
    print("FAIL: " + msg)
    sys.exit(1)


def run(cmd, data=None):
    p = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return p.returncode, p.stdout, p.stderr


# ------------------------------------------------------------------ kernel image
def kernel_image(path):
    """Unpack the LZMA payload of an ARM zImage (the stock kernel partition dump)."""
    z = open(path, "rb").read()
    magic, start, end = struct.unpack_from("<III", z, 0x24)
    if magic != 0x016F2818:
        raise ValueError("%s: not an ARM zImage" % path)
    i = 0
    while True:
        i = z.find(b"\x5d\x00\x00", i, end)
        if i < 0:
            raise ValueError("%s: no LZMA payload found" % path)
        try:
            out = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(z[i:end], max_length=64 << 20)
            if len(out) > (1 << 20) and b"Linux version " in out:
                return out
        except lzma.LZMAError:
            pass
        i += 1


def cert_der(pem_path):
    rc, out, err = run(["openssl", "x509", "-in", pem_path, "-outform", "DER"])
    if rc != 0 or not out:
        raise ValueError("%s: not a PEM certificate: %s" % (pem_path, err.decode(errors="replace")))
    return out


def cert_info(pem_path):
    rc, out, _ = run(["openssl", "x509", "-in", pem_path, "-noout", "-serial", "-issuer",
                      "-subject", "-startdate", "-enddate", "-dateopt", "iso_8601"])
    if rc != 0:
        rc, out, _ = run(["openssl", "x509", "-in", pem_path, "-noout", "-serial", "-issuer",
                          "-subject", "-startdate", "-enddate"])
    txt = out.decode()
    info = {}
    for line in txt.splitlines():
        k, _, v = line.partition("=")
        info[k.strip()] = v.strip()
    for k in ("notBefore", "notAfter"):
        info[k] = parse_time(info[k])
    info["serial_int"] = int(info["serial"], 16)
    return info


def parse_time(s):
    s = s.strip()
    for fmt in ("%Y-%m-%d %H:%M:%SZ", "%b %d %H:%M:%S %Y GMT", "%b  %d %H:%M:%S %Y GMT"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            pass
    raise ValueError("unknown time format: %r" % s)


# ------------------------------------------------------------------ PKCS#7
def verify_signature(db_path, p7s_path, pem_path):
    """True if the detached signature verifies with pem_path's key alone."""
    rc, out, err = run(["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-in", p7s_path,
                        "-content", db_path, "-certfile", pem_path, "-nointern", "-noverify",
                        "-out", os.devnull])
    return rc == 0, (out + err).decode(errors="replace").strip()


def p7s_properties(p7s_path):
    rc, out, err = run(["openssl", "cms", "-cmsout", "-print", "-inform", "DER", "-in", p7s_path,
                        "-noout"])
    if rc != 0:
        raise ValueError("cannot parse %s: %s" % (p7s_path, err.decode(errors="replace")))
    t = out.decode()
    props = {}
    m = re.search(r"contentType: (\S+)", t)
    props["contentType"] = m.group(1) if m else None
    m = re.search(r"eContentType: (\S+)", t)
    props["eContentType"] = m.group(1) if m else None
    versions = re.findall(r"^\s*version: (\d+)", t, re.M)
    props["versions"] = [int(v) for v in versions]
    m = re.search(r"signerInfos:\s*\n\s*version: (\d+)\s*\n\s*d\.issuerAndSerialNumber:\s*\n\s*issuer: ?(.*)\n\s*serialNumber: (\S+)", t)
    if m:
        props["signer_version"] = int(m.group(1))
        props["signer_issuer"] = m.group(2).strip()
        sn = m.group(3)
        props["signer_serial"] = int(sn, 16) if sn.lower().startswith("0x") else int(sn)
    m = re.search(r"digestAlgorithm:\s*\n\s*algorithm: (\S+)", t.split("signerInfos:")[-1])
    props["digest"] = m.group(1) if m else None
    m = re.search(r"signatureAlgorithm:\s*\n\s*algorithm: (\S+)", t.split("signerInfos:")[-1])
    props["sigalg"] = m.group(1) if m else None
    m = re.search(r"object: signingTime.*?\n\s*set:\s*\n\s*UTCTIME:(.*)", t)
    props["signingTime"] = parse_time(m.group(1)) if m else None
    return props


# ------------------------------------------------------------------ valid_regdb() of Linux 5.10
def be16(d, o):
    return struct.unpack_from(">H", d, o)[0]


def valid_wmm(d, ptr):
    for i in range(8):                      # 4 client + 4 AP access categories
        ecw, aifsn = d[ptr + 4 * i], d[ptr + 4 * i + 1]
        cw_min = (1 << ((ecw & 0xF0) >> 4)) - 1
        cw_max = (1 << (ecw & 0x0F)) - 1
        if cw_min >= cw_max or aifsn < 1:
            return False
    return True


def valid_rule(d, rule_ptr):
    off = rule_ptr << 2
    if off + 1 > len(d):
        return False
    rlen = d[off]
    if rlen < 16:                           # offsetofend(struct fwdb_rule, max_bw)
        return False
    if rlen >= 20:                          # offsetofend(struct fwdb_rule, wmm_ptr)
        if off + 20 > len(d):
            return False
        wmm = be16(d, off + 18) << 2
        if wmm + 32 > len(d) or not valid_wmm(d, wmm):
            return False
    return True


def rules_of(d, coll_ptr):
    off = coll_ptr << 2
    clen, n = d[off], d[off + 1]
    base = off + ((clen + 1) & ~1)
    out = []
    for i in range(n):
        r = be16(d, base + 2 * i) << 2
        rlen, flags, eirp = d[r], d[r + 1], be16(d, r + 2)
        start, end, bw = struct.unpack_from(">III", d, r + 4)
        out.append((start, end, bw, eirp, flags))
    return out


def valid_regdb(d):
    """The kernel's valid_regdb() minus the signature part; returns (ok, reason, countries)."""
    if len(d) < 8:
        return False, "shorter than the header", []
    magic, version = struct.unpack_from(">II", d, 0)
    if magic != FWDB_MAGIC:
        return False, "magic %#x is not RGDB" % magic, []
    if version != FWDB_VERSION:
        return False, "version %d is not %d" % (version, FWDB_VERSION), []
    countries = []
    off = 8
    while off + 4 <= len(d):
        alpha2 = d[off:off + 2].decode("latin-1")
        coll_ptr = be16(d, off + 2)
        if coll_ptr == 0:
            break
        coff = coll_ptr << 2
        if coff + 2 > len(d):
            return False, "country %s: collection outside the file" % alpha2, countries
        clen, n = d[coff], d[coff + 1]
        if coff + ((clen + 1) & ~1) + 2 * n > len(d):
            return False, "country %s: rule pointers outside the file" % alpha2, countries
        if clen < 3:                        # offsetofend(struct fwdb_collection, dfs_region)
            return False, "country %s: collection too short" % alpha2, countries
        base = coff + ((clen + 1) & ~1)
        for i in range(n):
            if not valid_rule(d, be16(d, base + 2 * i)):
                return False, "country %s: invalid rule %d" % (alpha2, i), countries
        countries.append((alpha2, coll_ptr))
        off += 4
    return True, "ok", countries


# ------------------------------------------------------------------ main check
def check(kernel, pem, db_path, p7s_path, quiet=False):
    """Returns a list of failed check names (empty = all passed)."""
    failed = []

    def ok(name, cond, detail=""):
        if not quiet:
            print("  %-4s %s%s" % ("ok" if cond else "FAIL", name, (": " + detail) if detail else ""))
        if not cond:
            failed.append(name)

    der = cert_der(pem)
    ci = cert_info(pem)
    if kernel:
        img = kernel_image(kernel)
        hits = [m.start() for m in re.finditer(re.escape(der), img)]
        ok("kernel embeds this certificate (DER, %d bytes)" % len(der), len(hits) == 1,
           "kernel %s, image sha256 %s, offset %s" % (os.path.basename(kernel),
                                                       hashlib.sha256(img).hexdigest()[:16],
                                                       [hex(h) for h in hits]))
    db = open(db_path, "rb").read()
    good, msg = verify_signature(db_path, p7s_path, pem)
    ok("PKCS#7 signature over regulatory.db verifies with this key alone", good, msg.splitlines()[0] if msg else "")
    p = p7s_properties(p7s_path)
    ok("content type pkcs7-data (kernel: 'Invalid unspecified sig (not pkcs7-data)')",
       p.get("eContentType") == "pkcs7-data", str(p.get("eContentType")))
    vers = [p["versions"][0] if p["versions"] else None, p.get("signer_version")]
    ok("SignedData and SignerInfo version 1 or 3", all(v in (1, 3) for v in vers), str(vers))
    ok("signer = the certificate's issuer and serial",
       p.get("signer_serial") == ci["serial_int"] and p.get("signer_issuer", "").replace(" ", "") ==
       ci["issuer"].replace(" ", ""),
       "issuer %s serial %s" % (p.get("signer_issuer"), hex(p["signer_serial"]) if "signer_serial" in p else None))
    ok("digest sha256 (built into the kernel: sha256_generic)", p.get("digest") == "sha256", str(p.get("digest")))
    ok("RSA signature (built into the kernel: rsa + pkcs1pad)", p.get("sigalg") in ("rsaEncryption", "sha256WithRSAEncryption"),
       str(p.get("sigalg")))
    st = p.get("signingTime")
    ok("signingTime inside the certificate's validity", st is None or ci["notBefore"] <= st <= ci["notAfter"],
       "%s in [%s, %s]" % (st, ci["notBefore"].date(), ci["notAfter"].date()))
    v, why, countries = valid_regdb(db)
    ok("valid_regdb(): header and all country / rule / WMM pointers", v,
       "%s, %d countries, %d bytes" % (why, len(countries), len(db)))
    if v and not quiet:
        world = [c for c in countries if c[0] == "00"]
        if world:
            print("       world (00) rules: " + "; ".join(
                "%g-%g MHz @%g MHz %g mBm flags %#x" % (s / 1000, e / 1000, b / 1000, eirp, f)
                for s, e, b, eirp, f in rules_of(db, world[0][1])))
    return failed


def self_test(kernel, pem, db_path, p7s_path):
    """Each broken variant must fail at least one check; the original must pass."""
    print("self-test: the shipped pair must pass")
    if check(kernel, pem, db_path, p7s_path, quiet=True):
        die("the shipped regulatory.db / .p7s do not pass")
    print("  ok   shipped pair passes")
    db = open(db_path, "rb").read()
    results = []
    with tempfile.TemporaryDirectory() as t:
        def variant(name, data=None, p7s=None, cert=None, expect=None):
            dp = os.path.join(t, "db")
            open(dp, "wb").write(data if data is not None else db)
            f = check(None, cert or pem, dp, p7s or p7s_path, quiet=True)
            hit = bool(f) and (expect is None or any(expect in x for x in f))
            print("  %-4s %s -> fails: %s" % ("ok" if hit else "FAIL", name, "; ".join(f) or "nothing"))
            results.append(hit)

        flip = bytearray(db); flip[len(db) // 2] ^= 0x01
        variant("one bit of regulatory.db flipped", bytes(flip), expect="signature")
        variant("regulatory.db truncated by 4 bytes", db[:-4], expect="signature")
        bad = bytearray(db); bad[0:4] = b"XXXX"
        variant("wrong magic", bytes(bad), expect="valid_regdb")
        badv = bytearray(db); badv[4:8] = struct.pack(">I", 19)
        variant("wrong version", bytes(badv), expect="valid_regdb")
        # a foreign key: a throw-away RSA key + self-signed cert signs the same database
        key, crt, sig = (os.path.join(t, n) for n in ("k.pem", "c.pem", "s.p7s"))
        rc, _, err = run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key,
                          "-out", crt, "-days", "2", "-subj", "/CN=not-the-kernel-key"])
        if rc != 0:
            die("openssl req: " + err.decode())
        rc, _, err = run(["openssl", "smime", "-sign", "-signer", crt, "-inkey", key, "-in", db_path,
                          "-nosmimecap", "-binary", "-outform", "DER", "-out", sig])
        if rc != 0:
            die("openssl smime -sign: " + err.decode())
        variant("same database signed by a foreign key, checked with the kernel's key", p7s=sig, expect="signature")
        good, _ = verify_signature(db_path, sig, crt)
        print("  %-4s   (the foreign signature itself is valid with its own key: %s)" % ("ok" if good else "FAIL", good))
        results.append(good)
    if not all(results):
        die("a broken variant passed")
    print("self-test: all broken variants rejected")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--kernel", help="stock kernel partition dump (zImage), e.g. dump/sd/kernel.bin")
    ap.add_argument("--cert", required=True, help="PEM certificate the kernel should trust")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("db")
    ap.add_argument("p7s")
    a = ap.parse_args()
    print("regdb_check: %s (%d bytes, sha256 %s), %s" % (a.db, os.path.getsize(a.db),
          hashlib.sha256(open(a.db, "rb").read()).hexdigest(), a.p7s))
    failed = check(a.kernel, a.cert, a.db, a.p7s)
    if failed:
        die("%d check(s) failed" % len(failed))
    print("regdb_check: all checks passed")
    if a.self_test:
        self_test(a.kernel, a.cert, a.db, a.p7s)


if __name__ == "__main__":
    main()
