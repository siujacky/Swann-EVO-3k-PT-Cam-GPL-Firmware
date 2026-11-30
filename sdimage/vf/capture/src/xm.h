/* SPDX-License-Identifier: MIT */
/*
 * xm.h - the xmedia kernel interface vf-capture uses: request numbers, argument sizes and the
 * byte offsets it reads or patches. Every value is CONFIRMED by the xmtrace recordings of the
 * stock app (sdimage/vf/spec/BRINGUP_SPEC.md, section numbers in brackets) unless marked
 * INFERRED. Argument images themselves come from vseq_gen.c (vendor data); this file only
 * names fields.
 *
 * All arguments are handled as little-endian byte arrays with explicit offsets (xm_rd32 /
 * xm_wr32), never as C structs, so the 32-bit camera and a 64-bit test host see the same bytes.
 */
#ifndef VFC_XM_H
#define VFC_XM_H

#include <stdint.h>
#include <string.h>

/* ------------------------------------------------------------------ devices */
#define XM_DEV_SYS   "/dev/sys"
#define XM_DEV_VB    "/dev/vb"
#define XM_DEV_MMZ   "/dev/mmz_userdev"
#define XM_DEV_LOG   "/dev/logmpp"
#define XM_DEV_VI    "/dev/vi"
#define XM_DEV_VPSS  "/dev/vpss"
#define XM_DEV_VENC  "/dev/venc"
#define XM_DEV_ISP   "/dev/isp"
#define XM_DEV_I2C   "/dev/i2c-0"
#define XM_DEV_MOTOR "/dev/stepper0"   /* "6 1" / "6 0": IR on / off (motor.ko) [5.12] */

/* ------------------------------------------------------------------ /dev/sys [5.1] */
#define SYS_INIT            0xc0685900u  /* 104 B */
#define SYS_EXIT            0x00005901u
#define SYS_BIND            0x40185905u  /* 24 B {src mod, dev, chn; dst mod, dev, chn} */
#define SYS_MOD_CTRL        0xc00c5915u  /* 12 B {id, op, value} (sdimage/enable_sensor) */
#define SYS_SET_OSD_LINK    0x40045918u
#define SYS_SET_YUV2RGB_LINK 0x4004591cu
#define SYS_MOD_CLK_GET_ID  9u
#define SYS_MOD_OP_CLK_GET  0x3eu        /* {9, 0x3e, x} -> value 24000000 [5.1] */

/* ------------------------------------------------------------------ /dev/vb [5.2] */
#define VB_GET_BUFFER_CONFIG 0xc040420fu /* 64 B: in +16 w, +20 h, +24 align; out +28 total */
#define VB_EXIT             0x0000420au  /* frees the pools and clears the config */
#define VB_SET_CONFIG       0x40c84209u  /* 200 B: +0 supplement, +4 max_pool_cnt, +8 pool[16] {size, cnt, remap} */
#define VB_GBC_W            16
#define VB_GBC_H            20
#define VB_GBC_TOTAL        28
#define VB_POOL0_SIZE       8            /* pool[0].blk_size in VB_SET_CONFIG */

/* ------------------------------------------------------------------ /dev/mmz_userdev [5.3] */
#define MMB_USER_REMAP        0xc0506d14u /* 80 B mmb_info: +0 phys, +8 size, +16 user VA (out), +20 0x103 */
#define MMB_USER_REMAP_CACHED 0xc0506d15u
#define MMB_USER_UNMAP        0xc0506d16u /* +16 user VA */
#define MMB_FLUSH_DCACHE_DIRTY 0x400c6432u /* 12 B {phys, VA, size} */
#define MMB_INFO_SIZE         80
#define MMB_PHYS              0
#define MMB_SIZE              8
#define MMB_VA                16
#define MMB_PROT              20
#define MMB_PROT_APP          0x103u

/* ------------------------------------------------------------------ /dev/logmpp */
#define LOGMPP_GET_BUF_INFO 0x80104c04u  /* 16 B out {u64 phys, u32 size, u32 ?} */

/* ------------------------------------------------------------------ /dev/vi [5.4] */
#define VI_BIND_FD          0x40044900u
#define VI_INIT             0x00004901u
#define VI_EXIT             0x00004902u
#define VI_SET_DEV_CONFIG   0x403c4903u
#define VI_ENABLE_DEV       0x00004905u
#define VI_SET_MIPI_PHY_CFG 0x40044907u
#define VI_BIND_DEV_PIPE    0x40044908u
#define VI_CREATE_PIPE      0x4030490du
#define VI_GET_PIPE_CONFIG  0x8030490fu
#define VI_START_PIPE       0x00004910u
#define VI_SET_CHN_CONFIG   0x402c4925u
#define VI_ENABLE_CHN       0x00004929u

