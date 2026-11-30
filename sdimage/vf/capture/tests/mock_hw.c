/* SPDX-License-Identifier: MIT */
/*
 * mock_hw.c - a kernel model that replaces hw_sys.c in vf-capture's test builds.
 *
 *  1. Sequence check: every device call of the "media" thread (the bring-up and, later, the
 *     teardown) is compared with tests/rec_run2.c, the xmtrace recording of the stock app (run2),
 *     byte for byte outside the per-run bytes (masks) and the documented deviations
 *     (../DEVIATIONS.md; the patch table below). The recorded kernel replies are handed back.
 *     The sensor writes are compared with run2's I2C writes one by one.
 *  2. Behaviour model for everything after the bring-up: frame starts at 20 fps once the sensor
 *     streams, statistics (a scene whose brightness follows the exposure the sensor model was
 *     given, through the BE sync records or I2C), BE/FE slots, VPSS frames, VENC 0 fed by the
 *     bind, VENC 1/2 by SEND_FRAME, encoded access units (real H.264 from a file) placed in a
 *     MIRRORED stream ring with the 64-byte pack headers, wrapping around its end, pack
 *     descriptors in the 136-byte layout, buffer ids, motor.ko, /dev/mem register reads.
 *     The ISP part as xm_isp.ko does it (disassembly): a frame start takes the newest PUT slot
 *     (drv_isp_alg_req_be_args), pushes its sync block into a queue (drv_isp_sync_route), writes the
 *     sensor records of the block before it (drv_isp_sync_config_sensor: delay max 3 - 2) and applies
 *     the ISP gain of the one before that; a slot replaced before a frame start took it hands its
 *     update flags on (hal_isp_alg_inherit_be_sync_cfg). The statistics of a frame are read after the
 *     next frame start, and there are none (all zero) until a slot was taken
 *     (drv_isp_stat_fmt_be_statistics needs the attribute drv_isp_alg_get_be_args queues).
 *  3. Echo checks: PUT_ALG/PUT_STAT = the GET answer, RELEASE_STREAM = GET_STREAM from +8,
 *     VPSS RELEASE and SEND_FRAME +48 = the acquired frame, SEND_FRAME +4..+47 zero.
 *  4. At exit: a report (VFC_MOCK_REPORT, default stderr) with "RESULT PASS" or the failures,
 *     leaked fds and mappings, frame counters and the motor commands.
 *     The ISP pipe's life (DEVIATIONS.md D18): WAIT_FRAME_START clears the pipe's busy mark (ctx+0x830)
 *     on entry and sets it when it returns 0 - also for the frame start still pending after VI_EXIT;
 *     close(/dev/sys) with the mark set gives up (0x80010013) and leaves the pipe open, which fails the
 *     run; ISP_OPEN_PIPE on an open pipe answers 0x80010010.
 *     VFC_MOCK_KSTATE=<file> keeps that state across processes, as the kernel does.
 *
 *  5. _IO value arguments: every value-argument request (bring-up, ISP thread, feeder, teardown)
 *     against the value the stock app passed in the recordings (bring-up: rec_call.b of the
 *     reference; the others: io_values[] below, from run1/run2 decoded.json).
 *  6. MJPEG channel 2 at run time (DEVIATIONS.md D15): with VFC_MOCK_SNAP=0 (snapshots off, the
 *     default jpeg.fps=0) any feeder / stream-thread call on channel 2 after the bring-up fails the
 *     run; with VFC_MOCK_SNAP=1 the channel must have been started, fed and drained (produced =
 *     handed out = released, SEND_FRAME only while it receives).
 *  7. BE slots (every mode): the sync block, the ISP digital gain in Q12 (4 equal words >= 4096 at
 *     0x20ac, 0x38c/0x390 = g<<16|g), update flags only on records whose data changed since the
 *     previous slot (none in the bring-up slot). isp.be=vendor in addition: every slot equals the
 *     vendor base of one state (be_{day,night}_mis4001_2304x1728.bin of VFC_MOCK_BE_DATA) outside the
 *     fields vf-capture owns per frame (frame counters, sync block, ISP gain, AE copies, WB, gamma
 *     enable), that state follows the IR the model was given, the frame counters count +1 per slot
 *     (0x2120 = 0x1858 + 1 = FE+0x08 + 1), the FE slot is the recorded FE image with the frame number,
 *     the gamma LUT is the base's, and the first DAY slot after a night has the WB words of the last
 *     DAY slot before it. Every mode: the AE copies match the records (the kernel reads them).
 *
 * Environment: VFC_MOCK_BE (none|zero|regs|vendor, as passed with -b), VFC_MOCK_BE_DATA (directory
 * of the vendor base images), VFC_MOCK_SCENE (luma at the longest exposure, 2245 lines x 63x,
 * default 4 = the recordings' dark room), VFC_MOCK_H264_MAIN, VFC_MOCK_H264_VIEW,
 * VFC_MOCK_JPEG, VFC_MOCK_REPORT, VFC_MOCK_NOSC (1: view packs without start codes),
 * VFC_MOCK_IDCHANGE (seconds: change the main ring's buffer id once, forcing a re-map),
 * VFC_MOCK_SNAP (0 default / 1 / - = do not check), VFC_MOCK_VENC_FAIL (seconds after stream on:
 * from then QUERY_STATUS on channel 1 fails while poll keeps reporting it readable), VFC_MOCK_IR (how
 * much brighter the IR LED makes the scene, default 6), VFC_MOCK_RGB ("rg,bg": the raw colour ratios of
 * the scene by day, default 0.60,0.70), VFC_MOCK_LAT (frames from a sensor write to the
 * frame integrated with it: 1 default, 2), VFC_MOCK_NOMEM (1: /dev/mem cannot be opened),
 * VFC_MOCK_KSTATE (file), VFC_MOCK_KILL9 (seconds after stream on: SIGKILL right after a frame start
 * was served, i.e. outside WAIT).
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../src/hw.h"
#include "../src/xm.h"
#include "rec.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#ifndef MAP_32BIT
#define MAP_32BIT 0
#endif

/* ------------------------------------------------------------------ report */
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;     /* frames, streams */
static int failures;
static char fail_log[16384];
static size_t fail_len;
static void fail(const char *fmt, ...)
{
    char b[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    failures++;
    fprintf(stderr, "MOCK FAIL: %s\n", b);
    if (fail_len + strlen(b) + 2 < sizeof fail_log) {
        memcpy(fail_log + fail_len, b, strlen(b));
        fail_len += strlen(b);
        fail_log[fail_len++] = '\n';
    }
}

static uint64_t mono_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u;
}

/* ------------------------------------------------------------------ configuration */
enum { MB_NONE = 0, MB_ZERO = 1, MB_REGS = 2, MB_VENDOR = 3 };
static struct {
    int be;                     /* MB_* */
    double scene;
    int nosc_view;
    int idchange_s;
    int stall_s;                /* VFC_MOCK_STALL: the sensor stops delivering frames after this many s */
    int snap;                   /* VFC_MOCK_SNAP: 0 no channel-2 use after the bring-up, 1 required, -1 any */
    int venc_fail_s;            /* VFC_MOCK_VENC_FAIL */
    double ir;                  /* VFC_MOCK_IR */
    double rg, bg;              /* VFC_MOCK_RGB */
    int lat;                    /* VFC_MOCK_LAT: 1 or 2 */
    int nomem;                  /* VFC_MOCK_NOMEM */
    int kill9_s;                /* VFC_MOCK_KILL9 */
    const char *kstate;         /* VFC_MOCK_KSTATE */
    const char *report;
} C;

/* the value argument of every _IO request in both recordings (run1 = run2); 0 for the rest */
static const struct { uint32_t req; unsigned long val; } io_values[] = {
    { 0x00004929u, 5 },          /* VI_ENABLE_CHN */
    { 0x00004505u, 0x58 },       /* VENC_STOP_RECV */
    { 0x00004d07u, 1 },          /* ISP_WAIT_FRAME_START (233 records) */
    { 0x00004902u, 1 },          /* VI_EXIT (teardown at 804.55 s) */
    { 0x00005001u, 1 },          /* VPSS_EXIT (teardown at 804.49 s) */
};
static unsigned long io_value_of(uint32_t req)
{
    for (unsigned i = 0; i < sizeof io_values / sizeof io_values[0]; i++)
        if (io_values[i].req == req)
            return io_values[i].val;
    return 0;
}

/* ------------------------------------------------------------------ fake fds */
enum { D_NONE, D_SYS, D_VB, D_MMZ, D_LOG, D_VI, D_VPSS, D_VENC, D_ISP, D_I2C, D_MOTOR, D_MEM };
struct mfd { int used, kind, flags, ch; uint32_t bound; char path[32]; };
#define FD0 1000
#define NFD 64
static struct mfd fds[NFD];
static __thread char role[16];
void hw_role(const char *r) { snprintf(role, sizeof role, "%s", r); }
static int is_media(void) { return !strcmp(role, "media"); }

static struct mfd *getfd(int fd)
{
    if (fd < FD0 || fd >= FD0 + NFD || !fds[fd - FD0].used)
        return NULL;
    return &fds[fd - FD0];
}

/* ------------------------------------------------------------------ the sequence check */
static int seq_i, seq_dead, seq_done, occ_n;
static struct { const char *name; int n; } occ[64];
static int i2c_i, i2c_bad, i2c_after;          /* writes matched, mismatches, writes after bring-up */
static int teardown_events[16], td_n;          /* order of the key teardown calls */
enum { TD_VENC_CLOSE = 1, TD_VPSS_EXIT, TD_VI_EXIT, TD_MMZ_CLOSE, TD_SYS_EXIT, TD_VB_EXIT };

static int occurrence(const char *name)
{
    for (int i = 0; i < occ_n; i++)
        if (!strcmp(occ[i].name, name))
            return occ[i].n++;
    if (occ_n < 64) {
        occ[occ_n].name = name;
        occ[occ_n].n = 1;
        occ_n++;
    }
    return 0;
}

/* documented deviations (../DEVIATIONS.md) applied to the recorded input bytes */
struct patch { const char *name; int occ; int off; uint32_t val; };
static const struct patch patches[] = {
    { "VB_GET_BUFFER_CONFIG", 0, 16, 2304 }, { "VB_GET_BUFFER_CONFIG", 0, 20, 1728 },     /* D2 */
    { "VB_SET_CONFIG", 0, 8, 2304 * 1728 * 3 / 2 },                                       /* D3 */
    { "VPSS_SET_OCHN_CFG", 0, 8, 2304 }, { "VPSS_SET_OCHN_CFG", 0, 12, 1728 },           /* D5 */
    { "VENC_CREATE_CHN", 0, 4, 2304 }, { "VENC_CREATE_CHN", 0, 8, 1728 },                /* D6 */
    { "VENC_CREATE_CHN", 0, 12, 2304 * 1728 * 3 / 4 }, { "VENC_CREATE_CHN", 0, 24, 2304 },
    { "VENC_CREATE_CHN", 0, 28, 1728 }, { "VENC_CREATE_CHN", 0, 64, 40 }, { "VENC_CREATE_CHN", 0, 80, 3072 },
    { "VENC_CREATE_CHN", 1, 64, 40 }, { "VENC_CREATE_CHN", 1, 80, 1536 },
    { "VENC_SET_CHN_ATTR", 0, 4, 2304 }, { "VENC_SET_CHN_ATTR", 0, 8, 1728 },            /* D7 */
    { "VENC_SET_CHN_ATTR", 0, 12, 2304 * 1728 * 3 / 4 }, { "VENC_SET_CHN_ATTR", 0, 24, 2304 },
    { "VENC_SET_CHN_ATTR", 0, 28, 1728 }, { "VENC_SET_CHN_ATTR", 0, 64, 40 }, { "VENC_SET_CHN_ATTR", 0, 80, 3072 },
    { "VENC_SET_CHN_ATTR", 1, 64, 40 }, { "VENC_SET_CHN_ATTR", 1, 80, 1536 },
    { "VENC_SET_RC_PARAM", 2, 232, 40 }, { "VENC_SET_RC_PARAM", 2, 236, 26 },             /* D8 */
    { "VENC_SET_RC_PARAM", 2, 240, 40 }, { "VENC_SET_RC_PARAM", 2, 244, 26 },
    { "VENC_SET_RC_PARAM", 3, 232, 40 }, { "VENC_SET_RC_PARAM", 3, 236, 26 },
    { "VENC_SET_RC_PARAM", 3, 240, 40 }, { "VENC_SET_RC_PARAM", 3, 244, 26 },
};

