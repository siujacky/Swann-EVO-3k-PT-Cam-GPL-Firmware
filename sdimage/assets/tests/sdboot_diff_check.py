#!/usr/bin/env python3
"""Offline check of the OPTIONAL integrator diff assets/diffs/sd_boot.py.optional.diff.

usage: python3 -I sdboot_diff_check.py <tools/sd_boot.py> <the diff> <ok image>... -- <refused image>...
The diff is applied to a temporary copy (the real tools/sd_boot.py is only read). The copy must
compile; then only its check_initrd() is taken out (ast) and run with a stand-in for step() that
returns what U-Boot 2020.01 prints for "md.l <addr> 0xc" over the first 48 bytes of an image.
sd_boot.py itself is never imported or run, and nothing talks to a serial port.
  ok images:      rootfs images that must pass (squashfs, bytes_used <= 2 MiB)
  refused images: images that must stop testboot (app.sq / data.sq: squashfs over 2 MiB; non-squashfs)
Also checks that cmd_testboot calls check_initrd on both paths and that stage/testboot take --name."""
import ast
import os
import py_compile
import re
import struct
import subprocess
import sys
import tempfile


def md_output(path, addr=0x38A08000):
    with open(path, "rb") as f:
        b = f.read(48).ljust(48, b"\0")
    lines = ["md.l ${bootarg_initrd_addr} 0xc"]
    for off in range(0, 48, 16):
        words = struct.unpack_from("<4I", b, off)
        asc = "".join(chr(c) if 32 <= c < 127 else "." for c in b[off:off + 16])
        lines.append(f"{addr + off:08x}: " + " ".join(f"{w:08x}" for w in words) + "    " + asc)
    lines.append("livingstyle# ")
    return "\r\n".join(lines)


def main(argv):
    src, diff = argv[0], argv[1]
    sep = argv.index("--")
    good, bad = argv[2:sep], argv[sep + 1:]
    fails = 0

    def check(ok, what):
        nonlocal fails
        print(f"   {'ok  ' if ok else 'FAIL'} {what}")
        fails += not ok

    with tempfile.TemporaryDirectory(dir=os.path.expanduser("~")) as td:
        cp = os.path.join(td, "sd_boot.py")
        with open(src, "rb") as f, open(cp, "wb") as g:
            g.write(f.read())
        # since the v0.8 integration tools/sd_boot.py carries the diff: then the file itself is checked
        rev = subprocess.run(["patch", "-s", "-f", "-R", "--dry-run", cp, diff], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL)
        if rev.returncode == 0:
            check(True, "the diff is applied in tools/sd_boot.py (it reverse-applies): checking that file")
        else:
            r = subprocess.run(["patch", "-s", "-f", cp, diff], capture_output=True, text=True, stdin=subprocess.DEVNULL)
            check(r.returncode == 0, "the diff applies to the current tools/sd_boot.py" + (f": {r.stdout}{r.stderr}" if r.returncode else ""))
            if r.returncode:
                return 1
        py_compile.compile(cp, cfile=os.path.join(td, "x.pyc"), doraise=True)
        check(True, "the patched copy compiles")
        code = open(cp).read()
        tree = ast.parse(code)
        funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        tb = ast.get_source_segment(code, funcs["cmd_testboot"])
        check(tb.count("check_initrd(") == 1 and tb.index("check_initrd(") > tb.index("if from_sd:")
              and "\n    check_initrd(" in tb, "cmd_testboot runs check_initrd on both paths (--from-sd and RAM from push)")
        check('f"fatload mmc 0:1 ${{bootarg_initrd_addr}} {name}"' in tb, "testboot --from-sd loads the --name file")
        st = ast.get_source_segment(code, funcs["cmd_stage"])
        check("/run/sdboot/{name}" in st and "re.fullmatch" in st, "stage writes the --name file (checked name)")
        ns = {"re": re, "sys": sys}
        exec(compile(ast.Module([funcs["check_initrd"]], []), cp, "exec"), ns)
        for path, want in [(p, True) for p in good] + [(p, False) for p in bad]:
            ns["step"] = lambda s, cmd, expect, timeout=30, _p=path: md_output(_p)
            try:
                ns["check_initrd"](None, os.path.basename(path))
                got = True
            except SystemExit as e:
                got, msg = False, str(e)
            size = os.path.getsize(path)
            check(got == want, f"{os.path.basename(path)} ({size} bytes): "
                  + ("accepted" if got else "refused") + ("" if got == want else f" - expected {'accepted' if want else 'refused'}"))
        # a truncated / garbled md output must stop too
        ns["step"] = lambda s, cmd, expect, timeout=30: "md.l ${bootarg_initrd_addr} 0xc\r\nlivingstyle# "
        try:
            ns["check_initrd"](None, "garbled")
            check(False, "no md output: refused")
        except SystemExit:
            check(True, "no md output: refused")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
