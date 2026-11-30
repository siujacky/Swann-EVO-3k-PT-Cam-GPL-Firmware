#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""FILE-structure checks for the uClibc-ng runtime of the vendor app (python3 -I; needs objdump).

  file_layout.py app-offsets APP
      Finds every inlined getc()/getchar() in APP (uClibc's __FGETC macro: user_locking ? (bufpos <
      bufgetc_u ? *bufpos++ : __fgetc_unlocked(f)) : fgetc(f)) and prints the FILE offsets it uses:
      "user_locking=N bufpos=N bufgetc_u=N sites=K". Exit 1 if no site is found or sites disagree.
  file_layout.py check APP LAYOUT_LINE
      Compares those offsets with the "layout: FILE ..." line printed by libc_abi_test (compiled
      against the new headers). Exit 1 on any difference.
(The instruction comparison of the libraries with stock is tests/code_compare.py: every function,
exported or not.)
"""
import os
import re
import subprocess
import sys

OBJDUMP = os.environ.get("OBJDUMP", "objdump")
INS_RE = re.compile(r"^\s*([0-9a-f]+):\s+(?:[0-9a-f]{8}\s+)?(\S+)\s*(.*?)\s*$")


def disasm(path, start=None, stop=None, cache=None):
    if cache and os.path.exists(cache):
        with open(cache) as f:
            return f.read()
    args = [OBJDUMP, "-d", "--no-show-raw-insn"]
    if start is not None:
        args += [f"--start-address={start:#x}", f"--stop-address={stop:#x}"]
    out = subprocess.run(args + [path], check=True, capture_output=True, text=True).stdout
    if cache:
        with open(cache, "w") as f:
            f.write(out)
    return out


def parse(text):
    ins = []
    for line in text.splitlines():
        m = INS_RE.match(line)
        if m and not line.rstrip().endswith(">:"):
            ins.append((int(m.group(1), 16), m.group(2), re.sub(r"\s*@.*$", "", m.group(3))))
    return ins


def app_offsets(app):
    cache = os.environ.get("APP_DISASM_CACHE")
    ins = parse(disasm(app, cache=cache))
    plt = {}
    for line in disasm(app, cache=cache).splitlines():
        m = re.match(r"^([0-9a-f]+) <(__fgetc_unlocked|fgetc)@plt>:", line)
        if m:
            plt[m.group(2)] = int(m.group(1), 16)
    if "__fgetc_unlocked" not in plt:
        return None, "the app imports no __fgetc_unlocked"
    slow = plt["__fgetc_unlocked"]
    found = []
    for i, (addr, op, arg) in enumerate(ins):
        # bufpos/bufgetc_u compare: ldr rP,[rF,#Y]; ldr rG,[rF,#Z]; cmp rP,rG; bcs <slow path>
        m1 = re.match(r"(r\d+|sl|fp|ip|lr), \[(r\d+|sl|fp|ip), #(\d+)\]$", arg) if op == "ldr" else None
        if not m1 or i + 3 >= len(ins):
            continue
        a2, a3, a4 = ins[i + 1], ins[i + 2], ins[i + 3]
        m2 = re.match(r"(r\d+|sl|fp|ip|lr), \[(r\d+|sl|fp|ip), #(\d+)\]$", a2[2]) if a2[1] == "ldr" else None
        if not m2 or m2.group(2) != m1.group(2):
            continue
        if a3[1] != "cmp" or a3[2] != f"{m1.group(1)}, {m2.group(1)}" or a4[1] != "bcs":
            continue
        fptr, bufpos, getcu = m1.group(2), int(m1.group(3)), int(m2.group(3))
        # the bcs target (or the code it reaches) must call __fgetc_unlocked with the same FILE
        tgt = int(a4[2].split()[0], 16)
        j = next((k for k, x in enumerate(ins) if x[0] == tgt), None)
        if j is None or not any(x[1] == "bl" and x[2].startswith(f"{slow:x} ") for x in ins[j:j + 3]):
            continue
        # bufpos++ store: str rN, [rF, #bufpos] shortly after
        if not any(x[1] == "str" and re.search(rf"\[{fptr}, #{bufpos}\]$", x[2]) for x in ins[i + 4:i + 8]):
            continue
        # user_locking test before: ldr rU, [rF, #X]; cmp rU, #0 (within the 12 previous instructions)
        ul = None
        for k in range(max(0, i - 12), i):
            mu = re.match(r"(r\d+|sl|fp|ip), \[" + fptr + r", #(\d+)\]$", ins[k][2]) if ins[k][1] == "ldr" else None
            if mu and k + 1 < len(ins) and ins[k + 1][1] == "cmp" and ins[k + 1][2] == f"{mu.group(1)}, #0":
                ul = int(mu.group(2))
        found.append(dict(addr=addr, user_locking=ul, bufpos=bufpos, bufgetc_u=getcu))
    if not found:
        return None, "no inlined getc site found"
    keys = {(f["user_locking"], f["bufpos"], f["bufgetc_u"]) for f in found}
    if len(keys) != 1:
        return None, f"sites disagree: {found}"
    ul, bp, gu = keys.pop()
    return dict(user_locking=ul, bufpos=bp, bufgetc_u=gu, sites=[hex(f["addr"]) for f in found]), None


def main(argv):
    if len(argv) == 3 and argv[1] == "app-offsets":
        r, err = app_offsets(argv[2])
        if err:
            print("FAIL: " + err)
            return 1
        print(f"app: user_locking={r['user_locking']} bufpos={r['bufpos']} bufgetc_u={r['bufgetc_u']} "
              f"sites={len(r['sites'])} ({' '.join(r['sites'])})")
        return 0
    if len(argv) == 4 and argv[1] == "check":
        r, err = app_offsets(argv[2])
        if err:
            print("FAIL: " + err)
            return 1
        lay = dict(re.findall(r"(\w+) (\d+)", argv[3].split(":", 1)[1]))
        want = {"user_locking": r["user_locking"], "bufpos": r["bufpos"], "bufgetc_u": r["bufgetc_u"]}
        bad = [f"{k}: app {v} != headers {lay.get(k)}" for k, v in want.items() if str(v) != lay.get(k)]
        print(f"app inlined getc ({len(r['sites'])} sites): " + " ".join(f"{k}={v}" for k, v in want.items()))
        print("new headers:            " + " ".join(f"{k}={lay.get(k)}" for k in want) + f" (sizeof FILE {lay.get('size')})")
        if bad:
            print("FAIL: " + "; ".join(bad))
            return 1
        print("FILE offsets used by the app = offsets of the new headers")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