static int masked(const struct rec_call *r, int off)
{
    for (int k = 0; k < r->nmask; k++)
        if (off >= r->mask[k].off && off < r->mask[k].off + r->mask[k].size)
            return 1;
    return 0;
}

static const char *devname_of(const struct mfd *f) { return f ? f->path : "?"; }

/* next expected record for a media call; NULL = nothing to check (sequence over or dead) */
static const struct rec_call *expect_next(int kind, const char *dev, uint32_t a)
{
    if (!is_media() || seq_dead || seq_done)
        return NULL;
    for (;;) {
        if (seq_i >= rec_run2_n) {
            seq_done = 1;
            return NULL;
        }
        const struct rec_call *r = &rec_run2[seq_i];
        if (r->kind != kind || strcmp(r->dev, dev) || (kind != REC_CLOSE && kind != REC_MUNMAP && r->a != a &&
                                                       !(kind == REC_MMAP))) {
            fail("bring-up call %d: got kind %d %s 0x%08x, the recording has %s %s 0x%08x", seq_i, kind, dev, a,
                 r->name, r->dev, r->a);
            seq_dead = 1;
            return NULL;
        }
        seq_i++;
        if (seq_i >= rec_run2_n)
            seq_done = 1;
        return r;
    }
}

static void check_in(const struct rec_call *r, const uint8_t *got, int len)
{
    int o = occurrence(r->name);
    if (r->in_len != len) {
        fail("%s #%d: argument size %d, recorded %d", r->name, o, len, r->in_len);
        return;
    }
    uint8_t want[512];
    memcpy(want, r->in, (size_t)len);
    for (unsigned k = 0; k < sizeof patches / sizeof patches[0]; k++)
        if (!strcmp(patches[k].name, r->name) && patches[k].occ == o)
            xm_wr32(want, (unsigned)patches[k].off, patches[k].val);
    for (int i = 0; i < len; i++)
        if (!masked(r, i) && want[i] != got[i]) {
            fail("%s #%d: byte +%d is 0x%02x, the recording (+ deviations) has 0x%02x", r->name, o, i, got[i], want[i]);
            return;
        }
}

/* ------------------------------------------------------------------ memory: MMZ mappings */
struct map { int used; uint32_t phys, size; uint8_t *va; size_t len; };
static struct map maps[32];
static uint8_t *map_new(size_t len)
{
    void *p = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_32BIT, -1, 0);
    if (p == MAP_FAILED || (uintptr_t)p + len > 0xffffffffu) {
        fail("mmap for the model failed or is above 4 GiB");
        return NULL;
    }
    return p;
}

static struct map *map_by_phys(uint32_t phys)
{
    for (int i = 0; i < 32; i++)
        if (maps[i].used && phys >= maps[i].phys && phys < maps[i].phys + maps[i].size)
            return &maps[i];
    return NULL;
}

/* ------------------------------------------------------------------ the camera model */
#define ST_PHYS   0x3decd000u
#define FST_PHYS  0x3decc000u
#define BE_PHYS   0x3debe000u
#define FE_PHYS   0x3deca000u
#define PROC_PHYS 0x3ded1000u
struct blk { int valid; uint8_t upd[6], data[6]; uint32_t gain; uint16_t rows, cols; };   /* a slot's sync block */
struct expo { uint32_t lines; int code; uint32_t gain; uint16_t rows, cols; int stat; };   /* one frame */
static struct {
    /* sensor */
    uint8_t reg[0x10000];
    int streaming;
    uint64_t stream_on_us;
    int clk_off, clk_on, rst_on;
    uint64_t rst_on_us;
    int clock_ok;
    uint32_t lines;             /* exposure the sensor has (its registers) */
    int code;
    /* the kernel's slot / sync pipeline */
    struct blk newest, q[6];    /* the newest PUT slot; the sync queue, q[0] = the slot in use */
    int newest_taken;           /* a frame start has taken it */
    struct expo regp, cur, fin; /* the registers one frame start ago; the frame being read out; the
                                   finished one (its statistics are read now) */
    uint32_t sync_writes, i2c_ae_writes;
    /* the ISP pipe (D18) */
    int pipe_open, pipe_foreign, pipe_busy, frame_pending;
    uint32_t pipe_closes, pipe_exists;
    struct { uint64_t tick; double peak, low, last; uint32_t n; } tr[2];   /* the luma from 6 frames after the last
                                   switch on: [0] NIGHT -> DAY (IR off), [1] DAY -> NIGHT (IR on) */
    int ir;                     /* last motor IR command */
    char motor_log[256];
    /* pipeline */
    int vb_cfg, sys_init, vi_init, vpss_init, vpss_on, vi_on, bound;
    uint32_t main_w, main_h;
    /* ISP */
    uint64_t tick;              /* frame counter */
    uint64_t next_tick_us;
    uint32_t alg_idx, stat_idx;
    uint8_t last_alg[32], last_stat[32];
    int alg_out, stat_out;
    uint32_t puts, gamma_seen, sync_valid_seen, stat_gets;
    int regs_mapped;
    /* slot checks (7.) */
    uint8_t prev_data[6];       /* record data of the previous slot */
    int have_prev;
    uint32_t upd_flags;         /* update flags seen (records written to the sensor) */
    /* isp.be=vendor */
    uint8_t vb_day[BE_SLOT_SIZE], vb_night[BE_SLOT_SIZE], vb_fe[FE_IMAGE_SIZE];
    int vb_loaded;
    uint32_t v_day, v_night, v_frame, v_lut_same, v_wb, v_dn_lag, v_dn_lag_max;
    int v_have_frame;
    uint32_t v_day_wb[2], v_wb_back;    /* the last DAY slot's WB words; first DAY slots after a night that have them */
    int v_prev_night;
    /* VPSS */
    uint8_t frame_out[3][VF_FRAME_SIZE];
    int frame_held[3];
    uint32_t time_ref[3];
    uint32_t vpss_acq[3];
    /* motor fds etc. */
} K;

/* ------------------------------------------------------------------ VENC model */
struct au { int n; uint32_t len[VENC_MAX_PACKS]; uint32_t off[VENC_MAX_PACKS]; };   /* NALs of one AU in the source */
struct src { uint8_t *data; size_t size; struct au *aus; int n_au; int next; };
static struct src src_main, src_view;
static uint8_t *jpeg_data;
static size_t jpeg_len;
struct pending { int npk; uint8_t pk[VENC_MAX_PACKS][PK_SIZE]; uint32_t seq; int out; };
struct vch {
    int created, started;
    uint8_t attr[104], rc[272];
    uint64_t phys;
    uint32_t size, id;
    int file;
    uint8_t *wmap;              /* the model's own mapping of the ring */
    uint32_t wpos;
    struct pending q[16];
    int qh, qn;
    uint32_t seq;
    uint32_t produced, got, released, dropped, remaps_seen;
    uint8_t *user_map;          /* the mirrored mapping handed to vf-capture */
    size_t user_len;
    uint32_t rt_calls, rt_start, rt_stop, rt_send, qerr;   /* after the bring-up (channel 2: D15) */
} V[3];
static const uint64_t ring_phys[3] = { 0x3e496000u, 0x3f0b0000u, 0x3f2d5000u };

static int load_file(const char *path, uint8_t **data, size_t *len)
{
    if (!path)
        return -1;
    FILE *f = fopen(path, "rb");
    if (!f)
        return -1;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    *data = malloc((size_t)n);
    if (!*data || fread(*data, 1, (size_t)n, f) != (size_t)n) {
        fclose(f);
        return -1;
    }
    fclose(f);
    *len = (size_t)n;
    return 0;
}

/* split Annex-B into access units: the non-VCL NALs before a slice + the slice; NAL payloads
 * keep their start codes (as the vendor's packs are assumed to) */
static void split(struct src *s)
{
    s->aus = calloc(4096, sizeof *s->aus);
    struct au cur;
    memset(&cur, 0, sizeof cur);
    size_t i = 0;
    while (i + 3 < s->size && s->n_au < 4096) {
        size_t sc = (s->data[i] == 0 && s->data[i + 1] == 0 && s->data[i + 2] == 1) ? 3 :
                    (s->data[i] == 0 && s->data[i + 1] == 0 && s->data[i + 2] == 0 && s->data[i + 3] == 1) ? 4 : 0;
        if (!sc) {
            i++;
            continue;
        }
        size_t j = i + sc;
        while (j + 3 < s->size && !(s->data[j] == 0 && s->data[j + 1] == 0 && (s->data[j + 2] == 1 ||
                                    (s->data[j + 2] == 0 && s->data[j + 3] == 1))))
            j++;
        if (j + 3 >= s->size)
            j = s->size;
        uint8_t t = s->data[i + sc] & 0x1f;
        if (cur.n < VENC_MAX_PACKS) {
            cur.off[cur.n] = (uint32_t)i;
            cur.len[cur.n] = (uint32_t)(j - i);
            cur.n++;
        }
        if (t == 1 || t == 5) {
            s->aus[s->n_au++] = cur;
            memset(&cur, 0, sizeof cur);
        }
        i = j;
    }
}

static void ring_put(struct vch *v, const uint8_t *p, uint32_t n)
{
    for (uint32_t k = 0; k < n; k++)
        v->wmap[(v->wpos + k) % v->size] = p[k];
    v->wpos = (v->wpos + n) % v->size;
}

/* one encoded frame into channel ch (lock held) */
static void produce(int ch)
{
    struct vch *v = &V[ch];
    if (!v->started || !v->wmap)
        return;
    if (v->qn >= 16) {
        v->dropped++;
        return;
    }
    struct pending *pd = &v->q[(v->qh + v->qn) % 16];
    memset(pd, 0, sizeof *pd);
    static const uint8_t hdr[PK_HDR] = { 0xee, 0xee, 0xee, 0xee };
    uint64_t pts = mono_us();
    if (ch == 2) {
        if (!jpeg_data)
            return;
        uint32_t start = v->wpos;
        ring_put(v, hdr, PK_HDR);
        ring_put(v, jpeg_data, (uint32_t)jpeg_len);
        xm_wr64(pd->pk[0], PK_PHYS, v->phys + start);
        xm_wr32(pd->pk[0], 8, 0xc0000000u + start);
        xm_wr32(pd->pk[0], PK_LEN, PK_HDR + (uint32_t)jpeg_len);
        xm_wr64(pd->pk[0], PK_PTS, pts);
        xm_wr32(pd->pk[0], 24, 1);
        pd->npk = 1;
    } else {
        struct src *s = ch == 0 ? &src_main : &src_view;
        if (!s->n_au)
            return;
        struct au *a = &s->aus[s->next];
        s->next = (s->next + 1) % s->n_au;
        for (int k = 0; k < a->n; k++) {
            const uint8_t *d = s->data + a->off[k];
            uint32_t len = a->len[k];
            if (ch == 1 && C.nosc_view) {       /* packs without the start code */
                uint32_t sc = d[2] == 1 ? 3 : 4;
                d += sc;
                len -= sc;
            }
            uint32_t start = v->wpos;
            ring_put(v, hdr, PK_HDR);
            ring_put(v, d, len);
            xm_wr64(pd->pk[k], PK_PHYS, v->phys + start);
            xm_wr32(pd->pk[k], 8, 0xc0000000u + start);
            xm_wr32(pd->pk[k], PK_LEN, PK_HDR + len);
            xm_wr64(pd->pk[k], PK_PTS, pts);
            xm_wr32(pd->pk[k], 24, k == a->n - 1);
            xm_wr32(pd->pk[k], 28, d[(d[2] == 1) ? 3 : (d[3] == 1 ? 4 : 0)] & 0x1f);
        }
        pd->npk = a->n;
    }
    pd->seq = v->seq++;
    v->qn++;
    v->produced++;
    pthread_cond_broadcast(&cv);
}

