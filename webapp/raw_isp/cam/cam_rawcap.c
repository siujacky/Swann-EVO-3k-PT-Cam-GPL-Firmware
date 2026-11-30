/* SPDX-License-Identifier: MIT */
/*
 * cam_rawcap.c - Zero-ISP raw Bayer sensor capture & streaming daemon for
 * Swann SWIFI-SE3KPT (MIS4001 + xm_vi.ko OFFLINE mode, zero /dev/isp).
 *
 * Modes:
 *   Mode A (Bit-exact RAW):
 *     - raw10       : 2304x1728 (or cropped) packed 10-bit RAW Bayer straight from VICAP
 *     - raw8        : 8-bit linear RAW Bayer
 *   Mode B (High-FPS ISP-bypass over Wi-Fi):
 *     - 4plane_raw8 : 10->8 sqrt-companded 4-quadrant (R|Gr/Gb|B) uncompressed (debug/LAN)
 *     - 4plane_mjpeg: 4-quadrant companded Bayer compressed by on-chip xm_jpege.ko
 *     - 4plane_h264 : 4-quadrant companded Bayer compressed by on-chip xm_h264e.ko
 *
 * Wire protocol (TCP, bidirectional on one port):
 *   Camera -> PC : 48-byte "RAW1" header + payload_len bytes per frame
 *   PC -> Camera : newline-delimited JSON control commands:
 *                  {"exp_lines":800,"gain_code":8,"vts":4500,"ir_night":0,"fps_div":1,"mode":"raw10"}\n
 */
#define _GNU_SOURCE
#include "bayer_pack.h"
#include "hw_iface.h"
#include "raw_xm.h"
#include "sensor_i2c.h"

#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_stop = 0;
static void on_sig(int sig) { (void)sig; g_stop = 1; }

struct cfg {
    uint32_t width;
    uint32_t height;
    uint32_t bit_width;      /* RAW_BITW_8 or RAW_BITW_10 */
    uint32_t wire_mode;      /* RAW_MODE_* */
    uint32_t crop_en;
    uint32_t crop_x, crop_y, crop_w, crop_h;
    uint32_t vts;
    uint32_t fps_div;        /* transmit every N-th acquired frame */
    uint32_t venc_kbps;      /* Mode B H.264 target max bitrate (kbit/s) */
    uint32_t venc_qp;        /* Mode B H.264 QP (14..32) */
    const char *regs_path;
    const char *bind_ip;
    uint16_t port;
    char auth_token[129];    /* required for non-loopback --bind unless allow_lan_noauth */
    int allow_lan_noauth;
    int force_hw;            /* bypass /proc media-device conflict guard */
    const char *probe_out;
    uint32_t burst_n;
    const char *burst_out;
    uint32_t max_frames;     /* 0 = unlimited */
};

struct cap_ctx {
    int fd_sys;
    int fd_vb;
    int fd_mmz;
    int fd_vi_ctl;
    int fd_vi_dev;
    int fd_vi_pipe;
    int fd_venc;
    int fd_venc_map;

    struct mis_sensor sensor;
    uint32_t raw_stride;
    uint32_t raw_frame_bytes;
    uint32_t cur_w;
    uint32_t cur_h;

    /* Mode B NV12 VB block + hardware VENC ring */
    int      venc_active;
    uint32_t venc_pt;
    uint32_t nv12_vb_handle;
    uint32_t nv12_pool_id;
    uint64_t nv12_phys;
    uint32_t nv12_size;
    uint32_t nv12_va_cookie;
    uint8_t *nv12_ptr;
    uint8_t *venc_ring_map;
    size_t   venc_ring_map_len;
    uint64_t venc_ring_phys;
    uint32_t venc_ring_size;
    uint32_t venc_buf_id;

    uint8_t  lut10to8[1024];
    uint16_t lut8to10[256];
    uint8_t *scratch_y;      /* for uncompressed 4plane_raw8 mode */
    uint32_t seq;
};

static uint8_t g_vi_frame[RAW_FRM_SIZE];
static uint8_t g_venc_packs[RAW_VENC_MAX_PACKS * RAW_VENC_PK_SIZE];

static uint64_t now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000ull + (uint64_t)(ts.tv_nsec / 1000l);
}

static uint32_t align_up(uint32_t v, uint32_t a) {
    return (v + a - 1u) & ~(a - 1u);
}

static int mmz_remap_cached(int fd_mmz, uint64_t phys, uint32_t size, uint32_t *va_cookie, uint8_t **ptr_out) {
    uint8_t a[RAW_MMB_INFO_SIZE];
    memset(a, 0, sizeof a);
    raw_wr32(a, RAW_MMB_PHYS, (uint32_t)phys);
    raw_wr32(a, RAW_MMB_SIZE, size);
    raw_wr32(a, RAW_MMB_PROT, RAW_MMB_PROT_APP);
    if (hw_ioctl(fd_mmz, RAW_MMB_USER_REMAP_CACHED, a) != 0)
        return -1;
    uint32_t va = raw_rd32(a, RAW_MMB_VA);
    if (!va) return -1;
    *va_cookie = va;
    *ptr_out = hw_mmz_ptr(phys, va);
    return *ptr_out ? 0 : -1;
}

static void mmz_unmap(int fd_mmz, uint32_t va_cookie) {
    if (!va_cookie) return;
    uint8_t a[RAW_MMB_INFO_SIZE];
    memset(a, 0, sizeof a);
    raw_wr32(a, RAW_MMB_VA, va_cookie);
    (void)hw_ioctl(fd_mmz, RAW_MMB_USER_UNMAP, a);
}

static void mmz_flush(int fd_mmz, uint64_t phys, uint32_t va_cookie, uint32_t size) {
    uint8_t a[12];
    raw_wr32(a, 0, (uint32_t)phys);
    raw_wr32(a, 4, va_cookie);
    raw_wr32(a, 8, size);
    (void)hw_ioctl(fd_mmz, RAW_MMB_FLUSH_DCACHE, a);
}

