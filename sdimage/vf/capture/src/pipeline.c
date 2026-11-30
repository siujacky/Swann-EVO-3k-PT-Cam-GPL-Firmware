/* SPDX-License-Identifier: MIT */
/*
 * pipeline.c - the media bring-up and teardown, call for call as the stock app makes them
 * (BRINGUP_SPEC.md section 4: the media thread from the sensor probe to the VUI set-up, and
 * section 9: teardown). Argument images are the recorded ones (vseq_gen.c, vendor data); the
 * only fields changed are listed in ../DEVIATIONS.md (Dn tags in the comments below).
 *
 * Topology (CONFIRMED): sensor -> VI dev 1 -> VI pipe 1 -> ISP pipe 1 -> VPSS group 1;
 * VPSS(1,0) main -> VENC 0 (kernel bind), VPSS(1,1) 960x720 -> VENC 1 (fed by feeder.c with
 * SEND_FRAME, as the vendor's sd_feeder thread), VPSS(1,2) 640x360 (AI channel, configured as the
 * vendor does; not read by vf-capture yet), VENC 2 = MJPEG 960x720 (snapshots, fed by feeder.c).
 */
#include "vfc.h"

#include <fcntl.h>
#include <sys/mman.h>

static int kmsg_fd = -1;

void vfc_kmsg(const char *fmt, ...)
{
#ifndef VFC_MOCK
    if (!G.trace_kmsg)
        return;
    if (kmsg_fd < 0)
        kmsg_fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    if (kmsg_fd < 0)
        return;
    char b[256];
    int n = snprintf(b, sizeof b, "<6>vf-capture: ");
    va_list ap;
    va_start(ap, fmt);
    int m = vsnprintf(b + n, sizeof b - (size_t)n - 2, fmt, ap);
    va_end(ap);
    if (m > 0) {
        size_t len = (size_t)n + (size_t)(m < (int)(sizeof b - (size_t)n - 2) ? m : (int)(sizeof b - (size_t)n - 2));
        b[len++] = '\n';
        if (write(kmsg_fd, b, len) < 0) {}
    }
#else
    (void)fmt;
#endif
}

static void kmsg_close(void)
{
    if (kmsg_fd >= 0) {
        close(kmsg_fd);
        kmsg_fd = -1;
    }
}

static int trace_step(const char *what, unsigned long req, const void *arg, unsigned sz, unsigned long val)
{
    if (atomic_load(&G.up))
        return 0;
    int seq = ++G.io_seq;
    if (G.trace_kmsg) {
        if (arg && sz > 0) {
            const uint8_t *p = arg;
            unsigned k = sz < 16 ? sz : 16;
            char hex[64];
            size_t pos = 0;
            for (unsigned i = 0; i < k && pos + 4 < sizeof hex; i++)
                pos += (size_t)snprintf(hex + pos, sizeof hex - pos, "%02x%s", p[i], (i + 1 < k) ? " " : "");
            vfc_kmsg("#%d %s req=0x%08lx sz=%u [%s]", seq, what, req, sz, hex);
        } else {
            vfc_kmsg("#%d %s req=0x%08lx val=0x%lx", seq, what, req, val);
        }
    }
    if (G.stop_before > 0 && seq == G.stop_before) {
        LOGI("stop-before %d reached before %s (0x%08lx)", G.stop_before, what, req);
        vfc_kmsg("stop-before %d reached before %s", G.stop_before, what);
        return -1;
    }
    return 0;
}

static int xio(int fd, unsigned long req, void *arg, const char *what)
{
    unsigned sz = (unsigned)((req >> 16) & 0x3fff);
    if (trace_step(what, req, arg, sz, 0) != 0)
        return -1;
    int r = hw_ioctl(fd, req, arg);
    if (r != 0) {
        LOGE("%s (0x%08lx): %s", what, req, hw_strerr(r, errno));
        vfc_kmsg("%s (0x%08lx) FAILED: %s", what, req, hw_strerr(r, errno));
        return -1;
    }
    return 0;
}

/* an _IO request with the value argument the stock app passes (xm.h "_IO value arguments") */
static int xiov(int fd, unsigned long req, unsigned long val, const char *what)
{
    if (trace_step(what, req, NULL, 0, val) != 0)
        return -1;
    int r = hw_ioctl_val(fd, req, val);
    if (r != 0) {
        LOGE("%s (0x%08lx): %s", what, req, hw_strerr(r, errno));
        vfc_kmsg("%s (0x%08lx) FAILED: %s", what, req, hw_strerr(r, errno));
        return -1;
    }
    return 0;
}

static int xio0(int fd, unsigned long req, const char *what) { return xiov(fd, req, 0, what); }

static int xopen(const char *path, int flags)
{
    int fd = hw_open(path, flags);
    if (fd < 0)
        LOGE("open %s: %s", path, strerror(errno));
    return fd;
}