/* ------------------------------------------------------------------ statistics model */
static void fill_stats(uint8_t *st, uint32_t idx)
{
    memset(st, 0, ST_SIZE);
    xm_wr64(st, ST_FRAME, 0);                     /* always 0 on the camera (run3) */
    if (!K.fin.stat)
        return;                                   /* no slot taken for that frame: no statistics */
    /* the scene: C.scene = the luma at the longest exposure (2245 lines, 15.75x analog x 4x ISP
       gain = the 63x cap), x C.ir with the IR LED; exposure and ISP gain are the finished frame's */
    double gain = (double)((1024u << (K.fin.code >> 5)) + ((unsigned)(K.fin.code & 31) << (5 + (K.fin.code >> 5)))) / 1024.0;
    double e = (double)K.fin.lines * gain * (K.fin.gain / 4096.0) / (2245.0 * 63.0);
    double luma = C.scene * e * (K.ir == 1 ? C.ir : 1.0);
    if (luma > 255) luma = 255;
    int sw = K.ir == 1;
    if (K.tr[sw].tick && K.tick >= K.tr[sw].tick + 6) {
        if (!K.tr[sw].n++ || luma > K.tr[sw].peak) K.tr[sw].peak = luma;
        if (K.tr[sw].n == 1 || luma < K.tr[sw].low) K.tr[sw].low = luma;
        K.tr[sw].last = luma;
    }
    /* zones only when the BE slot asked for a grid (stat attr rows/cols) */
    uint16_t rows = K.fin.rows, cols = K.fin.cols;
    xm_wr16(st, ST_ROWS, rows);
    xm_wr16(st, ST_COLS, cols);
    double rg = K.ir == 1 ? 1.09 : C.rg, bg = K.ir == 1 ? 1.03 : C.bg;
    for (int r = 0; r < rows; r++)
        for (int c = 0; c < cols; c++) {
            unsigned o = ST_ZONES + (unsigned)r * ST_ZONE_ROW_STRIDE + (unsigned)c * 16u;
            double g = luma * 256.0;
            xm_wr32(st, o, (uint32_t)(g * rg));
            xm_wr32(st, o + 4, (uint32_t)g);
            xm_wr32(st, o + 8, (uint32_t)(g * bg));
            xm_wr32(st, o + 12, (uint32_t)g);
        }
    /* 256-bin histogram around the luma, sigma 6 */
    for (int i = 0; i < 256; i++) {
        double d = (i - luma) / 6.0;
        xm_wr32(st, ST_HIST + 16u * (unsigned)i, (uint32_t)(4000.0 * exp(-d * d / 2)));
    }
    uint64_t G = (uint64_t)(luma * 4.0 * 1000.0) + 1;
    xm_wr64(st, ST_GROUP_A, (uint64_t)(G * rg));
    xm_wr64(st, ST_GROUP_A + 8, G);
    xm_wr64(st, ST_GROUP_A + 16, (uint64_t)(G * bg));
    xm_wr32(st, ST_COUNT_A, 1000);
    (void)idx;
}

/* ------------------------------------------------------------------ BE slot checks */
/* the words vf-capture owns per frame in isp.be=vendor, from spec/run3/isp/be_field_map.csv (its
 * "vendor_free_rewrite" column) - kept here independently of algo.c's be_compose(): everything
 * outside these ranges must be the vendor base byte for byte */
static const struct { unsigned off, len; const char *what; } vendor_dyn[] = {
    { 0x0374, 8, "WB gains (isp.awb_apply)" },
    { 0x038c, 8, "ISP digital gain" },
    { 0x1858, 4, "frame number" },
    { 0x1898, 4 + 16 + 6 * 32, "sync block" },
    { 0x20ac, 16, "sync ISP gains" },
    { 0x20c8, 8, "AE copies ISO, int_time" },
    { 0x20dc, 4, "AE copy ISP gain" },
    { 0x20f4, 8, "AE copies again, dgain" },
    { 0x2120, 4, "frame number + 1" },
    { 0x2124, 4, "gamma enable (isp.gamma)" },
    { 0x2128, 2 * 257, "gamma LUT (the PQBin's: must equal the base's, checked apart)" },
};
static int vendor_dyn_at(unsigned off)
{
    for (unsigned i = 0; i < sizeof vendor_dyn / sizeof vendor_dyn[0]; i++)
        if (off >= vendor_dyn[i].off && off < vendor_dyn[i].off + vendor_dyn[i].len)
            return 1;
    return 0;
}

static int load_exact(const char *dir, const char *name, uint8_t *dst, size_t n)
{
    char p[512];
    snprintf(p, sizeof p, "%s/%s", dir, name);
    uint8_t *d = NULL;
    size_t len = 0;
    if (load_file(p, &d, &len) != 0 || len != n) {
        free(d);
        return -1;
    }
    memcpy(dst, d, n);
    free(d);
    return 0;
}

static void vendor_load(void)
{
    const char *dir = getenv("VFC_MOCK_BE_DATA");
    K.vb_loaded = dir && load_exact(dir, "be_day_mis4001_2304x1728.bin", K.vb_day, BE_SLOT_SIZE) == 0 &&
                  load_exact(dir, "be_night_mis4001_2304x1728.bin", K.vb_night, BE_SLOT_SIZE) == 0 &&
                  load_exact(dir, "fe_mis4001.bin", K.vb_fe, FE_IMAGE_SIZE) == 0;
}

/* isp.be=vendor: the slot against the two bases, the counters, the AE copies, the FE slot */
static void vendor_check(uint32_t idx, const uint8_t *s)
{
    if (!K.vb_loaded) {
        static int once;
        if (!once++)
            fail("isp.be=vendor: the model has no base images (VFC_MOCK_BE_DATA)");
        return;
    }
    int nd = 0, nn = 0;
    unsigned fd = 0, fn = 0;
    for (unsigned o = 0; o < BE_SLOT_SIZE; o++) {
        if (vendor_dyn_at(o))
            continue;
        if (s[o] != K.vb_day[o] && !nd++) fd = o;
        if (s[o] != K.vb_night[o] && !nn++) fn = o;
    }
    int night;
    if (!nd) night = 0, K.v_day++;
    else if (!nn) night = 1, K.v_night++;
    else {
        fail("vendor slot %u: not a base outside the per-frame fields (%d bytes differ from the day base, first +0x%x; "
             "%d from the night base, first +0x%x)", idx, nd, fd, nn, fn);
        return;
    }
    const uint8_t *b = night ? K.vb_night : K.vb_day;
    /* the state follows the IR (motor.ko is written from its own thread: a slot or two of lag) */
    int ir_night = K.ir == 1;
    if (night != ir_night) {
        if (++K.v_dn_lag > K.v_dn_lag_max) K.v_dn_lag_max = K.v_dn_lag;
        if (K.v_dn_lag == 4)
            fail("vendor slot %u: the %s base for 4 slots in a row while the IR is %s", idx, night ? "night" : "day",
                 ir_night ? "on" : "off");
    } else {
        K.v_dn_lag = 0;
    }
    /* frame counters: +1 per slot, 0x2120 = 0x1858 + 1, FE+0x08 = 0x1858 */
    uint32_t fr = xm_rd32(s, BE_FRAME_NO);
    if (xm_rd32(s, BE_FRAME_NEXT) != fr + 1)
        fail("vendor slot %u: 0x2120 = %u, frame %u + 1 expected", idx, xm_rd32(s, BE_FRAME_NEXT), fr);
    if (K.v_have_frame ? fr != K.v_frame + 1 : fr != 0)
        fail("vendor slot %u: frame number %u after %u", idx, fr, K.v_frame);
    K.v_frame = fr;
    K.v_have_frame = 1;
    struct map *fm = map_by_phys(FE_PHYS);
    if (fm) {
        uint8_t want[FE_IMAGE_SIZE];
        memcpy(want, K.vb_fe, sizeof want);
        xm_wr32(want, FE_FRAME_NO, fr);
        if (memcmp(fm->va, want, sizeof want))
            fail("vendor slot %u: the FE slot is not the recorded FE image with frame %u", idx, fr);
    }
    /* WB: the base's words, or Q12 R/B with Gr = Gb = 1.0; the first DAY slot after a night carries the
       gains of the last DAY slot before it (2 %: one AWB run may lie between the two) */
    for (unsigned w = 0; w < 2 && !night; w++) {
        uint32_t v = xm_rd32(s, BE_WB + 4 * w) >> 16, o = K.v_day_wb[w];
        if (K.v_prev_night && K.v_day > 1) {
            if (v > o + o / 50 || v + o / 50 < o)
                fail("vendor slot %u: WB gain %u of the first DAY slot after a night is %u, it was %u in the last DAY slot before it",
                     idx, w, v, o);
            K.v_wb_back += w == 0;
        }
        K.v_day_wb[w] = v;
    }
    K.v_prev_night = night;
    for (unsigned w = 0; w < 2; w++) {
        uint32_t v = xm_rd32(s, BE_WB + 4 * w);
        if (v != xm_rd32(b, BE_WB + 4 * w)) {
            K.v_wb++;
            if ((v & 0xffffu) != 4096 || (v >> 16) < 4096)
                fail("vendor slot %u: WB word %u = 0x%08x (Q12 gain << 16 | 4096 expected)", idx, w, v);
            else if (night && (v >> 16) != 4096)
                fail("vendor slot %u: night WB word %u = 0x%08x, vf's night WB is 1.0 (0x10001000)", idx, w, v);
        }
    }
    /* gamma: the PQBin LUT vf-capture writes is the vendor's (RUN3_ISP 4.2.7: exact) */
    if (xm_rd32(s, BE_GAMMA_EN)) {
        if (memcmp(s + BE_GAMMA_LUT, b + BE_GAMMA_LUT, 2 * 257))
            fail("vendor slot %u: gamma LUT differs from the %s base's", idx, night ? "night" : "day");
        else
            K.v_lut_same++;
    }
}

/* a frame start, as the kernel's interrupt handles it: the exposure of the frame that ends and of the one
 * that begins, then the newest slot into the sync queue and the sensor records of the block before it */
static void frame_start(void)
{
    K.fin = K.cur;
    K.cur.lines = C.lat == 2 ? K.regp.lines : K.lines;
    K.cur.code = C.lat == 2 ? K.regp.code : K.code;
    K.cur.stat = 0;
    K.cur.gain = 4096;
    K.regp.lines = K.lines;
    K.regp.code = K.code;
    if (K.newest.valid) {
        memmove(&K.q[1], &K.q[0], 5 * sizeof K.q[0]);
        K.q[0] = K.newest;
        K.newest_taken = 1;
        K.cur.stat = 1;
        K.cur.rows = K.q[0].rows;
        K.cur.cols = K.q[0].cols;
        if (K.q[1 + C.lat].valid)
            K.cur.gain = K.q[1 + C.lat].gain;
        static const uint16_t regs[6] = { 0x3101, 0x3100, 0x4007, 0x3102, 0x401d, 0x4003 };
        for (int k = 0; k < 6 && K.q[1].valid; k++)
            if (K.q[1].upd[k]) {
                K.reg[regs[k]] = K.q[1].data[k];
                K.sync_writes++;
            }
        K.lines = (uint32_t)K.reg[0x3100] << 8 | K.reg[0x3101];
        K.code = K.reg[0x3102];
    }
    K.frame_pending = 1;
}