/* ------------------------------------------------------------------ /dev/isp [5.6] */
#define ISP_BIND_FD         0x40044d00u
#define ISP_OPEN_PIPE       0x40b44d01u  /* 180 B, sent as recorded (run1). +173..+175 are padding the
                                            app's builder never writes (0xfc run1/run2, 0xd8 run3,
                                            RUN3_TRACE 3.2 #5): the compares mask them, 0 would do */
#define ISP_OPEN_PIPE_PAD   173          /* first padding byte (3 bytes) */
#define ISP_CLOSE_PIPE      0x00004d02u  /* not in the recordings: closes the pipe, whoever opened it (xm_isp.ko
                                            isp_close_pipe, which close(/dev/sys) runs for its own process);
                                            vf-capture: only for a pipe a dead process left open (D18) */
#define ISP_PIPE_EXISTS     0x80010010u  /* ISP_OPEN_PIPE: the pipe is open already (drv_isp_ctx_init) */
#define ISP_GET_ALG_BUFF_INFO 0x80204d04u /* out {u64 BE phys, u32 slot size, u32 slots, u64 FE phys, u32 size, u32 n} */
#define ISP_GET_ALG_BUFF    0x80204d05u  /* out {u32 BE idx, garbage, u64 BE phys, u32 FE idx, garbage, u64 FE phys} */
#define ISP_PUT_ALG_BUFF    0x40204d06u  /* = GET_ALG_BUFF out */
#define ISP_WAIT_FRAME_START 0x00004d07u /* blocks <= 75 ms; 0x80010006 on timeout */
#define ISP_GET_STAT_BUFF_INFO 0x80204d08u /* out {u64 BE stat phys, u32 size, u32 n, u64 FE stat phys, u32 size, u32 n} */
#define ISP_GET_STAT_BUFF   0x80204d09u  /* out {u32 idx, u32 size, u64 phys, u32 FE idx, u32 size, u64 FE phys} */
#define ISP_PUT_STAT_BUFF   0x40204d0au  /* = GET_STAT_BUFF out */
#define ISP_GET_PROC_BUFF_INFO 0x80104d0bu /* out {u64 phys, u32 size, ?} */
#define ISP_LOCK            0x00004d0cu
#define ISP_UNLOCK          0x00004d0du
#define ISP_SET_PIPE_ATTR   0x400c4d0eu  /* 12 B {30, 1, 75 ms} */
#define ISP_FRAME_TIMEOUT   0x80010006u

/* BE algorithm buffer (one 0x2400 slot): the 7 DMA windows of ISP_NIGHT_SPEC 3.4, and the fields
 * located in the vendor's own per-frame images of run3-lit (spec/run3/RUN3_ISP.md 4.2 / 9,
 * spec/run3/isp/be_field_map.csv; [V] = seen in all 90 recorded slots, [I] = inferred) */
#define BE_SLOT_SIZE        0x2400u
#define Q12_ONE             4096u        /* gain 1.0 of the WB and ISP digital gains (Q12) [V] */
#define BE_ELSC             0x030c       /* lens shading: 3 x 16 B coefficients R/G/B, r/g/b_max at 0x33c,
                                            derived terms 0x4e4..0x573; follow the colour temperature [V] */
#define BE_WB               0x0374       /* WB gains, Q12: u32 R<<16 | Gr, u32 B<<16 | Gb [V] */
#define BE_DGN_EN           0x0384       /* u32 = 1 in every vendor slot (DGN enable [I]) */
#define BE_ISP_DGAIN        0x038c       /* ISP digital gain, Q12, 2 x u32 g<<16 | g (4 equal values; the
                                            kernel re-patches it from BE_SYNC_GAIN, 2 frames late) [V] */
