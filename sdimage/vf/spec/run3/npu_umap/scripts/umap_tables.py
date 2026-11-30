"""umap_tables.py - machine-readable tables from the run3 /proc/umap captures.

usage: python -I umap_tables.py CAPTURE_DIR OUT_DIR

Writes (OUT_DIR):
  mmz_map.csv        every MMB of /proc/umap/media-mem (phase A1; identical in all six captures), with
                     size, gap before it and the role this spec assigns to it
  vb_pools.csv       /proc/umap/vb pool table (A1)
  umap_static.txt    which pages are byte-identical in all six captures
Read-only on the capture files.
"""
import csv
import os
import re
import sys

ROLE = {
    "sys_scale_coef": "kernel: VPSS/VGS scaler coefficient table (sys)",
    "usr_level": "LOGMPP_GET_BUF_INFO buffer the app USER_REMAPs (user-side log levels)",
    "vgs_reg_node": "kernel: VGS register node list",
    "VbPool": "common VB pool (VB_SET_CONFIG)",
    "VbPool_supC": "per-pool supplement block (frame-info private area, VPSS frame +112/+120)",
    "vi_ldc_mesh": "kernel: VI LDC mesh (LDC disabled, still allocated)",
    "isp_be_buff": "ISP BE register slots 5 x 0x2400 (app REMAP_CACHED 0xb400)",
    "isp_fe_buff": "ISP FE buffer 0x100 used",
    "isp_frame_info_": "ISP frame info (0x58 used, umap isp ALG INFO)",
    "isp_fe_stat": "ISP FE statistics (8 B used)",
    "isp_be_stat": "ISP BE statistics 2 x 0x17c8",
    "isp_attr_buff": "ISP FE/BE stat attributes (5 x 8 + 5 x 0x40, umap isp STAT INFO)",
    "isp_user_proc": "ISP library status text (ISP_GET_PROC_BUFF_INFO)",
    "pipe1_y3d": "VPSS pipe 1 3DNR reference frame (2304x1728 YUV420 = 5,971,968 B)",
    "vpss1_luma": "kernel: VPSS group 1 luma statistics",
    "vpss1_luma_chec": "kernel: VPSS group 1 luma check",
    "h264e0_Node": "H.264 chn 0 node list", "h264e0_cabac": "H.264 chn 0 CABAC context",
    "h264e0_Str0": "H.264 chn 0 stream ring (GET_BUF_INFO 0x384000, app mmaps 2x)",
    "h264e0_Str_Ring": "H.264 chn 0 second stream area", "h264e0_mv_out": "H.264 chn 0 motion vectors",
    "h264e0_pic_info": "H.264 chn 0 picture info (private VB pools 3/4)",
    "h264e0_rcn0": "H.264 chn 0 reconstruction/reference frame (private VB pool 5)",
    "h264e1_Node": "H.264 chn 1 node list", "h264e1_cabac": "H.264 chn 1 CABAC context",
    "h264e1_Str0": "H.264 chn 1 stream ring (GET_BUF_INFO 0x7f000, app mmaps 2x)",
    "h264e1_Str_Ring": "H.264 chn 1 second stream area", "h264e1_mv_out": "H.264 chn 1 motion vectors",
    "h264e1_pic_info": "H.264 chn 1 picture info (private VB pools 6/7)",
    "h264e1_rcn0": "H.264 chn 1 reconstruction/reference frame (private VB pool 8)",
    "jpege2_str": "MJPEG chn 2 stream ring (GET_BUF_INFO 0xa9000; never used)",
    "npu_work_mem": "NPU work memory of the person/pet model (app ALLOC, REMAP_CACHED); outputs at seg*64K",
    "rgn_pin_pon0": "OSD canvas handle 0 (date/time, chn 0)", "rgn_pin_pon1": "OSD canvas handle 1 (name, chn 0)",
    "rgn_pin_pon2": "OSD canvas handle 2 (logo, chn 0)", "rgn_pin_pon3": "OSD canvas handle 3 (date/time, chn 1)",
    "rgn_pin_pon4": "OSD canvas handle 4 (name, chn 1)", "rgn_pin_pon5": "OSD canvas handle 5 (logo, chn 1)",
    "ai_dma_buf0": "AI DMA ring (umap ai cb_phy, 1280 B = 4 x 320 B used)",
    "ai_proc_buf0_0": "AI proc block (AI_GET_PROC_PHYADDR, app maps 616 B)",
    "ao(0) dma": "AO DMA ring (umap ao cb_phy, 1280 B used)",
    "ao(0/0) proc": "AO channel proc block (AO_GET_CHN_PROC, app maps 572 B)",
    "img buff": "YAMNet input 64x298 u8 (app ALLOC 0x4a80)",
    "npu_buf": "NPU model DMA blob sec[4..7] (person/pet at 0x3F62B000, YAMNet at 0x3FA93000)",
    "svp_rgb_mem": "VGS RGBX 640x360 output = NPU input (IMG_EXT_CFG)",
    "work_buff": "YAMNet NPU work memory (uncached)",
}
NOTIFY = {0x3F5CC000: "acomm 0x1e0100 mic FIFO (3084 B)", 0x3F5CF000: "acomm 0x1e0400 EC FIFO (3084 B)",
          0x3F5D2000: "acomm 0x1f0200 speaker FIFO (app ALLOC 7460 B)"}