static int venc_setup(struct cap_ctx *c, const struct cfg *cfg, uint32_t pt) {
    uint32_t w = c->cur_w, h = c->cur_h;
    uint32_t nv12_sz = align_up(w, 16u) * h * 3u / 2u;

    /* Acquire a VB block from Pool 1 (dedicated NV12 staging pool) so VENC_SEND_FRAME's
     * drv_vb_user_add(pool_id, yphys, 0x12) succeeds identically to real silicon! */
    uint8_t gb[24];
    memset(gb, 0, sizeof gb);
    raw_wr32(gb, 0, 1u);       /* Pool 1 */
    raw_wr32(gb, 4, nv12_sz);
    if (hw_ioctl(c->fd_vb, RAW_VB_GET_BLOCK, gb) != 0) {
        fprintf(stderr, "venc: VB_GET_BLOCK(pool 1, %u) failed\n", nv12_sz);
        return -1;
    }
    uint32_t hdl = raw_rd32(gb, 12);
    if (hdl == 0xffffffffu) {
        fprintf(stderr, "venc: VB_GET_BLOCK returned invalid handle\n");
        return -1;
    }
    c->nv12_vb_handle = hdl;
    c->nv12_pool_id = hdl >> 16;
    c->nv12_size = nv12_sz;

    uint8_t h2p[8];
    memset(h2p, 0, sizeof h2p);
    raw_wr32(h2p, 0, hdl);
    if (hw_ioctl(c->fd_vb, RAW_VB_HANDLE_TO_PHYS, h2p) != 0) {
        fprintf(stderr, "venc: VB_HANDLE_TO_PHYS failed\n");
        return -1;
    }
    c->nv12_phys = raw_rd64(h2p, 0);
    if (mmz_remap_cached(c->fd_mmz, c->nv12_phys, c->nv12_size, &c->nv12_va_cookie, &c->nv12_ptr) != 0) {
        fprintf(stderr, "venc: MMB_USER_REMAP_CACHED NV12 failed\n");
        return -1;
    }
    /* Initialize UV chroma plane once to flat 0x80 (neutral monochrome) */
    uint32_t y_sz = align_up(w, 16u) * h;
    memset(c->nv12_ptr, 0, y_sz);
    memset(c->nv12_ptr + y_sz, 0x80, c->nv12_size - y_sz);
    mmz_flush(c->fd_mmz, c->nv12_phys, c->nv12_va_cookie, c->nv12_size);

    c->fd_venc = hw_open(RAW_DEV_VENC, O_RDWR);
    c->fd_venc_map = hw_open(RAW_DEV_VENC, O_RDWR | O_DSYNC);
    if (c->fd_venc < 0 || c->fd_venc_map < 0) {
        fprintf(stderr, "venc: open %s failed\n", RAW_DEV_VENC);
        return -1;
    }
    uint8_t v[4];
    raw_wr32(v, 0, 0u); /* channel 0 */
    if (hw_ioctl(c->fd_venc, RAW_VENC_SET_CHN, v) != 0) return -1;

    uint8_t a[104];
    memset(a, 0, sizeof a);
    raw_wr32(a, 0, pt);                    /* payload type: H264 or MJPEG */
    raw_wr32(a, 4, w);                     /* max_w */
    raw_wr32(a, 8, h);                     /* max_h */
    raw_wr32(a, 12, w * h * 3u / 4u);      /* stream buf size */
    raw_wr32(a, 16, pt == RAW_PT_H264 ? 2u : 0u); /* High profile for H.264 */
    raw_wr32(a, 20, 1u);                   /* by_frame = 1 */
    raw_wr32(a, 24, w);                    /* pic_w */
    raw_wr32(a, 28, h);                    /* pic_h */
    if (pt == RAW_PT_H264) {
        raw_wr32(a, 32, 1u);
        raw_wr32(a, 60, 2u);               /* VBR */
        raw_wr32(a, 64, 20u);              /* GOP = 20 */
        raw_wr32(a, 68, 2u);               /* stat_time */
        raw_wr32(a, 72, 20u);              /* src_fps */
        raw_wr32(a, 76, 20u);              /* dst_fps */
        raw_wr32(a, 80, cfg->venc_kbps);   /* max_bitrate kbit/s */
        raw_wr32(a, 92, 2u);
    } else {
        raw_wr32(a, 60, 8u);               /* MJPEG FIXQP/Q-factor mode */
        raw_wr32(a, 64, 20u);
        raw_wr32(a, 68, 20u);
        raw_wr32(a, 72, 30u);
    }
    if (hw_ioctl(c->fd_venc, RAW_VENC_CREATE_CHN, a) != 0) {
        fprintf(stderr, "venc: CREATE_CHN(pt=%u, %ux%u) failed\n", pt, w, h);
        return -1;
    }

    uint8_t bi[32];
    memset(bi, 0, sizeof bi);
    if (hw_ioctl(c->fd_venc, RAW_VENC_GET_BUF_INFO, bi) != 0) return -1;
    c->venc_ring_phys = raw_rd64(bi, 0);
    c->venc_ring_size = raw_rd32(bi, 16);
    c->venc_buf_id = raw_rd32(bi, 28);
    if (!c->venc_ring_size) return -1;
    c->venc_ring_map_len = (size_t)c->venc_ring_size * 2u;
    void *mp = hw_mmap(c->venc_ring_map_len, PROT_READ | PROT_WRITE, MAP_SHARED,
                       c->fd_venc_map, (off_t)c->venc_ring_phys);
    if (mp == MAP_FAILED) {
        fprintf(stderr, "venc: mmap stream ring failed\n");
        return -1;
    }
    c->venc_ring_map = (uint8_t *)mp;

    if (pt == RAW_PT_H264) {
        uint8_t rc[272];
        memset(rc, 0, sizeof rc);
        if (hw_ioctl(c->fd_venc, RAW_VENC_GET_RC_PARAM, rc) == 0) {
            uint32_t qp = cfg->venc_qp;
            if (qp < 10u) qp = 10u;
            if (qp > 42u) qp = 42u;
            raw_wr32(rc, 212, 90u);
            raw_wr32(rc, 224, 0u);
            raw_wr32(rc, 232, qp + 6u);    /* max_qp */
            raw_wr32(rc, 236, qp);         /* min_qp */
            raw_wr32(rc, 240, qp + 4u);    /* max_iqp */
            raw_wr32(rc, 244, qp);         /* min_iqp */
            (void)hw_ioctl(c->fd_venc, RAW_VENC_SET_RC_PARAM, rc);
        }
    }

    raw_wr32(v, 0, 0xffffffffu); /* unlimited frames */
    if (hw_ioctl(c->fd_venc, RAW_VENC_START_RECV, v) != 0) return -1;
    c->venc_active = 1;
    c->venc_pt = pt;
    fprintf(stderr, "venc: Mode B hardware encoder ready (pt=%u, %ux%u, %u kbps, qp=%u)\n",
            pt, w, h, cfg->venc_kbps, cfg->venc_qp);
    return 0;
}

static void venc_teardown(struct cap_ctx *c) {
    if (c->venc_active && c->fd_venc >= 0) {
        (void)hw_ioctl_val(c->fd_venc, RAW_VENC_STOP_RECV, 0x58u);
        (void)hw_ioctl_val(c->fd_venc, RAW_VENC_DESTROY_CHN, 0u);
        c->venc_active = 0;
    }
    if (c->venc_ring_map) {
        hw_munmap(c->venc_ring_map, c->venc_ring_map_len);
        c->venc_ring_map = NULL;
    }
    if (c->fd_venc_map >= 0) { hw_close(c->fd_venc_map); c->fd_venc_map = -1; }
    if (c->fd_venc >= 0) { hw_close(c->fd_venc); c->fd_venc = -1; }
    if (c->nv12_va_cookie) {
        mmz_unmap(c->fd_mmz, c->nv12_va_cookie);
        c->nv12_va_cookie = 0;
        c->nv12_ptr = NULL;
    }
    if (c->nv12_vb_handle != 0xffffffffu && c->fd_vb >= 0) {
        uint8_t rb[4];
        raw_wr32(rb, 0, c->nv12_vb_handle);
        (void)hw_ioctl(c->fd_vb, RAW_VB_RELEASE_BLOCK, rb);
        c->nv12_vb_handle = 0xffffffffu;
    }
}

