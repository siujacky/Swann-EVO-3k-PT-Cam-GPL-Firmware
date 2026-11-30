/* SPDX-License-Identifier: MIT */
/*
 * mock_vi.c - Offline kernel ABI & physical MIS4001 sensor simulator for
 * cam_rawcap testing (runs under GCC ASan/UBSan on x86_64 AND qemu-arm-static).
 *
 * Enforces the exact kernel preconditions discovered from xm_common.ko,
 * xm_vi.ko, and xm_venc.ko:
 *   - sys_check_work_mode (viproc_vpss == 1 on all pipes, vicap_viproc == 0 offline)
 *   - VI_CREATE_PIPE (compress == 0, bit_width <= 2, pix_fmt == 0x110)
 *   - VI raw dump unlocked only in offline mode
 *   - VENC_SEND_FRAME requires a valid VB pool_id (venc_vb_add)
 *   - Real Baseline Grayscale JPEG encoder inside mock VENC MJPEG so OpenCV
 *     decodes Mode B bitstreams end-to-end with genuine DCT quantization!
 */
#include "hw_iface.h"
#include "raw_xm.h"
#include "sensor_i2c.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

enum {
    FD_BASE = 500,
    FD_SYS = 501,
    FD_VB = 502,
    FD_MMZ = 503,
    FD_VI_CTL = 504,
    FD_VI_DEV = 505,
    FD_VI_PIPE = 506,
    FD_VENC = 507,
    FD_VENC_MAP = 508,
    FD_I2C = 509,
    FD_MOTOR = 510,
};

struct vb_slot {
    uint64_t phys;
    uint32_t size;
    uint32_t pool_id;
    uint8_t *buf;
    int in_use;
};

static struct {
    int sys_inited;
    uint32_t pipe_offline[8];
    int vb_inited;
    uint32_t pool_sz[4];
    uint32_t pool_cnt[4];
    struct vb_slot slots[8];
    int nslots;

    int vi_inited;
    int vi_dev_enabled;
    int vi_pipe_created;
    int vi_pipe_started;
    int vi_dump_en;
    uint32_t pipe_w, pipe_h, pipe_bw;
    uint32_t crop_en, crop_x, crop_y, crop_w, crop_h;

    int i2c_slave;
    uint8_t regs[65536];
    uint32_t exp_lines;
    int gain_code;
    uint16_t vts;
    int ir_night;
    double scene_lux;
    uint32_t frame_no;

    int venc_created;
    int venc_started;
    uint32_t venc_pt;
    uint32_t venc_w, venc_h;
    uint8_t *venc_ring;
    uint32_t venc_ring_sz;
    uint32_t venc_last_len;
    int vi_open_seq;
} M = { .scene_lux = 1.0, .vts = 2250, .exp_lines = 1000, .gain_code = 1 };

void hw_mock_set_scene(double lux_scale) {
    if (lux_scale < 0.05) lux_scale = 0.05;
    if (lux_scale > 10.0) lux_scale = 10.0;
    M.scene_lux = lux_scale;
}