/* the kernel's use of a BE slot at PUT_ALG_BUFF: what it holds is checked, the next frame start takes it */
static void consume_slot(uint32_t idx)
{
    struct map *bm = map_by_phys(BE_PHYS);
    if (!bm)
        return;
    const uint8_t *s = bm->va + idx * BE_SLOT_SIZE;
    struct blk b;
    memset(&b, 0, sizeof b);
    b.valid = 1;
    b.rows = xm_rd16(s, BE_STAT_ATTR + 8);
    b.cols = xm_rd16(s, BE_STAT_ATTR + 10);
    if (b.rows > 8 || b.cols > 12) b.rows = b.cols = 0;
    b.gain = 4096;
    K.puts++;
    if (xm_rd32(s, BE_SYNC) != 0) {
        K.sync_valid_seen++;
        if (xm_rd32(s, BE_SYNC_REGS) != 0 || xm_rd32(s, BE_SYNC_REGS + 4) != 0 || xm_rd32(s, BE_SYNC_REGS + 8) != 3 ||
            xm_rd32(s, BE_SYNC_REGS + 12) != 6)
            fail("BE slot %u: sync header %u %u %u %u (want u32 0 0 3 6)", idx, xm_rd32(s, BE_SYNC_REGS),
                 xm_rd32(s, BE_SYNC_REGS + 4), xm_rd32(s, BE_SYNC_REGS + 8), xm_rd32(s, BE_SYNC_REGS + 12));
        static const uint16_t regs[6] = { 0x3101, 0x3100, 0x4007, 0x3102, 0x401d, 0x4003 };
        for (int k = 0; k < 6; k++) {
            const uint8_t *r = s + BE_SYNC_REGS + 16 + 32 * k;
            if (xm_rd32(r, 0) > 1 || xm_rd32(r, 4) != 2 || xm_rd32(r, 8) != 0 || xm_rd32(r, 12) != 0x60 ||
                xm_rd32(r, 16) != regs[k] || xm_rd32(r, 20) != 2 || xm_rd32(r, 28) != 1 || xm_rd32(r, 24) > 0xff)
                fail("BE slot %u record %d: {%u %u %u 0x%x 0x%x %u 0x%x %u}, want {0|1 2 0 0x60 0x%04x 2 data 1}", idx, k,
                     xm_rd32(r, 0), xm_rd32(r, 4), xm_rd32(r, 8), xm_rd32(r, 12), xm_rd32(r, 16), xm_rd32(r, 20),
                     xm_rd32(r, 24), xm_rd32(r, 28), regs[k]);
            /* the vendor's rule: update = 1 exactly on a record whose data changed since the previous
               slot; none in the first slot (the bring-up one comes before the sensor table) */
            uint8_t d = (uint8_t)xm_rd32(r, 24);
            int upd = xm_rd32(r, 0) != 0, changed = K.have_prev && d != K.prev_data[k];
            if (upd != changed)
                fail("BE slot %u record %d (0x%04x): update %d, data 0x%02x %s", idx, k, regs[k], upd, d,
                     !K.have_prev ? "in the first slot (nothing may reach the sensor yet)" :
                     changed ? "changed without the update flag (lost)" : "unchanged with the update flag (stale)");
            K.prev_data[k] = d;
            K.upd_flags += upd != 0;
            b.upd[k] = (uint8_t)(upd || (K.newest.valid && !K.newest_taken && K.newest.upd[k]));   /* inherited */
            b.data[k] = d;
        }
        K.have_prev = 1;
        /* the ISP digital gain, Q12 (RUN3_ISP 4.2.1): 4 equal words >= 1.0, 0x38c/0x390 = g<<16 | g */
        uint32_t g = xm_rd32(s, BE_SYNC_GAIN);
        for (int i = 0; i < 4; i++)
            if (!xm_rd32(s, BE_SYNC_GAIN + 4u * (unsigned)i))
                fail("BE slot %u: ISP gain word %d is 0 (black picture)", idx, i);
            else if (xm_rd32(s, BE_SYNC_GAIN + 4u * (unsigned)i) != g)
                fail("BE slot %u: the 4 ISP gain words differ", idx);
        if (g < 4096 || g > 65535)
            fail("BE slot %u: ISP gain %u, not a Q12 gain >= 1.0 (4096)", idx, g);
        if (xm_rd32(s, BE_ISP_DGAIN) != (g << 16 | g) || xm_rd32(s, BE_ISP_DGAIN + 4) != (g << 16 | g))
            fail("BE slot %u: 0x38c/0x390 = %08x %08x, not g<<16|g for g %u", idx, xm_rd32(s, BE_ISP_DGAIN),
                 xm_rd32(s, BE_ISP_DGAIN + 4), g);
        b.gain = g;
        /* the AE copies = the records of this slot, in every mode (xm_isp.ko hal_isp_alg_get_frame_info
           hands 0x20c8..0x211f on with the frame; +92 of the frame = 0x2114) */
        uint32_t lines = (uint32_t)xm_rd32(s, BE_SYNC_REGS + 16 + 32 * 1 + 24) << 8 | xm_rd32(s, BE_SYNC_REGS + 16 + 24);
        int code = (int)xm_rd32(s, BE_SYNC_REGS + 16 + 32 * 3 + 24);
        uint32_t again = (1024u << (code >> 5)) + ((unsigned)(code & 31) << (5 + (code >> 5)));
        uint32_t iso = xm_rd32(s, BE_AE_ISO), iso_lo = (uint32_t)(100ull * again * (g / 16u) / 256u / 1024u),
                 iso_hi = (uint32_t)(100ull * again * (g / 16u + 1u) / 256u / 1024u);
        if (xm_rd32(s, BE_AE_INT_US) != (uint32_t)((uint64_t)lines * 1000000u / 45000u) || xm_rd32(s, BE_AE_AGAIN) != again ||
            xm_rd32(s, BE_AE_DGAIN) != 1024 || xm_rd32(s, BE_AE_ISP_DGAIN) != g || iso < iso_lo || iso > iso_hi ||
            xm_rd32(s, 0x210c) != 1 || xm_rd32(s, 0x2114) != 1)
            fail("BE slot %u: AE copies %u us / again %u / dgain %u / isp %u / ISO %u / %u %u for %u lines, code %d, gain %u "
                 "(ISO %u..%u, 1 1)", idx, xm_rd32(s, BE_AE_INT_US), xm_rd32(s, BE_AE_AGAIN), xm_rd32(s, BE_AE_DGAIN),
                 xm_rd32(s, BE_AE_ISP_DGAIN), iso, xm_rd32(s, 0x210c), xm_rd32(s, 0x2114), lines, code, g, iso_lo, iso_hi);
        if (C.be == MB_VENDOR)
            vendor_check(idx, s);
    }
    K.newest = b;
    K.newest_taken = 0;
    if (xm_rd32(s, BE_GAMMA_EN)) {
        K.gamma_seen++;
        for (int i = 1; i < BE_GAMMA_NODES; i++)
            if (xm_rd16(s, BE_GAMMA_LUT + 2u * (unsigned)i) < xm_rd16(s, BE_GAMMA_LUT + 2u * (unsigned)(i - 1)) ||
                xm_rd16(s, BE_GAMMA_LUT + 2u * (unsigned)i) > 4095) {
                fail("BE slot %u: gamma LUT not monotonic 12-bit at node %d", idx, i);
                break;
            }
    }
}

/* ------------------------------------------------------------------ frame clock */
static pthread_t ticker;
static int ticker_on, quit;
static void *tick_thread(void *a)
{
    (void)a;
    pthread_mutex_lock(&mu);
    while (!quit) {
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 50 * 1000000L;
        if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
        pthread_cond_timedwait(&cv, &mu, &ts);
        if (quit)
            break;
        uint64_t now = mono_us();
        if (!K.streaming || !K.vi_on || now < K.stream_on_us + 100000u || now < K.next_tick_us)
            continue;
        if (C.stall_s > 0 && now > K.stream_on_us + (uint64_t)C.stall_s * 1000000u)
            continue;
        K.next_tick_us = (K.next_tick_us ? K.next_tick_us : now) + 50000u;
        if (K.next_tick_us < now) K.next_tick_us = now + 50000u;
        K.tick++;
        frame_start();
        if (K.bound && K.vpss_on)
            produce(0);
        if (C.idchange_s > 0 && K.tick == (uint64_t)C.idchange_s * 20u)
            V[0].id += 0x100;                     /* a "new" stream buffer: vf-capture must re-map */
        pthread_cond_broadcast(&cv);
    }
    pthread_mutex_unlock(&mu);
    return NULL;
}

static int wait_tick(uint64_t *seen, int timeout_ms)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    ts.tv_sec += timeout_ms / 1000;
    ts.tv_nsec += (long)(timeout_ms % 1000) * 1000000L;
    if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
    while (K.tick == *seen && !quit)
        if (pthread_cond_timedwait(&cv, &mu, &ts) != 0)
            return -1;
    *seen = K.tick;
    return 0;
}

/* the kernel's ISP pipe outlives the process: VFC_MOCK_KSTATE = "<open> <busy mark>" */
static void kstate_save(void)
{
    if (!C.kstate)
        return;
    int fd = open(C.kstate, O_WRONLY | O_CREAT | O_CLOEXEC, 0644);
    char b[4] = { (char)('0' + K.pipe_open), ' ', (char)('0' + K.pipe_busy), '\n' };
    if (fd >= 0) {
        if (pwrite(fd, b, 4, 0) != 4) perror(C.kstate);
        close(fd);
    }
}

static void kstate_load(void)
{
    char b[4] = { 0, 0, 0, 0 };
    int fd = C.kstate ? open(C.kstate, O_RDONLY | O_CLOEXEC) : -1;
    if (fd < 0)
        return;
    ssize_t n = read(fd, b, 4);
    close(fd);
    /* that process is gone and its /dev/sys closed: the kernel closed the pipe unless it was marked busy */
    if (n == 4 && b[0] == '1' && b[2] == '1')
        K.pipe_open = K.pipe_foreign = 1;
}

__attribute__((constructor)) static void mock_init(void)
{
    const char *b = getenv("VFC_MOCK_BE");
    C.be = !b ? MB_VENDOR : !strcmp(b, "none") ? MB_NONE : !strcmp(b, "zero") ? MB_ZERO : !strcmp(b, "regs") ? MB_REGS : MB_VENDOR;
    C.ir = getenv("VFC_MOCK_IR") ? atof(getenv("VFC_MOCK_IR")) : 6.0;
    C.rg = 0.60;
    C.bg = 0.70;
    if (getenv("VFC_MOCK_RGB") && sscanf(getenv("VFC_MOCK_RGB"), "%lf,%lf", &C.rg, &C.bg) != 2)
        fail("VFC_MOCK_RGB");
    C.lat = getenv("VFC_MOCK_LAT") && atoi(getenv("VFC_MOCK_LAT")) == 2 ? 2 : 1;
    C.nomem = getenv("VFC_MOCK_NOMEM") && atoi(getenv("VFC_MOCK_NOMEM"));
    C.kill9_s = getenv("VFC_MOCK_KILL9") ? atoi(getenv("VFC_MOCK_KILL9")) : 0;
    C.kstate = getenv("VFC_MOCK_KSTATE");
    kstate_load();
    if (C.be == MB_VENDOR || C.nomem)
        vendor_load();
    C.scene = getenv("VFC_MOCK_SCENE") ? atof(getenv("VFC_MOCK_SCENE")) : 4.0;
    C.nosc_view = getenv("VFC_MOCK_NOSC") && atoi(getenv("VFC_MOCK_NOSC"));
    C.idchange_s = getenv("VFC_MOCK_IDCHANGE") ? atoi(getenv("VFC_MOCK_IDCHANGE")) : 0;
    C.stall_s = getenv("VFC_MOCK_STALL") ? atoi(getenv("VFC_MOCK_STALL")) : 0;
    const char *sn = getenv("VFC_MOCK_SNAP");
    C.snap = !sn ? 0 : !strcmp(sn, "-") ? -1 : atoi(sn) != 0;
    C.venc_fail_s = getenv("VFC_MOCK_VENC_FAIL") ? atoi(getenv("VFC_MOCK_VENC_FAIL")) : 0;
    C.report = getenv("VFC_MOCK_REPORT");
    K.lines = 0x08c5;
    K.code = 1;
    K.regp.lines = K.cur.lines = K.lines;
    K.regp.code = K.cur.code = K.code;
    K.ir = -1;
    K.reg[0x3000] = 0x13;
    K.reg[0x3001] = 0x11;
    if (load_file(getenv("VFC_MOCK_H264_MAIN"), &src_main.data, &src_main.size) == 0)
        split(&src_main);
    if (load_file(getenv("VFC_MOCK_H264_VIEW"), &src_view.data, &src_view.size) == 0)
        split(&src_view);
    load_file(getenv("VFC_MOCK_JPEG"), &jpeg_data, &jpeg_len);
    for (int ch = 0; ch < 3; ch++) {
        V[ch].file = -1;
        V[ch].id = 0x112b + (uint32_t)ch;
    }
    if (pthread_create(&ticker, NULL, tick_thread, NULL) == 0)
        ticker_on = 1;
}