static void cap_teardown(struct cap_ctx *c) {
    venc_teardown(c);
    free(c->scratch_y);
    c->scratch_y = NULL;
    mis_sensor_close(&c->sensor);

    if (c->fd_vi_pipe >= 0) {
        uint8_t d[8] = { 0 };
        (void)hw_ioctl(c->fd_vi_pipe, RAW_VI_SET_PIPE_DUMP_ATTR, d);
        (void)hw_ioctl_val(c->fd_vi_pipe, RAW_VI_STOP_PIPE, 0u);
        (void)hw_ioctl_val(c->fd_vi_pipe, RAW_VI_DESTROY_PIPE, 0u);
        hw_close(c->fd_vi_pipe);
        c->fd_vi_pipe = -1;
    }
    if (c->fd_vi_dev >= 0) {
        (void)hw_ioctl_val(c->fd_vi_dev, RAW_VI_DISABLE_DEV, 0u);
        hw_close(c->fd_vi_dev);
        c->fd_vi_dev = -1;
    }
    if (c->fd_vi_ctl >= 0) {
        (void)hw_ioctl_val(c->fd_vi_ctl, RAW_VI_EXIT, 1u);
        hw_close(c->fd_vi_ctl);
        c->fd_vi_ctl = -1;
    }
    if (c->fd_sys >= 0) {
        (void)hw_ioctl_val(c->fd_sys, RAW_SYS_EXIT, 0u);
    }
    if (c->fd_vb >= 0) {
        (void)hw_ioctl_val(c->fd_vb, RAW_VB_EXIT, 0u);
        hw_close(c->fd_vb);
        c->fd_vb = -1;
    }
    if (c->fd_mmz >= 0) { hw_close(c->fd_mmz); c->fd_mmz = -1; }
    if (c->fd_sys >= 0) { hw_close(c->fd_sys); c->fd_sys = -1; }
}

static int cap_init(struct cap_ctx *c, const struct cfg *cfg) {
    memset(c, 0, sizeof *c);
    c->fd_sys = c->fd_vb = c->fd_mmz = -1;
    c->fd_vi_ctl = c->fd_vi_dev = c->fd_vi_pipe = -1;
    c->fd_venc = c->fd_venc_map = -1;
    c->sensor.fd_i2c = -1;
    c->nv12_vb_handle = 0xffffffffu;
    bayer_build_compand_lut(c->lut10to8, c->lut8to10);

    c->cur_w = cfg->crop_en ? cfg->crop_w : cfg->width;
    c->cur_h = cfg->crop_en ? cfg->crop_h : cfg->height;

    c->fd_sys = hw_open(RAW_DEV_SYS, O_RDWR);
    c->fd_vb  = hw_open(RAW_DEV_VB, O_RDWR);
    c->fd_mmz = hw_open(RAW_DEV_MMZ, O_RDWR);
    if (c->fd_sys < 0 || c->fd_vb < 0 || c->fd_mmz < 0) {
        fprintf(stderr, "cap: failed opening /dev/sys, /dev/vb, or /dev/mmz_userdev\n");
        return -1;
    }

    /* Reset prior SYS/VB state cleanly */
    (void)hw_ioctl_val(c->fd_sys, RAW_SYS_EXIT, 0u);
    (void)hw_ioctl_val(c->fd_vb, RAW_VB_EXIT, 0u);

    /* Query exact RAW buffer size from xm_common.ko vb_get_buffer_config */
    uint8_t gbc[64];
    memset(gbc, 0, sizeof gbc);
    raw_wr32(gbc, 4, RAW_PIX_BAYER);
    raw_wr32(gbc, 12, cfg->bit_width);
    raw_wr32(gbc, 16, cfg->width);
    raw_wr32(gbc, 20, cfg->height);
    raw_wr32(gbc, 24, 16u);
    if (hw_ioctl(c->fd_vb, RAW_VB_GET_BUF_CFG, gbc) != 0) {
        fprintf(stderr, "cap: VB_GET_BUFFER_CONFIG(RAW %ux%u bw=%u) failed\n",
                cfg->width, cfg->height, cfg->bit_width);
        return -1;
    }
    uint32_t raw_blk_sz = raw_rd32(gbc, 28);
    uint32_t raw_stride = raw_rd32(gbc, 56);
    if (!raw_blk_sz || !raw_stride) {
        uint32_t bpp = (cfg->bit_width << 1) + 8u;
        raw_stride = align_up((cfg->width * bpp + 7u) / 8u, 16u);
        raw_blk_sz = raw_stride * cfg->height;
    }
    c->raw_stride = raw_stride;
    c->raw_frame_bytes = raw_blk_sz;

    /* Configure VB pools:
     *   Pool 0: 4 raw Bayer frames (~19.0 MiB for 2304x1728 RAW10)
     *   Pool 1: 2 NV12 staging frames for Mode B VENC (~11.4 MiB for 2304x1728)
     * Total <= 31 MiB, fits comfortably inside the camera's 61 MiB MMZ! */
    uint32_t nv12_blk_sz = align_up(cfg->width, 16u) * cfg->height * 3u / 2u;
    uint8_t vbc[200];
    memset(vbc, 0, sizeof vbc);
    raw_wr32(vbc, 0, 1u);           /* supplement */
    raw_wr32(vbc, 4, 20u);          /* max_pool_cnt */
    raw_wr32(vbc, 8 + 0, raw_blk_sz);
    raw_wr32(vbc, 8 + 4, 4u);       /* 4 raw buffers */
    raw_wr32(vbc, 8 + 12, nv12_blk_sz);
    raw_wr32(vbc, 8 + 16, 2u);      /* 2 NV12 buffers for Mode B VENC */
    if (hw_ioctl(c->fd_vb, RAW_VB_SET_CONFIG, vbc) != 0) {
        fprintf(stderr, "cap: VB_SET_CONFIG failed\n");
        return -1;
    }

    /* SYS_INIT: ALL 8 pipes = {vicap_viproc=0 (OFFLINE!), viproc_vpss=1 (ONLINE), gdc_vpss=0}
     * Verified against xm_common.ko sys_check_work_mode @ 0x60dc:
     * unlocks VI raw dump ioctls without opening /dev/isp! */
    uint8_t si[104];
    memset(si, 0, sizeof si);
    for (int p = 0; p < 8; p++) {
        raw_wr32(si, (unsigned)p * 12u + 0u, 0u);  /* vicap_viproc = 0 (OFFLINE) */
        raw_wr32(si, (unsigned)p * 12u + 4u, 1u);  /* viproc_vpss  = 1 (required by kernel) */
        raw_wr32(si, (unsigned)p * 12u + 8u, 0u);  /* gdc_vpss     = 0 */
    }
    raw_wr32(si, 96u, 1u); /* cfg_valid = 1 */
    if (hw_ioctl(c->fd_sys, RAW_SYS_INIT, si) != 0) {
        fprintf(stderr, "cap: SYS_INIT(VI OFFLINE) failed\n");
        return -1;
    }

    /* Open /dev/vi control, dev 1, pipe 1 — ZERO /dev/isp calls! */
    c->fd_vi_ctl  = hw_open(RAW_DEV_VI, O_RDWR);
    c->fd_vi_dev  = hw_open(RAW_DEV_VI, O_RDWR);
    c->fd_vi_pipe = hw_open(RAW_DEV_VI, O_RDWR);
    if (c->fd_vi_ctl < 0 || c->fd_vi_dev < 0 || c->fd_vi_pipe < 0) {
        fprintf(stderr, "cap: open /dev/vi failed\n");
        return -1;
    }
    if (hw_ioctl_val(c->fd_vi_ctl, RAW_VI_INIT, 0u) != 0) {
        fprintf(stderr, "cap: VI_INIT failed\n");
        return -1;
    }

    /* Bind dev 1 (0x00010000) & configure MIPI CSI-2 2-lane RAW10 678 Mbit/s */
    uint8_t b4[4];
    raw_wr32(b4, 0, 0x00010000u);
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_BIND_FD, b4) != 0) return -1;

    uint8_t dcfg[60];
    memset(dcfg, 0, sizeof dcfg);
    raw_wr32(dcfg, 0, 3u);  /* intf = MIPI-CSI */
    raw_wr32(dcfg, 4, 1u);  /* data_type = RAW10 */
    raw_wr32(dcfg, 8, 1u);  /* lane_mode = 2 lanes */
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_SET_DEV_CONFIG, dcfg) != 0) return -1;

    raw_wr32(b4, 0, 678u);  /* 678 Mbit/s per lane */
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_SET_MIPI_PHY_CFG, b4) != 0) return -1;
    if (hw_ioctl_val(c->fd_vi_dev, RAW_VI_ENABLE_DEV, 0u) != 0) return -1;

    raw_wr32(b4, 0, 1u);    /* bind dev 1 -> pipe 1 */
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_BIND_DEV_PIPE, b4) != 0) return -1;

    /* Bind pipe 1 (0x00000100) & create RAW pipe (bypass_mode=0, bnr_en=0, compress=0) */
    raw_wr32(b4, 0, 0x00000100u);
    if (hw_ioctl(c->fd_vi_pipe, RAW_VI_BIND_FD, b4) != 0) return -1;

    uint8_t pcfg[48];
    memset(pcfg, 0, sizeof pcfg);
    raw_wr32(pcfg, 0,  0u);             /* bypass_mode = 0 (none) */
    raw_wr32(pcfg, 4,  0u);             /* isp_bypass  = 0 */
    raw_wr32(pcfg, 8,  0u);             /* rgbir       = 0 */
    raw_wr32(pcfg, 12, 0u);             /* bnr_en      = 0 (pure raw, zero on-chip denoise!) */
    raw_wr32(pcfg, 16, 0u);             /* bnr_cmp     = 0 */
    raw_wr32(pcfg, 20, cfg->width);     /* 2304 */
    raw_wr32(pcfg, 24, cfg->height);    /* 1728 */
    raw_wr32(pcfg, 28, RAW_PIX_BAYER);  /* 0x110 */
    raw_wr32(pcfg, 32, 0u);             /* compress    = 0 (mandatory in xm_vi.ko) */
    raw_wr32(pcfg, 36, cfg->bit_width); /* 0=RAW8, 1=RAW10, 2=RAW12 */
    raw_wr32(pcfg, 40, 0xffffffffu);    /* src_fps = -1 */
    raw_wr32(pcfg, 44, 0xffffffffu);    /* dst_fps = -1 */
    if (hw_ioctl(c->fd_vi_pipe, RAW_VI_CREATE_PIPE, pcfg) != 0) {
        fprintf(stderr, "cap: VI_CREATE_PIPE(RAW %ux%u bw=%u) failed\n",
                cfg->width, cfg->height, cfg->bit_width);
        return -1;
    }

    if (cfg->crop_en) {
        uint8_t crop[24];
        memset(crop, 0, sizeof crop);
        raw_wr32(crop, 0, 1u);
        raw_wr32(crop, 4, 0u);
        raw_wr32(crop, 8, cfg->crop_x);
        raw_wr32(crop, 12, cfg->crop_y);
        raw_wr32(crop, 16, cfg->crop_w);
        raw_wr32(crop, 20, cfg->crop_h);
        if (hw_ioctl(c->fd_vi_pipe, RAW_VI_SET_PIPE_CROP, crop) != 0) {
            fprintf(stderr, "cap: VI_SET_PIPE_CROP(%ux%u+%u+%u) failed\n",
                    cfg->crop_w, cfg->crop_h, cfg->crop_x, cfg->crop_y);
            return -1;
        }
    }

    /* Enable raw pipe frame dumping BEFORE starting pipe */
    uint8_t dump[8];
    raw_wr32(dump, 0, 1u);  /* dump_en = 1 */
    raw_wr32(dump, 4, 2u);  /* depth = 2 */
    if (hw_ioctl(c->fd_vi_pipe, RAW_VI_SET_PIPE_DUMP_ATTR, dump) != 0) {
        fprintf(stderr, "cap: VI_SET_PIPE_DUMP_ATTR failed\n");
        return -1;
    }

    if (hw_ioctl_val(c->fd_vi_pipe, RAW_VI_START_PIPE, 0u) != 0) {
        fprintf(stderr, "cap: VI_START_PIPE failed\n");
        return -1;
    }

    /* Start MIS4001 sensor over I2C (after VI is armed, matching stock bring-up order) */
    if (mis_sensor_init(&c->sensor, c->fd_sys, cfg->regs_path) != 0)
        return -1;
    if (cfg->vts && cfg->vts != MIS4001_DEFAULT_VTS)
        (void)mis_sensor_set_vts(&c->sensor, (uint16_t)cfg->vts);

    /* Scratch buffer for uncompressed 4plane_raw8 mode */
    c->scratch_y = (uint8_t *)malloc((size_t)cfg->width * cfg->height);
    if (!c->scratch_y) return -1;

    /* Optional Mode B hardware encoder setup */
    if (cfg->wire_mode == RAW_MODE_4PLANE_H264) {
        if (venc_setup(c, cfg, RAW_PT_H264) != 0) return -1;
    } else if (cfg->wire_mode == RAW_MODE_4PLANE_MJPEG) {
        if (venc_setup(c, cfg, RAW_PT_MJPEG) != 0) return -1;
    }

    fprintf(stderr, "cap: VI OFFLINE RAW pipeline ready (%ux%u, stride=%u, bw=%u, wire_mode=%u, ZERO /dev/isp)\n",
            c->cur_w, c->cur_h, c->raw_stride, cfg->bit_width, cfg->wire_mode);
    return 0;
}