/* --------------------- Minimal standards-compliant Grayscale Baseline JPEG encoder --------------------- */
static const uint8_t ZIGZAG[64] = {
     0, 1, 8,16, 9, 2, 3,10,17,24,32,25,18,11, 4, 5,
    12,19,26,33,40,48,41,34,27,20,13, 6, 7,14,21,28,
    35,42,49,56,57,50,43,36,29,22,15,23,30,37,44,51,
    58,59,52,45,38,31,39,46,53,60,61,54,47,55,62,63
};
/* Q=95 luminance quantization table (very clean for Mode B 4-plane Bayer) */
static const uint8_t QTBL_Q95[64] = {
     2, 1, 1, 2, 2, 4, 5, 6,  1, 1, 1, 2, 3, 6, 6, 6,
     1, 1, 2, 2, 4, 6, 7, 6,  1, 2, 2, 3, 5, 9, 8, 6,
     2, 2, 4, 6, 7,11,10, 8,  2, 4, 6, 6, 8,10,11, 9,
     5, 6, 8, 9,10,12,12,10,  7, 9,10,10,11,10,10,10
};
static const uint8_t DC_BITS[16] = { 0,1,5,1,1,1,1,1,1,0,0,0,0,0,0,0 };
static const uint8_t DC_VALS[12] = { 0,1,2,3,4,5,6,7,8,9,10,11 };
static const uint8_t AC_BITS[16] = { 0,2,1,3,3,2,4,3,5,5,4,4,0,0,1,0x7d };
static const uint8_t AC_VALS[162] = {
    0x01,0x02,0x03,0x00,0x04,0x11,0x05,0x12,0x21,0x31,0x41,0x06,0x13,0x51,0x61,0x07,
    0x22,0x71,0x14,0x32,0x81,0x91,0xa1,0x08,0x23,0x42,0xb1,0xc1,0x15,0x52,0xd1,0xf0,
    0x24,0x33,0x62,0x72,0x82,0x09,0x0a,0x16,0x17,0x18,0x19,0x1a,0x25,0x26,0x27,0x28,
    0x29,0x2a,0x34,0x35,0x36,0x37,0x38,0x39,0x3a,0x43,0x44,0x45,0x46,0x47,0x48,0x49,
    0x4a,0x53,0x54,0x55,0x56,0x57,0x58,0x59,0x5a,0x63,0x64,0x65,0x66,0x67,0x68,0x69,
    0x6a,0x73,0x74,0x75,0x76,0x77,0x78,0x79,0x7a,0x83,0x84,0x85,0x86,0x87,0x88,0x89,
    0x8a,0x92,0x93,0x94,0x95,0x96,0x97,0x98,0x99,0x9a,0xa2,0xa3,0xa4,0xa5,0xa6,0xa7,
    0xa8,0xa9,0xaa,0xb2,0xb3,0xb4,0xb5,0xb6,0xb7,0xb8,0xb9,0xba,0xc2,0xc3,0xc4,0xc5,
    0xc6,0xc7,0xc8,0xc9,0xca,0xd2,0xd3,0xd4,0xd5,0xd6,0xd7,0xd8,0xd9,0xda,0xe1,0xe2,
    0xe3,0xe4,0xe5,0xe6,0xe7,0xe8,0xe9,0xea,0xf1,0xf2,0xf3,0xf4,0xf5,0xf6,0xf7,0xf8,
    0xf9,0xfa
};

