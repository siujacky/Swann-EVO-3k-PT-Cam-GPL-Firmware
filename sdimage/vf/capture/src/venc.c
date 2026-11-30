/* SPDX-License-Identifier: MIT */
/*
 * venc.c - the encoder output, read exactly as the stock app reads it (BRINGUP_SPEC 5.8; app
 * code 0x48b158 .. 0x48b5c0, ISP review in the followups):
 *     poll(channel fd) -> QUERY_STATUS (cur packs) -> GET_BUF_INFO (buffer id check: a changed id
 *     means a new ring: munmap + mmap(2 x size, offset = phys) on the O_RDWR|O_DSYNC fd) ->
 *     GET_STREAM {timeout 1, pack array, capacity = cur packs} -> payload = mirrored ring at
 *     (pack phys + 64 - ring phys) mod size, length pack len - 64 -> RELEASE_STREAM (the
 *     GET_STREAM answer from +8, packs untouched)
 * and written to the VFR1 rings (../include/vf_ring.h): main.h264, view.h264, snap.jpg. Each
 * ring carries the writer generation in its header (+44); a restart makes a new file and marks
 * the old one CLOSED, so readers reconnect without waiting.
 */
#include "vfc.h"

#include <sys/mman.h>

static uint8_t packs[VENC_MAX_PACKS * PK_SIZE];       /* static: its address fits the 32-bit ABI */
_Atomic int g_jpeg_on;

/* failed reads in a row per channel (stream thread only). A lasting encoder error must neither spin
 * the single A7 core (xm_venc.ko venc_poll can report a channel ready at once, every time, with an
 * error code as its mask) nor flood the log: the thread sleeps after every failure and logs the
 * first 5 failures of a run, then every 100th. */
static unsigned err_row[3];
static int venc_err(int ch)
{
    atomic_fetch_add(&G.venc[ch].errors, 1);
    unsigned n = ++err_row[ch];
    return n <= 5 || n % 100 == 0;
}

static int ring_make(struct vf_ring_w *w, const char *name, uint32_t kind, uint32_t stream, uint32_t slots,
                     uint32_t cap, uint32_t maxf, uint32_t width, uint32_t height, uint32_t kbps, uint32_t gop)
{
    char p[128];
    if (vf_ring_path(p, sizeof p, name) != 0)
        return -1;
    struct vf_ring_desc d;
    memset(&d, 0, sizeof d);
    d.width = width;
    d.height = height;
    d.fps_num = 20;
    d.fps_den = 1;
    d.bitrate_kbps = kbps;
    d.gop = gop;
    struct vf_ring_cfg c;
    memset(&c, 0, sizeof c);
    c.name = name;
    c.kind = kind;
    c.stream = stream;
    c.clock_rate = VF_CLOCK_VIDEO;
    c.nslots = slots;
    c.data_cap = cap;
    c.max_frame = maxf;
    c.desc = &d;
    int r = vf_ring_create(w, p, &c);
    if (r != 0) {
        LOGE("ring %s: %s", p, strerror(-r));
        return -1;
    }
    LOGI("ring %s: generation %u, %u slots, %u KiB", p, w->h->gen, slots, cap >> 10);
    return 0;
}

int rings_open(void)
{
    if (vf_mkdirs(VF_SUB_RING, 0755) != 0) {
        LOGE("cannot create %s/%s", vf_rundir(), VF_SUB_RING);
        return -1;
    }
    struct vfc_settings s;
    conf_snapshot(&s);
    uint32_t mw = s.main_native ? 2304u : 2560u, mh = s.main_native ? 1728u : 1920u;
    if (ring_make(&G.ring_main, VF_RING_MAIN, VF_KIND_H264, VF_STREAM_MAIN, VF_RING_MAIN_SLOTS, VF_RING_MAIN_CAP,
                  VF_RING_MAIN_MAXF, mw, mh, (uint32_t)s.main_bitrate, (uint32_t)s.main_gop) ||
        ring_make(&G.ring_view, VF_RING_VIEW, VF_KIND_H264, VF_STREAM_VIEW, VF_RING_VIEW_SLOTS, VF_RING_VIEW_CAP,
                  VF_RING_VIEW_MAXF, 960, 720, (uint32_t)s.view_bitrate, (uint32_t)s.view_gop) ||
        ring_make(&G.ring_snap, VF_RING_SNAP, VF_KIND_JPEG, VF_STREAM_SNAP, VF_RING_SNAP_SLOTS, VF_RING_SNAP_CAP,
                  VF_RING_SNAP_MAXF, 960, 720, 0, 0))
        return -1;
    return 0;
}

