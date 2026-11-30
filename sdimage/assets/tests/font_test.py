#!/usr/bin/env python3
"""OSD font test: the new font must give the vendor app the same OSD picture sizes as the stock font.

usage: python3 -I font_test.py <stock font> <new font> [<png dir>]
Uses ../app_font_sim.py (the app's draw_and_save + app_fonts_get_font, run with the system FreeType)
at the two sizes the app uses (25 px: 960x720 streams, 78 px: 2560x1920; from the app's OSD region
table). Checks: all 88 OSD chars have a glyph, every glyph fits its cell, cell width and picture
height are identical to the stock font's. Then three broken fonts made from the new one (advance
widths patched in 'hmtx': 8 px, 7 px cells; 'cmap' cut at '0') must FAIL the same checks.
Prints how many pixels of each glyph differ from the stock font (the expected visual difference)."""
import importlib.util
import os
import struct
import sys
import tempfile

sys.dont_write_bytecode = True                      # no __pycache__ in the source tree
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("app_font_sim", os.path.join(HERE, "..", "app_font_sim.py"))
sim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sim)
SIZES = (25, 78)


def tables(b):
    n, = struct.unpack_from(">H", b, 4)
    return {b[12 + 16 * i:16 + 16 * i].decode("latin1"): struct.unpack_from(">III", b, 16 + 16 * i)[1:]
            for i in range(n)}


def patch_advance(src, dst, units):
    """every advance width in 'hmtx' := units (FreeType does not check table checksums)"""
    b = bytearray(open(src, "rb").read())
    t = tables(b)
    nh, = struct.unpack_from(">H", b, t["hhea"][0] + 34)
    for i in range(nh):
        struct.pack_into(">H", b, t["hmtx"][0] + 4 * i, units)
    struct.pack_into(">H", b, t["hhea"][0] + 10, units)          # advanceWidthMax
    open(dst, "wb").write(b)