static void build_wire_hdr(uint8_t hdr[RAW_WIRE_HDR_SIZE], const struct cap_ctx *c,
                           uint32_t mode, uint32_t w, uint32_t h, uint32_t stride,
                           uint32_t bw, uint64_t pts, uint32_t payload_len)
{
    memset(hdr, 0, RAW_WIRE_HDR_SIZE);
    memcpy(hdr, RAW_WIRE_MAGIC, 4);
    raw_wr32(hdr, 4,  c->seq);
    raw_wr64(hdr, 8,  pts);
    raw_wr32(hdr, 16, w);
    raw_wr32(hdr, 20, h);
    raw_wr32(hdr, 24, stride);
    raw_wr32(hdr, 28, bw);
    raw_wr32(hdr, 32, mode);
    raw_wr32(hdr, 36, c->sensor.exp_lines);
    raw_wr16(hdr, 40, c->sensor.gain_code);
    raw_wr16(hdr, 42, c->sensor.vts);
    raw_wr32(hdr, 44, payload_len);
}

static int send_all(int fd, const uint8_t *buf, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = send(fd, buf + sent, len - sent, MSG_NOSIGNAL);
        if (n > 0) {
            sent += (size_t)n;
        } else if (n < 0 && errno == EINTR) {
            continue;
        } else if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd p = { fd, POLLOUT, 0 };
            if (poll(&p, 1, 2000) <= 0) return -1;
        } else {
            return -1;
        }
    }
    return 0;
}

/* Acquire one raw Bayer frame, optionally pack+encode via Mode B VENC, and invoke emit callback */
typedef int (*frame_emit_fn)(void *user, const uint8_t hdr[RAW_WIRE_HDR_SIZE],
                             const uint8_t *payload, uint32_t payload_len);

