/* SPDX-License-Identifier: MIT */
/*
 * test_isp.c - the real ISP thread (src/isp.c, with algo.c, bebase.c, pqbin.c, conf.c) in closed loop
 * with a camera model on a virtual clock: no device, no threads, no waiting. The model is the kernel's
 * slot / sync pipeline as disassembled from xm_isp.ko:
 *   frame start k  takes the newest slot handed over (k-1: drv_isp_alg_req_be_args), pushes its sync block
 *                  into the queue (drv_isp_sync_route), writes the sensor records with update = 1 of the
 *                  block before it (delay max 3 - delay_frame_num 2, drv_isp_sync_config_sensor) and uses
 *                  the ISP gain of the block before that
 *   statistics     of frame k are read after frame start k+1, and only frames that had a slot have any
 *                  (drv_isp_stat_fmt_be_statistics needs the attribute drv_isp_alg_get_be_args queues)
 * A sensor write takes effect 1 or 2 frames later: a decision is seen 4 or 5 frames after it. The scene is
 * run3's lit room: luma per exposure unit by day and under the IR LED, the IR-cut moving for 150 ms.
 * Checked: the exposure around the day/night switches and light steps (no overshoot, no ringing), what it
 * regulates, the WB gains across a night, no exposure jump without statistics, what isp.be=regs does without /dev/mem,
 * isp.be=none, the frame information in every slot, the status text's size.
 * usage: test_isp <stock data dir> <sdimage/vf/capture dir>
 */
#include "../src/isp.c"

struct vfc G;
int g_loglevel = L_INFO;
_Atomic int g_ir_state = -1;

static int fails, checks, verbose;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static const char *data_dir, *cap_dir;
static char logbuf[8192];                       /* the W and E lines of the run */
void vlog(int level, const char *fmt, ...)
{
    char b[640];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    size_t l = strlen(logbuf);
    if (level <= L_WARN && l + strlen(b) + 4 < sizeof logbuf)
        snprintf(logbuf + l, sizeof logbuf - l, "%c %s\n", level == L_ERR ? 'E' : 'W', b);
    if (verbose)
        fprintf(stderr, "    %s\n", b);
}
void cctv_log(const char *fmt, ...) { (void)fmt; }
void vfc_kmsg(const char *fmt, ...) { (void)fmt; }

/* ------------------------------------------------------------------ the camera model */
#define NF 1200
struct blk { int valid; uint8_t upd[6], data[6]; uint32_t gain; };
struct ex { uint32_t lines; int code; double gain; int stat; };
static struct {
    /* the run's settings */
    int lat, frames, nomem, nostat;             /* sensor latency 1 / 2; length; no /dev/mem; no statistics at all */
    double sd, sn;                              /* luma per exposure unit, day / IR night */
    double rg, bg;                              /* raw ratios of the scene by day */
    double lamp;                                /* this share of the pixels is 8 x as bright as the rest */
    void (*hook)(int frame);
    /* state */
    uint64_t t_ms;
    int frame, slot, newest, taken, ir;
    double ir_ms;
    struct blk put, q[6];
    uint8_t reg_lines[2], reg_code;
    struct ex cur, fin, regp;
    uint8_t prev[6];
    uint32_t puts, i2c;
    /* per frame */
    double luma[NF + 8], target[NF + 8];
    uint32_t lines[NF + 8];
    int dn[NF + 8];
    uint32_t wb[NF + 8][2];
    int fi_bad;
} M;
static uint8_t be[5 * BE_SLOT_SIZE], fe[0x100], st[2 * ST_SIZE], regs_page[BE_REG_SPAN];

uint64_t now_ms(void) { return M.t_ms; }
int motor_ir(int on)
{
    if (on != M.ir) {
        M.ir = on;
        M.ir_ms = (double)M.t_ms;
    }
    atomic_store(&g_ir_state, on);
    return 0;
}