#define BE_CHROMA           0x08c0       /* u8 pair at +2/+3: 100/100 day, 0/0 night (chroma gain [I]) */
#define BE_DRC_CURVE        0x1174       /* 64 x u16 tone curve (identity in lit day, shadow lift at night) */
#define BE_CCM_EN           0x1474       /* bit 31: CCM on (1 day, 0 night) [V] */
#define BE_CCM              0x1480       /* 9 x s12 x512, memory order c00 c01 c10 c02 c11 c12 c20 c21 c22 [V] */
#define BE_CSC              0x1492       /* RGB->YUV BT.601 full range x512: the same day and night [V] */
#define BE_W3_DN            0x14b4       /* 0x3648 day, 0x283f night (meaning [U]) */
#define BE_STAT_ATTR        0x1858       /* 64 B: +0 frame number, +8 u16 zone rows, +10 u16 cols,
                                            +12 u16 zone width, +14 height, +16 grid (-> stat+0x1620) [V] */
#define BE_FRAME_NO         0x1858       /* u32 frame number, +1 per slot handed over [V] */
#define BE_SYNC             0x1898       /* u32 valid flag, then regs_info (2064 B) */
#define BE_SYNC_REGS        0x189c       /* all u32 [V]: +0 bus type 0, +4 i2c dev 0, +8 delay max 3,
                                            +12 reg_num 6, +16 rec[] */
#define BE_SYNC_REC_SIZE    32           /* 8 x u32 {update, delay 2, cfg_pos 0, dev_addr 0x60, reg,
                                            addr_bytes 2, data, data_bytes 1} [V] */