static int capture_and_emit_one(struct cap_ctx *c, const struct cfg *cfg,
                                frame_emit_fn emit, void *user)
{
    uint8_t acq[8];
    raw_wr32(acq, 0, 1000u); /* timeout 1000 ms */
    raw_wr32(acq, 4, (uint32_t)(uintptr_t)g_vi_frame);
    memset(g_vi_frame, 0, sizeof g_vi_frame);

    if (hw_ioctl(c->fd_vi_pipe, RAW_VI_ACQUIRE_PIPE_FRAME, acq) != 0)
        return -1;

    uint32_t fw = raw_rd32(g_vi_frame, RAW_FRM_W);
    uint32_t fh = raw_rd32(g_vi_frame, RAW_FRM_H);
    uint32_t fs = raw_rd32(g_vi_frame, RAW_FRM_YSTRIDE);
    uint64_t phys = raw_rd64(g_vi_frame, RAW_FRM_YPHYS);
    uint64_t pts = raw_rd64(g_vi_frame, RAW_FRM_PTS);
    if (!fw) fw = c->cur_w;
    if (!fh) fh = c->cur_h;
    if (!fs) fs = c->raw_stride;
    if (!pts) pts = now_us();

    uint32_t raw_bytes = fs * fh;
    uint32_t va_cookie = 0;
    uint8_t *raw_ptr = NULL;
    int rc = -1;

    if (mmz_remap_cached(c->fd_mmz, phys, raw_bytes, &va_cookie, &raw_ptr) != 0) {
        fprintf(stderr, "cap: MMB_USER_REMAP_CACHED(0x%llx, %u) failed\n",
                (unsigned long long)phys, raw_bytes);
        goto release;
    }

    uint8_t hdr[RAW_WIRE_HDR_SIZE];
    c->seq++;

    if (cfg->wire_mode == RAW_MODE_RAW10_MIPI || cfg->wire_mode == RAW_MODE_RAW10_LE ||
        cfg->wire_mode == RAW_MODE_RAW8) {
        /* Mode A: Direct bit-exact uncompressed RAW Bayer! */
        build_wire_hdr(hdr, c, cfg->wire_mode, fw, fh, fs, cfg->bit_width, pts, raw_bytes);
        rc = emit(user, hdr, raw_ptr, raw_bytes);
    } else if (cfg->wire_mode == RAW_MODE_4PLANE_RAW8) {
        /* Mode B uncompressed debug: 4-quadrant companded 8-bit Y plane */
        if (cfg->bit_width == RAW_BITW_8)
            bayer_pack_raw8_4plane(raw_ptr, fs, c->scratch_y, fw, fw, fh);
        else if (fs >= (fw * 3u) / 2u)
            bayer_pack_raw10_pack12le_4plane(raw_ptr, fs, c->scratch_y, fw, fw, fh, c->lut10to8);
        else
            bayer_pack_raw10_mipi_4plane(raw_ptr, fs, c->scratch_y, fw, fw, fh, c->lut10to8);
        build_wire_hdr(hdr, c, RAW_MODE_4PLANE_RAW8, fw, fh, fw, RAW_BITW_8, pts, fw * fh);
        rc = emit(user, hdr, c->scratch_y, fw * fh);
    } else if ((cfg->wire_mode == RAW_MODE_4PLANE_MJPEG || cfg->wire_mode == RAW_MODE_4PLANE_H264) &&
               c->venc_active) {
        /* Mode B full-FPS: pack into VB NV12 Y-plane -> flush -> hardware VENC -> emit bitstream */
        uint32_t y_stride = align_up(fw, 16u);
        if (cfg->bit_width == RAW_BITW_8)
            bayer_pack_raw8_4plane(raw_ptr, fs, c->nv12_ptr, y_stride, fw, fh);
        else if (fs >= (fw * 3u) / 2u)
            bayer_pack_raw10_pack12le_4plane(raw_ptr, fs, c->nv12_ptr, y_stride, fw, fh, c->lut10to8);
        else
            bayer_pack_raw10_mipi_4plane(raw_ptr, fs, c->nv12_ptr, y_stride, fw, fh, c->lut10to8);
        mmz_flush(c->fd_mmz, c->nv12_phys, c->nv12_va_cookie, y_stride * fh);

        uint8_t sf[208];
        memset(sf, 0, sizeof sf);
        raw_wr32(sf, 0, 1000u); /* timeout ms */
        uint8_t *fi = sf + 48;
        raw_wr32(fi, RAW_FRM_TIMEREF, c->seq);
        raw_wr32(fi, RAW_FRM_W, fw);
        raw_wr32(fi, RAW_FRM_H, fh);
        raw_wr64(fi, RAW_FRM_YPHYS, c->nv12_phys);
        raw_wr64(fi, RAW_FRM_CPHYS, c->nv12_phys + (uint64_t)y_stride * fh);
        raw_wr32(fi, RAW_FRM_YSTRIDE, y_stride);
        raw_wr32(fi, RAW_FRM_CSTRIDE, y_stride);
        raw_wr32(fi, RAW_FRM_PIXFMT, RAW_PIX_NV12);
        raw_wr64(fi, RAW_FRM_PTS, pts);
        raw_wr32(fi, RAW_FRM_POOLID, c->nv12_pool_id);
        raw_wr32(fi, RAW_FRM_MODID, 0x25u);

        if (hw_ioctl(c->fd_venc, RAW_VENC_SEND_FRAME, sf) != 0) {
            fprintf(stderr, "venc: SEND_FRAME failed\n");
            goto unmap;
        }

        uint8_t qs[88], gs[RAW_VENC_GS_SIZE], rs[RAW_VENC_RS_SIZE];
        memset(qs, 0, sizeof qs);
        if (hw_ioctl(c->fd_venc, RAW_VENC_QUERY_STATUS, qs) != 0) goto unmap;
        uint32_t cur_packs = raw_rd32(qs, 12);
        if (!cur_packs) cur_packs = 1u;
        if (cur_packs > RAW_VENC_MAX_PACKS) cur_packs = RAW_VENC_MAX_PACKS;

        memset(gs, 0, sizeof gs);
        raw_wr32(gs, 0, 1000u);
        raw_wr32(gs, 8, (uint32_t)(uintptr_t)g_venc_packs);
        raw_wr32(gs, 12, cur_packs);
        if (hw_ioctl(c->fd_venc, RAW_VENC_GET_STREAM, gs) != 0) goto unmap;

        uint32_t npacks = raw_rd32(gs, 12);
        if (npacks > RAW_VENC_MAX_PACKS) npacks = RAW_VENC_MAX_PACKS;

        /* Assemble packs from mirrored VENC stream ring */
        uint32_t total = 0;
        for (uint32_t i = 0; i < npacks; i++) {
            uint32_t plen = raw_rd32(g_venc_packs + i * RAW_VENC_PK_SIZE, 12);
            if (plen > RAW_VENC_PK_HDR) total += (plen - RAW_VENC_PK_HDR);
        }
        uint8_t *ebuf = total ? (uint8_t *)malloc(total) : NULL;
        if (ebuf) {
            uint32_t pos = 0;
            for (uint32_t i = 0; i < npacks; i++) {
                const uint8_t *pk = g_venc_packs + i * RAW_VENC_PK_SIZE;
                uint64_t pphys = raw_rd64(pk, 0);
                uint32_t plen  = raw_rd32(pk, 12);
                if (plen <= RAW_VENC_PK_HDR) continue;
                uint32_t dlen = plen - RAW_VENC_PK_HDR;
                uint32_t off = (uint32_t)((pphys + RAW_VENC_PK_HDR - c->venc_ring_phys) % c->venc_ring_size);
                memcpy(ebuf + pos, c->venc_ring_map + off, dlen);
                pos += dlen;
            }
            build_wire_hdr(hdr, c, cfg->wire_mode, fw, fh, y_stride, RAW_BITW_8, pts, total);
            rc = emit(user, hdr, ebuf, total);
            free(ebuf);
        }

        memcpy(rs, gs + 8, RAW_VENC_RS_SIZE);
        (void)hw_ioctl(c->fd_venc, RAW_VENC_RELEASE_STREAM, rs);
    }

unmap:
    mmz_unmap(c->fd_mmz, va_cookie);
release:
    (void)hw_ioctl(c->fd_vi_pipe, RAW_VI_RELEASE_PIPE_FRAME, g_vi_frame);
    return rc;
}