void rings_close(void)
{
    pthread_mutex_lock(&G.ring_lock);
    vf_ring_close(&G.ring_main);
    vf_ring_close(&G.ring_view);
    vf_ring_close(&G.ring_snap);
    pthread_mutex_unlock(&G.ring_lock);
}

void rings_heartbeat(void)
{
    pthread_mutex_lock(&G.ring_lock);
    vf_ring_heartbeat(&G.ring_main);
    vf_ring_heartbeat(&G.ring_view);
    vf_ring_heartbeat(&G.ring_snap);
    pthread_mutex_unlock(&G.ring_lock);
}

static int has_start_code(const uint8_t *p, uint32_t n)
{
    return (n >= 4 && !p[0] && !p[1] && !p[2] && p[3] == 1) || (n >= 3 && !p[0] && !p[1] && p[2] == 1);
}

static int remap(struct venc_chn *c, const uint8_t *bi)
{
    if (c->map) {
        hw_munmap(c->map, c->map_len);
        c->map = NULL;
    }
    c->ring_phys = xm_rd64(bi, BI_PHYS);
    c->ring_size = xm_rd32(bi, BI_SIZE);
    c->map_len = (size_t)c->ring_size * 2u;
    if (!c->ring_size || (c->ring_size & 0xfff))
        return -1;
    void *p = hw_mmap(c->map_len, PROT_READ | PROT_WRITE, MAP_SHARED, G.fd_venc_map, c->ring_phys);
    if (p == MAP_FAILED)
        return -1;                                /* read_one logs it (rate-limited) */
    c->map = p;
    atomic_fetch_add(&c->remaps, 1);
    return 0;
}

