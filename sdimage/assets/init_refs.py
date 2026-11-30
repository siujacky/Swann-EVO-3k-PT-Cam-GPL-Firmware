#!/usr/bin/env python3
"""What a rootfs's init scripts use from the app and data partitions, and whether an image has it.

usage: python3 -I init_refs.py <init.d dir> --app <MANIFEST.app | dir> --data <MANIFEST.data | dir>
                               [--label <text>] [--quiet]
Reads every regular file in <init.d dir> (rcS, S??*) with its shell comments removed (a '#' at
the start of a word, outside quotes) and backslash continuations joined, and collects:
  - literal paths below /mnt/app and /mnt/data (a token with $ * ? [ in it is skipped: variable
    or glob); they must exist (a directory, file or link)
  - programs run as ./<name> after "cd /mnt/app..." / "cd /mnt/data..." in the same command list
    (S97media: "cd /mnt/app && ./enable_sensor", S99camera: "cd /mnt/app && ... ./swann_2505ac");
    they must be files
  - in a script that calls insmod: the kernel modules it names (xm_*, gpio_driver, motor) ->
    /mnt/data/modules/<name>.ko, except ABSENT_OK (they fail at every boot either way)
An image is a MANIFEST.* from build_parts.sh (type mode size sha256 source path) or an unpacked
tree. Links are followed inside the image. Exit 1 if anything is missing.
Comments are ignored on purpose: S97media's comment "xm_otp: ... not loaded" must not make
xm_otp.ko a requirement, a comment naming /mnt/app/enable_sensor must not require that file."""
import os
import re
import sys

# modules an S97media may name that need not exist: insmod fails on them with or without the file
# (xm_pm needs xm_lsadc, which is never loaded; xm_fb needs a framebuffer core this kernel lacks).
# Add a module here only when its absence is proven harmless (e.g. xm_otp after its RAM test).
ABSENT_OK = {"xm_pm", "xm_fb"}
MODULE_WORD = re.compile(r"\b(xm_[a-z0-9_]+|gpio_driver|motor)\b")
MNT_TOKEN = re.compile(r"(?<![\w/.-])/mnt/(app|data)(?![\w.+-])((?:/[^\s;&|\"'<>()`\\]*)?)")
CD_RUN = re.compile(r"\bcd\s+(/mnt/(?:app|data)[^\s;&|]*)\s*&&([^;&|\n]*)")
DOT_PROG = re.compile(r"(?:^|\s)\./([\w.+-]+)")


def strip_comments(text):
    """Shell comments removed line by line (quotes tracked within a line), continuations joined."""
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        q, res, prev = None, [], " "
        for ch in line:
            if q:
                if ch == q:
                    q = None
            elif ch in "'\"":
                q = ch
            elif ch == "#" and (prev.isspace() or prev in ";&|("):
                break
            res.append(ch)
            prev = ch
        out.append("".join(res))
    return re.sub(r"\\\n", " ", "\n".join(out))


def refs(initd):
    """-> sorted list of (script, kind, partition, path in partition, needed type, context)"""
    found = set()
    for name in sorted(os.listdir(initd)):
        p = os.path.join(initd, name)
        if not os.path.isfile(p):
            continue
        with open(p, errors="replace") as f:
            code = strip_comments(f.read())
        for m in MNT_TOKEN.finditer(code):
            tok = m.group(0)
            if any(c in tok for c in "$*?["):
                continue
            rel = m.group(2).strip("/")
            rel = re.sub(r"/+", "/", rel)
            found.add((name, "path", m.group(1), rel, "any", tok))
        for m in CD_RUN.finditer(code):
            base = m.group(1)
            part, sub = base[len("/mnt/"):].split("/", 1) if base.count("/") > 2 else (base[len("/mnt/"):], "")
            for pm in DOT_PROG.finditer(m.group(2)):
                rel = "/".join(x for x in (sub.strip("/"), pm.group(1)) if x)
                found.add((name, "program", part, rel, "f", f"cd {base} && ./{pm.group(1)}"))
        if re.search(r"\binsmod\b", code):
            for w in sorted(set(MODULE_WORD.findall(code))):
                if w not in ABSENT_OK:
                    found.add((name, "module", "data", f"modules/{w}.ko", "f", f"insmod {w}.ko"))
    return sorted(found)


def load_image(src):
    """-> {path: (type, link target or None)}; '' is the image root"""
    ents = {"": ("d", None)}
    if os.path.isdir(src):
        for d, dirs, files in os.walk(src):
            for n in dirs + files:
                p = os.path.join(d, n)
                rel = os.path.relpath(p, src)
                if os.path.islink(p):
                    ents[rel] = ("l", os.readlink(p))
                elif os.path.isdir(p):
                    ents[rel] = ("d", None)
                else:
                    ents[rel] = ("f", None)
        return ents
    with open(src) as f:
        for ln in f:
            t, _mode, _size, _sha, srcf, path = ln.rstrip("\n").split(" ", 5)
            if path == ".":
                continue
            ents[path] = (t, srcf if t == "l" else None)
    return ents


def resolve(ents, rel, depth=0):
    """type of rel inside the image after following links ('f', 'd') or None if it does not exist"""
    if depth > 16:
        return None
    parts = [x for x in rel.split("/") if x and x != "."]
    cur = []
    for i, comp in enumerate(parts):
        if comp == "..":
            if not cur:
                return None
            cur.pop()
            continue
        cand = "/".join(cur + [comp])
        e = ents.get(cand)
        if e is None:
            return None
        if e[0] == "l":
            tgt = e[1]
            if tgt.startswith("/"):
                return None                      # absolute links leave the image: not resolvable here
            rest = "/".join(parts[i + 1:])
            nxt = "/".join(x for x in ("/".join(cur), tgt, rest) if x)
            return resolve(ents, nxt, depth + 1)
        cur.append(comp)
    return ents["/".join(cur)][0] if cur else "d"


def missing(found, images):
    """images: {'app': ents, 'data': ents} -> list of (ref, why)"""
    bad = []
    for r in found:
        _script, _kind, part, rel, need, _ctx = r
        t = resolve(images[part], rel)
        if t is None:
            bad.append((r, f"missing in the new {part} image"))
        elif need == "f" and t != "f":
            bad.append((r, f"a {'directory' if t == 'd' else t} in the new {part} image, not a file"))
    return bad


def main(argv):
    args = {"label": "init scripts", "quiet": False}
    it = iter(argv)
    pos = []
    for a in it:
        if a in ("--app", "--data", "--label"):
            args[a[2:]] = next(it)
        elif a == "--quiet":
            args["quiet"] = True
        else:
            pos.append(a)
    if len(pos) != 1 or "app" not in args or "data" not in args:
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    initd = pos[0]
    found = refs(initd)
    images = {"app": load_image(args["app"]), "data": load_image(args["data"])}
    bad = missing(found, images)
    badset = {r for r, _ in bad}
    if not args["quiet"]:
        for r in found:
            script, kind, part, rel, _need, ctx = r
            if r not in badset:
                print(f"   ok   {script}: /mnt/{part}{'/' + rel if rel else ''} ({kind}: {ctx})")
    for r, why in bad:
        script, kind, part, rel, _need, ctx = r
        print(f"   MISSING {script}: /mnt/{part}{'/' + rel if rel else ''} ({kind}: {ctx}) - {why}")
    scripts = len({r[0] for r in found})
    print(f"   {args['label']}: {len(found)} uses of /mnt/app and /mnt/data in {scripts} scripts, "
          + ("all present in the new images" if not bad else f"{len(bad)} MISSING"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