static void statistics(void)
{
    memset(st, 0, ST_SIZE);
    /* the optical change: from 14 ms (the motor write) to 150 ms after it, seen a frame later */
    double f = ((double)M.t_ms - M.ir_ms - 50.0 - 14.0) / 136.0;
    f = f < 0 ? 0 : f > 1 ? 1 : f;
    double s = M.ir ? M.sd + (M.sn - M.sd) * f : M.sn + (M.sd - M.sn) * f;
    double luma = s * M.fin.lines * (mis_again_x1024(M.fin.code) / 1024.0) * M.fin.gain;
    if (M.frame < NF + 8)
        M.luma[M.frame] = luma;
    if (!M.fin.stat || M.nostat)
        return;
    luma = luma > 255 ? 255 : luma;
    double hi = 8 * luma > 255 ? 255 : 8 * luma;
    for (int i = 0; i < 256; i++)
        xm_wr32(st, ST_HIST + 16u * (unsigned)i, (uint32_t)(40000.0 * ((1 - M.lamp) * exp(-(i - luma) * (i - luma) / 32.0) +
                                                                       M.lamp * exp(-(i - hi) * (i - hi) / 32.0))));
    double rg = M.ir ? 0.912 : M.rg, bg = M.ir ? 0.752 : M.bg;
    xm_wr16(st, ST_ROWS, 8);
    xm_wr16(st, ST_COLS, 12);
    for (unsigned k = 0; k < 96; k++) {
        unsigned o = ST_ZONES + k / 12 * ST_ZONE_ROW_STRIDE + k % 12 * 16u;
        double g = (luma < 12 ? 12 : luma > 200 ? 200 : luma) * 256.0;
        xm_wr32(st, o, (uint32_t)(g * rg));
        xm_wr32(st, o + 4, (uint32_t)g);
        xm_wr32(st, o + 8, (uint32_t)(g * bg));
        xm_wr32(st, o + 12, (uint32_t)g);
    }
    xm_wr64(st, ST_GROUP_A, (uint64_t)(luma * 2e6 * rg));
    xm_wr64(st, ST_GROUP_A + 8, (uint64_t)(luma * 2e6));
    xm_wr64(st, ST_GROUP_A + 16, (uint64_t)(luma * 2e6 * bg));
    xm_wr32(st, ST_COUNT_C, 100000);
}

static void frame_start(void)
{
    M.fin = M.cur;
    struct ex r = { (uint32_t)M.reg_lines[0] << 8 | M.reg_lines[1], M.reg_code, 1.0, 0 };
    M.cur = M.lat == 2 ? M.regp : r;
    M.cur.gain = 1.0;
    M.cur.stat = 0;
    M.regp = r;
    if (!M.put.valid)
        return;
    memmove(&M.q[1], &M.q[0], 5 * sizeof M.q[0]);
    M.q[0] = M.put;
    M.taken = M.cur.stat = 1;
    if (M.q[1 + M.lat].valid)
        M.cur.gain = M.q[1 + M.lat].gain / 4096.0;
    for (int k = 0; k < 6 && M.q[1].valid; k++)
        if (M.q[1].upd[k]) {
            if (be_sync_regs[k] == 0x3100) M.reg_lines[0] = M.q[1].data[k];
            if (be_sync_regs[k] == 0x3101) M.reg_lines[1] = M.q[1].data[k];
            if (be_sync_regs[k] == 0x3102) M.reg_code = M.q[1].data[k];
        }
}

