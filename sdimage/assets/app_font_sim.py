#!/usr/bin/env python3
"""Offline model of how the vendor app (swann_2505ac) turns the OSD font into text pictures.

usage:  python3 -I app_font_sim.py <font.ttf> [<other font.ttf>] [--png <dir>] [--sizes 25,78]

Reproduces app/fonts.c + third_party_apis/freetype2/freetype2.c "draw_and_save" (decoded from the
disassembly of swann_2505ac 2.3.76, see INTEGRATION.md) with the system FreeType (ctypes,
libfreetype.so.6; no headers or compiler needed):
  FT_Set_Pixel_Sizes(face, 0, size)                     size = 78 (2560x1920 stream), 25 (960x720)
  for every char of the 88-char OSD set:  FT_Load_Char(face, c, FT_LOAD_RENDER | FT_LOAD_TARGET_MONO)
      width  += max(bitmap.width, advance.x >> 6) + kerning      (app passes char codes as glyphs)
      ascent  = max(bitmap_top), descent = max(rows - bitmap_top)
  picture = width x (ascent + descent), each glyph at x = pen (bitmap_left ignored), y = ascent - top
  cell    = width // 88       (app_fonts_get_font: "font_width"; every OSD string is cut from it)
  string  = len * cell wide (rounded up to 16), picture height high.
Prints the metrics; with two fonts also how many pixels of each OSD glyph differ; --png writes
the OSD date/time and label pictures (white on black, 4x zoom for the small size) for both fonts.
Exit code 1 if a font lacks an OSD char or a glyph is wider than its cell (would break the cut).
Analysis tool: the fonts are only read as data."""
import ctypes as C
import ctypes.util
import os
import struct
import sys
import zlib

CHARSET = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789~!@#$%^&*()_+[]\\:"<>?,./- '
assert len(CHARSET) == 88                  # the app's m_chars_len (mov r3, #88)
OSD_TIME = "2026-11-28 SAT 23:59:59"       # the app's OSD clock: "%04d-%02d-%02d %s %02d:%02d:%02d", SUN..SAT
OSD_LABEL = "SWIFI SE3KPT"                 # the vendor's default label (swann_config.dat "Name")
FT_LOAD_RENDER = 1 << 2
FT_LOAD_TARGET_MONO = 2 << 16
FT_Pos = FT_Fixed = FT_Long = C.c_long


class FT_Generic(C.Structure):
    _fields_ = [("data", C.c_void_p), ("finalizer", C.c_void_p)]


class FT_BBox(C.Structure):
    _fields_ = [("xMin", FT_Pos), ("yMin", FT_Pos), ("xMax", FT_Pos), ("yMax", FT_Pos)]


class FT_Vector(C.Structure):
    _fields_ = [("x", FT_Pos), ("y", FT_Pos)]


class FT_Glyph_Metrics(C.Structure):
    _fields_ = [(n, FT_Pos) for n in ("width", "height", "horiBearingX", "horiBearingY", "horiAdvance",
                                      "vertBearingX", "vertBearingY", "vertAdvance")]


class FT_Bitmap(C.Structure):
    _fields_ = [("rows", C.c_uint), ("width", C.c_uint), ("pitch", C.c_int), ("buffer", C.POINTER(C.c_ubyte)),
                ("num_grays", C.c_ushort), ("pixel_mode", C.c_ubyte), ("palette_mode", C.c_ubyte),
                ("palette", C.c_void_p)]


class FT_GlyphSlotRec(C.Structure):       # leading fields only (we never allocate it)
    _fields_ = [("library", C.c_void_p), ("face", C.c_void_p), ("next", C.c_void_p), ("glyph_index", C.c_uint),
                ("generic", FT_Generic), ("metrics", FT_Glyph_Metrics), ("linearHoriAdvance", FT_Fixed),
                ("linearVertAdvance", FT_Fixed), ("advance", FT_Vector), ("format", C.c_uint),
                ("bitmap", FT_Bitmap), ("bitmap_left", C.c_int), ("bitmap_top", C.c_int)]


class FT_FaceRec(C.Structure):            # leading fields only
    _fields_ = [("num_faces", FT_Long), ("face_index", FT_Long), ("face_flags", FT_Long), ("style_flags", FT_Long),
                ("num_glyphs", FT_Long), ("family_name", C.c_char_p), ("style_name", C.c_char_p),
                ("num_fixed_sizes", C.c_int), ("available_sizes", C.c_void_p), ("num_charmaps", C.c_int),
                ("charmaps", C.c_void_p), ("generic", FT_Generic), ("bbox", FT_BBox), ("units_per_EM", C.c_ushort),
                ("ascender", C.c_short), ("descender", C.c_short), ("height", C.c_short),
                ("max_advance_width", C.c_short), ("max_advance_height", C.c_short),
                ("underline_position", C.c_short), ("underline_thickness", C.c_short),
                ("glyph", C.POINTER(FT_GlyphSlotRec))]


