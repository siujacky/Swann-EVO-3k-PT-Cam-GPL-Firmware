#!/usr/bin/env python3
"""Content test of the built app.sq / data.sq (independent of build_parts.sh's own checks).

usage: python3 -I check_parts.py <parts dir> <stock dump dir (dump/sd)> <sdimage dir>
Unpacks the images (unsquashfs) and the stock app/data/rootfs, then checks:
  - squashfs header: xz, 64 KiB blocks, fits the partition
  - app: swann_2505ac byte-identical to stock; no other stock app file than enable_sensor
    (program_name, cmd_exe, scripts/ ... gone); every file byte-identical to stock (libstdc++ =
    the stock rootfs copy) or declared ours in MANIFEST.app (build_parts.sh OURS_APP);
    lib/libstdc++.so.6 resolves to a file
  - data: the 22 removed files (and lib/, res/) are gone; every other stock file is there and
    byte-identical, except our font / logo / siren; NOTICE.txt; nothing else
  - our files: font = pinned Px437 IBM VGA 9x16, logo = sdimage/logo/logo_3k.argb (not the vendor's),
    siren = pinned make_siren.py output
  - every /mnt/data path named in swann_2505ac that stock had is present (except the 8 prompts)
  - the overlay's init scripts find everything they use from /mnt/app and /mnt/data (programs,
    paths, the modules S97media loads - code, not comments; assets/init_refs.py)
  - MANIFEST.app / MANIFEST.data describe the images exactly
Then defects are injected into copies of the unpacked trees (or of the overlay's init scripts);
each must make a check fail - and two harmless changes must not."""
import hashlib
import importlib.util
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

FONT_SHA = "6e28fafe0d5d85a4697eeb34c3a408c96cda863a7350ef5d05df76878c030184"
SIREN_SHA = "806509cd22593f7e4ec8441373750aeeb839d1a4710d599156e534c8366100b9"
REMOVED = ["lib/libagora-rtc-sdk.so", "PQBin_day_50HZ_other.bin", "PQBin_day_60HZ_other.bin",
           "PQBin_night_50HZ_other.bin", "PQBin_night_60HZ_other.bin", "res/ai_config.json", "res/face.json",
           "res/face_feature_data.txt", "modules/load", "modules/xm_dbi.ko", "modules/xm_lsadc.ko",
           "modules/xm_pm.ko", "modules/xm_fb.ko", "ready4pairing.pcm", "Setup_is_in_progress.pcm",
           "Connection_succeeded.pcm", "Connection_failed.pcm", "update_start.pcm", "update_successed.pcm",
           "update_failed.pcm", "success.pcm", "logo_960x720.argb"]
PROMPTS = {"ready4pairing.pcm", "Setup_is_in_progress.pcm", "Connection_succeeded.pcm", "Connection_failed.pcm",
           "update_start.pcm", "update_successed.pcm", "update_failed.pcm", "success.pcm"}
REPLACED = {"Perfect DOS VGA 437.ttf", "logo_3k.argb", "siren_sw.pcm"}
APP_STOCK_OK = {"swann_2505ac", "enable_sensor"}    # the stock app files app.sq may carry
NL = chr(10)
LIMITS = {"app": 4063232, "data": 5242880}


