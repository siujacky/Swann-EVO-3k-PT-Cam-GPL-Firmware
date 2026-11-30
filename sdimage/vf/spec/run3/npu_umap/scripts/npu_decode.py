"""npu_decode.py - reference decoder for the person/pet YOLOv8 outputs in an npu_work_mem image.

usage: python -I npu_decode.py MODEL_JSON WORKMEM(.mmz|.bin) [--conf 0.25] [--iou 0.45]

MODEL_JSON comes from npu_model.py. WORKMEM is an mmzdump file of 0x3F380000:0x200000 (first record used)
or a raw 2 MiB image. The six outputs are three (box, cls) pairs, one per stride:
    box: H x W x 4 uint8, channels l, t, r, b  (distances in grid units, dequantised)
    cls: H x W x 2 uint8 (+2 padding bytes per cell), logits; score = sigmoid(logit)
Decode per cell (gx, gy) with stride s = 640 / W (= 352 / H):
    cx, cy = (gx + 0.5) * s, (gy + 0.5) * s
    box = (cx - l*s, cy - t*s, cx + r*s, cy + b*s)  in 640x360 AI-image pixels (rows >= 352 never seen)
then a per-class greedy NMS. A validity report is printed first: a tensor that was overwritten by the
next inference (see RUN3_NPU_UMAP.md 1.5) shows no 4-byte cell structure and must not be decoded.
"""
import json
import math
import struct
import sys

import numpy as np


def load_workmem(path):
    d = open(path, "rb").read()
    if d[:4] == b"MMZ1":
        magic, ver, sample, idx, phys, ln, t = struct.unpack_from("<4sIIIQQQ", d, 0)
        if phys != 0x3F380000 or ln < 0x150000:
            raise ValueError("first record is not npu_work_mem")
        return np.frombuffer(d[40:40 + ln], np.uint8)
    return np.frombuffer(d, np.uint8)


def row_period_score(t, cell_bytes, w):
    """correlation of the byte stream with itself one tensor row later (high for a real HWC tensor)."""
    x = t.astype(float).ravel()
    x -= x.mean()
    lag = w * cell_bytes
    a, b = x[:-lag], x[lag:]
    den = math.sqrt(float(np.dot(a, a) * np.dot(b, b))) or 1.0
    return float(np.dot(a, b) / den)


def tensors(model, wm):
    out = []
    for o in model["outputs"]:
        raw = wm[o["offset"]:o["offset"] + o["bytes"]].reshape(o["h"], o["w"], o["c_stride"])
        out.append((o, raw))
    return out


def nms(dets, iou_thr):
    dets = sorted(dets, key=lambda d: -d[1])
    keep = []
    for d in dets:
        ok = True
        for k in keep:
            if k[0] != d[0]:
                continue
            ix = max(0.0, min(d[4], k[4]) - max(d[2], k[2]))
            iy = max(0.0, min(d[5], k[5]) - max(d[3], k[3]))
            inter = ix * iy
            union = (d[4] - d[2]) * (d[5] - d[3]) + (k[4] - k[2]) * (k[5] - k[3]) - inter
            if union > 0 and inter / union > iou_thr:
                ok = False
                break
        if ok:
            keep.append(d)
    return keep


def main():
    args = sys.argv[1:]
    conf = float(args[args.index("--conf") + 1]) if "--conf" in args else 0.25
    iou = float(args[args.index("--iou") + 1]) if "--iou" in args else 0.45
    model = json.load(open(args[0]))
    wm = load_workmem(args[1])
    ts = tensors(model, wm)
    force = "--force" in args
    print("validity: a cls tensor (2 channels + 2 padding bytes per cell) is taken as intact only if its")
    print("padding bytes hold one constant value; box tensors have no padding and cannot be self-checked")
    valid = {}
    for o, raw in ts:
        kind = "box" if o["c"] == 4 else "cls"
        extra = ""
        if o["c"] < o["c_stride"]:
            pad = np.unique(raw[:, :, o["c"]:])
            valid[(o["w"], o["h"])] = len(pad) == 1
            extra = " padding values %s -> %s" % ([int(v) for v in pad[:6]],
                                                   "intact" if len(pad) == 1 else "OVERWRITTEN")
        print("  hw%-3d %s %dx%d seg %d: row-period corr %.3f%s" % (
            o["hw_layer"], kind, o["w"], o["h"], o["seg"], row_period_score(raw, o["c_stride"], o["w"]), extra))
    # pair outputs by grid size
    grids = {}
    for o, raw in ts:
        grids.setdefault((o["w"], o["h"]), {})["box" if o["c"] == 4 else "cls"] = (o, raw)
    logit_thr = math.log(conf / (1 - conf))
    dets = []
    for (w, h), p in sorted(grids.items()):
        (ob, rb), (oc, rc) = p["box"], p["cls"]
        s = 640.0 / w
        qthr = math.ceil(oc["zero_point"] + logit_thr / oc["scale"])
        print("stride %2d grid %dx%d: cls q >= %d  (max score of this head %.3f)%s" % (
            s, w, h, qthr, 1 / (1 + math.exp(-oc["max_real"])),
            "" if valid.get((w, h)) or force else "  -> skipped (cls overwritten; --force to decode)"))
        if not (valid.get((w, h)) or force):
            continue
        cls = rc[:, :, :2].astype(int)
        hit = np.argwhere(cls >= qthr)
        for gy, gx, c in hit:
            logit = (cls[gy, gx, c] - oc["zero_point"]) * oc["scale"]
            score = 1 / (1 + math.exp(-logit))
            l, t, r, b = ((rb[gy, gx, :4].astype(float) - ob["zero_point"]) * ob["scale"]).tolist()
            cx, cy = (gx + 0.5) * s, (gy + 0.5) * s
            x1, y1, x2, y2 = cx - l * s, cy - t * s, cx + r * s, cy + b * s
            dets.append((int(c), score, max(0.0, x1), max(0.0, y1), min(640.0, x2), min(352.0, y2)))
    keep = nms(dets, iou)
    print("candidates %d, after NMS %d (conf %.2f, iou %.2f)" % (len(dets), len(keep), conf, iou))
    for d in keep[:30]:
        print("  class %d score %.3f box (%.0f, %.0f) - (%.0f, %.0f)" % d)


if __name__ == "__main__":
    main()