struct jbuf { uint8_t *p; uint32_t len, cap; uint32_t bits; int nbits; };
static void jput(struct jbuf *j, uint8_t b) { if (j->len < j->cap) j->p[j->len++] = b; }
static void jbits(struct jbuf *j, uint32_t val, int n) {
    j->bits = (j->bits << n) | (val & ((1u << n) - 1u));
    j->nbits += n;
    while (j->nbits >= 8) {
        j->nbits -= 8;
        uint8_t b = (uint8_t)((j->bits >> j->nbits) & 0xffu);
        jput(j, b);
        if (b == 0xffu) jput(j, 0x00u);
    }
}
static void build_huff(const uint8_t bits[16], const uint8_t *vals, uint16_t code[256], uint8_t len[256]) {
    memset(code, 0, 256 * sizeof(uint16_t));
    memset(len, 0, 256);
    uint16_t c = 0;
    int k = 0;
    for (int l = 1; l <= 16; l++) {
        for (int i = 0; i < bits[l - 1]; i++) {
            uint8_t sym = vals[k++];
            code[sym] = c++;
            len[sym] = (uint8_t)l;
        }
        c <<= 1;
    }
}
static int bitlen_val(int v) {
    int a = v < 0 ? -v : v, n = 0;
    while (a) { n++; a >>= 1; }
    return n;
}
static uint32_t encode_gray_jpeg(const uint8_t *y, uint32_t stride, uint32_t w, uint32_t h,
                                 uint8_t *out, uint32_t cap)
{
    static int cos_init = 0;
    static float C[8][8];
    static uint16_t dc_c[256], ac_c[256];
    static uint8_t  dc_l[256], ac_l[256];
    if (!cos_init) {
        for (int u = 0; u < 8; u++)
            for (int x = 0; x < 8; x++)
                C[u][x] = (float)(cos((2 * x + 1) * u * 3.14159265358979323846 / 16.0) *
                                  (u == 0 ? 0.35355339059327376 : 0.5));
        build_huff(DC_BITS, DC_VALS, dc_c, dc_l);
        build_huff(AC_BITS, AC_VALS, ac_c, ac_l);
        cos_init = 1;
    }

    struct jbuf j = { out, 0, cap, 0, 0 };
    /* SOI */
    jput(&j, 0xff); jput(&j, 0xd8);
    /* DQT (table 0) */
    jput(&j, 0xff); jput(&j, 0xdb); jput(&j, 0); jput(&j, 67); jput(&j, 0);
    for (int i = 0; i < 64; i++) jput(&j, QTBL_Q95[ZIGZAG[i]]);
    /* SOF0 (1 component, grayscale 8-bit) */
    jput(&j, 0xff); jput(&j, 0xc0); jput(&j, 0); jput(&j, 11); jput(&j, 8);
    jput(&j, (uint8_t)(h >> 8)); jput(&j, (uint8_t)(h & 0xff));
    jput(&j, (uint8_t)(w >> 8)); jput(&j, (uint8_t)(w & 0xff));
    jput(&j, 1); jput(&j, 1); jput(&j, 0x11); jput(&j, 0);
    /* DHT DC0 */
    jput(&j, 0xff); jput(&j, 0xc4); jput(&j, 0); jput(&j, 31); jput(&j, 0x00);
    for (int i = 0; i < 16; i++) jput(&j, DC_BITS[i]);
    for (int i = 0; i < 12; i++) jput(&j, DC_VALS[i]);
    /* DHT AC0 */
    jput(&j, 0xff); jput(&j, 0xc4); jput(&j, 0); jput(&j, 181); jput(&j, 0x10);
    for (int i = 0; i < 16; i++) jput(&j, AC_BITS[i]);
    for (int i = 0; i < 162; i++) jput(&j, AC_VALS[i]);
    /* SOS */
    jput(&j, 0xff); jput(&j, 0xda); jput(&j, 0); jput(&j, 8);
    jput(&j, 1); jput(&j, 1); jput(&j, 0x00); jput(&j, 0); jput(&j, 63); jput(&j, 0);

    int prev_dc = 0;
    float tmp[64], blk[64];
    int qblk[64];
    for (uint32_t by = 0; by < h; by += 8) {
        for (uint32_t bx = 0; bx < w; bx += 8) {
            for (int r = 0; r < 8; r++) {
                uint32_t sy = by + (uint32_t)r < h ? by + (uint32_t)r : h - 1;
                const uint8_t *row = y + (size_t)sy * stride;
                for (int c = 0; c < 8; c++) {
                    uint32_t sx = bx + (uint32_t)c < w ? bx + (uint32_t)c : w - 1;
                    blk[r * 8 + c] = (float)row[sx] - 128.0f;
                }
            }
            /* Separable 2D DCT */
            for (int r = 0; r < 8; r++)
                for (int u = 0; u < 8; u++) {
                    float s = 0.0f;
                    for (int c = 0; c < 8; c++) s += blk[r * 8 + c] * C[u][c];
                    tmp[r * 8 + u] = s;
                }
            for (int u = 0; u < 8; u++)
                for (int v = 0; v < 8; v++) {
                    float s = 0.0f;
                    for (int r = 0; r < 8; r++) s += tmp[r * 8 + u] * C[v][r];
                    int idx = v * 8 + u;
                    float qv = s / (float)QTBL_Q95[idx];
                    qblk[idx] = (int)(qv >= 0.0f ? qv + 0.5f : qv - 0.5f);
                }
            /* DC */
            int dc = qblk[0] - prev_dc;
            prev_dc = qblk[0];
            int s = bitlen_val(dc);
            jbits(&j, dc_c[s], dc_l[s]);
            if (s) jbits(&j, (uint32_t)(dc < 0 ? dc + (1 << s) - 1 : dc), s);
            /* AC */
            int zeros = 0;
            for (int k = 1; k < 64; k++) {
                int ac = qblk[ZIGZAG[k]];
                if (ac == 0) { zeros++; continue; }
                while (zeros >= 16) { jbits(&j, ac_c[0xf0], ac_l[0xf0]); zeros -= 16; }
                int sz = bitlen_val(ac);
                uint8_t sym = (uint8_t)((zeros << 4) | sz);
                jbits(&j, ac_c[sym], ac_l[sym]);
                jbits(&j, (uint32_t)(ac < 0 ? ac + (1 << sz) - 1 : ac), sz);
                zeros = 0;
            }
            if (zeros > 0) jbits(&j, ac_c[0x00], ac_l[0x00]);
        }
    }
    if (j.nbits > 0) jbits(&j, (1u << (8 - j.nbits)) - 1u, 8 - j.nbits);
    /* EOI */
    jput(&j, 0xff); jput(&j, 0xd9);
    return j.len;
}