static void put_slot_seen(const uint8_t *s)
{
    struct blk b;
    memset(&b, 0, sizeof b);
    b.valid = 1;
    b.gain = xm_rd32(s, BE_SYNC_GAIN);
    for (int k = 0; k < 6; k++) {
        b.upd[k] = (uint8_t)(xm_rd32(s, be_rec_off(k)) || (M.put.valid && !M.taken && M.put.upd[k]));
        b.data[k] = (uint8_t)xm_rd32(s, be_rec_off(k) + 24);
    }
    M.put = b;
    M.taken = 0;
    M.puts++;
    if (M.frame < NF + 8) {
        M.wb[M.frame][0] = xm_rd32(s, BE_WB);
        M.wb[M.frame][1] = xm_rd32(s, BE_WB + 4);
    }
    /* the frame information agrees with the records, whatever the base (xm.h BE_AE_ISO) */
    uint32_t lines = (uint32_t)b.data[1] << 8 | b.data[0];
    M.fi_bad += xm_rd32(s, 0x20cc) != mis_exp_us(lines) || xm_rd32(s, 0x20f4) != mis_again_x1024(b.data[3]) ||
                xm_rd32(s, 0x20f8) != 1024 || xm_rd32(s, 0x20dc) != b.gain || xm_rd32(s, 0x20c8) == 0 ||
                xm_rd32(s, 0x210c) != 1 || xm_rd32(s, 0x2114) != 1 || xm_rd32(s, 0x2110) != 0;
}

int hw_ioctl(int fd, unsigned long req, void *arg)
{
    (void)fd;
    uint8_t *a = arg;
    if (req == ISP_GET_STAT_BUFF) {
        memset(a, 0, 32);
        xm_wr64(a, 8, G.st_phys);
    } else if (req == ISP_GET_ALG_BUFF) {
        memset(a, 0, 32);
        xm_wr64(a, 8, G.be_phys + (uint64_t)M.slot * BE_SLOT_SIZE);
        xm_wr64(a, 24, G.fe_phys);
    } else if (req == ISP_PUT_ALG_BUFF) {
        put_slot_seen(be + M.slot * BE_SLOT_SIZE);
        M.slot = (M.slot + 1) % 5;
    }
    return 0;
}

int hw_ioctl_val(int fd, unsigned long req, unsigned long val)
{
    (void)fd; (void)val;
    if (req != ISP_WAIT_FRAME_START)
        return 0;
    if (M.frame < NF + 8) {                     /* what the thread left behind for the frame that ends */
        M.dn[M.frame] = I.dn_applied;
        M.target[M.frame] = I.ae.target;
        M.lines[M.frame] = I.ae.lines;
    }
    if (M.frame >= M.frames) {
        atomic_store(&G.stop, 1);
        return (int)ISP_FRAME_TIMEOUT;
    }
    M.frame++;
    M.t_ms += 50;
    if (M.hook)
        M.hook(M.frame);
    frame_start();
    statistics();
    return 0;
}

int hw_open(const char *p, int f) { (void)p; (void)f; errno = EACCES; return M.nomem ? -1 : 9; }
int hw_close(int fd) { (void)fd; return 0; }
void *hw_mmap(size_t l, int p, int f, int fd, uint64_t o) { (void)l; (void)p; (void)f; (void)fd; (void)o; return regs_page; }
int hw_munmap(void *a, size_t l) { (void)a; (void)l; return 0; }
ssize_t hw_write(int fd, const void *b, size_t n) { (void)fd; (void)b; return (ssize_t)n; }
void hw_usleep(unsigned us) { (void)us; }
void hw_role(const char *r) { (void)r; }
const char *hw_strerr(int r, int e) { (void)r; (void)e; return "stub"; }
int mmz_flush(uint32_t p, const void *v, uint32_t s) { (void)p; (void)v; (void)s; return 0; }
int sensor_read(uint16_t r, uint8_t *v) { (void)r; (void)v; return -1; }
int sensor_write(uint16_t r, uint8_t v) { (void)r; (void)v; M.i2c++; return 0; }

static void set(const char *k, const char *v) { conf_apply_kv(&G.set, k, v, NULL); }

