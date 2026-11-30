"""Search printable strings of every file under one or more extracted trees.

usage: python -I grep_strings.py "<regex>" <root> [<root> ...] [--min 4] [--max-per-file 30]

Prints  <file>: <string>  for each matching string (case-insensitive).
Reads files as data only.
"""
import argparse
import os
import re


def strings(data, n):
    for m in re.finditer(rb"[\x20-\x7e]{%d,}" % n, data):
        yield m.group().decode("ascii")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pattern")
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--min", type=int, default=4)
    ap.add_argument("--max-per-file", type=int, default=30)
    a = ap.parse_args()
    rx = re.compile(a.pattern, re.I)
    for root in a.roots:
        if os.path.isfile(root):                       # a single file is fine too
            walk = [(os.path.dirname(root), [], [os.path.basename(root)])]
        else:
            walk = os.walk(root)
        for dp, _ds, fs in walk:
            for fn in sorted(fs):
                full = os.path.join(dp, fn)
                try:
                    data = open(full, "rb").read()
                except OSError:
                    continue
                hits = [s for s in dict.fromkeys(strings(data, a.min)) if rx.search(s)]
                rel = os.path.relpath(full, os.path.dirname(root.rstrip("\\/")))
                for s in hits[:a.max_per_file]:
                    print(f"{rel}: {s[:220]}")
                if len(hits) > a.max_per_file:
                    print(f"{rel}: ... {len(hits) - a.max_per_file} more")


if __name__ == "__main__":
    main()