int mmz_remap(uint32_t phys, uint32_t size, int cached, uint8_t **va)
{
    uint8_t a[MMB_INFO_SIZE];
    memset(a, 0, sizeof a);
    xm_wr32(a, MMB_PHYS, phys);
    xm_wr32(a, MMB_SIZE, size);
    xm_wr32(a, MMB_PROT, MMB_PROT_APP);
    if (xio(G.fd_mmz, cached ? MMB_USER_REMAP_CACHED : MMB_USER_REMAP, a, "MMB_USER_REMAP") != 0)
        return -1;
    uint32_t v = xm_rd32(a, MMB_VA);
    if (!v) {
        LOGE("MMB_USER_REMAP 0x%08x: no address", phys);
        return -1;
    }
    *va = (uint8_t *)(uintptr_t)v;
    for (unsigned i = 0; i < sizeof G.maps / sizeof G.maps[0]; i++)
        if (!G.maps[i].used) {
            G.maps[i] = (struct mmz_map){ phys, size, *va, 1 };
            break;
        }
    return 0;
}

int mmz_flush(uint32_t phys, const void *va, uint32_t size)
{
    uint8_t a[12];
    xm_wr32(a, 0, phys);
    xm_wr32(a, 4, xm_uptr(va));
    xm_wr32(a, 8, size);
    return xio(G.fd_mmz, MMB_FLUSH_DCACHE_DIRTY, a, "MMB_FLUSH_DCACHE_DIRTY");
}

static void mmz_unmap_all(void)
{
    for (unsigned i = 0; i < sizeof G.maps / sizeof G.maps[0]; i++) {
        if (!G.maps[i].used)
            continue;
        uint8_t a[MMB_INFO_SIZE];
        memset(a, 0, sizeof a);
        xm_wr32(a, MMB_VA, xm_uptr(G.maps[i].va));
        hw_ioctl(G.fd_mmz, MMB_USER_UNMAP, a);          /* D14: the vendor leaves this to exit */
        G.maps[i].used = 0;
    }
}

/* ------------------------------------------------------------------ VENC helpers */
static int venc_map(struct venc_chn *c, const uint8_t *bi)
{
    c->ring_phys = xm_rd64(bi, BI_PHYS);
    c->ring_size = xm_rd32(bi, BI_SIZE);
    c->pt = xm_rd32(bi, BI_PT);
    if (!c->ring_size || (c->ring_size & 0xfff) || (c->ring_phys & 0xfff)) {
        LOGE("venc %d: stream ring 0x%llx size 0x%x is not page aligned", c->ch,
             (unsigned long long)c->ring_phys, c->ring_size);
        return -1;
    }
    /* the vendor's mapping (0x48a224): 2 x the ring at offset = phys on the O_DSYNC fd; the
       kernel maps the same pages twice, so a pack that wraps is contiguous */
    c->map_len = (size_t)c->ring_size * 2u;
    void *p = hw_mmap(c->map_len, PROT_READ | PROT_WRITE, MAP_SHARED, G.fd_venc_map, c->ring_phys);
    if (p == MAP_FAILED) {
        LOGE("venc %d: mmap of the stream ring (0x%zx at 0x%llx): %s", c->ch, c->map_len,
             (unsigned long long)c->ring_phys, strerror(errno));
        c->map = NULL;
        return -1;
    }
    c->map = p;
    return 0;
}

static void owner_rc(int ch, uint8_t *rc, const struct vfc_settings *s)
{
    int qmin = ch == 0 ? s->main_qp_min : s->view_qp_min, qmax = ch == 0 ? s->main_qp_max : s->view_qp_max;
    int imin = ch == 0 ? s->main_iqp_min : s->view_iqp_min, imax = ch == 0 ? s->main_iqp_max : s->view_iqp_max;
    if (qmin > qmax) qmin = qmax;                          /* a floor above the ceiling: the ceiling wins */
    if (imin > imax) imin = imax;
    xm_wr32(rc, RC_MAX_QP, (uint32_t)qmax);                /* D8 */
    xm_wr32(rc, RC_MIN_QP, (uint32_t)qmin);
    xm_wr32(rc, RC_MAX_IQP, (uint32_t)imax);
    xm_wr32(rc, RC_MIN_IQP, (uint32_t)imin);
}

static void owner_attr(int ch, uint8_t *a, const struct vfc_settings *s)
{
    xm_wr32(a, VA_GOP, (uint32_t)(ch == 0 ? s->main_gop : s->view_gop));          /* D6/D7 */
    xm_wr32(a, VA_MAX_BITRATE, (uint32_t)(ch == 0 ? s->main_bitrate : s->view_bitrate));
}

/* GET_CHN_ATTR -> SET_CHN_ATTR (bit rate, GOP) -> GET_RC_PARAM -> SET_RC_PARAM (final QPs):
 * the vendor's second VENC pass (45.2060 .. 45.2071), also used for live changes */