def load_init_refs(sdimage):
    spec = importlib.util.spec_from_file_location("init_refs", os.path.join(sdimage, "assets", "init_refs.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def tree(top):
    out = {}
    for d, dirs, files in os.walk(top):
        for n in dirs + files:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, top)
            out[rel] = "l" if os.path.islink(p) else "d" if os.path.isdir(p) else "f"
    return out


def unsquash(img, dst):
    subprocess.run(["unsquashfs", "-q", "-no-xattrs", "-d", dst, img], check=True, stdout=subprocess.DEVNULL)


def sq_header(img):
    b = open(img, "rb").read(96)
    magic, _, _, block, _, comp = struct.unpack_from("<IIIIIH", b, 0)
    return magic == 0x73717368, comp, block


def app_paths(app_bin):
    b = open(app_bin, "rb").read()
    # NUL-delimited strings; look-around so that adjacent strings sharing one NUL are all found
    return sorted({m.group(1).decode() for m in re.finditer(rb"(?<=\x00)(/mnt/data/[ -~]+?)(?=\x00)", b)
                   if b"%" not in m.group(1)})


def run_checks(c):
    """c: dict of paths; -> list of (ok, text)"""
    res = []
    add = lambda ok, t: res.append((bool(ok), t))
    app, data, st = c["app"], c["data"], c["stock"]
    # app
    got = tree(app)
    st_app = tree(st["app"])
    ours_app = c["ours_app"]                       # MANIFEST.app files with source "test"

    def stock_ref(p):
        if st_app.get(p) == "f":
            return os.path.join(st["app"], p)
        if p == "lib/libstdc++.so.6.0.30":
            return os.path.join(st["root"], p)
        return None
    f = os.path.join(app, "swann_2505ac")
    add(os.path.isfile(f) and not os.path.islink(f) and sha(f) == sha(os.path.join(st["app"], "swann_2505ac")),
        "app: swann_2505ac is there, byte-identical to stock")
    left = sorted(p for p in got if p in st_app and p not in APP_STOCK_OK)
    add(not left, "app: no other stock app file than enable_sensor (program_name, cmd_exe, scripts/ ... gone)"
        + (f" - still there: {left[:5]}" if left else ""))
    bad = [p for p, t in sorted(got.items()) if t == "f" and p not in ours_app
           and not (stock_ref(p) and sha(os.path.join(app, p)) == sha(stock_ref(p)))]
    add(not bad, f"app: every file is byte-identical to stock or declared ours ({len(ours_app)} declared)"
        + (f" - not: {bad[:5]}" if bad else ""))
    ents = c["init_refs"].load_image(app)
    add(c["init_refs"].resolve(ents, "lib/libstdc++.so.6") == "f",
        "app: lib/libstdc++.so.6 (NEEDED by swann_2505ac, LD_LIBRARY_PATH=/mnt/app/lib) resolves to a file")
    # data
    sd, nd = tree(st["data"]), tree(data)
    gone = [f for f in REMOVED + ["lib", "res"] if f in nd]
    add(not gone, f"data: the {len(REMOVED)} removed files and lib/, res/ are gone" + (f" - still there: {gone}" if gone else ""))
    keep = [f for f, t in sd.items() if t == "f" and f not in REMOVED and f not in REPLACED]
    bad = [f for f in keep if nd.get(f) != "f" or sha(os.path.join(data, f)) != sha(os.path.join(st["data"], f))]
    add(not bad, f"data: the other {len(keep)} stock files are there, byte-identical" + (f" - not: {bad[:5]}" if bad else ""))
    extra = sorted(set(nd) - set(sd) - {"NOTICE.txt"})
    add(not extra, "data: nothing else added (only NOTICE.txt)" + (f" - extra: {extra}" if extra else ""))
    f = os.path.join(data, "Perfect DOS VGA 437.ttf")
    add(os.path.isfile(f) and sha(f) == FONT_SHA, "data: OSD font = Px437 IBM VGA 9x16 v2.2 (pinned SHA-256)")
    f, ours = os.path.join(data, "logo_3k.argb"), c["logo"]
    add(os.path.isfile(f) and sha(f) == sha(ours) and sha(f) != sha(os.path.join(st["data"], "logo_3k.argb"))
        and os.path.getsize(f) == 304 * 100 * 2, "data: logo_3k.argb = sdimage/logo/logo_3k.argb (304x100 ARGB1555), not the vendor's")
    f = os.path.join(data, "siren_sw.pcm")
    add(os.path.isfile(f) and sha(f) == SIREN_SHA, "data: siren_sw.pcm = make_siren.py output (pinned SHA-256)")
    f = os.path.join(data, "NOTICE.txt")
    txt = open(f, errors="replace").read() if os.path.isfile(f) else ""
    add("CC BY-SA 4.0" in txt and "VileR" in txt and "\r" not in txt, "data: NOTICE.txt names the font's author and licence")
    # references
    miss = []
    for p in c["app_paths"]:
        r = p[len("/mnt/data/"):]
        if sd.get(r) == "f" and r not in PROMPTS and nd.get(r) != "f":
            miss.append(p)
    n = sum(1 for p in c["app_paths"] if sd.get(p[len('/mnt/data/'):]) == "f")
    add(not miss, f"data: the {n - len(PROMPTS)} stock files the vendor app names are there (the 8 prompts are not)"
        + (f" - missing: {miss}" if miss else ""))
    ir = c["init_refs"]
    found = ir.refs(c["initd"])
    miss = ir.missing(found, {"app": ir.load_image(app), "data": ir.load_image(data)})
    nmod = sum(1 for r in found if r[1] == "module")
    if miss:
        add(False, "the overlay's init scripts use what the images lack: "
            + ", ".join(f"/mnt/{r[2]}/{r[3]} ({r[0]})" for r, _ in miss[:4]))
    else:
        add(True, f"the overlay's init scripts find all {len(found)} things they use in the images "
            f"({nmod} modules S97media loads, programs, paths)")
    return res


def manifest_ok(man, top):
    want = {}
    for ln in open(man):
        t, mode, size, h, src, path = ln.rstrip("\n").split(" ", 5)
        want[path] = (t, h if t == "f" else src if t == "l" else None)
    got = {".": ("d", None)}
    for rel, t in tree(top).items():
        p = os.path.join(top, rel)
        got[rel] = (t, sha(p) if t == "f" else os.readlink(p) if t == "l" else None)
    return want == got


def main(argv):
    parts, dump, sdimage = argv
    fails = 0
    with tempfile.TemporaryDirectory(dir=os.path.expanduser("~")) as td:
        st = {}
        for n in ("app", "data"):
            img = os.path.join(parts, f"{n}.sq")
            ok, comp, block = sq_header(img)
            size = os.path.getsize(img)
            good = ok and comp == 4 and block == 65536 and size <= LIMITS[n]
            print(f"   {'ok  ' if good else 'FAIL'} {n}.sq: squashfs, xz, 64 KiB blocks, {size} bytes <= {LIMITS[n]} "
                  f"({(LIMITS[n] - size) // 1024} KiB free)")
            fails += not good
            unsquash(img, os.path.join(td, n))
        unsquash(os.path.join(dump, "app.bin"), os.path.join(td, "st_app"))
        unsquash(os.path.join(dump, "data.bin"), os.path.join(td, "st_data"))
        unsquash(os.path.join(dump, "rootfs.bin"), os.path.join(td, "st_root"))
        initd = os.path.join(td, "initd")             # the overlay's init scripts (copy: mutated below)
        shutil.copytree(os.path.join(sdimage, "overlay", "etc", "init.d"), initd)
        ours_app = set()
        for ln in open(os.path.join(parts, "MANIFEST.app")):
            t, _m, _s, _h, src, path = ln.rstrip(NL).split(" ", 5)
            if t == "f" and src == "test":
                ours_app.add(path)
        c = {"app": os.path.join(td, "app"), "data": os.path.join(td, "data"),
             "stock": {"app": os.path.join(td, "st_app"), "data": os.path.join(td, "st_data"),
                       "root": os.path.join(td, "st_root")},
             "logo": os.path.join(sdimage, "logo", "logo_3k.argb"),
             "init_refs": load_init_refs(sdimage), "initd": initd, "ours_app": ours_app,
             "app_paths": app_paths(os.path.join(td, "st_app", "swann_2505ac"))}
        for ok, t in run_checks(c):
            print(f"   {'ok  ' if ok else 'FAIL'} {t}")
            fails += not ok
        for n in ("app", "data"):
            ok = manifest_ok(os.path.join(parts, f"MANIFEST.{n}"), c[n])
            print(f"   {'ok  ' if ok else 'FAIL'} MANIFEST.{n} describes {n}.sq exactly")
            fails += not ok

        def edit(path, old, new):                     # a text change that must apply
            txt = open(path).read()
            assert old in txt, f"{old!r} not in {path}"
            open(path, "w").write(txt.replace(old, new, 1))

        def s97(d, old, new):
            edit(os.path.join(d, "S97media"), old, new)

        def relink(d):
            os.remove(os.path.join(d, "lib", "libstdc++.so.6"))
            os.symlink("libstdc++.so.6.0.29", os.path.join(d, "lib", "libstdc++.so.6"))

        # enable_sensor (its INTEGRATION.md diffs B and C): reach the same states from any tree state
        def vendor_gone(d):                           # the app image as with diff C
            p = os.path.join(d, "enable_sensor")
            if os.path.lexists(p):
                os.remove(p)

        def vendor_call(d):                           # S97media runs the vendor tool (before diff B)
            if "cd /mnt/app && ./enable_sensor" not in open(os.path.join(d, "S97media")).read():
                s97(d, "insmod /mnt/data/modules/motor.ko", "insmod /mnt/data/modules/motor.ko" + NL
                    + "    cd /mnt/app && ./enable_sensor")

        def own_call(d):                              # S97media runs the rootfs's own (diff B)
            if "cd /mnt/app && ./enable_sensor" in open(os.path.join(d, "S97media")).read():
                s97(d, "cd /mnt/app && ./enable_sensor", "/usr/libexec/cctv/enable_sensor")
        # injected defects: each must be caught (part: the tree or the init scripts that are changed)
        defects = [
            ("a referenced ISP file missing", "data", lambda d: os.remove(os.path.join(d, "PQBin_day_mis4001.bin"))),
            ("the vendor logo back", "data", lambda d: shutil.copy(os.path.join(c["stock"]["data"], "logo_3k.argb"),
                                                                   os.path.join(d, "logo_3k.argb"))),
            ("the stock font back", "data", lambda d: shutil.copy(os.path.join(c["stock"]["data"], "Perfect DOS VGA 437.ttf"),
                                                                  os.path.join(d, "Perfect DOS VGA 437.ttf"))),
            ("a loaded module missing (xm_osal.ko)", "data", lambda d: os.remove(os.path.join(d, "modules", "xm_osal.ko"))),
            ("a dead file left (res/face.json)", "data", lambda d: (os.makedirs(os.path.join(d, "res")), shutil.copy(
                os.path.join(c["stock"]["data"], "res", "face.json"), os.path.join(d, "res", "face.json")))),
            ("a model file changed", "data", lambda d: open(os.path.join(d, "models", "yamnet_audio", "output_data0.bin"), "ab").write(b"\0")),
            ("program_name left in app", "app", lambda d: shutil.copy(os.path.join(c["stock"]["app"], "program_name"),
                                                                       os.path.join(d, "program_name"))),
            ("enable_sensor gone while S97media runs /mnt/app/enable_sensor (diff C without B)", "app+initd",
             lambda d: (vendor_gone(d["app"]), vendor_call(d["initd"]))),
            ("an app file changed, not declared ours", "app", lambda d: open(os.path.join(d, "enable_sensor"), "ab").write(b"\0")),
            ("lib/libstdc++.so.6 points nowhere", "app", relink),
            ("S97media loads a module the data image lacks", "initd",
             lambda d: s97(d, "insmod /mnt/data/modules/motor.ko", "insmod /mnt/data/modules/motor.ko" + NL
                           + "    insmod xm_bogus.ko")),
            ("S97media runs a program the app image lacks", "initd",
             lambda d: s97(d, "insmod /mnt/data/modules/motor.ko", "insmod /mnt/data/modules/motor.ko" + NL
                           + "    cd /mnt/app && ./no_such_tool")),
        ]
        # harmless changes: no check may fail (comments do not count; diff B + C together are consistent)
        fine = [
            ("a comment in S97media names a module the image lacks (xm_bogus)", "initd",
             lambda d: s97(d, "MEM_START=", "#  - xm_bogus: not loaded, named in a comment only" + NL + "MEM_START=")),
            ("a comment names /mnt/app/no_such_tool", "initd",
             lambda d: s97(d, "MEM_START=", "# the vendor once ran cd /mnt/app && ./no_such_tool here" + NL + "MEM_START=")),
            ("app without enable_sensor + S97media running the rootfs's own (diffs B and C)", "app+initd",
             lambda d: (vendor_gone(d["app"]), own_call(d["initd"]))),
        ]
        for expect_fail, cases in ((True, defects), (False, fine)):
            for label, part, mutate in cases:
                mc = dict(c)
                targets = {}
                for k in part.split("+"):
                    m = os.path.join(td, f"mut_{k}")
                    shutil.rmtree(m, ignore_errors=True)
                    shutil.copytree(c[k], m, symlinks=True)
                    mc[k] = targets[k] = m
                mutate(targets[part] if "+" not in part else targets)
                res = run_checks(mc)
                bad = [t for ok, t in res if not ok]
                if expect_fail:
                    print(f"   {'ok  ' if bad else 'FAIL'} defect '{label}' is caught" + (f": {bad[0][:110]}" if bad else ""))
                    fails += not bad
                else:
                    print(f"   {'FAIL' if bad else 'ok  '} harmless '{label}' passes" + (f" - but: {bad[0][:110]}" if bad else ""))
                    fails += bool(bad)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