def load_ft():
    name = ctypes.util.find_library("freetype") or "libfreetype.so.6"
    ft = C.CDLL(name)
    ft.FT_Init_FreeType.argtypes = [C.POINTER(C.c_void_p)]
    ft.FT_New_Face.argtypes = [C.c_void_p, C.c_char_p, C.c_long, C.POINTER(C.POINTER(FT_FaceRec))]
    ft.FT_Set_Pixel_Sizes.argtypes = [C.POINTER(FT_FaceRec), C.c_uint, C.c_uint]
    ft.FT_Load_Char.argtypes = [C.POINTER(FT_FaceRec), C.c_ulong, C.c_int32]
    ft.FT_Get_Char_Index.argtypes = [C.POINTER(FT_FaceRec), C.c_ulong]
    ft.FT_Get_Char_Index.restype = C.c_uint
    ft.FT_Get_Kerning.argtypes = [C.POINTER(FT_FaceRec), C.c_uint, C.c_uint, C.c_uint, C.POINTER(FT_Vector)]
    ft.FT_Done_Face.argtypes = [C.POINTER(FT_FaceRec)]
    ft.FT_Done_FreeType.argtypes = [C.c_void_p]
    ft.FT_Library_Version.argtypes = [C.c_void_p, C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_int)]
    return ft


FT = None


def ft_version():
    lib = C.c_void_p()
    FT.FT_Init_FreeType(C.byref(lib))
    a, b, c = C.c_int(), C.c_int(), C.c_int()
    FT.FT_Library_Version(lib, C.byref(a), C.byref(b), C.byref(c))
    FT.FT_Done_FreeType(lib)
    return f"{a.value}.{b.value}.{c.value}"


def shr6(v):            # the app: (v < 0 ? v + 63 : v) >> 6
    return (v + 63 if v < 0 else v) >> 6


def draw_and_save(path, size, text=CHARSET):
    """-> dict(width, height, ascent, descent, cell, canvas (rows of 0/1), glyphs{c: (x0, adv, w, rows, top)},
    missing [chars without a glyph], too_wide [chars whose bitmap is wider than the cell])"""
    lib = C.c_void_p()
    if FT.FT_Init_FreeType(C.byref(lib)):
        raise RuntimeError("FT_Init_FreeType failed")
    face = C.POINTER(FT_FaceRec)()
    if FT.FT_New_Face(lib, path.encode(), 0, C.byref(face)):
        raise RuntimeError(f"FT_New_Face failed: {path}")
    if FT.FT_Set_Pixel_Sizes(face, 0, size):
        raise RuntimeError("FT_Set_Pixel_Sizes failed")
    missing = [c for c in text if c != " " and FT.FT_Get_Char_Index(face, ord(c)) == 0]
    kern = FT_Vector()
    glyphs = []
    total = asc = desc = 0
    prev = 0
    for c in text:                                         # pass 1: measure (0x43e34..0x43f00)
        if FT.FT_Load_Char(face, ord(c), FT_LOAD_RENDER | FT_LOAD_TARGET_MONO):
            raise RuntimeError(f"FT_Load_Char({c!r}) failed")
        g = face.contents.glyph.contents
        bm = g.bitmap
        rows, width, pitch, top = bm.rows, bm.width, bm.pitch, g.bitmap_top
        bits = []
        for r in range(rows):
            row = []
            for x in range(width):
                byte = bm.buffer[r * pitch + (x >> 3)] if pitch >= 0 else bm.buffer[(rows - 1 - r) * -pitch + (x >> 3)]
                row.append((byte >> (7 - (x & 7))) & 1)
            bits.append(row)
        adv = shr6(g.advance.x)
        d = max(rows - top, 0)
        a = max(top, 0)
        asc, desc = max(asc, a), max(desc, d)
        kern.x = kern.y = 0
        FT.FT_Get_Kerning(face, ord(c), prev, 0, C.byref(kern))   # sic: char codes, (current, previous)
        k = shr6(kern.x)
        glyphs.append((c, k, adv, width, rows, top, bits))
        total += k + (width if width > adv else adv)
        prev = ord(c)
    height = asc + desc
    canvas = [[0] * total for _ in range(height)]
    pen = 0
    info = {}
    for c, k, adv, width, rows, top, bits in glyphs:      # pass 2: compose (0x43f9c..0x440c4)
        x0 = pen + k
        y0 = height - top - desc if top >= 0 else height - desc
        for r in range(rows):
            for x in range(width):
                if bits[r][x] and 0 <= y0 + r < height and x0 + x < total:
                    canvas[y0 + r][x0 + x] = 1
        info[c] = (x0, adv, width, rows, top)
        pen = x0 + adv
    FT.FT_Done_Face(face)
    FT.FT_Done_FreeType(lib)
    cell = total // len(text)
    too_wide = [c for c, (x0, adv, w, rows, top) in info.items() if w > cell]
    return dict(width=total, height=height, ascent=asc, descent=desc, cell=cell, canvas=canvas, glyphs=info,
                missing=missing, too_wide=too_wide, aligned=all(info[c][0] == i * cell for i, c in enumerate(text)))