int venc_apply_rate(int ch)
{
    struct venc_chn *c = &G.venc[ch];
    struct vfc_settings s;
    conf_snapshot(&s);
    uint8_t a[104], rc[272];
    memset(a, 0, sizeof a);
    if (xio(c->fd, VENC_GET_CHN_ATTR, a, "VENC_GET_CHN_ATTR") != 0)
        return -1;
    owner_attr(ch, a, &s);
    if (xio(c->fd, VENC_SET_CHN_ATTR, a, "VENC_SET_CHN_ATTR") != 0)
        return -1;
    memset(rc, 0, sizeof rc);
    if (xio(c->fd, VENC_GET_RC_PARAM, rc, "VENC_GET_RC_PARAM") != 0)
        return -1;
    const uint8_t *fin = ch == 0 ? VSEQ_VENC_RC_SET0_FINAL : VSEQ_VENC_RC_SET1_FINAL;
    xm_wr32(rc, RC_CHANGE_POS, xm_rd32(fin, RC_CHANGE_POS));      /* vendor final: 90 */
    xm_wr32(rc, RC_REENC, xm_rd32(fin, RC_REENC));                /* vendor final: 0 */
    owner_rc(ch, rc, &s);
    if (xio(c->fd, VENC_SET_RC_PARAM, rc, "VENC_SET_RC_PARAM") != 0)
        return -1;
    LOGI("venc %d: VBR max %d kbit/s, GOP %d, QP %u..%u, I-QP %u..%u", ch, (int)xm_rd32(a, VA_MAX_BITRATE),
         (int)xm_rd32(a, VA_GOP), xm_rd32(rc, RC_MIN_QP), xm_rd32(rc, RC_MAX_QP), xm_rd32(rc, RC_MIN_IQP),
         xm_rd32(rc, RC_MAX_IQP));
    return 0;
}

/* first VENC pass for one channel (45.2014 .. 45.2060) */
static int venc_create(int ch, const struct vfc_settings *s)
{
    struct venc_chn *c = &G.venc[ch];
    c->ch = ch;
    c->fd = xopen(XM_DEV_VENC, O_RDWR);
    if (c->fd < 0)
        return -1;
    uint8_t v[4];
    xm_wr32(v, 0, (uint32_t)ch);
    if (xio(c->fd, VENC_SET_CHN, v, "VENC_SET_CHN") != 0)
        return -1;
    if (ch == 0) {                                     /* the vendor opens the map fd here */
        G.fd_venc_map = xopen(XM_DEV_VENC, O_RDWR | O_DSYNC);
        if (G.fd_venc_map < 0)
            return -1;
    }
    uint8_t a[104];
    memcpy(a, ch == 0 ? VSEQ_VENC_CREATE0 : ch == 1 ? VSEQ_VENC_CREATE1 : VSEQ_VENC_CREATE2, sizeof a);
    if (ch == 0) {                                     /* D6: owner's main stream */
        xm_wr32(a, VA_MAX_W, G.main_w);
        xm_wr32(a, VA_MAX_H, G.main_h);
        xm_wr32(a, VA_PIC_W, G.main_w);
        xm_wr32(a, VA_PIC_H, G.main_h);
        xm_wr32(a, VA_BUF_SIZE, G.main_w * G.main_h * 3u / 4u);  /* the vendor's w*h*3/4 */
    }
    if (ch < 2)
        owner_attr(ch, a, s);
    c->w = xm_rd32(a, VA_PIC_W);
    c->h = xm_rd32(a, VA_PIC_H);
    if (xio(c->fd, VENC_CREATE_CHN, a, "VENC_CREATE_CHN") != 0)
        return -1;
    c->created = 1;
    uint8_t bi[32];
    memset(bi, 0, sizeof bi);
    if (xio(c->fd, VENC_GET_BUF_INFO, bi, "VENC_GET_BUF_INFO") != 0)
        return -1;
    if (venc_map(c, bi) != 0)
        return -1;
    c->buf_id = 0;     /* not recorded yet: the first stream-loop check re-maps, as the vendor does */
    memset(a, 0, sizeof a);
    if (xio(c->fd, VENC_GET_CHN_ATTR, a, "VENC_GET_CHN_ATTR") != 0)
        return -1;
    uint8_t rc[272];
    memset(rc, 0, sizeof rc);
    if (xio(c->fd, VENC_GET_RC_PARAM, rc, "VENC_GET_RC_PARAM") != 0)
        return -1;
    if (ch < 2) {
        /* the vendor's intermediate values (change_pos 80, re-encode 0, QP 45/40, I 36/28) on
           top of what GET returned; the final ones follow in venc_apply_rate() */
        const uint8_t *first = ch == 0 ? VSEQ_VENC_RC_SET0_FIRST : VSEQ_VENC_RC_SET1_FIRST;
        static const unsigned offs[] = { RC_CHANGE_POS, RC_REENC, RC_MAX_QP, RC_MIN_QP, RC_MAX_IQP, RC_MIN_IQP };
        for (unsigned i = 0; i < sizeof offs / sizeof offs[0]; i++)
            xm_wr32(rc, offs[i], xm_rd32(first, offs[i]));
        if (xio(c->fd, VENC_SET_RC_PARAM, rc, "VENC_SET_RC_PARAM") != 0)
            return -1;
    }
    memcpy(v, VSEQ_VENC_START_RECV, 4);                /* -1: unlimited */
    if (xio(c->fd, VENC_START_RECV, v, "VENC_START_RECV") != 0)
        return -1;
    c->started = 1;
    return 0;
}