/* --------------------- Synthetic MIS4001 10-bit Linear RGGB Bayer Generator --------------------- */
static void render_synthetic_bayer(uint8_t *dst, uint32_t stride, uint32_t w, uint32_t h, uint32_t bw) {
    /* Physical linear exposure scaling: 1.0x at exp=1000 lines, gain_code=0 (1.0x), lux=1.0 */
    double gain = (double)mis_gain_x1024(M.gain_code) / 1024.0;
    double ev = M.scene_lux * ((double)M.exp_lines / 1000.0) * gain;
    /* Warm indoor tungsten illumination before AWB: R stronger, B weaker (unless IR night!) */
    double ch_r = M.ir_night ? 1.80 : 1.32;
    double ch_g = M.ir_night ? 1.80 : 1.00;
    double ch_b = M.ir_night ? 1.80 : 0.72;

    /* 6-patch ColorChecker linear reflectance (R, G, B) */
    static const double patches[6][3] = {
        { 0.55, 0.14, 0.12 }, /* Red */
        { 0.15, 0.52, 0.18 }, /* Green */
        { 0.12, 0.18, 0.58 }, /* Blue */
        { 0.62, 0.56, 0.12 }, /* Yellow */
        { 0.40, 0.40, 0.40 }, /* Mid Gray (AWB target) */
        { 0.78, 0.78, 0.78 }, /* White patch */
    };

    uint32_t bx = (M.frame_no * 16u) % (w > 64u ? w - 64u : 1u);
    uint32_t by = h / 5u;

    for (uint32_t y = 0; y < h; y++) {
        uint8_t *row = dst + (size_t)y * stride;
        int in_chart = (y >= h / 2u && y < (h * 4u) / 5u);
        uint32_t p_idx = 0;
        for (uint32_t x = 0; x < w; x++) {
            double r = 0.18 + 0.12 * ((double)x / (double)w);
            double g = 0.20 + 0.10 * ((double)y / (double)h);
            double b = 0.22 + 0.08 * (1.0 - (double)x / (double)w);

            if (in_chart && x >= w / 8u && x < (w * 7u) / 8u) {
                p_idx = ((x - w / 8u) * 6u) / ((w * 6u) / 8u);
                if (p_idx > 5u) p_idx = 5u;
                r = patches[p_idx][0];
                g = patches[p_idx][1];
                b = patches[p_idx][2];
            }
            /* Moving bright square to prove live motion */
            if (x >= bx && x < bx + 48u && y >= by && y < by + 48u) {
                r = 0.85; g = 0.85; b = 0.85;
            }

            /* Select RGGB Bayer site */
            double lin;
            if ((y & 1u) == 0u)
                lin = ((x & 1u) == 0u) ? (r * ch_r) : (g * ch_g);
            else
                lin = ((x & 1u) == 0u) ? (g * ch_g) : (b * ch_b);

            /* 10-bit sensor model: black level 64, full scale 959, subtle deterministic noise */
            uint32_t hsh = (x * 2654435761u ^ y * 2246822519u ^ M.frame_no * 3266489917u);
            double noise = ((double)(hsh & 7u) - 3.5) * 0.6;
            double v10 = 64.0 + lin * ev * 720.0 + noise;
            int iv = (int)(v10 + 0.5);
            if (iv < 0) iv = 0;
            if (iv > 1023) iv = 1023;

            if (bw == RAW_BITW_8) {
                row[x] = (uint8_t)(iv >> 2);
            } else {
                /* MIPI CSI-2 packed RAW10: 4 high bytes + 1 LSB byte per 4 pixels */
                uint32_t gidx = x >> 2;
                uint32_t lane = x & 3u;
                uint8_t *p = row + gidx * 5u;
                p[lane] = (uint8_t)(iv >> 2);
                if (lane == 0u) p[4] = 0;
                p[4] |= (uint8_t)((iv & 3) << (lane * 2u));
            }
        }
    }
    M.frame_no++;
}

static struct vb_slot *find_slot_by_phys(uint64_t phys) {
    for (int i = 0; i < M.nslots; i++)
        if (M.slots[i].phys == phys) return &M.slots[i];
    return NULL;
}