#define BE_SYNC_RECS        6            /* 0x3101 0x3100 0x4007 0x3102 0x401d 0x4003 */
#define BE_SYNC_GAIN        (BE_SYNC + 0x814) /* 0x20ac: 4 x u32 ISP digital gain, Q12, the same value
                                                 4 times (= 16 x the AE's isp_dgain x256) [V] */
/* the 88 bytes 0x20c8 .. 0x211f are the frame information: the kernel copies them out of every slot it
 * takes (xm_isp.ko hal_isp_alg_get_frame_info, for xm_vi.ko and xm_vpss.ko): all of them into the frame's
 * supplement, 0x2110 / 0x2114 into the video frame's words +88 / +92 (0 / 1 in the recorded frames) [D] */
#define BE_AE_ISO           0x20c8       /* the AE copies [V]: ISO = floor(100 x gain / 1024) */
#define BE_AE_INT_US        0x20cc       /*   exposure, us = trunc(lines x 22.222) */
#define BE_AE_ISP_DGAIN     0x20dc       /*   ISP digital gain, Q12 (= BE_SYNC_GAIN) */
#define BE_AE_AGAIN         0x20f4       /*   analog gain x1024 (MIS4001 table) */
#define BE_AE_DGAIN         0x20f8       /*   sensor digital gain x1024: always 1024 */
#define BE_FI_ONE           0x210c       /*   1 in every vendor slot (meaning [U]) */
#define BE_FI_W92           0x2114       /*   1 in every vendor slot: the video frame's word +92 */
#define BE_FRAME_NEXT       0x2120       /* u32 frame number + 1 [V] */
#define BE_GAMMA_EN         0x2124       /* u32 1: the kernel loads the LUT [V] */
#define BE_GAMMA_LUT        0x2128       /* u16[257], 12-bit: the PQBin gamma at nodes 0, 4 .. 1024 [V] */
#define BE_GAMMA_NODES      257
#define FE_IMAGE_SIZE       0x100u       /* the FE slot: +0x08 frame number, +0x12 u16 20, +0x14 HTS 3013,
                                            +0x18 VTS 2250, rest 0; the kernel's FE copy is a stub [V] */
#define FE_FRAME_NO         0x08
/* the 7 register windows the kernel copies at frame start (hal_isp_alg_get_be_ctrl_args) */
struct be_window { uint32_t off, len, reg; };
static const struct be_window be_windows[7] = {
    { 0x0000, 0x00e4, 0x30101110u }, { 0x00e4, 0x0490, 0x30102000u }, { 0x08c0, 0x0bf0, 0x3010334cu },
    { 0x14b0, 0x0014, 0x30104444u }, { 0x14c4, 0x00f8, 0x30106000u }, { 0x15bc, 0x00b8, 0x30107000u },
    { 0x1674, 0x00e4, 0x30108000u },
};
#define BE_REG_BASE         0x30101000u  /* first page of the BE register block */
#define BE_REG_SPAN         0x8000u      /* 0x30101000 .. 0x30109000 covers all windows */

/* BE statistics buffer (6088 B), stat_buffer_layout.csv; corrected by run3 (RUN3_ISP 7.1) */
#define ST_SIZE             0x17c8u
#define ST_FRAME            0x0000       /* u64: always 0 in run3 (36/36 halves) - not a frame counter */
#define ST_ROWS             0x0008       /* u16 */
#define ST_COLS             0x000a       /* u16 */
#define ST_ZONES            0x000c       /* [rows][12] x {u32 c0 R, c1 G, c2 B, c3 = c1} x256, row stride 0xc0 */
#define ST_ZONE_ROW_STRIDE  0xc0
#define ST_ZONE_MAX_ROWS    8
#define ST_ZONE_MAX_COLS    12
#define ST_HIST             0x061c       /* u32[1024]: bins at words 4*i, word 1023 = the clipped share; the
                                            vendor's AE luma reads all 1024 words (64 x sum j*h[j] / sum h) */
#define ST_HIST_WORDS       1024u
#define ST_GROUP_A          0x1650       /* u64 R, G, B sums at +0/+8/+16 (raw, pre-WB) */
#define ST_COUNT_A          0x1680
#define ST_COUNT_B          0x169c
#define ST_COUNT_C          0x16b4       /* the [DN] divisor: the first non-zero of C, B, A [V] */
#define ST_HIST64           0x16c0       /* 64 x u32, 24-bit saturating (the DRC input [I]) */
#define ST_HIST64_OVF       0x17c0       /* u32 (24-bit): its overflow count, sum bins + overflow = 16 W H */

/* ------------------------------------------------------------------ /dev/vpss [5.7] */
#define VPSS_INIT           0x00005000u
#define VPSS_EXIT           0x00005001u
#define VPSS_BIND_FD        0x40045002u  /* grp << 16 | chn */
#define VPSS_CREATE_PIPE    0x40585003u  /* 88 B */
#define VPSS_START_PIPE     0x00005005u
#define VPSS_SET_OCHN_CFG   0x4034500au  /* 52 B: +8 w, +12 h, +48 depth */
#define VPSS_ENABLE_OCHN    0x0000500du
#define VPSS_ACQUIRE        0xc0085015u  /* 8 B {i32 timeout ms, u32 frame ptr} */
#define VPSS_RELEASE        0x40a05016u  /* the 160-B frame */
#define VPSS_OCHN_W         8
#define VPSS_OCHN_H         12
#define VF_FRAME_SIZE       160          /* xm_video_frame_info (xmtap_abi.h layout, CONFIRMED) */
#define VF_FRAME_TIMEREF    0
#define VF_FRAME_W          4
#define VF_FRAME_H          8
#define VF_FRAME_YPHYS      32
#define VF_FRAME_PTS        96

/* ------------------------------------------------------------------ /dev/venc [5.8] */
#define VENC_CREATE_CHN     0x40684500u  /* 104 B attribute */
#define VENC_SET_RC_PARAM   0x41104502u  /* 272 B */
#define VENC_GET_RC_PARAM   0xc1104503u
#define VENC_START_RECV     0x40044504u  /* i32 frames, -1 = unlimited */
#define VENC_STOP_RECV      0x00004505u
#define VENC_GET_STREAM     0xc1884506u  /* 392 B {i32 timeout, pad, stream{u32 pack ptr, u32 n, u32 seq, info[]}} */
#define VENC_RELEASE_STREAM 0x41804507u  /* 384 B = GET_STREAM out from +8 */
#define VENC_QUERY_STATUS   0x80584508u  /* 88 B out, +12 cur packs */
#define VENC_GET_BUF_INFO   0x80204509u  /* 32 B out {u64 phys, u64 kva, u32 size, u32 pt, u32 ?, u32 buffer id} */
#define VENC_SET_CHN        0x4004450cu
#define VENC_SET_H264_VUI   0x401c451bu
#define VENC_GET_H264_VUI   0x801c451cu
#define VENC_SEND_FRAME     0x40d04527u  /* 208 B {i32 timeout, 44 B (unused by the kernel), frame[160]} */
#define VENC_SET_CHN_ATTR   0x40684530u
#define VENC_GET_CHN_ATTR   0xc0684531u

/* channel attribute (104 B) */
#define VA_PT               0
#define VA_MAX_W            4
#define VA_MAX_H            8
#define VA_BUF_SIZE         12
#define VA_PROFILE          16
#define VA_PIC_W            24
#define VA_PIC_H            28
#define VA_RC_MODE          60
#define VA_GOP              64
#define VA_STAT_TIME        68
#define VA_SRC_FPS          72
#define VA_DST_FPS          76
#define VA_MAX_BITRATE      80
/* rate-control parameter (272 B, VBR) */
#define RC_CHANGE_POS       212
#define RC_REENC            224
#define RC_MAX_QP           232
#define RC_MIN_QP           236
#define RC_MAX_IQP          240
#define RC_MIN_IQP          244
/* VUI (28 B): +8 u8 timing_info_present, +9 u8 fixed_frame_rate?, +12 units, +16 time scale */
#define VUI_TIMING          8
#define VUI_UNITS           12
#define VUI_SCALE           16
/* buffer info */
#define BI_PHYS             0
#define BI_SIZE             16
#define BI_PT               20
#define BI_VALID            24           /* the app maps only when this word is non-zero (0x48b244) */
#define BI_ID               28           /* buffer id / generation (0x48b234) */
/* GET_STREAM argument */
#define GS_TIMEOUT          0
#define GS_PACKS            8            /* user pointer to the pack array */
#define GS_NPACKS           12           /* in: capacity, out: count */
#define GS_SEQ              16
#define GS_ARG_SIZE         392
#define RS_ARG_SIZE         384
#define QS_CUR_PACKS        12
/* pack descriptor (136 B, HiSilicon VENC_PACK_S layout; read by the app at 0x48b2e8) */
#define PK_SIZE             136
#define PK_PHYS             0            /* u64: start of the 64-byte header */
#define PK_LEN              12           /* header + payload */
#define PK_PTS              16           /* u64 us [INFERRED] */
#define PK_HDR              64           /* the app adds 64 to phys, subtracts 64 from len */
#define VENC_MAX_PACKS      10           /* the kernel caps a frame at 10 packs (venc_get_stream 0x4074) */

/* payload types */
#define PT_H264             96u
#define PT_MJPEG            1002u

/* ------------------------------------------------------------------ _IO value arguments
 * The value the stock app passes as the third ioctl() argument of these _IO requests: the same in
 * every call of both recordings (run1 and run2 decoded.json). Most look like a register left over
 * in the app (only ISP_WAIT_FRAME_START was checked: xm_isp.ko drv_isp_pipe_wait_frame_start never
 * reads it); vf-capture passes exactly these values, so its calls equal the recorded ones. Every
 * other _IO request vf-capture makes was recorded with 0. */
#define VI_ENABLE_CHN_ARG        5u
#define VENC_STOP_RECV_ARG       0x58u
#define ISP_WAIT_FRAME_START_ARG 1u
#define VI_EXIT_ARG              1u
#define VPSS_EXIT_ARG            1u

/* ------------------------------------------------------------------ I2C */
#define I2C_SLAVE_FORCE_REQ 0x0706u
#define I2C_RDWR_REQ        0x0707u

/* ------------------------------------------------------------------ helpers */
static inline uint32_t xm_rd32(const uint8_t *b, unsigned off)
{
    return (uint32_t)b[off] | (uint32_t)b[off + 1] << 8 | (uint32_t)b[off + 2] << 16 |
           (uint32_t)b[off + 3] << 24;
}
static inline uint64_t xm_rd64(const uint8_t *b, unsigned off)
{
    return (uint64_t)xm_rd32(b, off) | (uint64_t)xm_rd32(b, off + 4) << 32;
}
static inline uint16_t xm_rd16(const uint8_t *b, unsigned off)
{
    return (uint16_t)(b[off] | b[off + 1] << 8);
}
static inline void xm_wr32(uint8_t *b, unsigned off, uint32_t v)
{
    b[off] = (uint8_t)v;
    b[off + 1] = (uint8_t)(v >> 8);
    b[off + 2] = (uint8_t)(v >> 16);
    b[off + 3] = (uint8_t)(v >> 24);
}
static inline void xm_wr64(uint8_t *b, unsigned off, uint64_t v)
{
    xm_wr32(b, off, (uint32_t)v);
    xm_wr32(b, off + 4, (uint32_t)(v >> 32));
}
static inline void xm_wr16(uint8_t *b, unsigned off, uint16_t v)
{
    b[off] = (uint8_t)v;
    b[off + 1] = (uint8_t)(v >> 8);
}

/* a user pointer as the 32-bit kernel ABI sees it. vf-capture only hands the kernel addresses of
 * its static buffers, which lie below 4 GiB on the camera (32-bit) and in the non-PIE test build */
static inline uint32_t xm_uptr(const void *p)
{
    return (uint32_t)(uintptr_t)p;
}

#endif /* VFC_XM_H */