/* Parse minimal JSON integer/string fields from PC control line */
static int json_get_int(const char *line, const char *key, int *out) {
    char pat[64];
    snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(line, pat);
    if (!p) return 0;
    p = strchr(p + strlen(pat), ':');
    if (!p) return 0;
    p++;
    while (*p == ' ' || *p == '\t') p++;
    char *end = NULL;
    long v = strtol(p, &end, 10);
    if (end == p) return 0;
    *out = (int)v;
    return 1;
}

static int json_get_str(const char *line, const char *key, char *out, size_t cap) {
    char pat[64];
    snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(line, pat);
    if (!p) return 0;
    p = strchr(p + strlen(pat), ':');
    if (!p) return 0;
    p = strchr(p, '"');
    if (!p) return 0;
    p++;
    size_t i = 0;
    while (*p && *p != '"' && i + 1 < cap) out[i++] = *p++;
    out[i] = '\0';
    return i > 0;
}

static void apply_control_line(struct cap_ctx *c, struct cfg *cfg, const char *line) {
    int iv = 0;
    int exp_chg = 0, gain_chg = 0;
    uint32_t new_exp = c->sensor.exp_lines;
    int new_gain = c->sensor.gain_code;

    if (json_get_int(line, "vts", &iv) && iv >= 1800 && iv <= 60000)
        (void)mis_sensor_set_vts(&c->sensor, (uint16_t)iv);
    if (json_get_int(line, "exp_lines", &iv) && iv >= 1) {
        new_exp = (uint32_t)iv;
        exp_chg = 1;
    }
    if (json_get_int(line, "gain_code", &iv) && iv >= 0 && iv <= 127) {
        new_gain = iv;
        gain_chg = 1;
    }
    if (exp_chg || gain_chg)
        (void)mis_sensor_set_exposure_gain(&c->sensor, new_exp, new_gain);
    if (json_get_int(line, "ir_night", &iv))
        (void)mis_sensor_set_ir(&c->sensor, iv ? 1 : 0);
    if (json_get_int(line, "fps_div", &iv) && iv >= 1 && iv <= 60)
        cfg->fps_div = (uint32_t)iv;
    if (json_get_int(line, "mock_lux_pct", &iv) && iv >= 5 && iv <= 800)
        hw_mock_set_scene((double)iv / 100.0);

    char mode[32];
    if (json_get_str(line, "mode", mode, sizeof mode)) {
        uint32_t want = cfg->wire_mode;
        if (!strcmp(mode, "raw10") || !strcmp(mode, "raw10_mipi")) want = RAW_MODE_RAW10_MIPI;
        else if (!strcmp(mode, "raw10_le")) want = RAW_MODE_RAW10_LE;
        else if (!strcmp(mode, "raw8")) want = RAW_MODE_RAW8;
        else if (!strcmp(mode, "4plane_raw8")) want = RAW_MODE_4PLANE_RAW8;
        else if (!strcmp(mode, "4plane_mjpeg")) want = RAW_MODE_4PLANE_MJPEG;
        else if (!strcmp(mode, "4plane_h264")) want = RAW_MODE_4PLANE_H264;
        if (want != cfg->wire_mode) {
            if (want == RAW_MODE_4PLANE_H264 || want == RAW_MODE_4PLANE_MJPEG) {
                uint32_t want_pt = (want == RAW_MODE_4PLANE_H264) ? RAW_PT_H264 : RAW_PT_MJPEG;
                if (!c->venc_active || c->venc_pt != want_pt) {
                    venc_teardown(c);
                    if (venc_setup(c, cfg, want_pt) == 0)
                        cfg->wire_mode = want;
                } else {
                    cfg->wire_mode = want;
                }
            } else {
                cfg->wire_mode = want;
            }
        }
    }
}

struct file_emit_ctx {
    FILE *fp;
    int print_stats;
};

static int emit_to_file(void *user, const uint8_t hdr[RAW_WIRE_HDR_SIZE],
                        const uint8_t *payload, uint32_t payload_len)
{
    struct file_emit_ctx *fc = (struct file_emit_ctx *)user;
    if (fwrite(hdr, 1, RAW_WIRE_HDR_SIZE, fc->fp) != RAW_WIRE_HDR_SIZE) return -1;
    if (fwrite(payload, 1, payload_len, fc->fp) != payload_len) return -1;
    if (fc->print_stats) {
        uint32_t w = raw_rd32(hdr, 16), h = raw_rd32(hdr, 20), s = raw_rd32(hdr, 24);
        uint32_t mode = raw_rd32(hdr, 32);
        uint64_t sum = 0;
        uint8_t mn = 255, mx = 0;
        for (uint32_t i = 0; i < payload_len; i++) {
            sum += payload[i];
            if (payload[i] < mn) mn = payload[i];
            if (payload[i] > mx) mx = payload[i];
        }
        printf("PROBE OK: %ux%u stride=%u mode=%u bytes=%u byte_min=%u byte_max=%u byte_mean=%.2f\n",
               w, h, s, mode, payload_len, mn, mx,
               payload_len ? (double)sum / (double)payload_len : 0.0);
    }
    return 0;
}

static int emit_to_sock(void *user, const uint8_t hdr[RAW_WIRE_HDR_SIZE],
                        const uint8_t *payload, uint32_t payload_len)
{
    int fd = *(int *)user;
    if (send_all(fd, hdr, RAW_WIRE_HDR_SIZE) != 0) return -1;
    if (send_all(fd, payload, payload_len) != 0) return -1;
    return 0;
}

/* Constant-time byte compare for AUTH token verification */
static int ct_streq(const char *a, const char *b) {
    size_t la = strlen(a), lb = strlen(b);
    size_t n = la > lb ? la : lb;
    unsigned char diff = (unsigned char)(la != lb);
    for (size_t i = 0; i < n; i++) {
        unsigned char ca = i < la ? (unsigned char)a[i] : 0;
        unsigned char cb = i < lb ? (unsigned char)b[i] : 0;
        diff |= (unsigned char)(ca ^ cb);
    }
    return diff == 0;
}

/* Require "AUTH <token>\n" within 3 s before sending any raw frame or accepting any command */
static int wait_client_auth(int cfd, const char *expect_tok) {
    char buf[256];
    size_t len = 0;
    uint64_t deadline = now_us() + 3000000ull;
    while (!g_stop) {
        uint64_t now = now_us();
        if (now >= deadline) return -1;
        int wait_ms = (int)((deadline - now) / 1000ull);
        if (wait_ms > 200) wait_ms = 200;
        struct pollfd p = { cfd, POLLIN, 0 };
        int pr = poll(&p, 1, wait_ms);
        if (pr < 0) { if (errno == EINTR) continue; return -1; }
        if (pr == 0) continue;
        if (p.revents & (POLLERR | POLLHUP)) return -1;
        /* Read 1 byte at a time until '\n' so we never swallow subsequent JSON control lines */
        char ch;
        ssize_t nr = recv(cfd, &ch, 1, 0);
        if (nr <= 0) return -1;
        if (ch == '\n') {
            while (len > 0 && buf[len - 1] == '\r') len--;
            buf[len] = '\0';
            if (strncmp(buf, "AUTH ", 5) != 0) return -1;
            return ct_streq(buf + 5, expect_tok) ? 0 : -1;
        }
        if (len + 1 >= sizeof buf) return -1;
        buf[len++] = ch;
    }
    return -1;
}

