/* SPDX-License-Identifier: MIT */
/*
 * vf_qrsetup.c - AP/setup-mode Wi-Fi QR lens scanner for cctv-sd (MIS4001 + xm_vi.ko OFFLINE).
 *
 * When the camera has no Wi-Fi configured (fresh flash / factory reset / AP setup mode),
 * vf-qrsetup reads monochrome Green-channel frames directly from MIS4001 via VI OFFLINE mode
 * (zero /dev/isp, zero vendor app) and scans for standard WIFI:T:WPA;S:<SSID>;P:<PASS>;;
 * QR codes (e.g., displayed on OpenWrt LuCI camnet.js or a phone).
 *
 * Safety invariants:
 *   1. Exits immediately (0) in daemon mode if /mnt/persist/cctv/wpa.conf already exists.
 *   2. Never opens /dev/vi while swann_2505ac or vf-capture owns media devices (exit 79).
 *   3. Checks /tmp/net_mode & wpa.conf every frame; tears down VI/SYS/VB cleanly BEFORE
 *      writing wpa.conf.try + /tmp/net_request, guaranteeing seamless handoff to S99vf.
 *   4. Never prints or stores plaintext Wi-Fi passwords (PBKDF2-SHA1 via cctv_crypto.c).
 */
#define _GNU_SOURCE
#include "cctv_crypto.h"
#include "hw_iface.h"
#include "quirc.h"
#include "raw_xm.h"
#include "sensor_i2c.h"
#include "wifi_qr.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_stop = 0;
static void on_sig(int s) { (void)s; g_stop = 1; }

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "vf-qrsetup: ");
    vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n");
    va_end(ap);
}

static void console_msg(const char *fmt, ...) {
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    size_t wlen = (size_t)n < sizeof buf ? (size_t)n : sizeof buf - 1;
    fprintf(stderr, "%s\n", buf);
    fflush(stderr);
#ifndef QRSETUP_MOCK
    int fd = open("/dev/console", O_WRONLY | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
    if (fd >= 0) {
        if (write(fd, buf, wlen) < 0) {}
        if (write(fd, "\n", 1) < 0) {}
        close(fd);
    }
#else
    (void)wlen;
#endif
}

static uint64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000ull + (uint64_t)(ts.tv_nsec / 1000000l);
}

static void sleep_ms(unsigned ms) {
    struct timespec ts = { (time_t)(ms / 1000u), (long)(ms % 1000u) * 1000000l };
    nanosleep(&ts, NULL);
}

static int file_nonempty(const char *path) {
    struct stat st;
    return stat(path, &st) == 0 && st.st_size > 0;
}

