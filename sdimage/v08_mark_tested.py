#!/usr/bin/env python3
"""After the v0.8 RAM test and flash: mark v0.8 as RAM-tested and flashed in the reports.

usage (Windows, in C:\\cctv-1):  python -I sdimage\\v08_mark_tested.py --date YYYY-MM-DD [--check]

Run it only after every step of sdimage/V08_RAMTEST.md has passed (step F3). It rewrites the v0.8
"RAM test pending" notes in STOCK_AUDIT.md, README.md and SECURITY.md to "RAM-tested and flashed
<date>", then regenerates STOCK_AUDIT.html and SECURITY.html with tools/md2html.py. Nothing is written
unless no such note is left afterwards: a note in a form this script does not know is listed (file and
line) for a hand edit, and the files stay as they were. --check shows what would change and writes
nothing. A second run finds nothing to do. It replaces regdb/STOCK_AUDIT-after-ramtest.diff, which was
made against the pre-v0.8 STOCK_AUDIT.md and no longer applies. Standard library only; no network.
"""
import argparse
import datetime
import difflib
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (file, old, new): the notes written in more than one way; each occurs once or not at all ({d} = the date)
SPECIAL = [
    ("README.md",
     "(built 2026-11-29; it goes onto the camera after its RAM test, `sdimage\\V08_RAMTEST.md`:\n"
     "until then the camera runs v0.7).",
     "(built 2026-11-29; RAM-tested and flashed {d}: `sdimage\\V08_RAMTEST.md`)."),
    ("README.md",
     "; **not yet run on the camera**: the RAM-test and flash\nchecklist is",
     "; **RAM-tested and flashed {d}**: the RAM-test and flash\nchecklist is"),
    ("STOCK_AUDIT.md",
     "not yet run on the camera (the RAM-test checklist is `sdimage/V08_RAMTEST.md`; the camera runs v0.7\n"
     "> until it passes).",
     "then RAM-tested on the camera and flashed on {d} (the checklist is\n> `sdimage/V08_RAMTEST.md`)."),
    ("SECURITY.md",
     "the RAM test on the camera is pending - `sdimage\\V08_RAMTEST.md`;\nuntil it passes the camera runs v0.7).",
     "then RAM-tested on the camera and flashed {d} - `sdimage\\V08_RAMTEST.md`)."),
    ("SECURITY.md",
     "in each RAM-test and flash state (pending).",
     "in each RAM-test and flash state (done: the v0.8 RAM test and flash, {d})."),
    ("SECURITY.md",
     "Nothing of v0.8 has run on the camera yet.",
     "v0.8 then passed its RAM test on the camera and was flashed on {d} (`sdimage\\V08_RAMTEST.md`)."),
]
GENERIC = ("RAM test pending", "RAM-tested and flashed {d}")      # every other note (STOCK_AUDIT.md: about 40)
LEFT = re.compile(r"RAM test pending|RAM-test pending|not yet run on the camera|is pending|\(pending\)|"
                  r"has run on the camera yet|until it passes|after its RAM test|until then the camera runs")
DOCS = ("STOCK_AUDIT.md", "README.md", "SECURITY.md")
HTML = (("STOCK_AUDIT.md", "STOCK_AUDIT.html"), ("SECURITY.md", "SECURITY.html"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", required=True, help="the day v0.8 was flashed and accepted (YYYY-MM-DD)")
    ap.add_argument("--check", action="store_true", help="show the changes, write nothing")
    ap.add_argument("--root", default=ROOT, help="the cctv-1 folder (default: the one this script is in)")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")         # the docs have non-ASCII text; a cp1252 console must not stop it
    try:
        d = datetime.date.fromisoformat(a.date).isoformat()
    except ValueError:
        sys.exit(f"--date: not a YYYY-MM-DD date: {a.date!r}")
    old, new = {}, {}
    for f in DOCS:
        with open(os.path.join(a.root, f), encoding="utf-8", newline="") as fh:
            old[f] = new[f] = fh.read()
        if "\r" in old[f]:
            sys.exit(f"{f} has CR line ends: not handled")
    counts = {}
    for f, o, n in SPECIAL:
        k = new[f].count(o)
        if k > 1:
            sys.exit(f"{f}: a note occurs {k} times (want 0 or 1), nothing written:\n{o}")
        new[f] = new[f].replace(o, n.format(d=d))
        counts[f] = counts.get(f, 0) + k
    for f in DOCS:
        k = new[f].count(GENERIC[0])
        new[f] = new[f].replace(GENERIC[0], GENERIC[1].format(d=d))
        counts[f] = counts.get(f, 0) + k
    left = [(f, new[f].count("\n", 0, m.start()) + 1, new[f][max(0, m.start() - 50):m.end() + 30].replace("\n", " "))
            for f in DOCS for m in LEFT.finditer(new[f])]
    for f in DOCS:
        print(f"{f}: {counts[f]} note(s) to change")
    if left:
        print("NOT written - notes in a form this script does not know (edit them by hand, then run it again):")
        for f, ln, ctx in left:
            print(f"   {f}:{ln}: ...{ctx}...")
        return 1
    changed = [f for f in DOCS if new[f] != old[f]]
    if not changed:
        print("nothing to do: no v0.8 RAM-test note is left")
        return 0
    if a.check:
        for f in changed:
            sys.stdout.writelines(difflib.unified_diff(old[f].splitlines(True), new[f].splitlines(True),
                                                       "a/" + f, "b/" + f, n=0))
        print("(--check: nothing written)")
        return 0
    for f in changed:
        with open(os.path.join(a.root, f), "w", encoding="utf-8", newline="") as fh:
            fh.write(new[f])
        print(f"wrote {f}")
    sys.stdout.flush()
    for md, html in HTML:
        if md in changed:
            subprocess.run([sys.executable, "-I", os.path.join(a.root, "tools", "md2html.py"),
                            os.path.join(a.root, md), os.path.join(a.root, html)], check=True)
            print(f"regenerated {html}")
    for m in ("regdb", "kmod"):
        if os.path.exists(os.path.join(a.root, "sdimage", m, "RAM-TEST-PENDING")):
            print(f"reminder: delete sdimage/{m}/RAM-TEST-PENDING too (V08_RAMTEST.md F3)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