/* Refuse to run while swann_2505ac, vf-capture, or another process holds exclusive media devices */
static long check_media_conflict(char *what, size_t wcap) {
#ifdef RAWCAP_MOCK
    (void)what; (void)wcap;
    return 0;
#else
    static const char *const devs[] = {
        "/dev/vi", "/dev/isp", "/dev/vpss", "/dev/venc", "/dev/vb", "/dev/sys", NULL
    };
    DIR *d = opendir("/proc");
    if (!d) return 0;
    long me = (long)getpid(), found = 0;
    struct dirent *e;
    while (!found && (e = readdir(d)) != NULL) {
        if (e->d_name[0] < '1' || e->d_name[0] > '9') continue;
        long pid = strtol(e->d_name, NULL, 10);
        if (pid == me) continue;
        char p[160], cmd[256];
        snprintf(p, sizeof p, "/proc/%ld/cmdline", pid);
        int fd = open(p, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            ssize_t k = read(fd, cmd, sizeof cmd - 1);
            close(fd);
            if (k > 0) {
                for (ssize_t i = 0; i < k; i++) if (!cmd[i]) cmd[i] = ' ';
                cmd[k] = '\0';
                if (strstr(cmd, "swann_2505ac") || strstr(cmd, "vf-capture") || strstr(cmd, "S99camera")) {
                    snprintf(what, wcap, "%.60s", cmd);
                    found = pid;
                    break;
                }
            }
        }
        snprintf(p, sizeof p, "/proc/%ld/fd", pid);
        DIR *fdd = opendir(p);
        if (!fdd) continue;
        struct dirent *f;
        while ((f = readdir(fdd)) != NULL) {
            if (f->d_name[0] == '.') continue;
            char lp[200], tgt[64];
            snprintf(lp, sizeof lp, "/proc/%ld/fd/%.20s", pid, f->d_name);
            ssize_t k = readlink(lp, tgt, sizeof tgt - 1);
            if (k <= 0) continue;
            tgt[k] = '\0';
            for (int i = 0; devs[i]; i++) {
                if (!strcmp(tgt, devs[i])) {
                    snprintf(what, wcap, "%s", tgt);
                    found = pid;
                    break;
                }
            }
            if (found) break;
        }
        closedir(fdd);
    }
    closedir(d);
    return found;
#endif
}

static int run_tcp_server(struct cap_ctx *c, struct cfg *cfg) {
    int lfd = socket(AF_INET, SOCK_STREAM, 0);
    if (lfd < 0) { perror("socket"); return -1; }
    int one = 1;
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);

    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons(cfg->port);
    if (inet_pton(AF_INET, cfg->bind_ip, &sa.sin_addr) != 1) {
        close(lfd);
        return -1;
    }
    if (bind(lfd, (struct sockaddr *)&sa, sizeof sa) < 0) {
        perror("bind");
        close(lfd);
        return -1;
    }
    if (listen(lfd, 2) < 0) {
        perror("listen");
        close(lfd);
        return -1;
    }
    fprintf(stderr, "cam_rawcap: listening on %s:%u (mode=%u, %ux%u)\n",
            cfg->bind_ip, cfg->port, cfg->wire_mode, c->cur_w, c->cur_h);
    fflush(stderr);

    uint32_t total_sent = 0;
    while (!g_stop) {
        struct pollfd lp = { lfd, POLLIN, 0 };
        int pr = poll(&lp, 1, 250);
        if (pr <= 0) continue;

        struct sockaddr_in peer;
        socklen_t plen = sizeof peer;
        int cfd = accept(lfd, (struct sockaddr *)&peer, &plen);
        if (cfd < 0) continue;
        setsockopt(cfd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        int fl = fcntl(cfd, F_GETFL, 0);
        if (fl >= 0) fcntl(cfd, F_SETFL, fl | O_NONBLOCK);
        fprintf(stderr, "cam_rawcap: PC client connected (%s)\n", inet_ntoa(peer.sin_addr));

        if (cfg->auth_token[0]) {
            if (wait_client_auth(cfd, cfg->auth_token) != 0) {
                fprintf(stderr, "cam_rawcap: auth failed/timeout from %s — closing\n", inet_ntoa(peer.sin_addr));
                close(cfd);
                continue;
            }
        }

        char cmdbuf[1024];
        size_t cmdlen = 0;
        uint32_t tick = 0;

        while (!g_stop) {
            /* Drain any incoming JSON control commands from PC (non-blocking) */
            struct pollfd cp = { cfd, POLLIN, 0 };
            if (poll(&cp, 1, 0) > 0) {
                if (cp.revents & (POLLERR | POLLHUP)) break;
                ssize_t nr = recv(cfd, cmdbuf + cmdlen, sizeof cmdbuf - 1 - cmdlen, 0);
                if (nr == 0) break;
                if (nr > 0) {
                    cmdlen += (size_t)nr;
                    cmdbuf[cmdlen] = '\0';
                    char *nl;
                    while ((nl = strchr(cmdbuf, '\n')) != NULL) {
                        *nl = '\0';
                        apply_control_line(c, cfg, cmdbuf);
                        size_t rem = cmdlen - (size_t)(nl + 1 - cmdbuf);
                        memmove(cmdbuf, nl + 1, rem);
                        cmdlen = rem;
                        cmdbuf[cmdlen] = '\0';
                    }
                    if (cmdlen >= sizeof cmdbuf - 1) cmdlen = 0;
                }
            }

            tick++;
            if (cfg->fps_div > 1u && (tick % cfg->fps_div) != 0u) {
                /* Acquire & immediately release skipped frames so VI queue stays fresh */
                uint8_t acq[8];
                raw_wr32(acq, 0, 1000u);
                raw_wr32(acq, 4, (uint32_t)(uintptr_t)g_vi_frame);
                if (hw_ioctl(c->fd_vi_pipe, RAW_VI_ACQUIRE_PIPE_FRAME, acq) == 0)
                    (void)hw_ioctl(c->fd_vi_pipe, RAW_VI_RELEASE_PIPE_FRAME, g_vi_frame);
                continue;
            }

            if (capture_and_emit_one(c, cfg, emit_to_sock, &cfd) != 0)
                break;

            total_sent++;
            if (cfg->max_frames && total_sent >= cfg->max_frames) {
                g_stop = 1;
                break;
            }
        }
        close(cfd);
        fprintf(stderr, "cam_rawcap: PC client disconnected (frames sent=%u)\n", total_sent);
    }

    close(lfd);
    return 0;
}