static int net_mode_is_setup(const char *mode_path) {
    int fd = open(mode_path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    char b[32];
    ssize_t n = read(fd, b, sizeof b - 1);
    close(fd);
    if (n <= 0) return 0;
    b[n] = '\0';
    b[strcspn(b, "\r\n ")] = '\0';
    return strcmp(b, "setup") == 0;
}

static long check_media_conflict(char *what, size_t wcap) {
#ifdef QRSETUP_MOCK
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
                if (strstr(cmd, "swann_2505ac") || strstr(cmd, "vf-capture") || strstr(cmd, "cam-rawcap")) {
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

/* ------------------------------------------------------------------ 10->8 LUT + Green Extractor */
static uint8_t g_lut10to8[1024];
static void build_lut(void) {
    for (int i = 0; i < 1024; i++) {
        double lin = i > 32 ? (double)(i - 32) / 991.0 : 0.0;
        int v = (int)floor(sqrt(lin) * 255.0 + 0.5);
        g_lut10to8[i] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
    }
}

/* Extract 1/4-res monochrome green channel (576x432 from 2304x1728) directly from raw Bayer DMA buffer.
 * Handles iPRO8500RV11AL VICAP pack12_le (stride >= w*3/2), MIPI RAW10 (stride >= w*5/4), or RAW8.
 * Returns mean grayscale value (0..255) for auto-exposure feedback. */
static double extract_gray_quarter(const uint8_t *raw, uint32_t w, uint32_t h, uint32_t stride,
                                   uint8_t *gray_out, uint32_t *gw_out, uint32_t *gh_out)
{
    uint32_t gw = w / 4u;
    uint32_t gh = h / 4u;
    *gw_out = gw;
    *gh_out = gh;

    int is_pack12 = (stride >= (w * 3u) / 2u);
    int is_mipi10 = (!is_pack12 && stride >= (w * 5u) / 4u);
    uint64_t sum = 0;

    for (uint32_t y = 0; y < gh; y++) {
        const uint8_t *row = raw + (size_t)(y * 4u) * stride;
        uint8_t *dst = gray_out + (size_t)y * gw;
        if (is_pack12) {
            /* 3 bytes = 2 pixels, even x = 4*col -> byte offset 6*col (GRBG site (0,0) = Green!) */
            for (uint32_t x = 0; x < gw; x++) {
                const uint8_t *p = row + (size_t)x * 6u;
                uint32_t v10 = (((uint32_t)p[0] | (((uint32_t)p[1] & 0x0fu) << 8)) >> 2) & 0x3ffu;
                uint8_t g8 = g_lut10to8[v10];
                dst[x] = g8;
                sum += g8;
            }
        } else if (is_mipi10) {
            /* 5 bytes = 4 pixels, x = 4*col -> byte offset 5*col */
            for (uint32_t x = 0; x < gw; x++) {
                const uint8_t *p = row + (size_t)x * 5u;
                uint32_t v10 = ((uint32_t)p[0] << 2) | ((uint32_t)p[4] & 3u);
                uint8_t g8 = g_lut10to8[v10];
                dst[x] = g8;
                sum += g8;
            }
        } else {
            for (uint32_t x = 0; x < gw; x++) {
                uint8_t g8 = row[x * 4u];
                dst[x] = g8;
                sum += g8;
            }
        }
    }

    /* Fast linear contrast stretch on 2%..98% histogram bounds to help quirc on dim or backlit screens */
    uint32_t hist[256] = { 0 };
    uint32_t npix = gw * gh;
    for (uint32_t i = 0; i < npix; i++) hist[gray_out[i]]++;
    uint32_t lo = 0, hi = 255, acc = 0;
    uint32_t t_lo = npix / 50u, t_hi = npix - npix / 50u;
    for (uint32_t i = 0; i < 256; i++) {
        acc += hist[i];
        if (acc >= t_lo) { lo = i; break; }
    }
    acc = 0;
    for (uint32_t i = 0; i < 256; i++) {
        acc += hist[i];
        if (acc >= t_hi) { hi = i; break; }
    }
    if (hi > lo + 24u && (lo > 12u || hi < 240u)) {
        uint32_t span = hi - lo;
        for (uint32_t i = 0; i < npix; i++) {
            uint32_t v = gray_out[i];
            if (v <= lo) gray_out[i] = 0;
            else if (v >= hi) gray_out[i] = 255;
            else gray_out[i] = (uint8_t)(((v - lo) * 255u) / span);
        }
    }

    return npix ? (double)sum / (double)npix : 0.0;
}

/* Try decoding a valid WIFI: QR from an 8-bit grayscale buffer (tries normal + inverted for dark-mode screens!) */
static int scan_gray_for_wifi_qr(struct quirc *q, const uint8_t *gray, uint32_t gw, uint32_t gh,
                                 struct wifi_qr_cfg *out, char *raw_out, size_t raw_cap)
{
    for (int inv = 0; inv < 2; inv++) {
        if (quirc_resize(q, (int)gw, (int)gh) < 0) return -1;
        int qw = 0, qh = 0;
        uint8_t *qbuf = quirc_begin(q, &qw, &qh);
        if (!qbuf) return -1;
        size_t n = (size_t)gw * gh;
        if (!inv) {
            memcpy(qbuf, gray, n);
        } else {
            for (size_t i = 0; i < n; i++) qbuf[i] = (uint8_t)(255u - gray[i]);
        }
        quirc_end(q);

        int count = quirc_count(q);
        for (int i = 0; i < count; i++) {
            struct quirc_code code;
            struct quirc_data data;
            quirc_extract(q, i, &code);
            quirc_decode_error_t err = quirc_decode(&code, &data);
            if (err == QUIRC_ERROR_DATA_ECC) {
                quirc_flip(&code);
                err = quirc_decode(&code, &data);
            }
            if (err != QUIRC_SUCCESS || data.payload_len <= 0) continue;
            char perr[96] = "";
            if (wifi_qr_parse((const char *)data.payload, (size_t)data.payload_len, out, perr, sizeof perr) == 0) {
                if (raw_out && raw_cap) {
                    size_t cp = (size_t)data.payload_len < raw_cap - 1 ? (size_t)data.payload_len : raw_cap - 1;
                    memcpy(raw_out, data.payload, cp);
                    raw_out[cp] = '\0';
                }
                explicit_bzero(&data, sizeof data);
                return 1;
            }
            explicit_bzero(&data, sizeof data);
        }
    }
    return 0;
}

/* ------------------------------------------------------------------ VI OFFLINE Capture Context */
struct vi_ctx {
    int fd_sys, fd_vb, fd_mmz, fd_vi_ctl, fd_vi_dev, fd_vi_pipe;
    struct mis_sensor sensor;
    uint32_t w, h, stride;
};

static uint8_t g_vi_frame[RAW_FRM_SIZE];

static int mmz_remap_cached(int fd_mmz, uint64_t phys, uint32_t size, uint32_t *va_cookie, uint8_t **ptr_out) {
    uint8_t a[RAW_MMB_INFO_SIZE];
    memset(a, 0, sizeof a);
    raw_wr32(a, RAW_MMB_PHYS, (uint32_t)phys);
    raw_wr32(a, RAW_MMB_SIZE, size);
    raw_wr32(a, RAW_MMB_PROT, RAW_MMB_PROT_APP);
    if (hw_ioctl(fd_mmz, RAW_MMB_USER_REMAP_CACHED, a) != 0) return -1;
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

static void vi_teardown(struct vi_ctx *c) {
    mis_sensor_close(&c->sensor);
    if (c->fd_vi_pipe >= 0) {
        (void)hw_ioctl_val(c->fd_vi_pipe, RAW_VI_STOP_PIPE, 0);
        (void)hw_ioctl_val(c->fd_vi_pipe, RAW_VI_DESTROY_PIPE, 0);
        hw_close(c->fd_vi_pipe);
        c->fd_vi_pipe = -1;
    }
    if (c->fd_vi_dev >= 0) {
        (void)hw_ioctl_val(c->fd_vi_dev, RAW_VI_DISABLE_DEV, 0);
        hw_close(c->fd_vi_dev);
        c->fd_vi_dev = -1;
    }
    if (c->fd_vi_ctl >= 0) {
        (void)hw_ioctl_val(c->fd_vi_ctl, RAW_VI_EXIT, 1);
        hw_close(c->fd_vi_ctl);
        c->fd_vi_ctl = -1;
    }
    if (c->fd_mmz >= 0) { hw_close(c->fd_mmz); c->fd_mmz = -1; }
    if (c->fd_sys >= 0) {
        (void)hw_ioctl_val(c->fd_sys, RAW_SYS_EXIT, 0);
        hw_close(c->fd_sys);
        c->fd_sys = -1;
    }
    if (c->fd_vb >= 0) {
        (void)hw_ioctl_val(c->fd_vb, RAW_VB_EXIT, 0);
        hw_close(c->fd_vb);
        c->fd_vb = -1;
    }
}

static int vi_init_offline(struct vi_ctx *c, const char *regs_path) {
    memset(c, 0, sizeof *c);
    c->fd_sys = c->fd_vb = c->fd_mmz = c->fd_vi_ctl = c->fd_vi_dev = c->fd_vi_pipe = -1;
    c->sensor.fd_i2c = -1;
    c->sensor.fd_sys = -1;
    c->w = MIS4001_NATIVE_W;
    c->h = MIS4001_NATIVE_H;
    c->stride = ((c->w * 3u) / 2u + 15u) & ~15u; /* 3456 on MIS4001 2304x1728 */
    uint32_t vb_blk = c->stride * c->h;

    if ((c->fd_vb = hw_open(RAW_DEV_VB, O_RDWR)) < 0) return -1;
    if ((c->fd_sys = hw_open(RAW_DEV_SYS, O_RDWR)) < 0) return -1;
    (void)hw_ioctl_val(c->fd_sys, RAW_SYS_EXIT, 0);
    (void)hw_ioctl_val(c->fd_vb, RAW_VB_EXIT, 0);

    uint8_t vbc[200];
    memset(vbc, 0, sizeof vbc);
    raw_wr32(vbc, 0, 1u);
    raw_wr32(vbc, 4, 4u);
    raw_wr32(vbc, 8, vb_blk);
    raw_wr32(vbc, 12, 3u); /* 3 RAW buffers = ~17 MiB MMZ */
    if (hw_ioctl(c->fd_vb, RAW_VB_SET_CONFIG, vbc) != 0) return -1;

    /* SYS_INIT with VI OFFLINE mode ({0, 1, 0}, zero /dev/isp — verified on real silicon) */
    uint8_t si[104];
    memset(si, 0, sizeof si);
    raw_wr32(si, 0, 0u);
    raw_wr32(si, 4, 1u);
    raw_wr32(si, 8, 0u);
    raw_wr32(si, 96, 1u);
    if (hw_ioctl(c->fd_sys, RAW_SYS_INIT, si) != 0) return -1;

    if ((c->fd_mmz = hw_open(RAW_DEV_MMZ, O_RDWR)) < 0) return -1;
    if ((c->fd_vi_ctl = hw_open(RAW_DEV_VI, O_RDONLY)) < 0) return -1;
    if (hw_ioctl_val(c->fd_vi_ctl, RAW_VI_INIT, 0) != 0) return -1;

    if ((c->fd_vi_dev = hw_open(RAW_DEV_VI, O_RDONLY)) < 0) return -1;
    uint8_t b4[4];
    raw_wr32(b4, 0, 0x00010000u); /* dev 1 */
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_BIND_FD, b4) != 0) return -1;

    uint8_t dcfg[60];
    memset(dcfg, 0, sizeof dcfg);
    raw_wr32(dcfg, 0, 3u);  /* MIPI-CSI */
    raw_wr32(dcfg, 4, 1u);  /* RAW10 */
    raw_wr32(dcfg, 8, 1u);  /* 2 lanes */
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_SET_DEV_CONFIG, dcfg) != 0) return -1;

    raw_wr32(b4, 0, 678u);  /* 678 Mbit/s per lane */
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_SET_MIPI_PHY_CFG, b4) != 0) return -1;
    if (hw_ioctl_val(c->fd_vi_dev, RAW_VI_ENABLE_DEV, 0u) != 0) return -1;

    raw_wr32(b4, 0, 1u);    /* bind dev 1 -> pipe 1 */
    if (hw_ioctl(c->fd_vi_dev, RAW_VI_BIND_DEV_PIPE, b4) != 0) return -1;

    if ((c->fd_vi_pipe = hw_open(RAW_DEV_VI, O_RDONLY)) < 0) return -1;
    raw_wr32(b4, 0, 0x00000100u); /* pipe 1 */
    if (hw_ioctl(c->fd_vi_pipe, RAW_VI_BIND_FD, b4) != 0) return -1;

    uint8_t pcfg[48];
    memset(pcfg, 0, sizeof pcfg);
    raw_wr32(pcfg, 20, c->w);
    raw_wr32(pcfg, 24, c->h);
    raw_wr32(pcfg, 28, RAW_PIX_BAYER);
    raw_wr32(pcfg, 36, RAW_BITW_10);
    raw_wr32(pcfg, 40, 0xffffffffu);
    raw_wr32(pcfg, 44, 0xffffffffu);
    if (hw_ioctl(c->fd_vi_pipe, RAW_VI_CREATE_PIPE, pcfg) != 0) return -1;

    uint8_t dump[8];
    raw_wr32(dump, 0, 1u);  /* dump_en = 1 */
    raw_wr32(dump, 4, 2u);  /* depth = 2 */
    if (hw_ioctl(c->fd_vi_pipe, RAW_VI_SET_PIPE_DUMP_ATTR, dump) != 0) return -1;
    if (hw_ioctl_val(c->fd_vi_pipe, RAW_VI_START_PIPE, 0u) != 0) return -1;

    if (mis_sensor_init(&c->sensor, c->fd_sys, regs_path) != 0) return -1;
    (void)mis_sensor_set_vts(&c->sensor, MIS4001_DEFAULT_VTS);
    (void)mis_sensor_set_exposure_gain(&c->sensor, 800u, 1);
    return 0;
}