static int venc_vui(int ch)
{
    struct venc_chn *c = &G.venc[ch];
    uint8_t v[28];
    memset(v, 0, sizeof v);
    if (xio(c->fd, VENC_GET_H264_VUI, v, "VENC_GET_H264_VUI") != 0)
        return -1;
    memcpy(v + VUI_TIMING, VSEQ_VENC_VUI_SET0 + VUI_TIMING, 12);   /* timing info 1, 1000/40000 */
    return xio(c->fd, VENC_SET_H264_VUI, v, "VENC_SET_H264_VUI");
}

/* ------------------------------------------------------------------ the ISP pipe's life (D18)
 * xm_isp.ko marks the pipe busy (ctx+0x830) from a WAIT_FRAME_START that returned 0 until the next one
 * is called. close(/dev/sys) - the only way to the module exits that close the ISP and VI pipes - waits
 * for that mark to go (500 x msleep(1)), else gives up (0x80010013, "osal_release - release failed!") and
 * leaves the pipes open: the next ISP_OPEN_PIPE then answers 0x80010010 until a reboot. The stock app
 * is inside WAIT when it ends, so its mark is 0; vf-capture's ISP thread is joined after a WAIT that
 * returned 0. So: WAIT here until one does not return 0 (no frame starts any more after VI_EXIT: at most
 * one is pending, then the 75 ms timeout). */
static void isp_wait_idle(void)
{
    for (int i = 0; i < 4; i++)
        if (hw_ioctl_val(G.fd_isp, ISP_WAIT_FRAME_START, ISP_WAIT_FRAME_START_ARG) != 0)
            return;
    LOGW("ISP: frames still start after VI_EXIT: the kernel may keep the ISP pipe open");
}

/* an earlier process left the pipe open: close it once and try again. The sensor was reset just before
 * (P07), so no frame of the old pipeline can start meanwhile. After a process that died outside WAIT
 * (SIGKILL, a crash) xm_vi.ko keeps its pipe as well (it is freed by its owner only, vi_sys_exit /
 * VI_EXIT): then VI_CREATE_PIPE answers the same 0x80010010 and only a reboot helps. */
static int isp_open_pipe(uint8_t *op)
{
    int r = hw_ioctl(G.fd_isp, ISP_OPEN_PIPE, op);
    if ((uint32_t)r == ISP_PIPE_EXISTS) {
        LOGW("ISP_OPEN_PIPE: 0x%08x, an earlier process left the ISP pipe open: ISP_CLOSE_PIPE, then again", (unsigned)r);
        if (xio0(G.fd_isp, ISP_CLOSE_PIPE, "ISP_CLOSE_PIPE") != 0)
            return -1;
        return xio(G.fd_isp, ISP_OPEN_PIPE, op, "ISP_OPEN_PIPE");
    }
    if (r != 0)
        LOGE("ISP_OPEN_PIPE (0x%08x): %s", ISP_OPEN_PIPE, hw_strerr(r, errno));
    return r != 0 ? -1 : 0;
}

/* ------------------------------------------------------------------ bring-up */
static int vb_query(const uint8_t *img, uint32_t w, uint32_t h, uint32_t *size)
{
    uint8_t a[64];
    memcpy(a, img, sizeof a);
    if (w) {                                           /* D2 */
        xm_wr32(a, VB_GBC_W, w);
        xm_wr32(a, VB_GBC_H, h);
    }
    if (xio(G.fd_vb, VB_GET_BUFFER_CONFIG, a, "VB_GET_BUFFER_CONFIG") != 0)
        return -1;
    *size = xm_rd32(a, VB_GBC_TOTAL);
    if (*size < xm_rd32(a, VB_GBC_W) * xm_rd32(a, VB_GBC_H)) {
        LOGE("VB_GET_BUFFER_CONFIG %ux%u: size %u", xm_rd32(a, VB_GBC_W), xm_rd32(a, VB_GBC_H), *size);
        return -1;
    }
    return 0;
}

