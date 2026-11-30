#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Section 6 of INTEGRATION.md (the on-camera RAM-test checklist) read as plain text, the way the main
session reads it (python3 -I; test-only).

  checklist.py extract INTEGRATION.md OUTDIR
      Writes every ```sh block of section 6 to OUTDIR/NN.sh (indentation of the fence removed) and, for a
      block whose first line is "# check: NAME", OUTDIR/NN.tag with NAME. Blocks whose first line is
      "# PC" run on the PC and are left out. Exit 1 if section 6 has a Markdown table row or a
      backslash-escaped pipe character (inside a table cell "|" must be written that way, and a command
      copied from the raw file then means something else), or if it has no console blocks.
"""
import os
import re
import sys


def main(argv):
    if len(argv) != 4 or argv[1] != "extract":
        print(__doc__)
        return 2
    lines = open(argv[2], encoding="utf-8").read().split("\n")
    try:
        a = next(i for i, l in enumerate(lines) if l.startswith("## 6."))
    except StopIteration:
        print("FAIL: no section 6")
        return 1
    b = next((i for i in range(a + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    sec = lines[a:b]
    bad = []
    for i, l in enumerate(sec):
        if re.match(r"^\s*\|", l):
            bad.append(f"line {a + i + 1}: a table row: {l[:80]}")
        if "\\|" in l:
            bad.append(f"line {a + i + 1}: a backslash-escaped pipe: {l[:80]}")
    os.makedirs(argv[3], exist_ok=True)
    n = pc = 0
    i = 0
    tags = []
    while i < len(sec):
        m = re.match(r"^(\s*)```sh\s*$", sec[i])
        if not m:
            i += 1
            continue
        ind = len(m.group(1))
        body = []
        i += 1
        while i < len(sec) and not re.match(r"^\s*```\s*$", sec[i]):
            body.append(sec[i][ind:] if sec[i][:ind].strip() == "" else sec[i])
            i += 1
        i += 1
        if body and body[0].strip() == "# PC":
            pc += 1
            continue
        n += 1
        with open(os.path.join(argv[3], f"{n:02d}.sh"), "w") as f:
            f.write("\n".join(body) + "\n")
        t = re.match(r"^# check: (\w+)\s*$", body[0]) if body else None
        if t:
            tags.append(t.group(1))
            with open(os.path.join(argv[3], f"{n:02d}.tag"), "w") as f:
                f.write(t.group(1) + "\n")
    print(f"section 6: {n} console blocks ({len(tags)} with a check: {' '.join(tags)}), {pc} PC blocks")
    for x in bad:
        print("FAIL: " + x)
    if not n:
        print("FAIL: no console blocks")
    return 1 if bad or not n else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