__attribute__((destructor)) static void mock_report(void)
{
    pthread_mutex_lock(&mu);
    quit = 1;
    pthread_cond_broadcast(&cv);
    pthread_mutex_unlock(&mu);
    if (ticker_on)
        pthread_join(ticker, NULL);
    FILE *f = C.report ? fopen(C.report, "w") : stderr;
    if (!f)
        f = stderr;
    int leak_fd = 0, leak_map = 0;
    for (int i = 0; i < NFD; i++)
        if (fds[i].used && fds[i].kind != D_MOTOR) {
            leak_fd++;
            fprintf(f, "leaked fd: %s\n", fds[i].path);
        }
    for (int i = 0; i < 32; i++)
        if (maps[i].used)
            leak_map++;
    for (int ch = 0; ch < 3; ch++)
        if (V[ch].user_map)
            leak_map++;
    int want_i2c = 177 + 6 + 3;
    if (seq_done != 1 && !seq_dead)
        fail("bring-up stopped after %d of %d recorded calls", seq_i, rec_run2_n);
    if (i2c_i < want_i2c)
        fail("sensor init: %d of %d recorded writes", i2c_i, want_i2c);
    /* D16: the recorded writes vf-capture does not make must be exactly the vendor's 2nd and 3rd
       mirror/flip pass (BRINGUP_SPEC 6, 45.43-45.50 s: standby, read 0x3007, 300b/3007/300b, stream) */
    static const struct rec_i2c d16[10] = { { 0x3006, 0x02 }, { 0x300b, 0x00 }, { 0x3007, 0x00 }, { 0x300b, 0x01 },
                                            { 0x3006, 0x00 }, { 0x3006, 0x02 }, { 0x300b, 0x00 }, { 0x3007, 0x00 },
                                            { 0x300b, 0x01 }, { 0x3006, 0x00 } };
    int d16_ok = rec_i2c_run2_n == want_i2c + 10;
    for (int k = 0; d16_ok && k < 10; k++)
        d16_ok = rec_i2c_run2[want_i2c + k].reg == d16[k].reg && rec_i2c_run2[want_i2c + k].val == d16[k].val;
    if (!d16_ok)
        fail("run2's sensor writes after the first %d are not the two mirror/flip passes of DEVIATIONS.md D16", want_i2c);
    /* D15: the MJPEG channel at run time */
    if (C.snap == 0 && (V[2].rt_calls || V[2].produced))
        fail("venc 2 (MJPEG): %u calls at run time, %u frames, with snapshots off", V[2].rt_calls, V[2].produced);
    if (C.snap == 1 && (!V[2].rt_start || !V[2].rt_send || !V[2].got || V[2].got != V[2].released))
        fail("venc 2 (MJPEG) with snapshots on: START_RECV %u, SEND_FRAME %u, handed out %u, released %u",
             V[2].rt_start, V[2].rt_send, V[2].got, V[2].released);
    if (leak_fd)
        fail("%d device fds left open at exit", leak_fd);
    if (leak_map)
        fail("%d MMZ / ring mappings left at exit", leak_map);
    if (K.pipe_open && !K.pipe_foreign)
        fail("the ISP pipe is still open in the kernel: the next ISP_OPEN_PIPE answers 0x80010010 (DEVIATIONS.md D18)");
    /* teardown order: venc closes < VPSS_EXIT < VI_EXIT < SYS_EXIT < VB_EXIT */
    int last = 0, ok = td_n > 0;
    for (int i = 0; i < td_n; i++) {
        if (teardown_events[i] < last)
            ok = 0;
        last = teardown_events[i];
    }
    if (!ok)
        fail("teardown order differs from the vendor's (venc fds, VPSS_EXIT, VI_EXIT, SYS_EXIT, VB_EXIT)");
    if (C.be == MB_VENDOR && K.puts && (!K.v_day || !K.v_have_frame))
        fail("isp.be=vendor: %u slots, %u on the day base, frames %s", K.puts, K.v_day, K.v_have_frame ? "counted" : "never seen");
    fprintf(f, "bring-up calls matched: %d of %d (be=%s)\n", seq_i, rec_run2_n,
            C.be == MB_NONE ? "none" : C.be == MB_ZERO ? "zero" : C.be == MB_VENDOR ? "vendor" : "regs");
    if (C.be != MB_NONE)
        fprintf(f, "BE slots: sync records, update flags (%u set, each on changed data only), ISP gain Q12 checked in every slot\n",
                K.upd_flags);
    if (C.be == MB_VENDOR)
        fprintf(f, "vendor slots: %u on the day base, %u on the night base (only the per-frame fields differ), frames 0..%u "
                "counted +1, FE = the recorded FE + frame, AE copies = records, gamma LUT = the base's in %u, WB written in %u, "
                "base vs IR lag max %u slot(s), day WB kept over %u night(s)\n", K.v_day, K.v_night, K.v_frame, K.v_lut_same,
                K.v_wb, K.v_dn_lag_max, K.v_wb_back);
    for (int k = 1; k >= 0; k--)
        if (K.tr[k].n)
            fprintf(f, "%s: luma peak %.1f low %.1f last %.1f in %u frames from the 6th after the switch on\n",
                    k ? "DAY -> NIGHT" : "NIGHT -> DAY", K.tr[k].peak, K.tr[k].low, K.tr[k].last, K.tr[k].n);
    fprintf(f, "ISP pipe: %s, ISP_OPEN_PIPE answered 0x80010010 %u time(s), ISP_CLOSE_PIPE %u\n",
            K.pipe_open ? "LEFT OPEN" : "closed", K.pipe_exists, K.pipe_closes);
    fprintf(f, "sensor writes matched: %d (mismatches %d), AE writes over I2C %u, via sync records %u\n", i2c_i, i2c_bad,
            K.i2c_ae_writes, K.sync_writes);
    fprintf(f, "recorded sensor writes not made: %d (D16: the vendor's mirror/flip passes 2 and 3)%s\n",
            rec_i2c_run2_n - i2c_i, d16_ok ? "" : " - NOT the D16 list");
    fprintf(f, "_IO value arguments: checked against the recording (bring-up records, io_values[])\n");
    for (int ch = 0; ch < 3; ch++)
        fprintf(f, "venc %d at run time: %u calls, START_RECV %u, STOP_RECV %u, SEND_FRAME %u, QUERY_STATUS errors %u\n",
                ch, V[ch].rt_calls, V[ch].rt_start, V[ch].rt_stop, V[ch].rt_send, V[ch].qerr);
    fprintf(f, "frames: ticks %llu, ISP slots put %u (sync valid %u, gamma %u), stat gets %u\n", (unsigned long long)K.tick,
            K.puts, K.sync_valid_seen, K.gamma_seen, K.stat_gets);
    for (int ch = 0; ch < 3; ch++)
        fprintf(f, "venc %d: produced %u, handed out %u, released %u, dropped %u, ring mmaps %u\n", ch, V[ch].produced,
                V[ch].got, V[ch].released, V[ch].dropped, V[ch].remaps_seen);
    fprintf(f, "vpss acquires: %u %u %u\n", K.vpss_acq[0], K.vpss_acq[1], K.vpss_acq[2]);
    fprintf(f, "motor: %s\n", K.motor_log);
    fprintf(f, "exposure at exit: %u lines, again code %d\n", K.lines, K.code);
    if (failures)
        fprintf(f, "failures:\n%s", fail_log);
    fprintf(f, "RESULT %s (%d failures)\n", failures ? "FAIL" : "PASS", failures);
    if (f != stderr)
        fclose(f);
}

/* ------------------------------------------------------------------ hw.h */
static int kind_of(const char *p)
{
    static const struct { const char *p; int k; } t[] = {
        { "/dev/sys", D_SYS }, { "/dev/vb", D_VB }, { "/dev/mmz_userdev", D_MMZ }, { "/dev/logmpp", D_LOG },
        { "/dev/vi", D_VI }, { "/dev/vpss", D_VPSS }, { "/dev/venc", D_VENC }, { "/dev/isp", D_ISP },
        { "/dev/i2c-0", D_I2C }, { "/dev/stepper0", D_MOTOR }, { "/dev/mem", D_MEM } };
    for (unsigned i = 0; i < sizeof t / sizeof t[0]; i++)
        if (!strcmp(p, t[i].p))
            return t[i].k;
    return D_NONE;
}

int hw_open(const char *path, int flags)
{
    pthread_mutex_lock(&mu);
    int k = kind_of(path);
    int fl = flags & ~(O_CLOEXEC | O_LARGEFILE);
    const struct rec_call *r = expect_next(REC_OPEN, path, (uint32_t)fl);
    if (r && r->a != (uint32_t)fl)
        fail("open %s: flags 0x%x, recorded 0x%x", path, fl, r->a);
    if (k == D_MOTOR && fl != O_RDWR)                   /* both recordings: /dev/stepper0 flags 2 */
        fail("open %s: flags 0x%x, the stock app opens it O_RDWR", path, fl);
    if (k == D_MEM && C.be != MB_REGS)                  /* D11: the register read is isp.be=regs only */
        fail("open /dev/mem with isp.be %d (only regs reads the live registers)", C.be);
    int fd = -1;
    if (k == D_NONE) {
        errno = ENOENT;
    } else if (k == D_MEM && C.nomem) {                 /* regs without the registers: the vendor images, else none */
        errno = EACCES;
        C.be = K.vb_loaded ? MB_VENDOR : MB_NONE;
    } else {
        for (int i = 0; i < NFD; i++)
            if (!fds[i].used) {
                fds[i] = (struct mfd){ 1, k, fl, -1, 0, "" };
                snprintf(fds[i].path, sizeof fds[i].path, "%s", path);
                fd = FD0 + i;
                break;
            }
    }
    pthread_mutex_unlock(&mu);
    return fd;
}

int hw_close(int fd)
{
    if (fd < 0)
        return 0;
    pthread_mutex_lock(&mu);
    struct mfd *f = getfd(fd);
    if (!f) {
        fail("close of an unknown fd %d", fd);
        pthread_mutex_unlock(&mu);
        return -1;
    }
    expect_next(REC_CLOSE, f->path, 0);
    if (is_media() && seq_done) {
        if (f->kind == D_VENC && td_n < 16) teardown_events[td_n++] = TD_VENC_CLOSE;
        if (f->kind == D_MMZ && td_n < 16) teardown_events[td_n++] = TD_MMZ_CLOSE;
    }
    if (f->kind == D_VENC && f->ch >= 0 && V[f->ch].created) {
        V[f->ch].created = V[f->ch].started = 0;      /* venc_close destroys the fd's channel */
        if (V[f->ch].file >= 0) {
            munmap(V[f->ch].wmap, V[f->ch].size);
            close(V[f->ch].file);
            V[f->ch].file = -1;
            V[f->ch].wmap = NULL;
        }
    }
    /* sys_release: the module exits close this process's ISP pipe, unless its thread is marked busy */
    if (f->kind == D_SYS && K.pipe_open && !K.pipe_foreign) {
        if (K.pipe_busy)
            fail("close(/dev/sys): 0x80010013 after 500 x msleep(1): the ISP pipe is marked busy (its last WAIT_FRAME_START "
                 "returned 0) and stays open");
        else
            K.pipe_open = 0;
        kstate_save();
    }
    f->used = 0;
    pthread_mutex_unlock(&mu);
    return 0;
}