/* one frame of one channel; 1 = got one, 0 = none ready, -1 = error */
static int read_one(int ch, int *spurious)
{
    struct venc_chn *c = &G.venc[ch];
    uint8_t qs[88], bi[32], gs[GS_ARG_SIZE], rs[RS_ARG_SIZE];
    memset(qs, 0, sizeof qs);
    int r = hw_ioctl(c->fd, VENC_QUERY_STATUS, qs);
    if (r != 0) {
        if (venc_err(ch))
            LOGW("venc %d: QUERY_STATUS: %s (%u in a row)", ch, hw_strerr(r, errno), err_row[ch]);
        return -1;
    }
    uint32_t cur = xm_rd32(qs, QS_CUR_PACKS);
    if (!cur) {
        (*spurious)++;
        return 0;
    }
    memset(bi, 0, sizeof bi);
    if ((r = hw_ioctl(c->fd, VENC_GET_BUF_INFO, bi)) != 0) {
        if (venc_err(ch))
            LOGW("venc %d: GET_BUF_INFO: %s (%u in a row)", ch, hw_strerr(r, errno), err_row[ch]);
        return -1;
    }
    uint32_t id = xm_rd32(bi, BI_ID);
    if (id != c->buf_id || !c->map) {            /* the vendor's generation check (0x48b234) */
        if (xm_rd32(bi, BI_VALID) && remap(c, bi) != 0) {
            if (venc_err(ch))
                LOGE("venc %d: re-map of the stream ring (0x%x at 0x%llx): %s (%u in a row)", ch, c->ring_size,
                     (unsigned long long)c->ring_phys, strerror(errno), err_row[ch]);
            return -1;
        }
        if (c->buf_id)
            LOGI("venc %d: stream buffer id 0x%x -> 0x%x: ring re-mapped", ch, c->buf_id, id);
        c->buf_id = id;
    }
    if (cur > VENC_MAX_PACKS)
        cur = VENC_MAX_PACKS;
    memset(gs, 0, sizeof gs);
    xm_wr32(gs, GS_TIMEOUT, 1);                   /* the vendor's value */
    xm_wr32(gs, GS_PACKS, xm_uptr(packs));
    xm_wr32(gs, GS_NPACKS, cur);
    memset(packs, 0, sizeof packs);
    if ((r = hw_ioctl(c->fd, VENC_GET_STREAM, gs)) != 0) {
        if (venc_err(ch))
            LOGW("venc %d: GET_STREAM: %s (%u in a row)", ch, hw_strerr(r, errno), err_row[ch]);
        return -1;
    }
    uint32_t n = xm_rd32(gs, GS_NPACKS), seq = xm_rd32(gs, GS_SEQ);
    if (n > VENC_MAX_PACKS)
        n = VENC_MAX_PACKS;
    /* size of the access unit */
    uint32_t total = 0;
    int ok = c->map != NULL && n > 0;
    for (uint32_t i = 0; ok && i < n; i++) {
        uint64_t ph = xm_rd64(packs, i * PK_SIZE + PK_PHYS);
        uint32_t len = xm_rd32(packs, i * PK_SIZE + PK_LEN);
        if (len < PK_HDR || len - PK_HDR > c->ring_size || ph < c->ring_phys ||
            ph - c->ring_phys >= 2ull * c->ring_size) {
            ok = 0;
            break;
        }
        uint32_t plen = len - PK_HDR;
        uint64_t off = (ph + PK_HDR - c->ring_phys) % c->ring_size;
        total += plen + (has_start_code(c->map + off, plen) || ch == 2 ? 0 : 4);
    }
    struct vf_ring_w *w = ch == 0 ? &G.ring_main : ch == 1 ? &G.ring_view : &G.ring_snap;
    if (ok && total) {
        pthread_mutex_lock(&G.ring_lock);
        uint8_t *dst = vf_ring_reserve(w, total);
        if (dst) {
            uint32_t o = 0, flags = 0;
            for (uint32_t i = 0; i < n; i++) {
                uint64_t ph = xm_rd64(packs, i * PK_SIZE + PK_PHYS);
                uint32_t plen = xm_rd32(packs, i * PK_SIZE + PK_LEN) - PK_HDR;
                const uint8_t *src = c->map + (ph + PK_HDR - c->ring_phys) % c->ring_size;
                if (ch != 2 && !has_start_code(src, plen)) {
                    static const uint8_t sc[4] = { 0, 0, 0, 1 };
                    memcpy(dst + o, sc, 4);
                    o += 4;
                }
                memcpy(dst + o, src, plen);
                o += plen;
            }
            struct vf_frame f;
            memset(&f, 0, sizeof f);
            uint64_t pts_us = xm_rd64(packs, PK_PTS);
            f.mono_us = vf_mono_us();
            f.pts = pts_us ? pts_us * 9u / 100u : f.mono_us * 9u / 100u;
            f.src_seq = seq;
            if (ch == 2) {
                flags = VF_FF_KEY;
                if (total < 4 || dst[0] != 0xff || dst[1] != 0xd8) {
                    flags = 0;                    /* not a JPEG: dropped below */
                }
            } else {
                uint32_t pos = 0, nl;
                const uint8_t *nal;
                struct vf_ring_desc d;
                int params = 0;
                while (vf_h264_next_nal(dst, total, &pos, &nal, &nl)) {
                    uint8_t t = nal[0] & 0x1f;
                    if (t == 5)
                        flags |= VF_FF_KEY;
                    if (t == 7 || t == 8)
                        params = 1;
                }
                if (params) {
                    flags |= VF_FF_PARAMS;
                    if (vf_ring_get_desc_w(w, &d) == 0 && vf_h264_find_params(dst, total, &d) == 3 &&
                        (d.sps_len != w->h->sps_len || memcmp(d.sps, w->h->sps, d.sps_len) ||
                         d.pps_len != w->h->pps_len || memcmp(d.pps, w->h->pps, d.pps_len))) {
                        vf_ring_set_desc(w, &d);
                        flags |= VF_FF_CONFIG;
                    }
                }
            }
            if (ch == 2 && !(flags & VF_FF_KEY)) {
                vf_ring_abort(w);
                atomic_fetch_add(&c->drops, 1);
            } else {
                f.flags = flags;
                vf_ring_commit(w, o, &f);
                atomic_fetch_add(&c->frames, 1);
                atomic_fetch_add(&c->bytes, o);
                if (flags & VF_FF_KEY)
                    atomic_fetch_add(&c->keyframes, 1);
                if (ch < 2)
                    atomic_store(&G.last_frame_ch[ch], now_ms());
            }
        } else {
            atomic_fetch_add(&c->drops, 1);
        }
        pthread_mutex_unlock(&G.ring_lock);
    } else {
        uint32_t nd = atomic_fetch_add(&c->drops, 1) + 1;
        if (!ok && (nd <= 5 || nd % 100 == 0))
            LOGW("venc %d: frame %u: %u packs do not lie in the stream ring - dropped (%u drops)", ch, seq, n, nd);
    }
    memcpy(rs, gs + 8, sizeof rs);               /* RELEASE = the GET_STREAM answer from +8 */
    if ((r = hw_ioctl(c->fd, VENC_RELEASE_STREAM, rs)) != 0) {
        if (venc_err(ch))
            LOGW("venc %d: RELEASE_STREAM: %s (%u in a row)", ch, hw_strerr(r, errno), err_row[ch]);
        return -1;
    }
    if (err_row[ch] > 5)
        LOGI("venc %d: reading again after %u failed reads", ch, err_row[ch]);
    err_row[ch] = 0;
    *spurious = 0;
    return 1;
}