/* ------------------------------------------------------------------ Offline Test Helpers */
static int test_pgm_file(const char *pgm_path, const char *write_dir) {
    FILE *f = fopen(pgm_path, "rb");
    if (!f) { perror(pgm_path); return 1; }
    char magic[4] = "";
    int w = 0, h = 0, maxv = 0;
    if (fscanf(f, "%3s", magic) != 1 || strcmp(magic, "P5") != 0) {
        fprintf(stderr, "vf-qrsetup: %s is not a binary P5 PGM\n", pgm_path);
        fclose(f);
        return 1;
    }
    int ch;
    while ((ch = fgetc(f)) != EOF) {
        if (ch == '#') { while ((ch = fgetc(f)) != EOF && ch != '\n') {} continue; }
        if (ch != ' ' && ch != '\t' && ch != '\r' && ch != '\n') { ungetc(ch, f); break; }
    }
    if (fscanf(f, "%d %d %d", &w, &h, &maxv) != 3 || w < 16 || h < 16 || w > 4096 || h > 4096 || maxv != 255) {
        fprintf(stderr, "vf-qrsetup: invalid PGM header (%dx%d max=%d)\n", w, h, maxv);
        fclose(f);
        return 1;
    }
    fgetc(f); /* single whitespace byte after maxval */
    size_t npix = (size_t)w * (size_t)h;
    uint8_t *gray = (uint8_t *)malloc(npix);
    if (!gray || fread(gray, 1, npix, f) != npix) {
        fprintf(stderr, "vf-qrsetup: short PGM read\n");
        free(gray);
        fclose(f);
        return 1;
    }
    fclose(f);

    struct quirc *q = quirc_new();
    struct wifi_qr_cfg cfg;
    int rc = 1;
    if (q && scan_gray_for_wifi_qr(q, gray, (uint32_t)w, (uint32_t)h, &cfg, NULL, 0) == 1) {
        printf("QR OK: ssid=%s sec=%s hidden=%d\n", cfg.ssid, cfg.sec == WIFI_SEC_WPA ? "WPA-PSK" : "OPEN", cfg.hidden);
        rc = 0;
        if (write_dir && write_dir[0]) {
            char wp[280], rp[280], err[128] = "";
            snprintf(wp, sizeof wp, "%s/wpa.conf.try", write_dir);
            snprintf(rp, sizeof rp, "%s/net_request", write_dir);
            if (wifi_qr_write_wpa_try(&cfg, wp, err, sizeof err) != 0 || wifi_qr_request_net_try(rp) != 0) {
                fprintf(stderr, "vf-qrsetup: write failed: %s\n", err);
                rc = 1;
            }
        }
    } else {
        fprintf(stderr, "vf-qrsetup: no valid WIFI: QR found in %s\n", pgm_path);
    }
    if (q) quirc_destroy(q);
    explicit_bzero(&cfg, sizeof cfg);
    free(gray);
    return rc;
}

