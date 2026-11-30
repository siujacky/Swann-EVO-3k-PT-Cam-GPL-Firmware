#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""ABI checks for the cctv-sd C runtime (run with python3 -I; needs binutils' readelf).

  abi_compare.py sets   STOCK_LIB NEW_LIB          libc / ld.so / libgcc_s: new is a superset of stock
  abi_compare.py resolve ROOT PROG [PROG...]       simulate uClibc ld.so: every import of every
                         [--libpath DIR:DIR] [--preload LIB] [--providers OUT]
  abi_compare.py shim   SHIM APP STOCK_LIBSTDCXX   the shim exports exactly what the app imports

Paths for "resolve" are inside ROOT (a rootfs tree, e.g. /mnt/app/swann_2505ac). Exit status 0 = all
checks passed, 1 = a check failed (the reason is printed), 2 = usage error.
"""
import os
import re
import subprocess
import sys

READELF = os.environ.get("READELF", "readelf")
SYM_RE = re.compile(r"^\s*(\d+):\s+([0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+|\d+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*(.*)$")


def readelf(*args):
    return subprocess.run([READELF, "-W", *args], check=True, capture_output=True, text=True).stdout


class Elf:
    def __init__(self, path):
        self.path = path
        self.syms = []          # dicts: name, ver, default, value, size, type, bind, ndx
        for line in readelf("--dyn-syms", path).splitlines():
            m = SYM_RE.match(line)
            if not m or not m.group(8):
                continue
            _, val, size, typ, bind, _vis, ndx, name = m.groups()
            name = re.sub(r" \(\d+\)$", "", name.strip())
            ver, default = None, False
            if "@@" in name:
                name, ver = name.split("@@", 1)
                default = True
            elif "@" in name:
                name, ver = name.split("@", 1)
            self.syms.append(dict(name=name, ver=ver, default=default, value=int(val, 16),
                                  size=int(size, 0), type=typ, bind=bind, ndx=ndx))
        dyn = readelf("-d", path)
        self.needed = re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dyn)
        so = re.findall(r"\(SONAME\)\s+Library soname: \[([^\]]+)\]", dyn)
        self.soname = so[0] if so else None
        self.flags = " ".join(re.findall(r"\(FLAGS\)\s+(.*)", dyn))
        self.flags1 = " ".join(re.findall(r"\(FLAGS_1\)\s+Flags: (.*)", dyn))
        self.textrel = "TEXTREL" in dyn
        self.verdefs, self.verdef_parents, self.verneed = [], {}, {}
        cur, sect = None, None
        for line in readelf("-V", path).splitlines():
            if line.startswith("Version definition"):
                sect = "d"
            elif line.startswith("Version needs"):
                sect = "r"
            elif line.startswith("Version symbols"):
                sect = None
            if sect == "d":
                m = re.search(r"Flags: (\S+)\s+Index: \d+\s+Cnt: \d+\s+Name: (\S+)", line)
                if m:
                    cur = m.group(2)
                    if m.group(1) != "BASE":
                        self.verdefs.append(cur)
                m = re.search(r"Parent \d+: (\S+)", line)
                if m and cur:
                    self.verdef_parents.setdefault(cur, []).append(m.group(1))
            elif sect == "r":
                m = re.search(r"File: (\S+)", line)
                if m:
                    cur = m.group(1)
                    self.verneed[cur] = []
                m = re.search(r"Name: (\S+)\s+Flags", line)
                if m and cur:
                    self.verneed[cur].append(m.group(1))
        hdr = readelf("-h", path)
        self.eflags = re.search(r"Flags:\s+(.*)", hdr).group(1).strip()
        self.etype = re.search(r"Type:\s+(\S+)", hdr).group(1)

    def exports(self):
        """name -> symbol, for every definition the dynamic loader can bind to"""
        out = {}
        for s in self.syms:
            if s["ndx"] == "UND" or s["bind"] == "LOCAL":
                continue
            if s["value"] == 0 and s["type"] != "TLS":
                continue        # version-node symbols, absolute zeros: ld.so's check_match() skips them
            if s["type"] not in ("NOTYPE", "OBJECT", "FUNC", "COMMON", "TLS"):
                continue
            out.setdefault(s["name"], s)
        return out

    def imports(self):
        return [s for s in self.syms if s["ndx"] == "UND" and s["bind"] != "LOCAL" and s["name"]]


FAIL = []


def fail(msg):
    FAIL.append(msg)
    print("   FAIL: " + msg)


def cmp_exports(label, stock, new, allow_extra=True):
    se, ne = stock.exports(), new.exports()
    missing = sorted(set(se) - set(ne))
    extra = sorted(set(ne) - set(se))
    print(f"   {label}: stock {len(se)} exports, new {len(ne)}; missing {len(missing)}, extra {len(extra)}")
    if missing:
        fail(f"{label}: missing exports: {' '.join(missing)}")
    if extra:
        print(f"      extra (not in stock): {' '.join(extra)}")
        if not allow_extra:
            fail(f"{label}: unexpected extra exports")
    for n in sorted(set(se) & set(ne)):
        a, b = se[n], ne[n]
        for k in ("type", "bind"):
            if a[k] != b[k]:
                fail(f"{label}: {n}: {k} {a[k]} (stock) != {b[k]} (new)")
        if a["type"] in ("OBJECT", "TLS") and a["size"] != b["size"]:
            fail(f"{label}: {n}: object size {a['size']} (stock) != {b['size']} (new)")
        if (a["ver"], a["default"]) != (b["ver"], b["default"]):
            fail(f"{label}: {n}: version {a['ver']}{'@@' if a['default'] else '@'} != {b['ver']}")
    nobj = sum(1 for n in set(se) & set(ne) if se[n]["type"] in ("OBJECT", "TLS"))
    print(f"      type/binding/version identical for all common exports; {nobj} data objects with equal sizes")


def cmp_dynamic(label, stock, new):
    for k in ("soname", "needed", "flags", "flags1", "eflags", "etype", "textrel"):
        a, b = getattr(stock, k), getattr(new, k)
        if a != b:
            fail(f"{label}: {k}: {a!r} (stock) != {b!r} (new)")
    print(f"   {label}: soname {new.soname}, NEEDED {new.needed or '-'}, FLAGS '{new.flags or '-'}', "
          f"FLAGS_1 '{new.flags1 or '-'}', e_flags '{new.eflags}': identical" if not any(
              getattr(stock, k) != getattr(new, k) for k in ("soname", "needed", "flags", "flags1", "eflags"))
          else f"   {label}: dynamic section differs (see FAIL lines)")


def cmd_sets(stock_dir, new_dir):
    pairs = [("libc", "libuClibc-1.0.48.so"), ("ld.so", "ld-uClibc-1.0.48.so"), ("libgcc_s", "libgcc_s.so.1")]
    for label, f in pairs:
        s, n = Elf(os.path.join(stock_dir, f)), Elf(os.path.join(new_dir, f))
        print(f"== {label} ({f})")
        cmp_dynamic(label, s, n)
        cmp_exports(label, s, n)
        if label == "libgcc_s":
            if s.verdefs != n.verdefs:
                fail(f"libgcc_s: version definitions {s.verdefs} (stock) != {n.verdefs} (new)")
            else:
                print(f"      version definitions identical: {' '.join(n.verdefs)}")
            if s.verdef_parents != n.verdef_parents:
                fail("libgcc_s: version parents differ")
        else:
            if n.verdefs or n.verneed:
                fail(f"{label}: unexpected symbol versioning in the new library")


# ----------------------------------------------------------------------------------------------
# uClibc-ng 1.0.48 ld.so model (ldso/ldso/ldso.c, dl-elf.c, dl-hash.c):
#  - modules: the executable, LD_PRELOAD objects, then the DT_NEEDED entries of every loaded module
#    in load order (breadth first); "ld-uClibc.so.1" is the interpreter itself (matched by name)
#  - search: LD_LIBRARY_PATH, the interpreter's directory, /lib:/usr/lib:/usr/X11R6/lib
#    (no RPATH/RUNPATH in these binaries); an already loaded file (same inode) is reused
#  - binding: the first module of the global scope with a definition (value != 0, or TLS) wins;
#    weak and global definitions are equal; symbol versions are not checked by this ld.so
# ----------------------------------------------------------------------------------------------
def host(root, p):
    return os.path.join(root, p.lstrip("/"))


def find_lib(root, name, dirs):
    for d in dirs:
        p = host(root, os.path.join(d, name))
        if os.path.exists(p):
            return os.path.join(d, name), os.path.realpath(p)
    return None, None


def load(root, prog, libpath, preload):
    exe = Elf(host(root, prog))
    interp = "/lib/ld-uClibc.so.0"
    dirs = [d for d in libpath if d] + [os.path.dirname(interp), "/lib", "/usr/lib", "/usr/X11R6/lib"]
    mods = [(prog, exe)]
    seen = {os.path.realpath(host(root, prog)): 0}
    ldso = None
    for p in preload:
        rp = os.path.realpath(host(root, p))
        if rp not in seen:
            seen[rp] = len(mods)
            mods.append((p, Elf(host(root, p))))
    i = 0
    missing = []
    while i < len(mods):
        for n in mods[i][1].needed:
            if n == "ld-uClibc.so.1":
                if ldso is None:
                    ldso = len(mods)
                    rp = os.path.realpath(host(root, interp))
                    mods.append((interp, Elf(rp)))
                continue
            path, rp = find_lib(root, n, dirs)
            if path is None:
                missing.append(f"{mods[i][0]} needs {n}: not found")
                continue
            if rp not in seen:
                seen[rp] = len(mods)
                mods.append((path, Elf(rp)))
        i += 1
    if ldso is None:
        mods.append((interp, Elf(os.path.realpath(host(root, interp)))))
    return mods, missing


def resolve(root, prog, libpath, preload):
    mods, missing = load(root, prog, libpath, preload)
    exports = [(path, e, e.exports()) for path, e in mods]
    providers, unresolved = {}, []
    for path, e in mods:
        for s in e.imports():
            prov = None
            for ppath, pe, pex in exports:
                if s["name"] in pex:
                    prov = (ppath, pe, pex[s["name"]])
                    break
            key = f"{os.path.basename(path)}:{s['name']}" + (f"@{s['ver']}" if s["ver"] else "")
            if prov is None:
                if s["bind"] != "WEAK":
                    unresolved.append(key)
                providers[key] = "(none)"
                continue
            ppath, pe, d = prov
            providers[key] = pe.soname or os.path.basename(ppath)
            if s["ver"] and d["ver"] != s["ver"]:
                # uClibc's ld.so would still bind it; report it, because a versioned import that
                # lands on another version (or none) means the replacement is not exact
                unresolved.append(f"{key}: bound to {providers[key]} with version {d['ver']!r}")
    return mods, missing, providers, unresolved


def cmd_resolve(root, progs, libpath, preload, out):
    ok = True
    lines = []
    for prog in progs:
        mods, missing, prov, unres = resolve(root, prog, libpath, preload)
        print(f"== {prog}: modules {' '.join(os.path.basename(m[0]) for m in mods)}")
        for m in missing:
            fail(m)
        if unres:
            fail(f"{prog}: {len(unres)} imports not resolvable: {' '.join(unres[:40])}")
            ok = False
        n = sum(1 for v in prov.values() if v != "(none)")
        print(f"   {len(prov)} imports, {n} bound, {len(unres)} unresolved/version-mismatched")
        lines += [f"{os.path.basename(prog)} {k} {v}" for k, v in sorted(prov.items())]
    if out:
        with open(out, "w") as f:
            f.write("\n".join(lines) + "\n")
    return ok


def cmd_shim(shim_p, app_p, stock_p):
    shim, app, stock = Elf(shim_p), Elf(app_p), Elf(stock_p)
    print("== libstdc++ shim")
    want = {}
    vn = app.verneed.get("libstdc++.so.6", [])
    stock_ex = stock.exports()
    for s in app.imports():
        if s["ver"] in vn:
            want[s["name"]] = s["ver"]
    # symbols the app imports without a version but that only libstdc++ defines would also bind
    # to it: there must be none
    for s in app.imports():
        if s["name"] in stock_ex and s["name"] not in want:
            fail(f"app import {s['name']} is defined by the stock libstdc++ but has no libstdc++ version")
    print(f"   app imports from libstdc++.so.6 ({' '.join(vn)}): {len(want)} symbols")
    for n, v in sorted(want.items()):
        sv = stock_ex.get(n)
        print(f"      {n}@{v}   (stock libstdc++: {sv['name'] + '@' + ('@' if sv['default'] else '') + sv['ver'] if sv else 'MISSING'})")
        if not sv or sv["ver"] != v:
            fail(f"stock libstdc++ does not define {n}@{v}")
    ex = shim.exports()
    got = {n: s["ver"] for n, s in ex.items()}
    if got != want:
        fail(f"shim exports {sorted(got.items())} != app imports {sorted(want.items())}")
    else:
        print(f"   shim exports exactly these {len(got)} symbols with these versions")
    for n, s in ex.items():
        if not s["default"]:
            fail(f"shim: {n}@{s['ver']} is not the default version")
        if s["type"] != stock_ex[n]["type"]:
            fail(f"shim: {n} type {s['type']} != {stock_ex[n]['type']}")
    if sorted(shim.verdefs) != sorted(vn):
        fail(f"shim version definitions {shim.verdefs} != app needs {vn}")
    if shim.soname != "libstdc++.so.6":
        fail(f"shim soname {shim.soname}")
    if shim.needed != ["libc.so.0"]:
        fail(f"shim NEEDED {shim.needed} (want only libc.so.0)")
    if shim.textrel:
        fail("shim has text relocations")
    imps = sorted(s["name"] for s in shim.imports())
    print(f"   soname {shim.soname}, NEEDED {shim.needed}, imports: {' '.join(imps)}")
    if "hard-float" not in shim.eflags or "Version5 EABI" not in shim.eflags:
        fail(f"shim e_flags {shim.eflags} (want EABI5 hard-float like the app: {app.eflags})")


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "sets" and len(argv) == 4:
        cmd_sets(argv[2], argv[3])
    elif cmd == "resolve" and len(argv) >= 4:
        args, libpath, preload, out = [], [], [], None
        it = iter(argv[3:])
        for a in it:
            if a == "--libpath":
                libpath = next(it).split(":")
            elif a == "--preload":
                preload.append(next(it))
            elif a == "--providers":
                out = next(it)
            else:
                args.append(a)
        cmd_resolve(argv[2], args, libpath, preload, out)
    elif cmd == "shim" and len(argv) == 5:
        cmd_shim(argv[2], argv[3], argv[4])
    else:
        print(__doc__)
        return 2
    if FAIL:
        print(f"== {len(FAIL)} check(s) FAILED")
        return 1
    print("== all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