static uint32_t align_up(uint32_t v, uint32_t a) { return (v + a - 1) / a * a; }

/* VFC_MOCK_VENC_FAIL: channel 1 fails QUERY_STATUS (and polls readable) from N s after stream on */
static int venc_failing(int ch)
{
    return C.venc_fail_s > 0 && ch == 1 && K.streaming &&
           mono_us() > K.stream_on_us + (uint64_t)C.venc_fail_s * 1000000u;
}

static int venc_ioctl(struct mfd *f, unsigned long req, uint8_t *a, const struct rec_call *r)
{
    int ch = f->ch;
    struct vch *v = ch >= 0 ? &V[ch] : NULL;
    if (v && !is_media() && req != VENC_SET_CHN) {      /* run time (feeder / stream thread) */
        v->rt_calls++;
        if (req == VENC_START_RECV) v->rt_start++;
        if (req == VENC_STOP_RECV) v->rt_stop++;
        if (req == VENC_SEND_FRAME) v->rt_send++;
        if (ch == 2 && C.snap == 0 && v->rt_calls == 1)
            fail("venc 2 (MJPEG) request 0x%08lx at run time with snapshots off (DEVIATIONS.md D15)", req);
    }
    switch (req) {
    case VENC_SET_CHN:
        f->ch = (int)xm_rd32(a, 0);
        if (f->ch < 0 || f->ch > 2) { fail("VENC_SET_CHN %d", f->ch); return -1; }
        return 0;
    case VENC_CREATE_CHN:
        if (!v) return -1;
        memcpy(v->attr, a, 104);
        v->created = 1;
        v->size = align_up(xm_rd32(a, VA_BUF_SIZE), 4096);
        v->phys = ring_phys[ch];
        return 0;
    case VENC_GET_BUF_INFO:
        if (!v || !v->created) return -1;
        memset(a, 0, 32);
        xm_wr64(a, BI_PHYS, v->phys);
        xm_wr64(a, 8, 0xcd000000u + (uint32_t)ch * 0x01000000u);
        xm_wr32(a, BI_SIZE, v->size);
        xm_wr32(a, BI_PT, xm_rd32(v->attr, 0));
        xm_wr32(a, BI_VALID, 1);
        xm_wr32(a, BI_ID, v->id);
        return 0;
    case VENC_GET_CHN_ATTR:
        if (!v || !v->created) return -1;
        memcpy(a, v->attr, 104);
        return 0;
    case VENC_SET_CHN_ATTR:
        if (!v || !v->created) return -1;
        memcpy(v->attr, a, 104);
        return 0;
    case VENC_GET_RC_PARAM:
        if (!v || !v->created) return -1;
        if (r && r->out_len == 272)
            memcpy(v->rc, r->out, 272);
        memcpy(a, v->rc, 272);
        return 0;
    case VENC_SET_RC_PARAM:
        if (!v) return -1;
        memcpy(v->rc, a, 272);
        return 0;
    case VENC_START_RECV:
        if (!v || !v->created || (int32_t)xm_rd32(a, 0) != -1) { fail("VENC_START_RECV %d", (int32_t)xm_rd32(a, 0)); return -1; }
        v->started = 1;
        return 0;
    case VENC_STOP_RECV:
        if (!v) return -1;
        v->started = 0;
        return 0;
    case VENC_GET_H264_VUI:
        if (r && r->out_len == 28) memcpy(a, r->out, 28);
        else { static const uint8_t vui[28] = { 0, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0x3c };
               memcpy(a, vui, 28); }
        return 0;
    case VENC_SET_H264_VUI:
        if (xm_rd32(a, VUI_UNITS) != 1000 || xm_rd32(a, VUI_SCALE) != 40000 || a[VUI_TIMING] != 1)
            fail("VENC_SET_H264_VUI: timing %u %u/%u", a[VUI_TIMING], xm_rd32(a, VUI_UNITS), xm_rd32(a, VUI_SCALE));
        return 0;
    case VENC_QUERY_STATUS:
        if (!v) return -1;
        if (venc_failing(ch)) {
            v->qerr++;
            return (int)0x80010012u;
        }
        memset(a, 0, 88);
        if (v->qn > 0 && !v->q[v->qh].out)
            xm_wr32(a, QS_CUR_PACKS, (uint32_t)v->q[v->qh].npk);
        xm_wr32(a, 8, (uint32_t)v->qn);
        return 0;
    case VENC_GET_STREAM: {
        if (!v) return -1;
        if (xm_rd32(a, GS_TIMEOUT) != 1)
            fail("VENC_GET_STREAM: timeout %u (the vendor passes 1)", xm_rd32(a, GS_TIMEOUT));
        if (v->qn == 0 || v->q[v->qh].out)
            return (int)0x8001000cu;
        struct pending *p = &v->q[v->qh];
        if (xm_rd32(a, GS_NPACKS) < (uint32_t)p->npk)
            return (int)0x80010001u;          /* the kernel: capacity below the frame's packs */
        uint8_t *dst = (uint8_t *)(uintptr_t)xm_rd32(a, GS_PACKS);
        if (!dst) return (int)0x80010001u;
        memcpy(dst, p->pk, (size_t)p->npk * PK_SIZE);
        xm_wr32(a, GS_NPACKS, (uint32_t)p->npk);
        xm_wr32(a, GS_SEQ, p->seq);
        p->out = 1;
        v->got++;
        return 0;
    }
    case VENC_RELEASE_STREAM: {
        if (!v || v->qn == 0 || !v->q[v->qh].out) { fail("RELEASE_STREAM without a frame out (venc %d)", ch); return -1; }
        struct pending *p = &v->q[v->qh];
        uint8_t *pk = (uint8_t *)(uintptr_t)xm_rd32(a, 0);
        if (xm_rd32(a, 4) != (uint32_t)p->npk || xm_rd32(a, 8) != p->seq)
            fail("RELEASE_STREAM venc %d: count %u seq %u, GET_STREAM gave %d / %u", ch, xm_rd32(a, 4), xm_rd32(a, 8), p->npk, p->seq);
        else if (!pk || memcmp(pk, p->pk, (size_t)p->npk * PK_SIZE))
            fail("RELEASE_STREAM venc %d: the pack descriptors were changed", ch);
        v->qh = (v->qh + 1) % 16;
        v->qn--;
        v->released++;
        return 0;
    }
    case VENC_SEND_FRAME: {
        if (!v) return -1;
        if (xm_rd32(a, 0) != 1000)
            fail("SEND_FRAME: timeout %u", xm_rd32(a, 0));
        for (int i = 4; i < 48; i++)
            if (a[i]) { fail("SEND_FRAME: byte +%d not zero", i); break; }
        if (!K.frame_held[1] || memcmp(a + 48, K.frame_out[1], VF_FRAME_SIZE))
            fail("SEND_FRAME venc %d: +48 is not the acquired VPSS(1,1) frame", ch);
        if (ch == 2 && !v->started)
            fail("SEND_FRAME to venc 2 while it does not receive (no START_RECV since its STOP_RECV)");
        if (ch == 0)
            fail("SEND_FRAME to venc 0 (fed by the SYS_BIND of VPSS(1,0))");
        if (ch == 1 || ch == 2)
            produce(ch);
        return 0;
    }
    }
    fail("venc request 0x%08lx not modelled", req);
    return -1;
}

static int vpss_ioctl(struct mfd *f, unsigned long req, uint8_t *a)
{
    switch (req) {
    case VPSS_INIT: K.vpss_init = 1; return 0;
    case VPSS_EXIT:
        if (is_media() && seq_done && td_n < 16) teardown_events[td_n++] = TD_VPSS_EXIT;
        K.vpss_init = K.vpss_on = 0;
        return 0;
    case VPSS_BIND_FD: f->bound = xm_rd32(a, 0); return 0;
    case VPSS_CREATE_PIPE: case VPSS_SET_OCHN_CFG: case VPSS_ENABLE_OCHN: return 0;
    case VPSS_START_PIPE: K.vpss_on = 1; return 0;
    case VPSS_ACQUIRE: {
        int ch = (int)(f->bound & 0xff);
        if (ch > 2 || (f->bound >> 16) != 1) { fail("VPSS_ACQUIRE on 0x%x", f->bound); return -1; }
        if (K.frame_held[ch]) { fail("VPSS_ACQUIRE (1,%d): the previous frame was not released", ch); return -1; }
        uint64_t seen = K.tick;
        if (!K.vpss_on || wait_tick(&seen, (int)xm_rd32(a, 0)) != 0)
            return (int)0x8001000eu;
        uint8_t *fr = (uint8_t *)(uintptr_t)xm_rd32(a, 4);
        uint8_t *m = K.frame_out[ch];
        memset(m, 0, VF_FRAME_SIZE);
        uint32_t w = ch == 1 ? 960 : 640, h = ch == 1 ? 720 : 360;
        uint32_t y = 0x3d81c000u + (K.time_ref[ch] / 2 % 5) * 0x100000u;
        xm_wr32(m, 0, K.time_ref[ch]);
        xm_wr32(m, 4, w);
        xm_wr32(m, 8, h);
        xm_wr64(m, 16, y); xm_wr64(m, 24, y); xm_wr64(m, 32, y); xm_wr64(m, 40, y + w * h);
        xm_wr32(m, 56, w); xm_wr32(m, 60, w);
        xm_wr64(m, 96, mono_us());
        xm_wr64(m, 112, 0x3dd0e000u); xm_wr64(m, 120, 0x3dd0e058u);
        xm_wr32(m, 136, 0xc5000000u); xm_wr32(m, 140, 0xc5000100u);
        xm_wr32(m, 152, (uint32_t)ch); xm_wr32(m, 156, 9);
        K.time_ref[ch] += 2;
        if (fr) memcpy(fr, m, VF_FRAME_SIZE);
        K.frame_held[ch] = 1;
        K.vpss_acq[ch]++;
        return 0;
    }
    case VPSS_RELEASE: {
        int ch = (int)(f->bound & 0xff);
        if (ch > 2 || !K.frame_held[ch]) { fail("VPSS_RELEASE without a frame"); return -1; }
        if (memcmp(a, K.frame_out[ch], VF_FRAME_SIZE))
            fail("VPSS_RELEASE (1,%d): the frame differs from the acquired one", ch);
        K.frame_held[ch] = 0;
        return 0;
    }
    }
    fail("vpss request 0x%08lx not modelled", req);
    return -1;
}

