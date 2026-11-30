# SPDX-License-Identifier: MIT
"""zig_tree.py - fingerprint of a ziglang tree, to check a zig toolchain file by file.

usage: python3 -I zig_tree.py dir  SITE-PACKAGES/ziglang   (an installed venv)
       python3 -I zig_tree.py wheel ziglang-*.whl          (the wheel it came from)

Prints "<file count> <sha256>": the SHA-256 of the sorted lines "ziglang/<path> <sha256 of the
file>" (no __pycache__). An installed tree and the wheel it was installed from give the same
value, so build.sh can pin the value of the genuine wheel and verify the venv it compiles with.
"""
import hashlib
import os
import sys
import zipfile


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("dir", "wheel"):
        sys.exit(__doc__)
    kind, path = sys.argv[1], sys.argv[2]
    lines = []
    if kind == "wheel":
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name.startswith("ziglang/") and not name.endswith("/") and "__pycache__" not in name:
                    lines.append("%s %s" % (name, hashlib.sha256(z.read(name)).hexdigest()))
    else:
        base = os.path.dirname(os.path.abspath(path).rstrip("/"))
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                full = os.path.join(root, f)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                h = hashlib.sha256()
                with open(full, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
                lines.append("%s %s" % (rel, h.hexdigest()))
    lines.sort()
    print(len(lines), hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest())


if __name__ == "__main__":
    main()