/* one run of the ISP thread: isp.be = mode, M's settings as the caller left them */
static void run(const char *mode, const char *extra_key, const char *extra_val)
{
    int lat = M.lat, frames = M.frames, nomem = M.nomem, nostat = M.nostat;
    double sd = M.sd, sn = M.sn, rg = M.rg, bg = M.bg, lamp = M.lamp;
    void (*hook)(int) = M.hook;
    memset(&M, 0, sizeof M);
    M.lat = lat; M.frames = frames; M.nomem = nomem; M.nostat = nostat;
    M.sd = sd; M.sn = sn; M.rg = rg; M.bg = bg; M.lamp = lamp; M.hook = hook;
    M.t_ms = 1000000;
    M.ir_ms = -1e9;
    M.reg_lines[0] = 0x08; M.reg_lines[1] = 0xc5; M.reg_code = 1;
    M.cur = M.fin = M.regp = (struct ex){ 2245, 1, 1.0, 0 };
    memset(&I, 0, sizeof I);
    memset(&G, 0, sizeof G);
    memset(be, 0, sizeof be);
    logbuf[0] = 0;
    pthread_mutex_init(&G.lock, NULL);
    pthread_mutex_init(&G.isp_json_lock, NULL);
    G.ev.fd = -1;
    conf_defaults(&G.set);
    set("isp.be", mode);
    if (extra_key)
        set(extra_key, extra_val);
    G.data_dir = data_dir;
    static char vd[300];
    snprintf(vd, sizeof vd, "%s/data", cap_dir);
    G.vendor_dir = vd;
    G.be_phys = 0x3DEBE000; G.be_slot = BE_SLOT_SIZE; G.be_slots = 5; G.be_va = be;
    G.fe_phys = 0x3DECA000; G.fe_size = sizeof fe; G.fe_va = fe;
    G.st_phys = 0x3DECD000; G.st_size = ST_SIZE; G.st_n = 2; G.st_va = st;
    if (M.nomem == 2)
        G.vendor_dir = "/nonexistent";
    isp_prepare();
    isp_initial_buffers();
    isp_thread(NULL);
}
static void lit_room(int lat, int frames, void (*hook)(int))
{
    memset(&M, 0, sizeof M);
    M.lat = lat;
    M.frames = frames;
    M.hook = hook;
    M.sd = 0.01026;                             /* run3: 56.5 at 5506 lines x gain by day, 18.4 at 761 at night */
    M.sn = 0.02424;
    M.rg = 0.57;
    M.bg = 0.48;
}

/* ------------------------------------------------------------------ the tests */
static void h_switch(int f)
{
    if (f == 300) set("isp.daynight", "night");
    if (f == 600) set("isp.daynight", "auto");
}
/* luma over frames a..b: peak and low */
static void span(int a, int b, double *peak, double *low)
{
    *peak = 0;
    *low = 1e9;
    for (int f = a; f <= b; f++) {
        *peak = fmax(*peak, M.luma[f]);
        *low = fmin(*low, M.luma[f]);
    }
}
static int switch_frame(int from, int to)
{
    for (int f = 2; f < M.frame; f++)
        if (M.dn[f - 1] == from && M.dn[f] == to)
            return f;
    return -1;
}