static int isp_ioctl(unsigned long req, uint8_t *a)
{
    switch (req) {
    case ISP_BIND_FD: case ISP_SET_PIPE_ATTR: case ISP_LOCK: case ISP_UNLOCK: return 0;
    case ISP_OPEN_PIPE:
        K.pipe_open = 1;
        K.pipe_foreign = K.pipe_busy = K.frame_pending = 0;
        kstate_save();
        return 0;
    case ISP_GET_STAT_BUFF_INFO:
        memset(a, 0, 32);
        xm_wr64(a, 0, ST_PHYS); xm_wr32(a, 8, ST_SIZE); xm_wr32(a, 12, 2);
        xm_wr64(a, 16, FST_PHYS); xm_wr32(a, 24, 8); xm_wr32(a, 28, 1);
        return 0;
    case ISP_GET_PROC_BUFF_INFO:
        memset(a, 0, 16);
        xm_wr64(a, 0, PROC_PHYS); xm_wr32(a, 8, 0x4000);
        return 0;
    case ISP_GET_ALG_BUFF_INFO:
        memset(a, 0, 32);
        xm_wr64(a, 0, BE_PHYS); xm_wr32(a, 8, BE_SLOT_SIZE); xm_wr32(a, 12, 5);
        xm_wr64(a, 16, FE_PHYS); xm_wr32(a, 24, 0x100); xm_wr32(a, 28, 1);
        return 0;
    case ISP_GET_ALG_BUFF:
        if (K.alg_out) { fail("ISP_GET_ALG_BUFF twice without PUT"); return -1; }
        memset(a, 0, 32);
        xm_wr32(a, 0, K.alg_idx);
        xm_wr32(a, 4, 0xc007a935u);
        xm_wr64(a, 8, BE_PHYS + K.alg_idx * BE_SLOT_SIZE);
        xm_wr32(a, 20, 0xc007a935u);
        xm_wr64(a, 24, FE_PHYS);
        memcpy(K.last_alg, a, 32);
        K.alg_out = 1;
        return 0;
    case ISP_PUT_ALG_BUFF:
        if (!K.alg_out || memcmp(a, K.last_alg, 32)) { fail("ISP_PUT_ALG_BUFF: not the GET_ALG_BUFF answer"); return -1; }
        K.alg_out = 0;
        consume_slot(K.alg_idx);
        K.alg_idx = (K.alg_idx + 1) % 5;
        return 0;
    case ISP_WAIT_FRAME_START: {                     /* drv_isp_pipe_wait_frame_start */
        uint64_t seen = K.tick;
        if (K.pipe_busy) {
            K.pipe_busy = 0;
            kstate_save();
        }
        if (!K.streaming) {
            pthread_mutex_unlock(&mu);
            usleep(75000);
            pthread_mutex_lock(&mu);
            return (int)ISP_FRAME_TIMEOUT;
        }
        if (!K.frame_pending && wait_tick(&seen, 75) != 0)
            return (int)ISP_FRAME_TIMEOUT;
        K.frame_pending = 0;
        K.pipe_busy = 1;
        kstate_save();
        if (C.kill9_s > 0 && mono_us() > K.stream_on_us + (uint64_t)C.kill9_s * 1000000u)
            kill(getpid(), SIGKILL);
        return 0;
    }
    case ISP_GET_STAT_BUFF: {
        if (K.stat_out) { fail("ISP_GET_STAT_BUFF twice without PUT"); return -1; }
        struct map *m = map_by_phys(ST_PHYS);
        memset(a, 0, 32);
        xm_wr32(a, 0, K.stat_idx);
        xm_wr32(a, 4, ST_SIZE);
        xm_wr64(a, 8, ST_PHYS + K.stat_idx * ST_SIZE);
        xm_wr32(a, 20, 8);
        xm_wr64(a, 24, FST_PHYS);
        if (m)
            fill_stats(m->va + K.stat_idx * ST_SIZE, K.stat_idx);
        memcpy(K.last_stat, a, 32);
        K.stat_out = 1;
        K.stat_gets++;
        return 0;
    }
    case ISP_PUT_STAT_BUFF:
        if (!K.stat_out || memcmp(a, K.last_stat, 32)) { fail("ISP_PUT_STAT_BUFF: not the GET_STAT_BUFF answer"); return -1; }
        K.stat_out = 0;
        K.stat_idx ^= 1;
        return 0;
    }
    fail("isp request 0x%08lx not modelled", req);
    return -1;
}

static int sys_ioctl(unsigned long req, uint8_t *a)
{
    switch (req) {
    case SYS_EXIT:
        if (is_media() && seq_done && td_n < 16) teardown_events[td_n++] = TD_SYS_EXIT;
        K.sys_init = 0;
        return 0;
    case SYS_INIT: K.sys_init = 1; return 0;
    case SYS_SET_OSD_LINK: case SYS_SET_YUV2RGB_LINK: return 0;
    case SYS_BIND:
        if (xm_rd32(a, 0) != 9 || xm_rd32(a, 4) != 1 || xm_rd32(a, 8) != 0 || xm_rd32(a, 12) != 18)
            fail("SYS_BIND: not VPSS(1,0) -> VENC");
        K.bound = 1;
        return 0;
    case SYS_MOD_CTRL: {
        uint32_t id = xm_rd32(a, 0), op = xm_rd32(a, 4), val = xm_rd32(a, 8);
        if (id == 9 && op == 0x3c) { if (val) K.clk_on = 1; else K.clk_off = 1; }
        else if (id == 9 && op == 0x3d) { if (val != 24000000u) fail("sensor clock %u", val); }
        else if (id == 0x3f && op == 0x79) {
            if (val) { K.rst_on = 1; K.rst_on_us = mono_us(); }
            else {
                if (!K.rst_on || mono_us() - K.rst_on_us < 200)
                    fail("sensor reset released after %llu us (>= 200 us required)", (unsigned long long)(mono_us() - K.rst_on_us));
                K.clock_ok = K.clk_off && K.clk_on;
            }
        } else if (id == 9 && op == 0x3e) { xm_wr32(a, 8, 24000000u); }
        else fail("SYS_MOD_CTRL {%u, 0x%x, %u}: not the enable_sensor sequence", id, op, val);
        return 0;
    }
    }
    fail("sys request 0x%08lx not modelled", req);
    return -1;
}

static int mmz_ioctl(unsigned long req, uint8_t *a)
{
    switch (req) {
    case MMB_USER_REMAP: case MMB_USER_REMAP_CACHED: {
        uint32_t ph = xm_rd32(a, MMB_PHYS), sz = xm_rd32(a, MMB_SIZE);
        if (!ph || !sz || xm_rd32(a, MMB_PROT) != MMB_PROT_APP) { fail("MMB_USER_REMAP phys 0x%x size %u prot 0x%x", ph, sz, xm_rd32(a, MMB_PROT)); return -1; }
        for (int i = 0; i < 32; i++)
            if (!maps[i].used) {
                size_t len = align_up(sz, 4096);
                uint8_t *va = map_new(len);
                if (!va) return -1;
                maps[i] = (struct map){ 1, ph, sz, va, len };
                xm_wr32(a, MMB_VA, (uint32_t)(uintptr_t)va);
                return 0;
            }
        return -1;
    }
    case MMB_USER_UNMAP: {
        uint32_t va = xm_rd32(a, MMB_VA);
        for (int i = 0; i < 32; i++)
            if (maps[i].used && (uint32_t)(uintptr_t)maps[i].va == va) {
                munmap(maps[i].va, maps[i].len);
                maps[i].used = 0;
                return 0;
            }
        fail("MMB_USER_UNMAP of an unknown address 0x%x", va);
        return -1;
    }
    case MMB_FLUSH_DCACHE_DIRTY: {
        uint32_t ph = xm_rd32(a, 0), va = xm_rd32(a, 4), sz = xm_rd32(a, 8);
        struct map *m = map_by_phys(ph);
        if (!m || (uint32_t)(uintptr_t)m->va + (ph - m->phys) != va || ph - m->phys + sz > m->size)
            fail("FLUSH_DCACHE_DIRTY {0x%x, 0x%x, %u} does not match a mapping", ph, va, sz);
        return 0;
    }
    }
    fail("mmz request 0x%08lx not modelled", req);
    return -1;
}

static int ioctl_model(struct mfd *f, unsigned long req, uint8_t *a, unsigned sz, const struct rec_call *r);

int hw_ioctl(int fd, unsigned long req, void *arg)
{
    pthread_mutex_lock(&mu);
    struct mfd *f = getfd(fd);
    if (!f) {
        pthread_mutex_unlock(&mu);
        errno = EBADF;
        return -1;
    }
    unsigned sz = (unsigned)(req >> 16) & 0x3fff;
    uint8_t *a = arg;
    int ret = 0;
    if (f->kind == D_I2C && req == I2C_RDWR_REQ) {
        struct m { uint16_t addr, flags, len; uint8_t *buf; } *msgs = *(struct m **)arg;
        uint32_t n = *(uint32_t *)((uint8_t *)arg + sizeof(void *));
        if (n != 2 || msgs[0].len != 2 || msgs[1].len != 1 || !(msgs[1].flags & 1) || msgs[0].addr != 0x30) {
            fail("I2C_RDWR shape");
            ret = -1;
        } else {
            uint16_t reg = (uint16_t)(msgs[0].buf[0] << 8 | msgs[0].buf[1]);
            const struct rec_call *r = expect_next(REC_I2CRD, "/dev/i2c-0", reg);
            msgs[1].buf[0] = K.reg[reg];
            if (r && r->out_len == 1 && r->out[0] != K.reg[reg])
                fail("I2C read %04x: model %02x recorded %02x", reg, K.reg[reg], r->out[0]);
            ret = 2;
        }
        pthread_mutex_unlock(&mu);
        return ret;
    }
    if (f->kind == D_ISP && req == ISP_OPEN_PIPE && K.pipe_open) {      /* not a recorded step: an open pipe in the way */
        K.pipe_exists++;
        pthread_mutex_unlock(&mu);
        return (int)ISP_PIPE_EXISTS;
    }
    const struct rec_call *r = expect_next(REC_IOCTL, f->path, (uint32_t)req);
    if (r && r->in_len)
        check_in(r, a, (int)sz);
    else if (r)
        occurrence(r->name);
    if (!sz && !(req >> 30))
        fail("_IO request 0x%08lx on %s through hw_ioctl: the kernel would get a pointer as its value", req, f->path);
    ret = ioctl_model(f, req, a, sz, r);
    pthread_mutex_unlock(&mu);
    if (ret < 0 && ret != -1)
        return ret;
    if (ret == -1)
        errno = EINVAL;
    return ret;
}

/* the device models (mu held); r = the bring-up record this call matched, or NULL */
static int ioctl_model(struct mfd *f, unsigned long req, uint8_t *a, unsigned sz, const struct rec_call *r)
{
    int ret = 0;
    switch (f->kind) {
    case D_VB:
        if (req == VB_GET_BUFFER_CONFIG) {
            uint32_t w = xm_rd32(a, 16), h = xm_rd32(a, 20), al = xm_rd32(a, 24) ? xm_rd32(a, 24) : 16;
            uint32_t stride = align_up(w, al), luma = stride * h, total = luma * 3 / 2;
            xm_wr32(a, 28, total); xm_wr32(a, 48, total); xm_wr32(a, 52, luma); xm_wr32(a, 56, stride);
            if (r && r->out_len == 64 && w == xm_rd32(r->in, 16) && memcmp(a, r->out, 64))
                fail("VB_GET_BUFFER_CONFIG %ux%u: model differs from the recorded reply", w, h);
        } else if (req == VB_EXIT) {
            if (is_media() && seq_done && td_n < 16) teardown_events[td_n++] = TD_VB_EXIT;
            K.vb_cfg = 0;
        } else if (req == VB_SET_CONFIG) {
            K.vb_cfg = 1;
        } else {
            fail("vb request 0x%08lx", req);
            ret = -1;
        }
        break;
    case D_SYS: ret = sys_ioctl(req, a); break;
    case D_MMZ: ret = mmz_ioctl(req, a); break;
    case D_LOG:
        if (req == LOGMPP_GET_BUF_INFO) {
            memset(a, 0, 16);
            xm_wr64(a, 0, 0x3c301000u); xm_wr32(a, 8, 0x1000); xm_wr32(a, 12, 1);
        } else ret = -1;
        break;
    case D_VI:
        if (req == VI_INIT) K.vi_init = 1;
        else if (req == VI_EXIT) {
            if (is_media() && seq_done && td_n < 16) teardown_events[td_n++] = TD_VI_EXIT;
            if (K.vi_on && K.tick)
                K.frame_pending = 1;   /* the last frame start, which nobody waited for (on the camera the teardown
                                          takes longer than a frame): the next WAIT returns 0 once more */
            K.vi_init = K.vi_on = 0;
        } else if (req == VI_START_PIPE) {
            /* vf-vi-crash regression guard: in online mode xm_vi.ko hal_vi_viproc_online_config
               dereferences uninitialized kmalloc'd be_ctrl_args if no BE slot has been put yet */
            if (K.puts == 0)
                fail("VI_START_PIPE called before any ISP_PUT_ALG_BUFF (crashes xm_vi.ko hal_vi_viproc_online_config)");
        } else if (req == VI_ENABLE_CHN) K.vi_on = 1;
        else if (req == VI_GET_PIPE_CONFIG) { if (r && r->out_len == 48) memcpy(a, r->out, 48); }
        else if (req == VI_BIND_FD) f->bound = xm_rd32(a, 0);
        break;
    case D_VPSS: ret = vpss_ioctl(f, req, a); break;
    case D_VENC: ret = venc_ioctl(f, req, a, r); break;
    case D_ISP: ret = isp_ioctl(req, a); break;
    default:
        fail("ioctl 0x%08lx on %s not modelled", req, f->path);
        ret = -1;
    }
    if (r && r->out_len && ret == 0 && (req >> 30) & 2) {
        /* replies that are not modelled above come from the recording: compare where both exist */
        if (req == ISP_GET_STAT_BUFF_INFO || req == ISP_GET_ALG_BUFF_INFO || req == ISP_GET_PROC_BUFF_INFO ||
            req == LOGMPP_GET_BUF_INFO) {
            for (int i = 0; i < r->out_len && i < (int)sz; i++)
                if (a[i] != r->out[i]) { fail("%s: model reply differs from the recording at +%d", r->name, i); break; }
        }
    }
    return ret;
}

