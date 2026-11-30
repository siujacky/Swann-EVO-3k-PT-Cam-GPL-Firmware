/* SPDX-License-Identifier: MIT */
/*
 * raw_xm.h - Verified kernel ABI constants for zero-ISP raw Bayer capture from
 * MIS4001 via xm_vi.ko (OFFLINE mode), xm_common.ko (/dev/sys, /dev/vb),
 * /dev/mmz_userdev, and xm_venc.ko (/dev/venc, for Mode B 4-plane transport).
 *
 * Every ioctl number & struct layout below was verified against the camera's
 * kernel modules (xm_vi.ko, xm_common.ko, xm_venc.ko) and BRINGUP_SPEC.md.
 */
#ifndef RAW_XM_H
#define RAW_XM_H

#include <stdint.h>
#include <string.h>

/* Device nodes */
#define RAW_DEV_SYS   "/dev/sys"
#define RAW_DEV_VB    "/dev/vb"
#define RAW_DEV_MMZ   "/dev/mmz_userdev"
#define RAW_DEV_VI    "/dev/vi"
#define RAW_DEV_VENC  "/dev/venc"
#define RAW_DEV_I2C   "/dev/i2c-0"
#define RAW_DEV_MOTOR "/dev/stepper0"

/* /dev/sys (xm_common.ko) */
#define RAW_SYS_INIT          0xc0685900u  /* 104 B: 8x{vicap_viproc, viproc_vpss, gdc_vpss} + valid=1 */
#define RAW_SYS_EXIT          0x00005901u
#define RAW_SYS_MOD_CTRL      0xc00c5915u  /* 12 B {dev, op, val} */

/* /dev/vb (xm_common.ko base_ioctl) */
#define RAW_VB_GET_BLOCK      0xc0184203u  /* 24 B: in +0 pool_id(-1=any), +4 size; out +12 handle */
#define RAW_VB_RELEASE_BLOCK  0xc0044204u  /* 4 B: +0 handle */
#define RAW_VB_HANDLE_TO_PHYS 0xc0084206u  /* 8 B: in +0 handle; out +0 u64 phys */
#define RAW_VB_SET_CONFIG     0x40c84209u  /* 200 B: +0 supp, +4 max_cnt, +8 pool[16]{size,cnt,remap} */
#define RAW_VB_EXIT           0x0000420au
#define RAW_VB_GET_BUF_CFG    0xc040420fu  /* 64 B: in +4 pix_fmt, +12 bit_width, +16 w, +20 h, +24 align; out +28 total, +56 stride */

/* /dev/mmz_userdev */
#define RAW_MMB_USER_REMAP        0xc0506d14u
#define RAW_MMB_USER_REMAP_CACHED 0xc0506d15u
#define RAW_MMB_USER_UNMAP        0xc0506d16u
#define RAW_MMB_FLUSH_DCACHE      0x400c6432u  /* 12 B {u32 phys, u32 va, u32 size} */
#define RAW_MMB_INFO_SIZE         80
#define RAW_MMB_PHYS              0
#define RAW_MMB_SIZE              8
#define RAW_MMB_VA                16
#define RAW_MMB_PROT              20
#define RAW_MMB_PROT_APP          0x103u

/* /dev/vi (xm_vi.ko, verified from .rodata+0x0188 dispatch table) */
#define RAW_VI_BIND_FD             0x40044900u  /* grp<<24 | dev<<16 | pipe<<8 | chn */
#define RAW_VI_INIT                0x00004901u
#define RAW_VI_EXIT                0x00004902u
#define RAW_VI_SET_DEV_CONFIG      0x403c4903u  /* 60 B */
#define RAW_VI_ENABLE_DEV          0x00004905u
#define RAW_VI_DISABLE_DEV         0x00004906u
#define RAW_VI_SET_MIPI_PHY_CFG    0x40044907u  /* 4 B: 678 Mbit/s */
#define RAW_VI_BIND_DEV_PIPE       0x40044908u  /* 4 B: pipe id = 1 */
#define RAW_VI_CREATE_PIPE         0x4030490du  /* 48 B */
#define RAW_VI_DESTROY_PIPE        0x0000490eu
#define RAW_VI_START_PIPE          0x00004910u
#define RAW_VI_STOP_PIPE           0x00004911u
#define RAW_VI_SET_PIPE_FRAMERATE  0x40084912u  /* 8 B: {i32 src_fps, i32 dst_fps} */
#define RAW_VI_SET_PIPE_CROP       0x40184917u  /* 24 B: {u32 en, u32 mode(0), i32 x, i32 y, u32 w, u32 h} */
#define RAW_VI_SET_PIPE_DUMP_ATTR  0x40084919u  /* 8 B: {u32 dump_en(0|1), u32 depth(0..8)} */
#define RAW_VI_GET_PIPE_DUMP_ATTR  0x8008491au
#define RAW_VI_ACQUIRE_PIPE_FRAME  0xc008491bu  /* 8 B: {i32 timeout_ms, u32 frame_ptr(160 B)} */
#define RAW_VI_RELEASE_PIPE_FRAME  0xc0a0491cu  /* 160 B xm_video_frame_info */

