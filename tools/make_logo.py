"""Make the camera's video watermark from any PNG (the vendor app burns these into the stream).

usage:  python -I tools\\make_logo.py <logo.png> <out_dir> [--align right|left|center] [--frame <frame.png>]

The vendor app reads two raw files from /mnt/data (no header, row-major, 16-bit little-endian
ARGB1555 = 1 alpha bit + 5/5/5 colour):
    logo_960x720.argb   144 x 47 px   (960x720 streams)
    logo_3k.argb        304 x 100 px  (2560x1920 encoder)
The source is cropped to its visible pixels, scaled (alpha-correct) to fill the box height,
aligned inside the box (default right: the box sits in the bottom-right corner of the video),
then reduced to 1-bit alpha. Writes both .argb files and previews (checkerboard, and on a video
frame if --frame is given).
"""
import argparse
import os
import numpy as np
from PIL import Image, ImageDraw

BOXES = {"logo_960x720.argb": (144, 47), "logo_3k.argb": (304, 100)}


def fit(src, box, align):
    w, h = box
    bb = src.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if not bb:
        raise SystemExit("the image is fully transparent")
    img = src.crop(bb)
    scale = min(w / img.width, h / img.height)
    nw, nh = max(1, round(img.width * scale)), max(1, round(img.height * scale))
    img = img.convert("RGBa").resize((nw, nh), Image.LANCZOS).convert("RGBA")    # premultiplied resample
    out = Image.new("RGBA", box, (0, 0, 0, 0))
    x = {"right": w - nw, "left": 0, "center": (w - nw) // 2}[align]
    out.alpha_composite(img, (x, h - nh))
    return out


def to_argb1555(img):
    a = np.asarray(img, dtype=np.uint16)
    r, g, b, al = (a[..., 0] * 31 + 127) // 255, (a[..., 1] * 31 + 127) // 255, (a[..., 2] * 31 + 127) // 255, a[..., 3]
    v = np.where(al >= 128, (1 << 15) | (r << 10) | (g << 5) | b, 0).astype("<u2")
    return v.tobytes()


def from_argb1555(buf, w):
    v = np.frombuffer(buf, dtype="<u2").reshape(-1, w).astype(np.uint32)
    rgba = np.dstack([((v >> 10) & 31) * 255 // 31, ((v >> 5) & 31) * 255 // 31, (v & 31) * 255 // 31,
                      np.where(v >> 15, 255, 0)]).astype(np.uint8)
    return Image.fromarray(rgba, "RGBA")


def checker(size, sq=8):
    im = Image.new("RGBA", size, (190, 190, 190, 255))
    d = ImageDraw.Draw(im)
    for y in range(0, size[1], sq):
        for x in range(0, size[0], sq):
            if (x // sq + y // sq) % 2:
                d.rectangle([x, y, x + sq - 1, y + sq - 1], fill=(120, 120, 120, 255))
    return im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("png")
    ap.add_argument("out")
    ap.add_argument("--align", default="right", choices=["right", "left", "center"])
    ap.add_argument("--frame", help="a 960-wide video frame to preview on")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    src = Image.open(a.png).convert("RGBA")
    for name, box in BOXES.items():
        data = to_argb1555(fit(src, box, a.align))
        assert len(data) == box[0] * box[1] * 2
        open(os.path.join(a.out, name), "wb").write(data)
        back = from_argb1555(data, box[0])
        prev = checker((box[0] * 3, box[1] * 3))
        prev.alpha_composite(back.resize((box[0] * 3, box[1] * 3), Image.NEAREST))
        prev.convert("RGB").save(os.path.join(a.out, name + ".preview.png"))
        print(f"{name}: {box[0]}x{box[1]} ARGB1555, {len(data)} bytes, opaque pixels "
              f"{sum(1 for i in range(0, len(data), 2) if data[i + 1] & 0x80)}")
        if a.frame and box == (144, 47):
            fr = Image.open(a.frame).convert("RGBA")
            x, y = fr.width - box[0] - 14, fr.height - box[1] - 10      # where the stock logo sits
            fr.alpha_composite(back, (x, y))
            fr.convert("RGB").save(os.path.join(a.out, "on_video_preview.png"))
            print("on-video preview:", os.path.join(a.out, "on_video_preview.png"))


if __name__ == "__main__":
    main()