int pipeline_up(void)
{
    struct vfc_settings s;
    conf_snapshot(&s);
    G.main_w = s.main_native ? 2304u : 2560u;
    G.main_h = s.main_native ? 1728u : 1920u;
    hw_role("media");

    /* P04: MIS4001 probe (D1: the GC3003 probe at 0x3f is skipped) */
    int needs_clock = 0, r = sensor_probe(&needs_clock);
    if (r != 0 && needs_clock && !G.no_sensor_probe_retry) {
        /* the stock app relies on S97media's enable_sensor at boot; when the sensor does not
           answer, clock and reset it first (BRINGUP_SPEC 0.3) and probe again */
        LOGW("sensor not answering: clock + reset first, then probe again");
        G.fd_sys = xopen(XM_DEV_SYS, O_RDWR);
        if (G.fd_sys < 0)
            return VF_EXIT_HW;
        r = sensor_clock_reset();
        hw_close(G.fd_sys);
        G.fd_sys = -1;
        if (r == 0)
            r = sensor_probe(&needs_clock);
    }
    if (r != 0)
        return VF_EXIT_HW;

    /* P05: VB sizes, SYS_EXIT + VB_EXIT (stale state of an earlier run), VB config, SYS_INIT */
    if ((G.fd_vb = xopen(XM_DEV_VB, O_RDWR)) < 0)
        return VF_EXIT_HW;
    if (vb_query(VSEQ_VB_GBC_MAIN, s.main_native ? G.main_w : 0, G.main_h, &G.vb_size[0]) ||
        vb_query(VSEQ_VB_GBC_VIEW, 0, 0, &G.vb_size[1]) || vb_query(VSEQ_VB_GBC_AI, 0, 0, &G.vb_size[2]))
        return VF_EXIT_HW;
    if ((G.fd_sys = xopen(XM_DEV_SYS, O_RDWR)) < 0)
        return VF_EXIT_HW;
    if (xio0(G.fd_sys, SYS_EXIT, "SYS_EXIT") != 0)
        return VF_EXIT_HW;
    hw_close(G.fd_sys);
    G.fd_sys = -1;
    if (xio0(G.fd_vb, VB_EXIT, "VB_EXIT") != 0)
        return VF_EXIT_HW;
    hw_close(G.fd_vb);
    if ((G.fd_vb = xopen(XM_DEV_VB, O_RDWR)) < 0)
        return VF_EXIT_HW;
    uint8_t vbc[200];
    memcpy(vbc, VSEQ_VB_SET_CONFIG, sizeof vbc);
    xm_wr32(vbc, VB_POOL0_SIZE, G.vb_size[0]);         /* D3 */
    if (xio(G.fd_vb, VB_SET_CONFIG, vbc, "VB_SET_CONFIG") != 0)
        return VF_EXIT_HW;
    G.vb_configured = 1;
    LOGI("VB pools: %u x3, %u x5, %u x5", G.vb_size[0], G.vb_size[1], G.vb_size[2]);
    if ((G.fd_sys = xopen(XM_DEV_SYS, O_RDWR)) < 0)
        return VF_EXIT_HW;
    uint8_t si[104];
    memcpy(si, VSEQ_SYS_INIT, sizeof si);
    if (xio(G.fd_sys, SYS_INIT, si, "SYS_INIT") != 0)
        return VF_EXIT_HW;
    G.sys_inited = 1;

    /* P06: MMZ, MPP log buffer, VI_INIT, VPSS_INIT, link config */
    if ((G.fd_mmz = xopen(XM_DEV_MMZ, O_RDWR)) < 0 || (G.fd_log = xopen(XM_DEV_LOG, O_RDWR)) < 0)
        return VF_EXIT_HW;
    uint8_t lb[16];
    memset(lb, 0, sizeof lb);
    uint8_t *logva = NULL;
    if (xio(G.fd_log, LOGMPP_GET_BUF_INFO, lb, "LOGMPP_GET_BUF_INFO") != 0 ||
        mmz_remap((uint32_t)xm_rd64(lb, 0), xm_rd32(lb, 8), 0, &logva) != 0)
        return VF_EXIT_HW;
    if ((G.fd_vi = xopen(XM_DEV_VI, O_RDONLY)) < 0 || xio0(G.fd_vi, VI_INIT, "VI_INIT") != 0)
        return VF_EXIT_HW;
    G.vi_inited = 1;
    if ((G.fd_vpss = xopen(XM_DEV_VPSS, O_RDONLY)) < 0 || xio0(G.fd_vpss, VPSS_INIT, "VPSS_INIT") != 0)
        return VF_EXIT_HW;
    G.vpss_inited = 1;
    if ((G.fd_venc0 = xopen(XM_DEV_VENC, O_RDWR)) < 0)     /* the vendor's unused fd 18 */
        return VF_EXIT_HW;
    uint8_t w4[4];
    memcpy(w4, VSEQ_SYS_YUV2RGB_LINK, 4);
    if (xio(G.fd_sys, SYS_SET_YUV2RGB_LINK, w4, "SYS_SET_YUV2RGB_LINK_CFG") != 0)
        return VF_EXIT_HW;
    memcpy(w4, VSEQ_SYS_OSD_LINK, 4);
    if (xio(G.fd_sys, SYS_SET_OSD_LINK, w4, "SYS_SET_OSD_LINK_CFG") != 0)
        return VF_EXIT_HW;

    /* P07: sensor clock + reset (sdimage/enable_sensor's sequence), the sensor's I2C fd */
    if (sensor_clock_reset() != 0)
        return VF_EXIT_HW;
    if ((G.fd_i2c = xopen(XM_DEV_I2C, O_RDWR)) < 0)
        return VF_EXIT_HW;
    if (hw_ioctl_val(G.fd_i2c, I2C_SLAVE_FORCE_REQ, MIS_ADDR7) < 0) {
        LOGE("I2C_SLAVE_FORCE 0x30: %s", strerror(errno));
        return VF_EXIT_HW;
    }

    /* P08: ISP pipe 1, its buffers, the first BE/FE image, proc lock */
    if ((G.fd_isp = xopen(XM_DEV_ISP, O_RDONLY)) < 0)
        return VF_EXIT_HW;
    memcpy(w4, VSEQ_ISP_BIND, 4);
    uint8_t op[180], pa[12];
    memcpy(op, VSEQ_ISP_OPEN_PIPE, sizeof op);
    memcpy(pa, VSEQ_ISP_PIPE_ATTR, sizeof pa);
    if (xio(G.fd_isp, ISP_BIND_FD, w4, "ISP_BIND_FD") != 0 || isp_open_pipe(op) != 0)
        return VF_EXIT_HW;
    G.isp_open = 1;
    if (xio(G.fd_isp, ISP_SET_PIPE_ATTR, pa, "ISP_SET_PIPE_ATTR") != 0)
        return VF_EXIT_HW;
    uint8_t b32[32];
    memset(b32, 0, sizeof b32);
    if (xio(G.fd_isp, ISP_GET_STAT_BUFF_INFO, b32, "ISP_GET_STAT_BUFF_INFO") != 0)
        return VF_EXIT_HW;
    G.st_phys = xm_rd64(b32, 0);
    G.st_size = xm_rd32(b32, 8);
    G.st_n = xm_rd32(b32, 12);
    G.fst_phys = xm_rd64(b32, 16);
    uint32_t fst_size = xm_rd32(b32, 24);
    if (G.st_size < ST_SIZE || G.st_n < 1 || G.st_n > 4) {
        LOGE("ISP statistics buffers %u x %u: unexpected", G.st_size, G.st_n);
        return VF_EXIT_HW;
    }
    if (mmz_remap((uint32_t)G.fst_phys, fst_size, 1, &G.fst_va) != 0 ||
        mmz_remap((uint32_t)G.st_phys, G.st_size * G.st_n, 1, &G.st_va) != 0)
        return VF_EXIT_HW;
    uint8_t b16[16];
    memset(b16, 0, sizeof b16);
    if (xio(G.fd_isp, ISP_GET_PROC_BUFF_INFO, b16, "ISP_GET_PROC_BUFF_INFO") != 0)
        return VF_EXIT_HW;
    G.proc_phys = xm_rd64(b16, 0);
    G.proc_size = xm_rd32(b16, 8);
    if (mmz_remap((uint32_t)G.proc_phys, G.proc_size, 1, &G.proc_va) != 0)
        return VF_EXIT_HW;
    memset(b32, 0, sizeof b32);
    if (xio(G.fd_isp, ISP_GET_ALG_BUFF_INFO, b32, "ISP_GET_ALG_BUFF_INFO") != 0)
        return VF_EXIT_HW;
    G.be_phys = xm_rd64(b32, 0);
    G.be_slot = xm_rd32(b32, 8);
    G.be_slots = xm_rd32(b32, 12);
    G.fe_phys = xm_rd64(b32, 16);
    G.fe_size = xm_rd32(b32, 24);
    if (G.be_slot != BE_SLOT_SIZE || G.be_slots < 1 || G.be_slots > 8 || !G.fe_size || G.fe_size > 0x1000) {
        LOGE("ISP algorithm buffers %u x %u, FE %u: unexpected", G.be_slot, G.be_slots, G.fe_size);
        return VF_EXIT_HW;
    }
    if (mmz_remap((uint32_t)G.fe_phys, G.fe_size, 1, &G.fe_va) != 0 ||
        mmz_remap((uint32_t)G.be_phys, G.be_slot * G.be_slots, 1, &G.be_va) != 0)
        return VF_EXIT_HW;
    LOGI("ISP buffers: BE 0x%08x (%u x 0x%x), FE 0x%08x (0x%x), statistics 0x%08x (%u x 0x%x)", (uint32_t)G.be_phys,
         G.be_slots, G.be_slot, (uint32_t)G.fe_phys, G.fe_size, (uint32_t)G.st_phys, G.st_n, G.st_size);
    if (isp_prepare() != 0 || isp_initial_buffers() != 0)
        return VF_EXIT_HW;

    /* P09: VI dev 1 (MIPI 2 lanes RAW10 678 Mbit/s), pipe 1, chn 0 */
    uint8_t dc[60], pc[48], cc[44];
    if ((G.fd_vi_dev = xopen(XM_DEV_VI, O_RDONLY)) < 0)
        return VF_EXIT_HW;
    memcpy(w4, VSEQ_VI_BIND_DEV, 4);
    memcpy(dc, VSEQ_VI_DEV_CONFIG, sizeof dc);
    if (xio(G.fd_vi_dev, VI_BIND_FD, w4, "VI_BIND_FD dev") || xio(G.fd_vi_dev, VI_SET_DEV_CONFIG, dc, "VI_SET_DEV_CONFIG"))
        return VF_EXIT_HW;
    memcpy(w4, VSEQ_VI_MIPI, 4);
    if (xio(G.fd_vi_dev, VI_SET_MIPI_PHY_CFG, w4, "VI_SET_MIPI_PHY_CFG") || xio0(G.fd_vi_dev, VI_ENABLE_DEV, "VI_ENABLE_DEV"))
        return VF_EXIT_HW;
    G.vi_dev_on = 1;
    memcpy(w4, VSEQ_VI_DEV_PIPE, 4);
    if (xio(G.fd_vi_dev, VI_BIND_DEV_PIPE, w4, "VI_BIND_DEV_PIPE"))
        return VF_EXIT_HW;
    if ((G.fd_vi_pipe = xopen(XM_DEV_VI, O_RDONLY)) < 0)
        return VF_EXIT_HW;
    memcpy(w4, VSEQ_VI_BIND_PIPE, 4);
    memcpy(pc, VSEQ_VI_CREATE_PIPE, sizeof pc);
    if (xio(G.fd_vi_pipe, VI_BIND_FD, w4, "VI_BIND_FD pipe") || xio(G.fd_vi_pipe, VI_CREATE_PIPE, pc, "VI_CREATE_PIPE") ||
        xio0(G.fd_vi_pipe, VI_START_PIPE, "VI_START_PIPE"))
        return VF_EXIT_HW;
    G.vi_pipe_on = 1;
    if ((G.fd_vi_chn = xopen(XM_DEV_VI, O_RDONLY)) < 0)
        return VF_EXIT_HW;
    memcpy(w4, VSEQ_VI_BIND_CHN, 4);
    memcpy(cc, VSEQ_VI_CHN_CONFIG, sizeof cc);
    if (xio(G.fd_vi_chn, VI_BIND_FD, w4, "VI_BIND_FD chn") || xio(G.fd_vi_chn, VI_SET_CHN_CONFIG, cc, "VI_SET_CHN_CONFIG"))
        return VF_EXIT_HW;
    memset(pc, 0, sizeof pc);
    if (xio(G.fd_vi_chn, VI_GET_PIPE_CONFIG, pc, "VI_GET_PIPE_CONFIG") ||
        xiov(G.fd_vi_chn, VI_ENABLE_CHN, VI_ENABLE_CHN_ARG, "VI_ENABLE_CHN"))
        return VF_EXIT_HW;
    G.vi_chn_on = 1;
    uint8_t mc[12];
    xm_wr32(mc, 0, SYS_MOD_CLK_GET_ID);
    xm_wr32(mc, 4, SYS_MOD_OP_CLK_GET);
    xm_wr32(mc, 8, 0);
    if (xio(G.fd_sys, SYS_MOD_CTRL, mc, "SYS_MOD_CTRL clock get"))
        return VF_EXIT_HW;
    if (xm_rd32(mc, 8) != 24000000u)
        LOGW("sensor clock reads %u Hz (expected 24000000)", xm_rd32(mc, 8));

    /* the ISP thread starts now (vendor: its first WAIT_FRAME_START at 45.1226, during the init) */
    if (pthread_create(&G.th_isp, NULL, isp_thread, NULL) != 0) {
        LOGE("ISP thread: %s", strerror(errno));
        return VF_EXIT_ERROR;
    }
    G.th_isp_on = 1;

    /* P10: sensor register table, AE seed, mirror/flip */
    if (sensor_init() != 0)
        return VF_EXIT_HW;

    /* P11: VPSS group 1 + 3 channels */
    uint8_t vp[88], oc[52];
    if ((G.fd_vpss_grp = xopen(XM_DEV_VPSS, O_RDONLY)) < 0)
        return VF_EXIT_HW;
    memcpy(w4, VSEQ_VPSS_BIND_GRP, 4);
    memcpy(vp, VSEQ_VPSS_CREATE_PIPE, sizeof vp);
    if (xio(G.fd_vpss_grp, VPSS_BIND_FD, w4, "VPSS_BIND_FD grp") || xio(G.fd_vpss_grp, VPSS_CREATE_PIPE, vp, "VPSS_CREATE_PIPE"))
        return VF_EXIT_HW;
    G.vpss_grp_made = 1;
    static const uint8_t *const binds[3] = { VSEQ_VPSS_BIND_CHN0, VSEQ_VPSS_BIND_CHN1, VSEQ_VPSS_BIND_CHN2 };
    static const uint8_t *const ochn[3] = { VSEQ_VPSS_OCHN0, VSEQ_VPSS_OCHN1, VSEQ_VPSS_OCHN2 };
    for (int i = 0; i < 3; i++) {
        if ((G.fd_vpss_chn[i] = xopen(XM_DEV_VPSS, O_RDONLY)) < 0)
            return VF_EXIT_HW;
        memcpy(w4, binds[i], 4);
        memcpy(oc, ochn[i], sizeof oc);
        if (i == 0) {                                  /* D5 */
            xm_wr32(oc, VPSS_OCHN_W, G.main_w);
            xm_wr32(oc, VPSS_OCHN_H, G.main_h);
        }
        if (xio(G.fd_vpss_chn[i], VPSS_BIND_FD, w4, "VPSS_BIND_FD chn") ||
            xio(G.fd_vpss_chn[i], VPSS_SET_OCHN_CFG, oc, "VPSS_SET_OCHN_CFG"))
            return VF_EXIT_HW;
    }
    for (int i = 0; i < 3; i++)
        if (xio0(G.fd_vpss_chn[i], VPSS_ENABLE_OCHN, "VPSS_ENABLE_OCHN"))
            return VF_EXIT_HW;
    if (xio0(G.fd_vpss_grp, VPSS_START_PIPE, "VPSS_START_PIPE"))
        return VF_EXIT_HW;
    G.vpss_started = 1;

    /* P12: VENC 0 main H.264, 1 view H.264, 2 MJPEG; final rates; bind; VUI */
    for (int ch = 0; ch < 3; ch++)
        if (venc_create(ch, &s) != 0)
            return VF_EXIT_HW;
    if (venc_apply_rate(0) != 0 || venc_apply_rate(1) != 0)
        return VF_EXIT_HW;
    if (xiov(G.venc[2].fd, VENC_STOP_RECV, VENC_STOP_RECV_ARG, "VENC_STOP_RECV jpeg"))
        return VF_EXIT_HW;
    G.venc[2].started = 0;
    uint8_t bd[24];
    memcpy(bd, VSEQ_SYS_BIND, sizeof bd);
    if (xio(G.fd_sys, SYS_BIND, bd, "SYS_BIND VPSS(1,0)->VENC(0)"))
        return VF_EXIT_HW;
    G.bound = 1;
    if (venc_vui(0) != 0 || venc_vui(1) != 0)
        return VF_EXIT_HW;
    LOGI("pipeline up: main %ux%u, view 960x720, AI 640x360, MJPEG 960x720, 20 fps", G.main_w, G.main_h);
    vfc_kmsg("pipeline up ok (%d bring-up ioctls)", G.io_seq);
    kmsg_close();
    return 0;
}