int hw_open(const char *path, int flags) {
    (void)flags;
    if (!strcmp(path, RAW_DEV_SYS)) return FD_SYS;
    if (!strcmp(path, RAW_DEV_VB))  return FD_VB;
    if (!strcmp(path, RAW_DEV_MMZ)) return FD_MMZ;
    if (!strcmp(path, RAW_DEV_VI)) {
        int s = M.vi_open_seq++;
        return s == 0 ? FD_VI_CTL : s == 1 ? FD_VI_DEV : FD_VI_PIPE;
    }
    if (!strcmp(path, RAW_DEV_VENC)) return (flags & O_DSYNC) ? FD_VENC_MAP : FD_VENC;
    if (!strcmp(path, RAW_DEV_I2C)) return FD_I2C;
    if (!strcmp(path, RAW_DEV_MOTOR)) return FD_MOTOR;
    errno = ENOENT;
    return -1;
}

int hw_close(int fd) {
    if (fd == FD_VI_CTL) M.vi_open_seq = 0;
    return 0;
}

ssize_t hw_write(int fd, const void *buf, size_t len) {
    const uint8_t *b = (const uint8_t *)buf;
    if (fd == FD_I2C && len == 3) {
        uint16_t reg = (uint16_t)(((uint16_t)b[0] << 8) | b[1]);
        M.regs[reg] = b[2];
        if (reg == 0x3100u || reg == 0x3101u)
            M.exp_lines = ((uint32_t)M.regs[0x3100u] << 8) | M.regs[0x3101u];
        else if (reg == 0x3102u)
            M.gain_code = b[2] & 127;
        else if (reg == 0x310cu || reg == 0x310du) {
            uint16_t v = (uint16_t)(((uint16_t)M.regs[0x310cu] << 8) | M.regs[0x310du]);
            if (v >= 1800u) M.vts = v;
        }
        return 3;
    }
    if (fd == FD_MOTOR && len >= 3) {
        if (!strncmp((const char *)b, "6 1", 3)) M.ir_night = 1;
        else if (!strncmp((const char *)b, "6 0", 3)) M.ir_night = 0;
        return (ssize_t)len;
    }
    return (ssize_t)len;
}

void *hw_mmap(size_t len, int prot, int flags, int fd, off_t off) {
    (void)prot; (void)flags; (void)off;
    if (fd == FD_VENC_MAP || fd == FD_VENC) {
        (void)len;
        return M.venc_ring;
    }
    return MAP_FAILED;
}

int hw_munmap(void *addr, size_t len) { (void)addr; (void)len; return 0; }

void hw_usleep(unsigned usec) {
    /* Cap sleeps in mock tests to keep test suites fast */
    if (usec > 5000u) usec = 5000u;
    struct timespec ts = { 0, (long)usec * 1000l };
    nanosleep(&ts, NULL);
}

uint8_t *hw_mmz_ptr(uint64_t phys, uint32_t va_cookie) {
    (void)va_cookie;
    struct vb_slot *sl = find_slot_by_phys(phys);
    return sl ? sl->buf : NULL;
}

int hw_ioctl_val(int fd, unsigned long req, unsigned long val) {
    (void)val;
    if (fd == FD_SYS && req == RAW_SYS_EXIT) { M.sys_inited = 0; return 0; }
    if (fd == FD_VB && req == RAW_VB_EXIT) {
        for (int i = 0; i < M.nslots; i++) { free(M.slots[i].buf); M.slots[i].buf = NULL; }
        M.nslots = 0;
        M.vb_inited = 0;
        return 0;
    }
    if (fd == FD_VI_CTL && req == RAW_VI_INIT) { M.vi_inited = 1; return 0; }
    if (fd == FD_VI_CTL && req == RAW_VI_EXIT) { M.vi_inited = 0; return 0; }
    if (fd == FD_VI_DEV && req == RAW_VI_ENABLE_DEV) { M.vi_dev_enabled = 1; return 0; }
    if (fd == FD_VI_DEV && req == RAW_VI_DISABLE_DEV) { M.vi_dev_enabled = 0; return 0; }
    if (fd == FD_VI_PIPE && req == RAW_VI_START_PIPE) { M.vi_pipe_started = 1; return 0; }
    if (fd == FD_VI_PIPE && req == RAW_VI_STOP_PIPE) { M.vi_pipe_started = 0; return 0; }
    if (fd == FD_VI_PIPE && req == RAW_VI_DESTROY_PIPE) { M.vi_pipe_created = 0; return 0; }
    if (fd == FD_VENC && req == RAW_VENC_STOP_RECV) { M.venc_started = 0; return 0; }
    if (fd == FD_VENC && req == RAW_VENC_DESTROY_CHN) {
        free(M.venc_ring); M.venc_ring = NULL; M.venc_created = 0;
        return 0;
    }
    if (fd == FD_I2C && req == RAW_I2C_SLAVE_FORCE) { M.i2c_slave = (int)val; return 0; }
    return 0;
}