static void t_switches(void)
{
    for (int lat = 1; lat <= 2; lat++) {
        lit_room(lat, 900, h_switch);
        run("vendor", NULL, NULL);
        int L = 3 + lat, fn = switch_frame(DN_DAY, DN_NIGHT), fd = switch_frame(DN_NIGHT, DN_DAY);
        CHECK(fn >= 300 && fn <= 301 && fd >= 678 && fd <= 684, "latency %d: NIGHT at %d (forced at 300), DAY at %d (auto at 600 + 40 ticks)", L, fn, fd);
        if (fn < 0 || fd < 0)
            continue;
        double p, l, p2, l2;
        CHECK(fabs(M.luma[fn] - M.target[fn - 2]) <= 3, "latency %d: before the night: luma %.1f target %.1f", L, M.luma[fn], M.target[fn - 2]);
        /* to NIGHT: the IR light floods the scene until the 1/8 exposure is in; then at the target, no swing */
        span(fn + L + 1, fn + 60, &p, &l);
        span(fn + 24, fn + 60, &p2, &l2);
        fprintf(stderr, "  latency %d: DAY -> NIGHT: luma %.0f..%.0f from +%d frames on, %.1f..%.1f from +24 (target 20)\n", L, l, p, L + 1, l2, p2);
        CHECK(p <= 1.4 * 20 && l >= 0.6 * 20 && p2 <= 23 && l2 >= 17, "latency %d: to NIGHT: %.1f..%.1f, from +24 %.1f..%.1f", L, l, p, l2, p2);
        /* to DAY: the vendor peaked at 100 (target 56) and settled at +2.1 s; vf: no overshoot, no dip */
        span(fd + L + 1, fd + 60, &p, &l);
        span(fd + 24, fd + 60, &p2, &l2);
        fprintf(stderr, "  latency %d: NIGHT -> DAY: luma %.0f..%.0f from +%d frames on, %.1f..%.1f from +24 (target 56)\n", L, l, p, L + 1, l2, p2);
        CHECK(p <= 1.3 * 56 && l >= 0.75 * 56 && p2 <= 59 && l2 >= 53, "latency %d: to DAY: %.1f..%.1f, from +24 %.1f..%.1f", L, l, p, l2, p2);
        CHECK(M.puts == (uint32_t)M.frame + 1 && M.fi_bad == 0, "latency %d: %u slots in %d frames, frame information wrong in %d", L, M.puts,
              M.frame, M.fi_bad);
        CHECK(strlen(G.isp_json) > 900 && strlen(G.isp_json) < sizeof G.isp_json - 200 && strstr(G.isp_json, "\"ae_luma\":") &&
              G.isp_json[strlen(G.isp_json) - 1] == '}', "status JSON: %zu of %zu bytes", strlen(G.isp_json), sizeof G.isp_json);
    }
}

static double step_k;
static void h_step(int f) { if (f == 300) M.sd *= step_k; }
static void t_steps(void)
{
    static const double ks[4] = { 0.25, 0.5, 2.0, 4.0 };
    for (int lat = 1; lat <= 2; lat++)
        for (int i = 0; i < 4; i++) {
            step_k = ks[i];
            lit_room(lat, 500, h_step);
            run("vendor", NULL, NULL);
            /* after the step the luma goes to the target without crossing it by more than 10 %, and stays */
            double p, l, p2, l2;
            span(302, 480, &p, &l);
            span(380, 480, &p2, &l2);
            double t = M.target[480];
            fprintf(stderr, "  latency %d: light x %.2f: luma %.0f..%.0f, from +80 frames %.1f..%.1f (target %.0f)\n", 3 + lat, step_k, l, p, l2, p2, t);
            CHECK((step_k < 1 ? p <= 1.1 * t : l >= 0.9 * t) && fabs(p2 - t) <= 3 && fabs(l2 - t) <= 3,
                  "latency %d: light x %.2f: luma %.1f..%.1f, then %.1f..%.1f, target %.1f", 3 + lat, step_k, l, p, l2, p2, t);
        }
}

/* the thread regulates the weighted measure, not the plain mean: a lamp in view at night. The night PQBin has
 * s = 128 and A = 64 at every ISO: w[i] = trunc(4 + 64 (i/64)) = 4 + i */