static int test_raw_file(const char *raw_path) {
    FILE *f = fopen(raw_path, "rb");
    if (!f) { perror(raw_path); return 1; }
    uint8_t hdr[RAW_WIRE_HDR_SIZE];
    if (fread(hdr, 1, sizeof hdr, f) != sizeof hdr || memcmp(hdr, "RAW1", 4) != 0) {
        fprintf(stderr, "vf-qrsetup: %s is not a RAW1 dump\n", raw_path);
        fclose(f);
        return 1;
    }
    uint32_t w = raw_rd32(hdr, 16), h = raw_rd32(hdr, 20), s = raw_rd32(hdr, 24), plen = raw_rd32(hdr, 44);
    uint64_t need = (uint64_t)s * (uint64_t)h;
    if (w < 64 || w > 4096 || h < 64 || h > 4096 || s < w || s > 16384 ||
        plen > 16u * 1024u * 1024u || (uint64_t)plen < need) {
        fprintf(stderr, "vf-qrsetup: invalid RAW1 dims %ux%u stride=%u plen=%u\n", w, h, s, plen);
        fclose(f);
        return 1;
    }
    uint8_t *pl = (uint8_t *)malloc(plen);
    if (!pl || fread(pl, 1, plen, f) != plen) {
        free(pl);
        fclose(f);
        return 1;
    }
    fclose(f);

    uint32_t gw = 0, gh = 0;
    uint8_t *gray = (uint8_t *)malloc((size_t)(w / 4u) * (h / 4u));
    struct quirc *q = quirc_new();
    int rc = 1;
    if (gray && q) {
        double mean = extract_gray_quarter(pl, w, h, s, gray, &gw, &gh);
        struct wifi_qr_cfg cfg;
        memset(&cfg, 0, sizeof cfg);
        if (scan_gray_for_wifi_qr(q, gray, gw, gh, &cfg, NULL, 0) == 1) {
            printf("RAW QR OK: %ux%u->%ux%u mean=%.1f ssid=%s sec=%s\n",
                   w, h, gw, gh, mean, cfg.ssid, cfg.sec == WIFI_SEC_WPA ? "WPA-PSK" : "OPEN");
            rc = 0;
        } else {
            fprintf(stderr, "vf-qrsetup: no valid WIFI: QR in RAW1 (%ux%u mean=%.1f)\n", w, h, mean);
        }
        explicit_bzero(&cfg, sizeof cfg);
    }
    if (q) quirc_destroy(q);
    free(gray);
    free(pl);
    return rc;
}