static void usage(const char *prog) {
    fprintf(stderr,
            "Usage: %s [options]\n"
            "  --width W --height H       Sensor dimensions (default 2304x1728)\n"
            "  --crop X,Y,W,H             Hardware VI pipe crop ROI\n"
            "  --mode M                   raw10 | raw8 | 4plane_raw8 | 4plane_mjpeg | 4plane_h264\n"
            "  --regs PATH                MIS4001 register table (empty = skip for mock)\n"
            "  --vts N                    Sensor VTS (2250=20fps, 4500=10fps, 9000=5fps)\n"
            "  --fps-div N                Send every N-th frame (default 1)\n"
            "  --kbps N --qp N            Mode B H.264 max bitrate (default 12000) & QP (default 16)\n"
            "  --probe FILE               Capture 1 raw frame, print stats, and exit\n"
            "  --burst N FILE             Capture N consecutive frames into FILE and exit\n"
            "  --bind IP --listen PORT    TCP raw streamer (default 127.0.0.1:9000)\n"
            "  --auth-token TOK           Require 'AUTH <TOK>\\n' handshake (required for non-loopback --bind)\n"
            "  --auth-file PATH           Read auth token from file (keeps token out of /proc/cmdline)\n"
            "  --allow-lan-noauth         Explicitly allow unauthenticated non-loopback --bind (bench only)\n"
            "  --force                    Bypass /proc media-device conflict guard\n"
            "  --max-frames N             Exit cleanly after N streamed frames (for tests)\n",
            prog);
}

int main(int argc, char **argv) {
    struct cfg cfg;
    memset(&cfg, 0, sizeof cfg);
    cfg.width = MIS4001_NATIVE_W;
    cfg.height = MIS4001_NATIVE_H;
    cfg.bit_width = RAW_BITW_10;
    cfg.wire_mode = RAW_MODE_RAW10_MIPI;
    cfg.vts = MIS4001_DEFAULT_VTS;
    cfg.fps_div = 1u;
    cfg.venc_kbps = 12000u;
    cfg.venc_qp = 16u;
    cfg.bind_ip = "127.0.0.1";
    cfg.port = 9000u;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--width") && i + 1 < argc) cfg.width = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--height") && i + 1 < argc) cfg.height = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--crop") && i + 1 < argc) {
            if (sscanf(argv[++i], "%u,%u,%u,%u", &cfg.crop_x, &cfg.crop_y, &cfg.crop_w, &cfg.crop_h) == 4)
                cfg.crop_en = 1u;
        } else if (!strcmp(argv[i], "--mode") && i + 1 < argc) {
            const char *m = argv[++i];
            if (!strcmp(m, "raw10")) { cfg.wire_mode = RAW_MODE_RAW10_MIPI; cfg.bit_width = RAW_BITW_10; }
            else if (!strcmp(m, "raw10_le")) { cfg.wire_mode = RAW_MODE_RAW10_LE; cfg.bit_width = RAW_BITW_10; }
            else if (!strcmp(m, "raw8")) { cfg.wire_mode = RAW_MODE_RAW8; cfg.bit_width = RAW_BITW_8; }
            else if (!strcmp(m, "4plane_raw8")) { cfg.wire_mode = RAW_MODE_4PLANE_RAW8; cfg.bit_width = RAW_BITW_10; }
            else if (!strcmp(m, "4plane_mjpeg")) { cfg.wire_mode = RAW_MODE_4PLANE_MJPEG; cfg.bit_width = RAW_BITW_10; }
            else if (!strcmp(m, "4plane_h264")) { cfg.wire_mode = RAW_MODE_4PLANE_H264; cfg.bit_width = RAW_BITW_10; }
            else { fprintf(stderr, "Unknown mode: %s\n", m); return 2; }
        } else if (!strcmp(argv[i], "--regs") && i + 1 < argc) cfg.regs_path = argv[++i];
        else if (!strcmp(argv[i], "--vts") && i + 1 < argc) cfg.vts = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--fps-div") && i + 1 < argc) cfg.fps_div = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--kbps") && i + 1 < argc) cfg.venc_kbps = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--qp") && i + 1 < argc) cfg.venc_qp = (uint32_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--probe") && i + 1 < argc) cfg.probe_out = argv[++i];
        else if (!strcmp(argv[i], "--burst") && i + 2 < argc) {
            cfg.burst_n = (uint32_t)atoi(argv[++i]);
            cfg.burst_out = argv[++i];
        } else if (!strcmp(argv[i], "--bind") && i + 1 < argc) cfg.bind_ip = argv[++i];
        else if (!strcmp(argv[i], "--listen") && i + 1 < argc) cfg.port = (uint16_t)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--auth-token") && i + 1 < argc) {
            snprintf(cfg.auth_token, sizeof cfg.auth_token, "%s", argv[++i]);
        } else if (!strcmp(argv[i], "--auth-file") && i + 1 < argc) {
            FILE *af = fopen(argv[++i], "r");
            if (!af || !fgets(cfg.auth_token, (int)sizeof cfg.auth_token, af)) {
                fprintf(stderr, "cam_rawcap: failed reading --auth-file\n");
                if (af) fclose(af);
                return 2;
            }
            fclose(af);
            cfg.auth_token[strcspn(cfg.auth_token, "\r\n")] = '\0';
        } else if (!strcmp(argv[i], "--allow-lan-noauth")) cfg.allow_lan_noauth = 1;
        else if (!strcmp(argv[i], "--force")) cfg.force_hw = 1;
        else if (!strcmp(argv[i], "--max-frames") && i + 1 < argc) cfg.max_frames = (uint32_t)atoi(argv[++i]);
        else { usage(argv[0]); return 2; }
    }

    if (!cfg.probe_out && !(cfg.burst_n && cfg.burst_out)) {
        int is_lo = !strcmp(cfg.bind_ip, "127.0.0.1");
        if (!is_lo && !cfg.auth_token[0] && !cfg.allow_lan_noauth) {
            fprintf(stderr, "cam_rawcap: refusing non-loopback --bind %s without --auth-token/--auth-file (or --allow-lan-noauth)\n",
                    cfg.bind_ip);
            return 2;
        }
    }

    if (!cfg.force_hw) {
        char conflict[96] = "";
        long cpid = check_media_conflict(conflict, sizeof conflict);
        if (cpid) {
            fprintf(stderr, "cam_rawcap: refusing to start while pid %ld (%s) owns media hardware (stop S99camera/S99vf first)\n",
                    cpid, conflict);
            return 79;
        }
    }

    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    signal(SIGPIPE, SIG_IGN);

    struct cap_ctx ctx;
    if (cap_init(&ctx, &cfg) != 0) {
        cap_teardown(&ctx);
        return 1;
    }

    int ret = 0;
    if (cfg.probe_out) {
        FILE *fp = fopen(cfg.probe_out, "wb");
        if (!fp) { perror(cfg.probe_out); ret = 1; }
        else {
            struct file_emit_ctx fc = { fp, 1 };
            ret = capture_and_emit_one(&ctx, &cfg, emit_to_file, &fc);
            fclose(fp);
        }
    } else if (cfg.burst_n && cfg.burst_out) {
        FILE *fp = fopen(cfg.burst_out, "wb");
        if (!fp) { perror(cfg.burst_out); ret = 1; }
        else {
            struct file_emit_ctx fc = { fp, 0 };
            for (uint32_t k = 0; k < cfg.burst_n && !g_stop; k++) {
                if (capture_and_emit_one(&ctx, &cfg, emit_to_file, &fc) != 0) { ret = 1; break; }
            }
            fclose(fp);
            printf("BURST OK: %u frames written to %s\n", ctx.seq, cfg.burst_out);
        }
    } else {
        ret = run_tcp_server(&ctx, &cfg);
    }

    cap_teardown(&ctx);
    return ret;
}
