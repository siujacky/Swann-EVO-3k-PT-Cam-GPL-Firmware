#!/usr/bin/env python3
"""lsrun.py - power-cycle a virtual camera with a virtual SD card inserted and report what the
stock U-Boot lsupdate does at each power-on.

  lsrun.py --card CARD_DIR [--flash IMG | --our-camera] [--migrate-done N | --no-migrate-done]
           [--boots N] [--out OUTDIR] [--readonly-card] [--power-cut-after N] [-v]
  lsrun.py --no-card ...

CARD_DIR is copied, never modified. The card and the flash persist across the boots of one run
(lsupdate's `reset` starts the next boot; a boot that reaches bootdelay_process counts as one
power cycle too). The environment is re-read from the virtual flash (CRC32) at every boot, as
U-Boot does. OUTDIR gets report.json, console_bootN.txt (stub lines marked), otalog_bootN.txt,
flash_after.bin and card_after/.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakeflash  # noqa: E402
import lsemu  # noqa: E402
from ubimg import Img  # noqa: E402


def run(card_dir, flash_bytes, boots=3, outdir=None, card_readonly=False, power_cut_after=None,
        stop_when_idle=True, emu_kwargs=None, verbose=False, remove_card_after_boot=None,
        flash_cls=lsemu.FakeFlash):
    """flash_cls: a FakeFlash subclass to model flash faults (e.g. a write-protected chip)."""
    img = Img()
    flash = flash_cls(flash_bytes, power_cut_after=power_cut_after)
    work = tempfile.mkdtemp(prefix="lsrun_")
    card = None
    if card_dir is not None:
        card = os.path.join(work, "card")
        shutil.copytree(card_dir, card)
    results = []
    try:
        for n in range(1, boots + 1):
            present = card if (remove_card_after_boot is None or n <= remove_card_after_boot) else None
            sd = lsemu.FakeSD(present, readonly=card_readonly)
            nops = len(flash.ops)
            emu = lsemu.LsEmu(flash, sd, img=img, **(emu_kwargs or {}))
            emu.run_boot()
            rep = emu.report()
            rep["boot"] = n
            rep["card_present"] = present is not None
            rep["flash_ops"] = flash.ops[nops:]
            rep["flash_modifying_ops"] = [o for o in rep["flash_ops"] if o["op"] != "read"]
            results.append(rep)
            if verbose:
                print("=== boot %d: stop=%s reset=%s (%.1f s) ===" % (n, rep["stop"], rep["reset"], rep["seconds"]))
                print(rep["console_marked"])
            if rep["stop"] not in ("reset", "bootdelay_process", "POWER-CUT"):
                break                                  # crash / timeout: report it as it is
            if stop_when_idle and not rep["reset"] and rep["stop"] != "POWER-CUT" and n > 1 \
                    and not rep["flash_modifying_ops"]:
                break
        summary = dict(boots=results, final_flash_md5=hashlib.md5(flash.data).hexdigest(),
                       card_after=lsemu.FakeSD(card).listing() if card else None)
        card_files = {}
        if card:
            for e in os.listdir(card):
                with open(os.path.join(card, e), "rb") as f:
                    card_files[e] = f.read()
        if outdir:
            os.makedirs(outdir, exist_ok=True)
            for r in results:
                with open(os.path.join(outdir, "console_boot%d.txt" % r["boot"]), "w") as f:
                    f.write(r["console_marked"])
                with open(os.path.join(outdir, "otalog_boot%d.txt" % r["boot"]), "w") as f:
                    f.write(r["otalog"] or "")
            with open(os.path.join(outdir, "flash_after.bin"), "wb") as f:
                f.write(flash.data)
            if card:
                dst = os.path.join(outdir, "card_after")
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(card, dst)
            with open(os.path.join(outdir, "report.json"), "w") as f:
                json.dump(summary, f, indent=1, default=str)
        summary["flash"] = bytes(flash.data)
        summary["card_files"] = card_files
        return summary
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--card")
    g.add_argument("--no-card", action="store_true")
    ap.add_argument("--flash", help="16 MiB flash image to start from (default: synthetic stock camera)")
    ap.add_argument("--our-camera", action="store_true", help="start from our camera's images (v0.7 rootfs, v0.6 app/data)")
    ap.add_argument("--migrate-done", default="1")
    ap.add_argument("--no-migrate-done", action="store_true")
    ap.add_argument("--boots", type=int, default=3)
    ap.add_argument("--out")
    ap.add_argument("--readonly-card", action="store_true")
    ap.add_argument("--power-cut-after", type=int)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    md = None if a.no_migrate_done else a.migrate_done
    if a.flash:
        with open(a.flash, "rb") as f:
            fb = f.read()
    elif a.our_camera:
        rd = lambda p: open(os.path.join(fakeflash.ROOT, p), "rb").read()
        fb = fakeflash.our_camera(rd("sdimage/release/v0.7/rootfs.sq"), rd("sdimage/out/v0.6-parts/app.sq"),
                                  rd("sdimage/out/v0.6-parts/data.sq"), md)
    else:
        fb = fakeflash.stock_camera(migrate_done=md)
    s = run(None if a.no_card else a.card, fb, a.boots, a.out, a.readonly_card, a.power_cut_after,
            verbose=a.verbose)
    for r in s["boots"]:
        print("boot %d: stop=%s reset=%s  flash erase/write: %s" % (
            r["boot"], r["stop"], r["reset"],
            ["%s %#x+%#x %s" % (o["op"], o["off"], o["len"], "/".join(o["parts"])) for o in r["flash_modifying_ops"]] or "none"))
    print("card after:", s["card_after"])


if __name__ == "__main__":
    main()