int hw_ioctl(int fd, unsigned long req, void *arg) {
    uint8_t *a = (uint8_t *)arg;

    if (fd == FD_SYS) {
        if (req == RAW_SYS_INIT) {
            /* Enforce xm_common.ko sys_check_work_mode @ 0x60dc! */
            if (raw_rd32(a, 96u) != 1u) return -EINVAL;
            for (int p = 0; p < 8; p++) {
                uint32_t v2v = raw_rd32(a, (unsigned)p * 12u + 0u);
                uint32_t v2p = raw_rd32(a, (unsigned)p * 12u + 4u);
                if (v2p != 1u) return -EINVAL;               /* kernel requires viproc_vpss == 1 */
                if (p <= 1 && v2v > 1u) return -EINVAL;
                if (p >= 2 && v2v != 0u) return -EINVAL;
                M.pipe_offline[p] = (v2v == 0u) ? 1u : 0u;
            }
            M.sys_inited = 1;
            return 0;
        }
        if (req == RAW_SYS_MOD_CTRL) return 0;
    }

    if (fd == FD_VB) {
        if (req == RAW_VB_GET_BUF_CFG) {
            uint32_t pix = raw_rd32(a, 4), bw = raw_rd32(a, 12);
            uint32_t w = raw_rd32(a, 16), h = raw_rd32(a, 20), al = raw_rd32(a, 24);
            if (!al) al = 16u;
            if (pix == RAW_PIX_BAYER) {
                if (bw > 4u) return -EINVAL;
                uint32_t bpp = (bw << 1) + 8u;
                uint32_t stride = (((w * bpp + 7u) / 8u) + al - 1u) & ~(al - 1u);
                uint32_t total = stride * h;
                raw_wr32(a, 28, total);
                raw_wr32(a, 56, stride);
                return 0;
            }
            return -EINVAL;
        }
        if (req == RAW_VB_SET_CONFIG) {
            uint64_t phys = 0x3c400000ull;
            M.nslots = 0;
            for (int p = 0; p < 2; p++) {
                uint32_t sz = raw_rd32(a, 8u + (unsigned)p * 12u);
                uint32_t cnt = raw_rd32(a, 8u + (unsigned)p * 12u + 4u);
                if (!sz || !cnt) continue;
                M.pool_sz[p] = sz;
                M.pool_cnt[p] = cnt;
                if (cnt > 2u) cnt = 2u; /* cap mock RAM to 2 blocks per pool */
                for (uint32_t k = 0; k < cnt && M.nslots < 8; k++) {
                    struct vb_slot *sl = &M.slots[M.nslots++];
                    sl->phys = phys;
                    sl->size = sz;
                    sl->pool_id = (uint32_t)p;
                    sl->buf = (uint8_t *)calloc(1, sz);
                    sl->in_use = 0;
                    phys += (sz + 0xfffu) & ~0xfffu;
                }
            }
            M.vb_inited = 1;
            return 0;
        }
        if (req == RAW_VB_GET_BLOCK) {
            uint32_t want_pool = raw_rd32(a, 0);
            uint32_t want_sz = raw_rd32(a, 4);
            for (int i = 0; i < M.nslots; i++) {
                if (!M.slots[i].in_use && M.slots[i].size >= want_sz &&
                    (want_pool == 0xffffffffu || M.slots[i].pool_id == want_pool)) {
                    M.slots[i].in_use = 1;
                    uint32_t hdl = (M.slots[i].pool_id << 16) | (uint32_t)i;
                    raw_wr32(a, 12, hdl);
                    return 0;
                }
            }
            raw_wr32(a, 12, 0xffffffffu);
            return -ENOMEM;
        }
        if (req == RAW_VB_HANDLE_TO_PHYS) {
            uint32_t hdl = raw_rd32(a, 0);
            uint32_t idx = hdl & 0xffffu;
            if (idx >= (uint32_t)M.nslots) return -EINVAL;
            raw_wr64(a, 0, M.slots[idx].phys);
            return 0;
        }
        if (req == RAW_VB_RELEASE_BLOCK) {
            uint32_t hdl = raw_rd32(a, 0);
            uint32_t idx = hdl & 0xffffu;
            if (idx < (uint32_t)M.nslots) M.slots[idx].in_use = 0;
            return 0;
        }
    }

    if (fd == FD_MMZ) {
        if (req == RAW_MMB_USER_REMAP_CACHED || req == RAW_MMB_USER_REMAP) {
            uint32_t phys = raw_rd32(a, RAW_MMB_PHYS);
            struct vb_slot *sl = find_slot_by_phys(phys);
            if (!sl) return -EINVAL;
            raw_wr32(a, RAW_MMB_VA, phys); /* cookie = phys; resolved by hw_mmz_ptr */
            return 0;
        }
        if (req == RAW_MMB_USER_UNMAP || req == RAW_MMB_FLUSH_DCACHE) return 0;
    }

    if (fd == FD_VI_DEV) {
        if (req == RAW_VI_BIND_FD || req == RAW_VI_SET_DEV_CONFIG ||
            req == RAW_VI_SET_MIPI_PHY_CFG || req == RAW_VI_BIND_DEV_PIPE)
            return 0;
    }

    if (fd == FD_VI_PIPE) {
        if (req == RAW_VI_BIND_FD) return 0;
        if (req == RAW_VI_CREATE_PIPE) {
            /* Enforce xm_vi.ko drv_vi_create_pipe checks! */
            if (raw_rd32(a, 28) != RAW_PIX_BAYER) return -EINVAL;
            if (raw_rd32(a, 32) != 0u) return -EINVAL; /* compress MUST be 0 */
            if (raw_rd32(a, 36) > 2u) return -EINVAL;  /* bit_width <= 2 */
            M.pipe_w = raw_rd32(a, 20);
            M.pipe_h = raw_rd32(a, 24);
            M.pipe_bw = raw_rd32(a, 36);
            M.vi_pipe_created = 1;
            return 0;
        }
        if (req == RAW_VI_SET_PIPE_CROP) {
            if (!M.pipe_offline[1]) return -EPERM;     /* blocked in online mode! */
            M.crop_en = raw_rd32(a, 0);
            M.crop_x  = raw_rd32(a, 8);
            M.crop_y  = raw_rd32(a, 12);
            M.crop_w  = raw_rd32(a, 16);
            M.crop_h  = raw_rd32(a, 20);
            return 0;
        }
        if (req == RAW_VI_SET_PIPE_DUMP_ATTR) {
            if (!M.pipe_offline[1]) return -EPERM;     /* blocked in online mode! */
            if (raw_rd32(a, 0) > 1u || raw_rd32(a, 4) > 8u) return -EINVAL;
            M.vi_dump_en = (int)raw_rd32(a, 0);
            return 0;
        }
        if (req == RAW_VI_ACQUIRE_PIPE_FRAME) {
            if (!M.pipe_offline[1] || !M.vi_dump_en || !M.vi_pipe_started) return -EPERM;
            uint32_t w = M.crop_en ? M.crop_w : M.pipe_w;
            uint32_t h = M.crop_en ? M.crop_h : M.pipe_h;
            uint32_t bpp = (M.pipe_bw << 1) + 8u;
            uint32_t stride = (((w * bpp + 7u) / 8u) + 15u) & ~15u;
            struct vb_slot *sl = NULL;
            for (int i = 0; i < M.nslots; i++)
                if (M.slots[i].pool_id == 0u && !M.slots[i].in_use) { sl = &M.slots[i]; break; }
            if (!sl) return -ENOMEM;
            sl->in_use = 1;
            render_synthetic_bayer(sl->buf, stride, w, h, M.pipe_bw);

            uint8_t *fi = (uint8_t *)(uintptr_t)raw_rd32(a, 4);
            memset(fi, 0, RAW_FRM_SIZE);
            raw_wr32(fi, RAW_FRM_TIMEREF, M.frame_no);
            raw_wr32(fi, RAW_FRM_W, w);
            raw_wr32(fi, RAW_FRM_H, h);
            raw_wr64(fi, RAW_FRM_YPHYS, sl->phys);
            raw_wr32(fi, RAW_FRM_YSTRIDE, stride);
            raw_wr32(fi, RAW_FRM_PIXFMT, RAW_PIX_BAYER);
            struct timespec ts;
            clock_gettime(CLOCK_MONOTONIC, &ts);
            raw_wr64(fi, RAW_FRM_PTS, (uint64_t)ts.tv_sec * 1000000ull + (uint64_t)(ts.tv_nsec / 1000l));
            raw_wr32(fi, RAW_FRM_POOLID, sl->pool_id);
            return 0;
        }
        if (req == RAW_VI_RELEASE_PIPE_FRAME) {
            struct vb_slot *sl = find_slot_by_phys(raw_rd64(a, RAW_FRM_YPHYS));
            if (sl) sl->in_use = 0;
            return 0;
        }
    }

    if (fd == FD_VENC) {
        if (req == RAW_VENC_SET_CHN) return 0;
        if (req == RAW_VENC_CREATE_CHN) {
            M.venc_pt = raw_rd32(a, 0);
            M.venc_w  = raw_rd32(a, 24);
            M.venc_h  = raw_rd32(a, 28);
            M.venc_ring_sz = M.venc_w * M.venc_h + 65536u;
            M.venc_ring = (uint8_t *)calloc(2, M.venc_ring_sz);
            M.venc_created = 1;
            return M.venc_ring ? 0 : -ENOMEM;
        }
        if (req == RAW_VENC_GET_BUF_INFO) {
            memset(a, 0, 32);
            raw_wr64(a, 0, 0x3e500000ull);
            raw_wr32(a, 16, M.venc_ring_sz);
            raw_wr32(a, 20, M.venc_pt);
            raw_wr32(a, 24, 1u);
            raw_wr32(a, 28, 1u);
            return 0;
        }
        if (req == RAW_VENC_GET_RC_PARAM || req == RAW_VENC_SET_RC_PARAM) return 0;
        if (req == RAW_VENC_START_RECV) { M.venc_started = 1; return 0; }
        if (req == RAW_VENC_SEND_FRAME) {
            const uint8_t *fi = a + 48;
            uint32_t pool_id = raw_rd32(fi, RAW_FRM_POOLID);
            uint64_t yphys   = raw_rd64(fi, RAW_FRM_YPHYS);
            uint32_t ystride = raw_rd32(fi, RAW_FRM_YSTRIDE);
            uint32_t fw      = raw_rd32(fi, RAW_FRM_W);
            uint32_t fh      = raw_rd32(fi, RAW_FRM_H);
            struct vb_slot *sl = find_slot_by_phys(yphys);
            /* Enforce venc_vb_add(pool_id, yphys, 0x12) check! */
            if (!sl || sl->pool_id != pool_id) return -EINVAL;
            /* Encode real grayscale Baseline JPEG into ring[PK_HDR..] */
            uint32_t jlen = encode_gray_jpeg(sl->buf, ystride, fw, fh,
                                             M.venc_ring + RAW_VENC_PK_HDR,
                                             M.venc_ring_sz - RAW_VENC_PK_HDR);
            M.venc_last_len = jlen;
            return jlen > 0 ? 0 : -EIO;
        }
        if (req == RAW_VENC_QUERY_STATUS) {
            memset(a, 0, 88);
            raw_wr32(a, 12, M.venc_last_len ? 1u : 0u);
            return 0;
        }
        if (req == RAW_VENC_GET_STREAM) {
            uint8_t *pk = (uint8_t *)(uintptr_t)raw_rd32(a, 8);
            memset(pk, 0, RAW_VENC_PK_SIZE);
            raw_wr64(pk, 0, 0x3e500000ull);
            raw_wr32(pk, 12, M.venc_last_len + RAW_VENC_PK_HDR);
            raw_wr32(a, 12, 1u);
            return 0;
        }
        if (req == RAW_VENC_RELEASE_STREAM) {
            M.venc_last_len = 0;
            return 0;
        }
    }

    if (fd == FD_I2C && req == RAW_I2C_RDWR) {
        struct { uint16_t addr, flags, len; uint8_t *buf; } *msgs;
        struct { void *msgs; uint32_t nmsgs; } *rdwr = (void *)arg;
        msgs = rdwr->msgs;
        if (rdwr->nmsgs == 2 && msgs[0].len == 2 && msgs[1].len == 1) {
            uint16_t reg = (uint16_t)(((uint16_t)msgs[0].buf[0] << 8) | msgs[0].buf[1]);
            if (reg == 0x3000u) msgs[1].buf[0] = 0x13u;      /* MIS4001 ID hi */
            else if (reg == 0x3001u) msgs[1].buf[0] = 0x11u; /* MIS4001 ID lo */
            else msgs[1].buf[0] = M.regs[reg];
            return 2;
        }
        return -EIO;
    }

    return -EINVAL;
}