/* ------------------------------------------------------------------ teardown
 * the vendor's order (BRINGUP_SPEC 9): VENC fds, VPSS_EXIT, VI_EXIT, SYS_EXIT, VB_EXIT; every
 * step only when vf-capture did the matching set-up in this run */
void pipeline_down(void)
{
    for (int ch = 0; ch < 3; ch++) {
        struct venc_chn *c = &G.venc[ch];
        if (c->map) {
            hw_munmap(c->map, c->map_len);
            c->map = NULL;
        }
    }
    for (int ch = 0; ch < 3; ch++) {                   /* venc_close destroys the fd's channel */
        if (G.venc[ch].fd >= 0)
            hw_close(G.venc[ch].fd);
        G.venc[ch].fd = -1;
    }
    if (G.fd_venc_map >= 0)
        hw_close(G.fd_venc_map);
    if (G.fd_venc0 >= 0)
        hw_close(G.fd_venc0);
    G.fd_venc_map = G.fd_venc0 = -1;
    if (G.vpss_inited && G.fd_vpss >= 0) {
        int r = hw_ioctl_val(G.fd_vpss, VPSS_EXIT, VPSS_EXIT_ARG);
        if (r)
            LOGW("VPSS_EXIT: %s", hw_strerr(r, errno));
    }
    for (int i = 0; i < 3; i++)
        if (G.fd_vpss_chn[i] >= 0)
            hw_close(G.fd_vpss_chn[i]);
    if (G.fd_vpss_grp >= 0)
        hw_close(G.fd_vpss_grp);
    if (G.fd_vpss >= 0)
        hw_close(G.fd_vpss);
    G.fd_vpss_chn[0] = G.fd_vpss_chn[1] = G.fd_vpss_chn[2] = G.fd_vpss_grp = G.fd_vpss = -1;
    if (G.vi_inited && G.fd_vi >= 0) {
        int r = hw_ioctl_val(G.fd_vi, VI_EXIT, VI_EXIT_ARG);
        if (r)
            LOGW("VI_EXIT: %s", hw_strerr(r, errno));
    }
    if (G.isp_open && G.fd_isp >= 0)
        isp_wait_idle();                               /* before close(/dev/sys) below */
    if (G.fd_vi_dev >= 0) hw_close(G.fd_vi_dev);
    if (G.fd_vi_pipe >= 0) hw_close(G.fd_vi_pipe);
    if (G.fd_vi_chn >= 0) hw_close(G.fd_vi_chn);
    if (G.fd_vi >= 0) hw_close(G.fd_vi);
    G.fd_vi_dev = G.fd_vi_pipe = G.fd_vi_chn = G.fd_vi = -1;
    if (G.fd_mmz >= 0)
        mmz_unmap_all();
    if (G.fd_log >= 0) hw_close(G.fd_log);
    if (G.fd_mmz >= 0) hw_close(G.fd_mmz);
    G.fd_log = G.fd_mmz = -1;
    if (G.fd_sys >= 0) {
        if (G.sys_inited) {
            int r = hw_ioctl_val(G.fd_sys, SYS_EXIT, 0);
            if (r)
                LOGW("SYS_EXIT: %s", hw_strerr(r, errno));
        }
        hw_close(G.fd_sys);
        G.fd_sys = -1;
    }
    if (G.fd_vb >= 0) {
        if (G.vb_configured) {
            int r = hw_ioctl_val(G.fd_vb, VB_EXIT, 0);
            if (r)
                LOGW("VB_EXIT: %s", hw_strerr(r, errno));
        }
        hw_close(G.fd_vb);
        G.fd_vb = -1;
    }
    if (G.fd_isp >= 0) hw_close(G.fd_isp);   /* the vendor leaves these two to its process exit */
    if (G.fd_i2c >= 0) hw_close(G.fd_i2c);
    G.fd_isp = G.fd_i2c = -1;
    G.vb_configured = G.sys_inited = G.vi_inited = G.vpss_inited = G.isp_open = 0;
    kmsg_close();
    LOGI("pipeline down");
}
