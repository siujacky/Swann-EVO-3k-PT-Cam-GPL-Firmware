"""Show the printable strings located near each occurrence of a needle in a binary.

usage: python -I string_context.py <file> <needle> [--window 1536]

Compilers usually place related string literals (route names, JSON keys,
log messages of the same function) next to each other in .rodata, so the
neighbourhood of a string hints at how it is used. Reads the file as data only.
"""
import argparse
import re


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("needle")
    ap.add_argument("--window", type=int, default=1536)
    a = ap.parse_args()
    data = open(a.file, "rb").read()
    needle = a.needle.encode()
    pos = data.find(needle)
    while pos != -1:
        lo, hi = max(0, pos - a.window), min(len(data), pos + a.window)
        print(f"--- {a.needle!r} at {pos:#x} (strings in {lo:#x}..{hi:#x}) ---")
        for m in re.finditer(rb"[\x20-\x7e]{4,}", data[lo:hi]):
            mark = ">>" if needle in m.group() else "  "
            print(f"{mark} {lo + m.start():#09x}  {m.group().decode()[:160]}")
        pos = data.find(needle, pos + 1)


if __name__ == "__main__":
    main()