void *stream_thread(void *arg)
{
    (void)arg;
    hw_role("stream");
    int spurious[3] = { 0, 0, 0 };
    unsigned last_gen = 0;
    struct vfc_settings prev;
    conf_snapshot(&prev);
    last_gen = prev.gen;
    while (!atomic_load(&G.stop)) {
        struct pollfd pf[3];
        int map[3], n = 0;
        for (int ch = 0; ch < 3; ch++) {
            if (ch == 2 && !atomic_load(&g_jpeg_on))
                continue;                         /* a stopped channel may poll as readable */
            pf[n].fd = G.venc[ch].fd;
            pf[n].events = POLLIN;
            pf[n].revents = 0;
            map[n++] = ch;
        }
        int r = hw_poll(pf, (unsigned)n, 200);
        if (r < 0) {
            if (errno != EINTR) {
                LOGW("poll on the encoder: %s", strerror(errno));
                hw_usleep(100000);
            }
            continue;
        }
        for (int i = 0; i < n; i++) {
            short ev = pf[i].revents;
            if (!ev)
                continue;
            int ch = map[i];
            if (!(ev & (POLLIN | POLLERR | POLLHUP))) {   /* POLLNVAL or an event that is not read */
                if (venc_err(ch))
                    LOGW("venc %d: poll events 0x%x (%u in a row)", ch, (unsigned)ev, err_row[ch]);
                hw_usleep(20000);
                continue;
            }
            if (read_one(ch, &spurious[ch]) < 0)
                hw_usleep(err_row[ch] <= 10 ? 5000 : 20000);  /* a failing channel: never spin */
            if (spurious[ch] >= 3) {              /* readable without a frame: never spin */
                hw_usleep(5000);
                spurious[ch] = 0;
            }
        }
        /* live encoder settings (vf_ctl venc.*: VF_KF_LIVE) */
        struct vfc_settings s;
        conf_snapshot(&s);
        if (s.gen != last_gen) {
            last_gen = s.gen;
            if (s.main_bitrate != prev.main_bitrate || s.main_gop != prev.main_gop || s.main_qp_min != prev.main_qp_min ||
                s.main_qp_max != prev.main_qp_max || s.main_iqp_min != prev.main_iqp_min || s.main_iqp_max != prev.main_iqp_max)
                venc_apply_rate(0);
            if (s.view_bitrate != prev.view_bitrate || s.view_gop != prev.view_gop || s.view_qp_min != prev.view_qp_min ||
                s.view_qp_max != prev.view_qp_max || s.view_iqp_min != prev.view_iqp_min || s.view_iqp_max != prev.view_iqp_max)
                venc_apply_rate(1);
            prev = s;
        }
    }
    return NULL;
}