/* ------------------------------------------------------------------ Live Camera Scan Loop */
static void speak_async(const char *voice_path) {
    const char *bin = "/usr/libexec/cctv/cctv-speak";
    if (access(bin, X_OK) != 0 || access(voice_path, R_OK) != 0) return;
    pid_t p = fork();
    if (p == 0) {
        int nfd = open("/dev/null", O_RDWR);
        if (nfd >= 0) {
            dup2(nfd, STDIN_FILENO);
            dup2(nfd, STDOUT_FILENO);
            dup2(nfd, STDERR_FILENO);
            if (nfd > 2) close(nfd);
        }
        execl(bin, "cctv-speak", voice_path, (char *)NULL);
        _exit(127);
    }
}

static int run_camera_scan(const char *regs_path, int daemon_mode, int timeout_s,
                           const char *wpa_path, const char *wpa_try_path,
                           const char *mode_path, const char *req_path)
{
    struct quirc *q = quirc_new();
    uint8_t *gray = (uint8_t *)malloc((size_t)(MIS4001_NATIVE_W / 4u) * (MIS4001_NATIVE_H / 4u));
    if (!q || !gray) {
        if (q) quirc_destroy(q);
        free(gray);
        return 1;
    }

    uint64_t t_start = now_ms();
    int ret = 0;

    while (!g_stop) {
        if (daemon_mode) {
            if (file_nonempty(wpa_path)) {
                console_msg("[sd] qrsetup: Wi-Fi already configured — exiting");
                break;
            }
            if (!net_mode_is_setup(mode_path)) {
                sleep_ms(500);
                continue;
            }
        }

        char conflict[96] = "";
        long cpid = check_media_conflict(conflict, sizeof conflict);
        if (cpid) {
            fprintf(stderr, "vf-qrsetup: pid %ld (%s) owns media hardware — refusing\n", cpid, conflict);
            ret = 79;
            break;
        }

        struct vi_ctx vc;
        if (vi_init_offline(&vc, regs_path) != 0) {
            vi_teardown(&vc);
            if (!daemon_mode) { ret = 1; break; }
            sleep_ms(3000);
            continue;
        }
        console_msg("[sd] qrsetup: lens QR scanner active (hold WIFI:T:WPA;S:...;P:...;; QR in front of camera)");
        if (daemon_mode) {
            speak_async("/usr/share/cctv/voice/looking_qr.ulaw");
        }

        struct wifi_qr_cfg prev_cfg;
        memset(&prev_cfg, 0, sizeof prev_cfg);
        int prev_valid = 0;
        uint64_t prev_ms = 0;
        uint32_t exp_ae = 800u;
        int gain_ae = 1;
        uint32_t fnum = 0;
        int got_cfg = 0;
        struct wifi_qr_cfg accepted_cfg;
        memset(&accepted_cfg, 0, sizeof accepted_cfg);

        while (!g_stop) {
            if (daemon_mode && (file_nonempty(wpa_path) || !net_mode_is_setup(mode_path))) {
                console_msg("[sd] qrsetup: setup mode ended — releasing camera");
                break;
            }
            if (!daemon_mode && timeout_s > 0 && (now_ms() - t_start) >= (uint64_t)timeout_s * 1000ull) {
                fprintf(stderr, "vf-qrsetup: scan-once timeout (%d s), no WIFI: QR detected\n", timeout_s);
                ret = 1;
                break;
            }

            uint8_t acq[8];
            raw_wr32(acq, 0, 1000u);
            raw_wr32(acq, 4, (uint32_t)(uintptr_t)g_vi_frame);
            if (hw_ioctl(vc.fd_vi_pipe, RAW_VI_ACQUIRE_PIPE_FRAME, acq) != 0) {
                sleep_ms(50);
                continue;
            }
            uint32_t fw = raw_rd32(g_vi_frame, RAW_FRM_W);
            uint32_t fh = raw_rd32(g_vi_frame, RAW_FRM_H);
            uint32_t fs = raw_rd32(g_vi_frame, RAW_FRM_YSTRIDE);
            uint64_t phys = raw_rd64(g_vi_frame, RAW_FRM_YPHYS);
            if (!fw) fw = vc.w;
            if (!fh) fh = vc.h;
            if (!fs) fs = vc.stride;

            uint32_t va_cookie = 0;
            uint8_t *raw_ptr = NULL;
            double mean = 0.0;
            uint32_t gw = 0, gh = 0;
            int found = 0;
            struct wifi_qr_cfg cur_cfg;
            memset(&cur_cfg, 0, sizeof cur_cfg);

            uint64_t map_sz = (uint64_t)fs * (uint64_t)fh;
            if (fw >= 64u && fw <= MIS4001_NATIVE_W && fh >= 64u && fh <= MIS4001_NATIVE_H &&
                fs >= fw && fs <= 16384u && map_sz > 0 && map_sz <= 16ull * 1024ull * 1024ull &&
                mmz_remap_cached(vc.fd_mmz, phys, (uint32_t)map_sz, &va_cookie, &raw_ptr) == 0) {
                mean = extract_gray_quarter(raw_ptr, fw, fh, fs, gray, &gw, &gh);
                mmz_unmap(vc.fd_mmz, va_cookie);
                found = scan_gray_for_wifi_qr(q, gray, gw, gh, &cur_cfg, NULL, 0);
            }
            (void)hw_ioctl(vc.fd_vi_pipe, RAW_VI_RELEASE_PIPE_FRAME, g_vi_frame);

            fnum++;
            if (found == 1) {
                uint64_t now = now_ms();
                int confirmed = (!daemon_mode) ||
                                (prev_valid && (now - prev_ms) < 4000ull &&
                                 strcmp(prev_cfg.ssid, cur_cfg.ssid) == 0 &&
                                 strcmp(prev_cfg.pass, cur_cfg.pass) == 0 &&
                                 prev_cfg.sec == cur_cfg.sec);
                if (confirmed) {
                    accepted_cfg = cur_cfg;
                    explicit_bzero(&cur_cfg, sizeof cur_cfg);
                    got_cfg = 1;
                    break;
                }
                prev_cfg = cur_cfg;
                explicit_bzero(&cur_cfg, sizeof cur_cfg);
                prev_valid = 1;
                prev_ms = now;
            } else {
                explicit_bzero(&cur_cfg, sizeof cur_cfg);
                /* Screen-aware exposure bracketing:
                 * every 3rd frame uses short backlit-screen exposure (120 lines),
                 * otherwise gently regulates room exposure toward mean ~115/255 */
                if (fnum % 3u == 0u) {
                    (void)mis_sensor_set_exposure_gain(&vc.sensor, 120u, 1);
                } else {
                    if (mean > 155.0 && exp_ae > 60u) {
                        exp_ae = (exp_ae * 3u) / 4u;
                        if (gain_ae > 1) gain_ae = (gain_ae * 3) / 4;
                    } else if (mean < 75.0 && mean > 1.0) {
                        if (exp_ae < 2000u) exp_ae = (exp_ae * 4u) / 3u;
                        else if (gain_ae < 48) gain_ae += 8;
                    }
                    if (exp_ae < 40u) exp_ae = 40u;
                    if (exp_ae > 2240u) exp_ae = 2240u;
                    (void)mis_sensor_set_exposure_gain(&vc.sensor, exp_ae, gain_ae);
                }
            }
            sleep_ms(180); /* ~3-4 Hz scan rate: low CPU/heat in setup mode */
        }

        explicit_bzero(&prev_cfg, sizeof prev_cfg);
        /* ALWAYS tear down VI cleanly BEFORE signaling S99network so S99vf/S99camera never collide */
        vi_teardown(&vc);

        if (got_cfg) {
            if (!daemon_mode) {
                printf("SCAN OK: ssid=%s sec=%s hidden=%d\n",
                       accepted_cfg.ssid,
                       accepted_cfg.sec == WIFI_SEC_WPA ? "WPA-PSK" : "OPEN",
                       accepted_cfg.hidden);
                explicit_bzero(&accepted_cfg, sizeof accepted_cfg);
                break;
            }
            char werr[128] = "";
            if (wifi_qr_write_wpa_try(&accepted_cfg, wpa_try_path, werr, sizeof werr) == 0 &&
                wifi_qr_request_net_try(req_path) == 0) {
                console_msg("[sd] qrsetup: scanned Wi-Fi QR for '%s' (%s) — joining Wi-Fi",
                            accepted_cfg.ssid,
                            accepted_cfg.sec == WIFI_SEC_WPA ? "WPA-PSK" : "OPEN");
                explicit_bzero(&accepted_cfg, sizeof accepted_cfg);
                /* Wait for S99network to switch out of setup mode; if auth fails, loop resumes automatically */
                sleep_ms(4000);
            } else {
                explicit_bzero(&accepted_cfg, sizeof accepted_cfg);
                console_msg("[sd] qrsetup: failed to save scanned Wi-Fi (%s)", werr);
                sleep_ms(2000);
            }
        } else if (!daemon_mode) {
            explicit_bzero(&accepted_cfg, sizeof accepted_cfg);
            break;
        }
        explicit_bzero(&accepted_cfg, sizeof accepted_cfg);
    }

    quirc_destroy(q);
    free(gray);
    return ret;
}