static void t_measure(void)
{
    lit_room(1, 300, NULL);
    M.lamp = 0.05;
    run("vendor", "isp.daynight", "night");
    double s0 = 0, s1 = 0;
    for (unsigned j = 0; j < ST_HIST_WORDS; j++) {
        double h = (4.0 + (j >> 4)) * xm_rd32(st, ST_HIST + 4u * j);
        s0 += h;
        s1 += h * j;
    }
    double want = s1 / s0 / 4;
    fprintf(stderr, "  a lamp in view at night: measure %.1f (by hand %.1f), target %.0f, plain mean %.1f\n", I.ae.luma, want, I.ae.target,
            I.m.y);
    CHECK(fabs(I.ae.target - 20) < 0.5 && fabs(I.ae.luma - 20) <= 2 && fabs(I.ae.luma - want) < 0.3 && I.m.y < 0.75 * want,
          "lamp: measure %.2f, by hand %.2f, plain %.2f, target %.1f", I.ae.luma, want, I.m.y, I.ae.target);
}

static int hold_at;
static void h_awb(int f)
{
    if (f == hold_at) set("isp.awb", "hold");
    if (f == 300) set("isp.daynight", "night");
    if (f == 500) set("isp.daynight", "day");
}
static double wb_gain(uint32_t w) { return (w >> 16) / 4096.0; }
/* R: the WB gains survive a night (isp.awb_apply=1), running or held */
static void t_awb_night(void)
{
    for (int held = 0; held <= 1; held++) {
        hold_at = held ? 250 : -1;
        lit_room(1, 640, h_awb);
        M.rg = 1 / 1.434;                       /* the 2856 K calibration point: far from the base's gains */
        M.bg = 1 / 2.723;
        run("vendor", "isp.awb_apply", "1");
        int fn = switch_frame(DN_DAY, DN_NIGHT), fd = switch_frame(DN_NIGHT, DN_DAY);
        CHECK(fn > 0 && fd > 0, "awb: switches at %d %d", fn, fd);
        if (fn < 0 || fd < 0)
            continue;
        /* the slot of the switch frame itself already has the new state */
        const uint32_t *before = M.wb[fn - 1], *night = M.wb[fn + 50], *first = M.wb[fd], *last = M.wb[M.frame - 1];
        CHECK(fabs(wb_gain(before[0]) - 1.434) < 0.05 && fabs(wb_gain(before[1]) - 2.723) < 0.08, "awb: converged to %.3f %.3f (1.434 2.723)",
              wb_gain(before[0]), wb_gain(before[1]));
        CHECK(night[0] == 0x10001000u && night[1] == 0x10001000u, "awb: night slots %08x %08x (1.0)", night[0], night[1]);
        CHECK(fabs(wb_gain(first[0]) / wb_gain(before[0]) - 1) < 0.005 && fabs(wb_gain(first[1]) / wb_gain(before[1]) - 1) < 0.005,
              "awb %s: the first DAY slot after the night has %.3f %.3f, before it %.3f %.3f", held ? "held" : "auto", wb_gain(first[0]),
              wb_gain(first[1]), wb_gain(before[0]), wb_gain(before[1]));
        CHECK(fabs(wb_gain(last[0]) / wb_gain(before[0]) - 1) < 0.01 && fabs(wb_gain(last[1]) / wb_gain(before[1]) - 1) < 0.01,
              "awb %s: 140 frames later %.3f %.3f", held ? "held" : "auto", wb_gain(last[0]), wb_gain(last[1]));
        CHECK((first[0] & 0xffff) == 4096 && (first[1] & 0xffff) == 4096, "awb: Gr/Gb 1.0");
    }
    /* before any AWB run the vendor mode writes the day image's own gains, not 5000 K */
    hold_at = 0;
    lit_room(1, 30, NULL);
    M.hook = NULL;
    run("vendor", "isp.awb_apply", "1");
    CHECK(M.wb[0][0] == 0x1d301000u && M.wb[0][1] == 0x21501000u, "awb: the bring-up slot has %08x %08x (the base's 1d301000 21501000)",
          M.wb[0][0], M.wb[0][1]);
}