/* /dev/venc (xm_venc.ko, for Mode B 4-plane Bayer over hardware H.264/MJPEG) */
#define RAW_VENC_CREATE_CHN     0x40684500u
#define RAW_VENC_DESTROY_CHN    0x00004501u
#define RAW_VENC_SET_RC_PARAM   0x41104502u
#define RAW_VENC_GET_RC_PARAM   0xc1104503u
#define RAW_VENC_START_RECV     0x40044504u
#define RAW_VENC_STOP_RECV      0x00004505u
#define RAW_VENC_GET_STREAM     0xc1884506u
#define RAW_VENC_RELEASE_STREAM 0x41804507u
#define RAW_VENC_QUERY_STATUS   0x80584508u
#define RAW_VENC_GET_BUF_INFO   0x80204509u
#define RAW_VENC_SET_CHN        0x4004450cu
#define RAW_VENC_SEND_FRAME     0x40d04527u

#define RAW_PT_H264             96u
#define RAW_PT_MJPEG            1002u

/* Pixel formats & bit widths */
#define RAW_PIX_NV12            0u
#define RAW_PIX_BAYER           0x110u
#define RAW_BITW_8              0u
#define RAW_BITW_10             1u
#define RAW_BITW_12             2u

/* 160-byte xm_video_frame_info offsets (CONFIRMED) */
#define RAW_FRM_SIZE            160u
#define RAW_FRM_TIMEREF         0u
#define RAW_FRM_W               4u
#define RAW_FRM_H               8u
#define RAW_FRM_YPHYS           32u   /* u64 */
#define RAW_FRM_CPHYS           40u   /* u64 */
#define RAW_FRM_YSTRIDE         56u   /* u32 */
#define RAW_FRM_CSTRIDE         60u   /* u32 */
#define RAW_FRM_PIXFMT          68u   /* u32 */
#define RAW_FRM_PTS             96u   /* u64 us */
#define RAW_FRM_POOLID          152u  /* u32 */
#define RAW_FRM_MODID           156u  /* u32 */

/* VENC buffer & pack offsets */
#define RAW_VENC_PK_SIZE        136u
#define RAW_VENC_PK_HDR         64u
#define RAW_VENC_MAX_PACKS      10u
#define RAW_VENC_GS_SIZE        392u
#define RAW_VENC_RS_SIZE        384u

/* I2C ioctls */
#define RAW_I2C_SLAVE_FORCE     0x0706u
#define RAW_I2C_RDWR            0x0707u
#define MIS4001_ADDR7           0x30u
#define MIS4001_NATIVE_W        2304u
#define MIS4001_NATIVE_H        1728u
#define MIS4001_DEFAULT_VTS     2250u   /* 20 fps */

/* Little-endian byte helpers (ABI-safe on both 32-bit ARM and 64-bit x86 host) */
static inline uint16_t raw_rd16(const uint8_t *b, unsigned o) {
    return (uint16_t)(b[o] | ((uint16_t)b[o + 1] << 8));
}
static inline uint32_t raw_rd32(const uint8_t *b, unsigned o) {
    return (uint32_t)b[o] | ((uint32_t)b[o + 1] << 8) |
           ((uint32_t)b[o + 2] << 16) | ((uint32_t)b[o + 3] << 24);
}
static inline uint64_t raw_rd64(const uint8_t *b, unsigned o) {
    return (uint64_t)raw_rd32(b, o) | ((uint64_t)raw_rd32(b, o + 4) << 32);
}
static inline void raw_wr16(uint8_t *b, unsigned o, uint16_t v) {
    b[o] = (uint8_t)v;
    b[o + 1] = (uint8_t)(v >> 8);
}
static inline void raw_wr32(uint8_t *b, unsigned o, uint32_t v) {
    b[o] = (uint8_t)v;
    b[o + 1] = (uint8_t)(v >> 8);
    b[o + 2] = (uint8_t)(v >> 16);
    b[o + 3] = (uint8_t)(v >> 24);
}
static inline void raw_wr64(uint8_t *b, unsigned o, uint64_t v) {
    raw_wr32(b, o, (uint32_t)v);
    raw_wr32(b, o + 4, (uint32_t)(v >> 32));
}

/* Wire protocol header (48 bytes little-endian) sent before every frame payload */
#define RAW_WIRE_MAGIC          "RAW1"
#define RAW_WIRE_HDR_SIZE       48u
#define RAW_MODE_RAW10_MIPI     0u  /* 4 high bytes + 1 packed LSBs byte per 4 px */
#define RAW_MODE_RAW10_LE       1u  /* pure little-endian 10-bit stream */
#define RAW_MODE_RAW8           2u  /* 1 byte/px linear 8-bit Bayer */
#define RAW_MODE_4PLANE_MJPEG   3u  /* Mode B: 10->8 companded 4-quadrant Bayer encoded as MJPEG */
#define RAW_MODE_4PLANE_H264    4u  /* Mode B: 10->8 companded 4-quadrant Bayer encoded as H.264 Annex-B */
#define RAW_MODE_4PLANE_RAW8    5u  /* Mode B uncompressed debug/test: 4-quadrant 8-bit companded Y plane */

#endif /* RAW_XM_H */