static void usage(const char *prog) {
    fprintf(stderr,
            "Usage: %s [options]\n"
            "  --daemon              Run in AP/setup mode until /mnt/persist/cctv/wpa.conf exists\n"
            "  --scan-once           Scan live sensor once (dry-run, does not touch /mnt/persist)\n"
            "  --timeout SEC         Timeout for --scan-once (default 15 s)\n"
            "  --regs PATH           MIS4001 register table (default /usr/share/vf/mis4001_2304x1728_20fps.regs)\n"
            "  --test-pgm FILE       Offline test: decode 8-bit P5 PGM image\n"
            "  --write-wpa DIR       With --test-pgm: write wpa.conf.try + net_request into DIR\n"
            "  --test-raw FILE       Offline test: decode RAW1 dump via green-channel extractor\n",
            prog);
}

int main(int argc, char **argv) {
    int daemon_mode = 0, scan_once = 0, timeout_s = 15;
    const char *regs_path = "/usr/share/vf/mis4001_2304x1728_20fps.regs";
    const char *test_pgm = NULL, *write_dir = NULL, *test_raw = NULL;
    const char *wpa_path = "/mnt/persist/cctv/wpa.conf";
    const char *wpa_try_path = "/mnt/persist/cctv/wpa.conf.try";
    const char *mode_path = "/tmp/net_mode";
    const char *req_path = "/tmp/net_request";

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--daemon")) daemon_mode = 1;
        else if (!strcmp(argv[i], "--scan-once")) scan_once = 1;
        else if (!strcmp(argv[i], "--timeout") && i + 1 < argc) timeout_s = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--regs") && i + 1 < argc) regs_path = argv[++i];
        else if (!strcmp(argv[i], "--test-pgm") && i + 1 < argc) test_pgm = argv[++i];
        else if (!strcmp(argv[i], "--write-wpa") && i + 1 < argc) write_dir = argv[++i];
        else if (!strcmp(argv[i], "--test-raw") && i + 1 < argc) test_raw = argv[++i];
        else if (!strcmp(argv[i], "--wpa") && i + 1 < argc) wpa_path = argv[++i];
        else if (!strcmp(argv[i], "--wpa-try") && i + 1 < argc) wpa_try_path = argv[++i];
        else if (!strcmp(argv[i], "--net-mode") && i + 1 < argc) mode_path = argv[++i];
        else if (!strcmp(argv[i], "--net-req") && i + 1 < argc) req_path = argv[++i];
        else { usage(argv[0]); return 2; }
    }

    build_lut();
    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    signal(SIGPIPE, SIG_IGN);
    signal(SIGCHLD, SIG_IGN);

    if (test_pgm) return test_pgm_file(test_pgm, write_dir);
    if (test_raw) return test_raw_file(test_raw);
    if (!daemon_mode && !scan_once) { usage(argv[0]); return 2; }

    return run_camera_scan(regs_path, daemon_mode, timeout_s, wpa_path, wpa_try_path, mode_path, req_path);
}