static void h_forced(int f)
{
    if (f == 100) set("isp.daynight", "night");
    if (f == 200) set("isp.daynight", "day");
}
static void exposure_still(const char *what, int nf)
{
    int moved = 0;
    for (int f = 1; f < nf; f++)
        moved += M.lines[f] != 2245;
    CHECK(moved == 0 && I.ae.lines == 2245 && I.ae.code == 1 && I.ae.updates == 0, "%s: the exposure moved in %d frames, now %u lines code %d",
          what, moved, I.ae.lines, I.ae.code);
    CHECK(switch_frame(DN_DAY, DN_NIGHT) > 0 && switch_frame(DN_NIGHT, DN_DAY) > 0, "%s: the forced switches happened", what);
}
static void t_no_statistics(void)
{
    /* no statistics: a forced switch must not jump the exposure (nothing would ever correct it) */
    lit_room(1, 300, h_forced);
    M.nostat = 1;
    run("vendor", NULL, NULL);
    exposure_still("vendor without statistics", 300);
    /* isp.be=none: mandatory bring-up slot only (required by xm_vi.ko), no per-frame BE updates, fixed exposure */
    lit_room(1, 300, h_forced);
    run("none", NULL, NULL);
    exposure_still("none", 300);
    CHECK(M.puts == 1 && M.i2c == 0 && strstr(I.be_note, "fixed exposure") &&
          strstr(G.isp_json, "fixed exposure") && strstr(logbuf, "W isp.be=none:"), "none: %u slots, %u I2C writes, note '%s'",
          M.puts, M.i2c, I.be_note);
}

static void t_regs(void)
{
    /* the registers readable: regs, mandatory bring-up slot + 300 per-frame slots */
    lit_room(1, 300, NULL);
    run("regs", NULL, NULL);
    CHECK(I.be == BEM_REGS && M.puts == 301 && I.m.y_valid && I.be_note[0] == 0 && M.fi_bad == 0 && fabs(I.ae.luma - I.ae.target) <= 2,
          "regs: be %s, %u slots, frame information wrong in %d, measure %.1f target %.1f", be_mode_name(I.be), M.puts, M.fi_bad,
          I.ae.luma, I.ae.target);
    lit_room(1, 120, NULL);
    run("zero", NULL, NULL);
    CHECK(I.be == BEM_ZERO && M.puts == 121 && M.fi_bad == 0, "zero: %u slots, frame information wrong in %d", M.puts, M.fi_bad);
    /* no /dev/mem: the vendor images (bring-up slot + 300 vendor frame slots) */
    lit_room(1, 300, NULL);
    M.nomem = 1;
    run("regs", NULL, NULL);
    CHECK(I.be == BEM_VENDOR && I.be_active && M.puts == 301 && I.frame_no == 300 && strstr(I.be_note, "running as vendor") &&
          strstr(logbuf, "running as isp.be=vendor") && !memcmp(be + BE_CSC, I.vb.day + BE_CSC, 18) && fabs(I.ae.luma - I.ae.target) <= 2,
          "regs without /dev/mem: be %s, %u slots, note '%s'", be_mode_name(I.be), M.puts, I.be_note);
    /* and without the images: none (bring-up slot only), said aloud */
    lit_room(1, 100, NULL);
    M.nomem = 2;
    run("regs", NULL, NULL);
    CHECK(I.be == BEM_NONE && M.puts == 1 && strstr(I.be_note, "fixed exposure") && strstr(logbuf, "E isp.be=regs not possible") &&
          strstr(G.isp_json, "\"be\":\"none\""), "regs without /dev/mem and images: be %s, note '%s', log %s", be_mode_name(I.be), I.be_note, logbuf);
}

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: test_isp <stock data dir> <sdimage/vf/capture dir> [-v]\n");
        return 2;
    }
    data_dir = argv[1];
    cap_dir = argv[2];
    verbose = argc > 3;
    t_switches();
    t_steps();
    t_measure();
    t_awb_night();
    t_no_statistics();
    t_regs();
    printf("test_isp: %d checks, %d failures\n", checks, fails);
    return fails ? 1 : 0;
}