def cut_cmap(src, dst, ch):
    """unmap ch and the rest of its cmap segment (format 4: the segment's endCode := ch - 1)"""
    b = bytearray(open(src, "rb").read())
    off = tables(b)["cmap"][0]
    nsub, = struct.unpack_from(">H", b, off + 2)
    c = ord(ch)
    done = 0
    for i in range(nsub):
        _, _, so = struct.unpack_from(">HHI", b, off + 4 + 8 * i)
        s = off + so
        if struct.unpack_from(">H", b, s)[0] != 4:
            continue
        segx2, = struct.unpack_from(">H", b, s + 6)
        ends, starts = s + 14, s + 14 + segx2 + 2
        for k in range(segx2 // 2):
            end, = struct.unpack_from(">H", b, ends + 2 * k)
            start, = struct.unpack_from(">H", b, starts + 2 * k)
            if start < c <= end:
                struct.pack_into(">H", b, ends + 2 * k, c - 1)
                done += 1
    if not done:
        raise SystemExit(f"cut_cmap: no format-4 segment holds {ch!r} after its start")
    open(dst, "wb").write(b)


def metrics(path):
    return {sz: sim.draw_and_save(path, sz) for sz in SIZES}


def compare(ref, new, label):
    """-> list of problems (empty = same OSD picture sizes, every char usable)"""
    bad = []
    for sz in SIZES:
        r, n = ref[sz], new[sz]
        if n["missing"]:
            bad.append(f"{sz} px: no glyph for {n['missing']!r}")
        if n["too_wide"]:
            bad.append(f"{sz} px: glyphs wider than the {n['cell']} px cell: {n['too_wide'][:8]!r}")
        if not n["aligned"]:
            bad.append(f"{sz} px: glyphs not on the {n['cell']} px cell grid")
        for k in ("cell", "height", "ascent", "descent"):
            if r[k] != n[k]:
                bad.append(f"{sz} px: {k} {n[k]} != stock {r[k]}")
    return bad


def main(argv):
    stock, new = argv[0], argv[1]
    pngdir = argv[2] if len(argv) > 2 else None
    sim.FT = sim.load_ft()
    print(f"   FreeType {sim.ft_version()} (system), sizes {SIZES} px (the app's OSD table: 960x720 -> 25, 2560x1920 -> 78)")
    ref, cur = metrics(stock), metrics(new)
    fails = 0
    for sz in SIZES:
        r, n = ref[sz], cur[sz]
        print(f"   {sz} px: stock cell {r['cell']} px, picture height {r['height']} (asc {r['ascent']} desc {r['descent']}); "
              f"new cell {n['cell']} px, height {n['height']} (asc {n['ascent']} desc {n['descent']}); "
              f"{sim.OSD_TIME!r} box {(len(sim.OSD_TIME) * n['cell'] + 15) & ~15} x {n['height']} px")
    bad = compare(ref, cur, "new")
    print(f"   {'ok  ' if not bad else 'FAIL'} new font: same OSD box sizes as the stock font, all 88 chars usable"
          + (f": {bad}" if bad else ""))
    fails += bool(bad)
    for sz in SIZES:
        diff = []
        for ch in sim.CHARSET:
            a, b = sim.cell_of(ref[sz], ch), sim.cell_of(cur[sz], ch)
            n = sum(1 for y in range(len(a)) for x in range(len(a[0])) if a[y][x] != b[y][x]) if a and a[0] else 0
            ink = sum(map(sum, a)) if a and a[0] else 0
            if n:
                diff.append((n, ch, ink))
        diff.sort(reverse=True)
        same = "".join(ch for ch in sim.CHARSET if not any(ch == d[1] for d in diff))
        print(f"   {sz} px: {88 - len(diff)} of 88 glyphs pixel-identical to stock ({same!r}); most different: "
              + ", ".join(f"{ch!r} {n}/{ink}" for n, ch, ink in diff[:10]) + " (differing pixels / stock ink pixels)")
    with tempfile.TemporaryDirectory() as td:
        variants = []
        p = os.path.join(td, "cell8.ttf"); patch_advance(new, p, 800); variants.append(("8 px cells (like Px437 VGA 8x16)", p))
        p = os.path.join(td, "cell7.ttf"); patch_advance(new, p, 700); variants.append(("7 px cells, glyphs wider than their cell", p))
        p = os.path.join(td, "no0.ttf"); cut_cmap(new, p, "0"); variants.append(("no glyphs from '0' on (cmap cut)", p))
        for label, path in variants:
            bad = compare(ref, metrics(path), label)
            print(f"   {'ok  ' if bad else 'FAIL'} broken font '{label}' is rejected" + (f": {bad[0]}" if bad else ""))
            fails += not bad
    if pngdir:
        os.makedirs(pngdir, exist_ok=True)
        for tag, m in (("stock", ref), ("new", cur)):
            for sz in SIZES:
                a, b = sim.osd_image(m[sz], sim.OSD_TIME), sim.osd_image(m[sz], sim.OSD_LABEL)
                w = max(len(a[0]), len(b[0]))
                pad = lambda im: [r + [0] * (w - len(r)) for r in im]
                sim.png(os.path.join(pngdir, f"osd_{tag}_{sz}px.png"), pad(a) + [[0] * w] * 4 + pad(b), 3 if sz < 40 else 1)
        # the whole OSD charset, stock row above new row; 16 px = the fonts' design grid (1:1)
        for sz, zoom in ((16, 3), (25, 2)):
            ms, mn = sim.draw_and_save(stock, sz), sim.draw_and_save(new, sz)
            rows = []
            for part in (sim.CHARSET[:44], sim.CHARSET[44:]):
                a, b = sim.osd_image(ms, part), sim.osd_image(mn, part)
                rows += [(a, b)]
            w = max(len(im[0]) for pair in rows for im in pair)
            pad = lambda im: [r + [0] * (w - len(r)) for r in im]
            img = []
            for a, b in rows:
                img += pad(a) + [[0] * w] * 2 + pad(b) + [[0] * w] * 2 + [[1] * w] + [[0] * w] * 2
            sim.png(os.path.join(pngdir, f"charset_stock_over_new_{sz}px.png"), img, zoom)
        print(f"   previews (white = text pixels as the app renders them): {pngdir}/osd_{{stock,new}}_{{25,78}}px.png, "
              f"charset_stock_over_new_{{16,25}}px.png")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
