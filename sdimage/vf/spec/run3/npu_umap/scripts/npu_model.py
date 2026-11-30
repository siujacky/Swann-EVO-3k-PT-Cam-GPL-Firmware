"""npu_model.py - parse an XMedia NPU model file (.bin / .xmm) into its hardware layer table and outputs.

usage: python -I npu_model.py MODEL.bin OUT.json

Layout (DERIVED from the stock models, cross-checked against /proc/umap/xmcl.<pid> and the run3 work-buffer
dump; field positions first proposed by the third-party xm_xmm_model.c, re-derived and checked here):
  header      : u32 sec_size[8], 32 + sum == file size
  sec[0]      : 16-byte records; op = bits 0..4. op 0 = network header, op 3 = per-layer quantisation record
                (bit 44 = "is a graph output", bits 12..43 = float32 output scale, bits 68..77 = layer ref),
                op 12 = companion record of each op 3
  sec[4]      : 16-byte NPU records, 3 per hardware layer: X (bit0=1, bit127=1), P (bit0=1, bit127=0),
                L (bit0=0). P bits 25..36 = out_w, 73..84 = out_h; L bits 1..12 in_w, 13..24 in_h,
                25..36 in_c, 49..60 out_c, 77..84 out zero point, 112..116 output segment
  sec[4..7]   : the DMA blob copied to `npu_buf`
Output tensors are HWC uint8 at work_mem + seg * seg_size, channel stride = c rounded up to a multiple of 4,
row stride = w * channel stride (VERIFIED in run3 for c = 2, 3, 4, 16, 32).
op-3 output record k refers to hardware layer ref + (hw_layers - op0.layers) (= +6 for the person/pet model).
"""
import json
import struct
import sys


def bits(rec, pos, n):
    return (int.from_bytes(rec, "little") >> pos) & ((1 << n) - 1)


def parse(path):
    b = open(path, "rb").read()
    sz = struct.unpack_from("<8I", b, 0)
    if 32 + sum(sz) != len(b):
        raise ValueError("section sizes do not add up to the file size")
    off = [32]
    for s in sz:
        off.append(off[-1] + s)
    sec0 = b[off[0]:off[0] + sz[0]]
    hdr = None
    op3 = []
    for r in range(len(sec0) // 16):
        rec = sec0[r * 16:(r + 1) * 16]
        op = bits(rec, 0, 5)
        if op == 0 and hdr is None:
            hdr = dict(version=bits(rec, 5, 8), seg_cnt=bits(rec, 19, 7), unsign=bits(rec, 26, 1),
                       layers=bits(rec, 33, 10), post=bits(rec, 43, 3), ext_img=bits(rec, 49, 1),
                       seg_size=bits(rec, 50, 32), in_w=bits(rec, 82, 12), in_h=bits(rec, 94, 12),
                       in_c=bits(rec, 106, 4), tf_flag_b110=bits(rec, 110, 1))
        elif op == 3:
            scale = struct.unpack("<f", struct.pack("<I", bits(rec, 12, 32)))[0]
            op3.append(dict(index=len(op3), sec0_record=r, is_output=bits(rec, 44, 1), scale=scale,
                            ref=bits(rec, 68, 10), hex=rec.hex()))
    sec4 = b[off[4]:off[4] + sz[4]]
    recs = [sec4[i * 16:(i + 1) * 16] for i in range(len(sec4) // 16)]
    hw = []
    pend = None
    for rec in recs:
        b0, b127 = rec[0] & 1, rec[15] >> 7
        if b0 == 1 and b127 == 0:
            pend = (bits(rec, 25, 12), bits(rec, 73, 12))
        elif b0 == 0:
            iw, ih, ic = bits(rec, 1, 12), bits(rec, 13, 12), bits(rec, 25, 12)
            ow, oh = pend if pend else (iw, ih)
            oc = bits(rec, 49, 12)
            cs = oc if oc % 4 == 0 else (oc + 3) // 4 * 4
            seg = bits(rec, 112, 5)
            nbytes = ow * oh * cs
            hw.append(dict(layer=len(hw), in_w=iw, in_h=ih, in_c=ic, out_w=ow, out_h=oh, out_c=oc,
                           c_stride=cs, seg=seg, offset=seg * hdr["seg_size"], bytes=nbytes,
                           end=seg * hdr["seg_size"] + nbytes, zero_point=bits(rec, 77, 8)))
            pend = None
    delta = len(hw) - hdr["layers"]
    outs = []
    for o in op3:
        if not o["is_output"]:
            continue
        L = hw[o["ref"] + delta]
        outs.append(dict(op3_index=o["index"], hw_layer=L["layer"], w=L["out_w"], h=L["out_h"], c=L["out_c"],
                         c_stride=L["c_stride"], seg=L["seg"], offset=L["offset"], bytes=L["bytes"],
                         scale=o["scale"], zero_point=L["zero_point"],
                         max_real=(255 - L["zero_point"]) * o["scale"],
                         min_real=(0 - L["zero_point"]) * o["scale"]))
    return dict(file=path.replace("\\", "/").split("/")[-1], size=len(b), sec_size=list(sz),
                sec_offset=off[:8], dma_blob_bytes=sum(sz[4:8]), header=hdr,
                workbuf_bytes=hdr["seg_cnt"] * hdr["seg_size"], hw_layers=len(hw), op3_records=len(op3),
                hw_minus_op0_layers=delta, max_extent_bytes=max(L["end"] for L in hw),
                outputs=outs, layers=hw)


def main():
    m = parse(sys.argv[1])
    json.dump(m, open(sys.argv[2], "w"), indent=1)
    print(m["file"], "hw layers", m["hw_layers"], "workbuf", hex(m["workbuf_bytes"]),
          "max extent", hex(m["max_extent_bytes"]), "seg_size", m["header"]["seg_size"])
    for o in m["outputs"]:
        print("  op3#%d hw%d %dx%dx%d (stride %d) seg %d off 0x%05x %d B scale %.6g zp %d real [%.2f, %.2f]" % (
            o["op3_index"], o["hw_layer"], o["w"], o["h"], o["c"], o["c_stride"], o["seg"], o["offset"],
            o["bytes"], o["scale"], o["zero_point"], o["min_real"], o["max_real"]))


if __name__ == "__main__":
    main()