def osd_image(m, s):
    """app_fonts_get_str_image: cut each char's cell out of the font picture"""
    cell, h = m["cell"], m["height"]
    w = len(s) * cell
    w16 = (w + 15) & ~15
    img = [[0] * w16 for _ in range(h)]
    for i, ch in enumerate(s):
        j = CHARSET.index(ch)
        for y in range(h):
            img[y][i * cell:(i + 1) * cell] = m["canvas"][y][j * cell:(j + 1) * cell]
    return img


def cell_of(m, ch):
    j, cell = CHARSET.index(ch), m["cell"]
    return [row[j * cell:(j + 1) * cell] for row in m["canvas"]]


def png(path, img, zoom=1):
    h, w = len(img), len(img[0]) if img else 0
    raw = b"".join(b"\0" + bytes(255 if img[y // zoom][x // zoom] else 0 for x in range(w * zoom))
                   for y in range(h * zoom))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w * zoom, h * zoom, 8, 0, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def main(argv):
    global FT
    fonts, pngdir, sizes = [], None, [25, 78]
    it = iter(argv)
    for a in it:
        if a == "--png":
            pngdir = next(it)
        elif a == "--sizes":
            sizes = [int(x) for x in next(it).split(",")]
        else:
            fonts.append(a)
    if not 1 <= len(fonts) <= 2:
        sys.exit(__doc__)
    FT = load_ft()
    print(f"FreeType {ft_version()} (system library; the app links its own FreeType 2 statically)")
    bad = 0
    res = {}
    for f in fonts:
        for sz in sizes:
            m = draw_and_save(f, sz)
            res[(f, sz)] = m
            print(f"{os.path.basename(f)} @ {sz} px: font picture {m['width']} x {m['height']} "
                  f"(ascent {m['ascent']}, descent {m['descent']}), cell {m['cell']} px, "
                  f"cells aligned {m['aligned']}, missing {m['missing']!r}, wider than cell {m['too_wide']!r}")
            for s in (OSD_TIME, OSD_LABEL):
                print(f"    OSD {s!r}: {(len(s) * m['cell'] + 15) & ~15} x {m['height']} px")
            if m["missing"] or m["too_wide"]:
                bad = 1
            if pngdir:
                os.makedirs(pngdir, exist_ok=True)
                z = 4 if sz < 40 else 1
                tag = os.path.splitext(os.path.basename(f))[0].replace(" ", "_")
                a, b = osd_image(m, OSD_TIME), osd_image(m, OSD_LABEL)
                wmax = max(len(a[0]), len(b[0]))
                pad = lambda im: [r + [0] * (wmax - len(r)) for r in im]
                png(os.path.join(pngdir, f"osd_{tag}_{sz}px.png"), pad(a) + [[0] * wmax] * 4 + pad(b), z)
    if len(fonts) == 2:
        a, b = fonts
        for sz in sizes:
            ma, mb = res[(a, sz)], res[(b, sz)]
            same = ma["cell"] == mb["cell"] and ma["height"] == mb["height"]
            print(f"@ {sz} px: cell {ma['cell']} vs {mb['cell']}, height {ma['height']} vs {mb['height']} -> "
                  f"{'same OSD box sizes' if same else 'DIFFERENT OSD box sizes'}")
            diffs = {}
            for ch in CHARSET:
                ca, cb = cell_of(ma, ch), cell_of(mb, ch)
                n = sum(1 for y in range(min(len(ca), len(cb))) for x in range(min(len(ca[0]), len(cb[0])))
                        if ca[y][x] != cb[y][x]) if ca and cb and ca[0] and cb[0] else 0
                ink = sum(map(sum, ca)) if ca and ca[0] else 0
                diffs[ch] = (n, ink)
            dd = sorted(((n, ch, ink) for ch, (n, ink) in diffs.items() if n), reverse=True)
            print(f"    glyphs with any differing pixel: {len(dd)} of 88; "
                  f"identical: {''.join(ch for ch in CHARSET if not diffs[ch][0])!r}")
            print("    most different (pixels differ / ink pixels of the stock glyph): " +
                  ", ".join(f"{ch!r} {n}/{ink}" for n, ch, ink in dd[:14]))
            osd = "0123456789-: "
            print(f"    date/time glyphs ({osd!r}) differing: " +
                  (", ".join(f"{ch!r} {diffs[ch][0]}" for ch in osd if diffs[ch][0]) or "none"))
    return bad


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