FILES = ["umap_A1_litday.txt", "umap_A2_litday.txt", "umap_B1_night_lit.txt", "umap_B2_night_lit.txt",
         "umap_C1_auto_after_night.txt", "umap_C2_auto_after_night.txt"]


def pages(path):
    t = open(path, encoding="latin-1").read()
    parts = re.split(r"^=== /proc/umap/(\S+)\n", t, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def main():
    cap, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    P = [pages(os.path.join(cap, f)) for f in FILES]
    with open(os.path.join(out, "umap_static.txt"), "w") as f:
        for name in P[0]:
            same = all(p.get(name) == P[0][name] for p in P)
            f.write(f"{name:12s} {'identical in A1..C2' if same else 'changes'}\n")
    mm = P[0]["media-mem"]
    rows = []
    prev_end = None
    for m in re.finditer(r"MMB: phys\(0x([0-9A-F]+), 0x([0-9A-F]+)\), kvirt=0x([0-9A-F]+), flags=0x([0-9A-F]+), "
                         r"length=(\d+)KB,\s+name=\"([^\"]*)\"", mm):
        a, e, kv, fl, kb, name = int(m[1], 16), int(m[2], 16), int(m[3], 16), int(m[4], 16), int(m[5]), m[6]
        gap = a - prev_end if prev_end is not None else a - 0x3C300000
        role = NOTIFY.get(a, ROLE.get(name, ""))
        rows.append(dict(phys=f"0x{a:08X}", end=f"0x{e:08X}", bytes=e - a + 1, kb=kb, name=name,
                         kvirt=f"0x{kv:08X}", flags=f"0x{fl:X}", gap_before=gap, role=role))
        prev_end = e + 1
    tail = 0x40000000 - prev_end
    with open(os.path.join(out, "mmz_map.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    vb = P[0]["vb"]
    pools = re.findall(r"^(\d+)\s+(0x[0-9a-f]+)\s+(0x[0-9a-f]+)\s+(\d)\s+(-?\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)",
                       vb, flags=re.M)
    with open(os.path.join(out, "vb_pools.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["pool_id", "phy_addr", "vir_addr", "is_comm", "owner", "blk_size", "blk_cnt", "free_A1",
                    "min_free_A1", "end"])
        for p in pools:
            w.writerow(list(p) + [hex(int(p[1], 16) + int(p[5]) * int(p[6]))])
    print(len(rows), "MMBs; free tail after the last MMB:", hex(tail), "; pools:", len(pools))
    gaps = [(r["phys"], r["gap_before"]) for r in rows if r["gap_before"]]
    print("gaps before:", [(g[0], hex(g[1])) for g in gaps])


if __name__ == "__main__":
    main()