int hw_ioctl_val(int fd, unsigned long req, unsigned long val)
{
    pthread_mutex_lock(&mu);
    struct mfd *f = getfd(fd);
    if (!f) {
        pthread_mutex_unlock(&mu);
        errno = EBADF;
        return -1;
    }
    if (f->kind == D_I2C && req == I2C_SLAVE_FORCE_REQ) {
        const struct rec_call *r = expect_next(REC_I2CSLAVE, "/dev/i2c-0", I2C_SLAVE_FORCE_REQ);
        if (val != 0x30 || (r && r->b != val))
            fail("I2C_SLAVE_FORCE 0x%lx", val);
        pthread_mutex_unlock(&mu);
        return 0;
    }
    if ((req >> 16) & 0x3fff) {
        fail("hw_ioctl_val with request 0x%08lx, which has an argument size", req);
        pthread_mutex_unlock(&mu);
        errno = EINVAL;
        return -1;
    }
    if (f->kind == D_ISP && req == ISP_CLOSE_PIPE) {   /* D18: only for a pipe a dead process left open */
        if (!K.pipe_open || !K.pipe_foreign || !K.pipe_exists || val)
            fail("ISP_CLOSE_PIPE(%lu): only after ISP_OPEN_PIPE answered 0x80010010 for a dead process's pipe", val);
        K.pipe_open = K.pipe_foreign = 0;
        K.pipe_closes++;
        kstate_save();
        pthread_mutex_unlock(&mu);
        return 0;
    }
    /* the value argument: a bring-up call against its reference record, every other call (ISP
       thread, feeder, teardown) against the value the stock app passed for this request */
    const struct rec_call *r = expect_next(REC_IOCTL, f->path, (uint32_t)req);
    if (r) {
        occurrence(r->name);
        if (r->b != val)
            fail("%s: value argument 0x%lx, recorded 0x%x", r->name, val, r->b);
    } else if (val != io_value_of((uint32_t)req)) {
        fail("_IO 0x%08lx on %s: value argument 0x%lx, the stock app passes 0x%lx", req, f->path, val,
             io_value_of((uint32_t)req));
    }
    int ret = ioctl_model(f, req, NULL, 0, r);
    pthread_mutex_unlock(&mu);
    if (ret < 0 && ret != -1)
        return ret;
    if (ret == -1)
        errno = EINVAL;
    return ret;
}

ssize_t hw_write(int fd, const void *buf, size_t n)
{
    pthread_mutex_lock(&mu);
    struct mfd *f = getfd(fd);
    ssize_t ret = -1;
    if (f && f->kind == D_I2C && n == 3) {
        const uint8_t *b = buf;
        uint16_t reg = (uint16_t)(b[0] << 8 | b[1]);
        if (i2c_i < 186 && !strcmp(role, "media")) {
            if (i2c_i >= rec_i2c_run2_n || rec_i2c_run2[i2c_i].reg != reg || rec_i2c_run2[i2c_i].val != b[2]) {
                if (!i2c_bad++)
                    fail("sensor write %d: %04x=%02x, the recording has %04x=%02x", i2c_i, reg, b[2],
                         rec_i2c_run2[i2c_i].reg, rec_i2c_run2[i2c_i].val);
            }
            i2c_i++;
        } else {
            static const uint16_t ae[6] = { 0x3101, 0x3100, 0x4007, 0x3102, 0x401d, 0x4003 };
            int ok = 0;
            for (int k = 0; k < 6; k++) ok |= ae[k] == reg;
            if (!ok)
                fail("sensor write %04x=%02x after the bring-up (only the 6 AE registers may change)", reg, b[2]);
            K.i2c_ae_writes++;
            i2c_after++;
        }
        K.reg[reg] = b[2];
        if (reg == 0x3006) {
            if (b[2] == 0x00 && !K.streaming) { K.streaming = 1; K.stream_on_us = mono_us(); }
            else if (b[2] == 0x02) K.streaming = 0;
        }
        if (reg == 0x3100 || reg == 0x3101 || reg == 0x3102) {
            K.lines = (uint32_t)K.reg[0x3100] << 8 | K.reg[0x3101];
            K.code = K.reg[0x3102];
        }
        ret = 3;
    } else if (f && f->kind == D_MOTOR) {
        const char *c = buf;
        if (n == 3 && c[0] == '6' && c[1] == ' ' && (c[2] == '0' || c[2] == '1')) {
            int on = c[2] - '0';
            if (K.ir >= 0 && K.ir != on) {
                K.tr[on].tick = K.tick;
                K.tr[on].n = 0;
            }
            K.ir = on;
            size_t l = strlen(K.motor_log);
            snprintf(K.motor_log + l, sizeof K.motor_log - l, "\"6 %c\" ", c[2]);
            ret = 3;
        } else {
            fail("motor write of %zu bytes: only \"6 0\" / \"6 1\" allowed", n);
        }
    } else {
        fail("write of %zu bytes to %s", n, devname_of(f));
    }
    pthread_mutex_unlock(&mu);
    return ret;
}

ssize_t hw_read(int fd, void *buf, size_t n)
{
    (void)fd; (void)buf; (void)n;
    fail("hw_read is not used by vf-capture");
    return -1;
}

void *hw_mmap(size_t len, int prot, int flags, int fd, uint64_t off)
{
    pthread_mutex_lock(&mu);
    struct mfd *f = getfd(fd);
    void *ret = MAP_FAILED;
    if (f && f->kind == D_MEM) {
        if (off != BE_REG_BASE || len != BE_REG_SPAN || prot != PROT_READ)
            fail("/dev/mem mmap 0x%llx len 0x%zx prot %d: only the BE registers read-only", (unsigned long long)off, len, prot);
        uint8_t *p = map_new(len);
        if (p) {
            for (size_t i = 0; i < len / 4; i++)
                xm_wr32(p, (unsigned)(4 * i), 0x00010000u | (uint32_t)(i & 0xffff));
            xm_wr32(p, 0x301022a8u - BE_REG_BASE, 0x01000100u);
            xm_wr32(p, 0x301022acu - BE_REG_BASE, 0x01000100u);
            K.regs_mapped = 1;
            ret = p;
        }
    } else if (f && f->kind == D_VENC && (f->flags & O_DSYNC)) {
        int ch = -1;
        for (int i = 0; i < 3; i++)
            if (V[i].created && V[i].phys == off)
                ch = i;
        const struct rec_call *r = expect_next(REC_MMAP, "/dev/venc", (uint32_t)len);
        if (ch < 0 || len != 2u * V[ch].size || prot != (PROT_READ | PROT_WRITE) || !(flags & MAP_SHARED)) {
            fail("venc mmap len 0x%zx at 0x%llx: not 2 x a stream ring at its phys, RW, shared", len, (unsigned long long)off);
        } else {
            if (r && r->b != off)
                fail("venc mmap offset 0x%llx, recorded 0x%x", (unsigned long long)off, r->b);
            struct vch *v = &V[ch];
            if (v->file < 0) {
                char p[] = "/tmp/vfc-mock-ring-XXXXXX";
                v->file = mkstemp(p);
                if (v->file >= 0) {
                    unlink(p);
                    if (ftruncate(v->file, v->size) != 0) fail("ftruncate");
                    v->wmap = mmap(NULL, v->size, PROT_READ | PROT_WRITE, MAP_SHARED, v->file, 0);
                    v->wpos = (uint32_t)(v->size - 1000);      /* start near the end: the first AUs wrap */
                }
            }
            uint8_t *base = mmap(NULL, len, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_32BIT, -1, 0);
            if (base != MAP_FAILED &&
                mmap(base, v->size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, v->file, 0) != MAP_FAILED &&
                mmap(base + v->size, v->size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, v->file, 0) != MAP_FAILED) {
                v->remaps_seen++;
                v->user_map = base;
                v->user_len = len;
                ret = base;
            }
        }
    } else {
        fail("mmap on %s", devname_of(f));
    }
    pthread_mutex_unlock(&mu);
    return ret;
}

int hw_munmap(void *addr, size_t len)
{
    pthread_mutex_lock(&mu);
    for (int ch = 0; ch < 3; ch++)
        if (V[ch].user_map == addr) {
            if (len != V[ch].user_len) fail("munmap of the venc ring %d with length 0x%zx", ch, len);
            V[ch].user_map = NULL;
        }
    pthread_mutex_unlock(&mu);
    return munmap(addr, len);
}

int hw_poll(struct pollfd *pf, unsigned n, int timeout_ms)
{
    pthread_mutex_lock(&mu);
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    ts.tv_sec += timeout_ms / 1000;
    ts.tv_nsec += (long)(timeout_ms % 1000) * 1000000L;
    if (ts.tv_nsec >= 1000000000L) { ts.tv_sec++; ts.tv_nsec -= 1000000000L; }
    int ready = 0;
    for (;;) {
        ready = 0;
        for (unsigned i = 0; i < n; i++) {
            struct mfd *f = getfd(pf[i].fd);
            pf[i].revents = 0;
            if (!f || f->kind != D_VENC || f->ch < 0) { fail("poll on a non-venc fd"); pf[i].revents = POLLNVAL; ready++; continue; }
            if (f->ch == 2 && C.snap == 0 && !V[2].rt_calls++)
                fail("poll on venc 2 (MJPEG) with snapshots off (DEVIATIONS.md D15)");
            if ((V[f->ch].qn > 0 && !V[f->ch].q[V[f->ch].qh].out) || venc_failing(f->ch)) { pf[i].revents = POLLIN; ready++; }
        }
        if (ready || quit)
            break;
        if (pthread_cond_timedwait(&cv, &mu, &ts) != 0)
            break;
    }
    pthread_mutex_unlock(&mu);
    return ready;
}

void hw_usleep(unsigned us)
{
    struct timespec t = { (time_t)(us / 1000000u), (long)(us % 1000000u) * 1000L };
    while (nanosleep(&t, &t) != 0 && errno == EINTR)
        ;
}

const char *hw_strerr(int ret, int err)
{
    static __thread char b[48];
    if (ret == -1)
        snprintf(b, sizeof b, "%s", strerror(err));
    else
        snprintf(b, sizeof b, "0x%08x", (unsigned)ret);
    return b;
}
