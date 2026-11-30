/* SPDX-License-Identifier: MIT */
/*
 * test_algo.c - unit tests of vf-capture's pure parts, against the recordings' own data:
 *   - MIS4001 gain table = isp/mis4001_again_table.csv (all 128 codes, with 0x401d / 0x4003)
 *   - exposure registers: the vendor's AE seed, the 0x4007 rule, us = trunc(lines x 22.222)
 *   - day/night: replay of every [DN] line of the three recordings (dn_run1.csv, dn_run2.csv and
 *     run3's dn_ticks_run3.csv): our counters before each tick must equal the vendor's printed ones,
 *     the switch must happen on the same line; run3 also the rule terms that fired
 *   - day/night stability: an hour of IR-lit dark room, a dusk ramp, a lamp, headlights
 *   - the re-arm after a forced mode (RUN3_DELTA R8): DAY after the vendor's 40 ticks
 *   - AE: the anti-flicker steps (749 lines) and the 2245-line top step, the ISP digital gain and
 *     ISO of the vendor's AE rules (run3 A2 / C2 / B2), the target linear in ISO (56 at ISO 256 and
 *     245), dark room to the limit, bright scene to the target, the IR flash within 2.1 s with 4 and 5
 *     frames of latency, the delays (too dark 8 frames, too bright none), no scene left off the target
 *     by the line rounding
 *   - run3 statistics (tests/data/run3_stat_halves.*, every BE statistics half of run3-lit): the
 *     vendor's ori_avg and the measure its AE regulates (status text target - error), the [DN] lines
 *     they reproduce (luma, RG, BG, diff, R/G/B), the night count source C, the clipped word 1023; AE
 *     decides as the vendor did in all 18 samples (tests/data/run3_slots.csv: hold; B1 darker, darker,
 *     hold) and can set each of the 90 recorded exposure states
 *   - the BE slot (isp.be=vendor): the base images load and verify, vf-capture's composition of the
 *     vendor's state reproduces the recorded slots byte for byte, the Q12 gain placement, the
 *     update flags, the base swap at a day/night switch, the counters, tampered files refused
 *   - AWB: grey zones lit at 2856 / 5000 / 6500 K; the Q12 WB words
 *   - PQBin: gamma, AE targets, ISO, flicker, AWB points from the stock files
 *   - sensor table: the vendor data file loads; a changed value or a missing END is refused
 *   - settings: registry defaults (owner's rate control), override lines, bad lines
 * usage: test_algo <sdimage/vf/spec dir> <extract/data dir> <sdimage/vf/capture dir>
 */
#include "../src/vfc.h"

#include <math.h>

struct vfc G;
int g_loglevel = L_WARN;
_Atomic int g_ir_state = -1;
void vlog(int level, const char *fmt, ...)
{
    if (level > g_loglevel) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}
void cctv_log(const char *fmt, ...) { (void)fmt; }
uint64_t now_ms(void) { return vf_mono_ms(); }
/* sensor.c needs these; the tests below never reach a device */
int hw_open(const char *p, int f) { (void)p; (void)f; errno = ENODEV; return -1; }
int hw_close(int fd) { (void)fd; return 0; }
int hw_ioctl(int fd, unsigned long r, void *a) { (void)fd; (void)r; (void)a; errno = ENODEV; return -1; }
int hw_ioctl_val(int fd, unsigned long r, unsigned long v) { (void)fd; (void)r; (void)v; errno = ENODEV; return -1; }
ssize_t hw_write(int fd, const void *b, size_t n) { (void)fd; (void)b; (void)n; return -1; }
void hw_usleep(unsigned us) { (void)us; }
const char *hw_strerr(int r, int e) { (void)r; (void)e; return "stub"; }
int sensor_table_check(void);

static int fails, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static char spec_dir[256], data_dir[256], cap_dir[256];

static void t_gain(void)
{
    char p[300];
    snprintf(p, sizeof p, "%s/isp/mis4001_again_table.csv", spec_dir);
    FILE *f = fopen(p, "r");
    CHECK(f != NULL, "open %s", p);
    if (!f) return;
    char line[200];
    int n = 0;
    if (!fgets(line, sizeof line, f)) { fclose(f); return; }
    while (fgets(line, sizeof line, f)) {
        int code;
        unsigned g, r401d, r4003;
        double gf;
        if (sscanf(line, "%d,%u,%lf,0x%x,0x%x", &code, &g, &gf, &r401d, &r4003) != 5)
            continue;
        CHECK(mis_again_x1024(code) == g, "gain code %d: %u, table %u", code, mis_again_x1024(code), g);
        CHECK(mis_again_code(g) == code, "code of gain %u: %d, table %d", g, mis_again_code(g), code);
        struct mis_regs r;
        mis_exposure_regs(1000, code, MIS_VTS, &r);
        CHECK(r.r401d == r401d && r.r4003 == r4003, "code %d: 401d %02x 4003 %02x, table %02x %02x", code, r.r401d, r.r4003, r401d, r4003);
        n++;
    }
    fclose(f);
    CHECK(n == 128, "%d table rows", n);
    CHECK(mis_again_code(100000) == 127 && mis_again_x1024(127) == MIS_AGAIN_MAX, "gain clamp at 15.75x");
}

static void t_regs(void)
{
    struct mis_regs r;
    mis_exposure_regs(2245, 1, MIS_VTS, &r);   /* the vendor's seed: 3101=c5 3100=08 4007=c4 3102=01 401d=a0 4003=0b */
    CHECK(r.r3101 == 0xc5 && r.r3100 == 0x08 && r.r4007 == 0xc4 && r.r3102 == 0x01 && r.r401d == 0xa0 && r.r4003 == 0x0b,
          "seed %02x %02x %02x %02x %02x %02x", r.r3101, r.r3100, r.r4007, r.r3102, r.r401d, r.r4003);
    mis_exposure_regs(201, 0, MIS_VTS, &r);
    CHECK(r.r4007 == 0x78, "201 lines -> 0x78");
    mis_exposure_regs(200, 0, MIS_VTS, &r);
    CHECK(r.r4007 == 0xc4, "200 lines -> 0xc4");
    mis_exposure_regs(2049, 0, MIS_VTS, &r);
    CHECK(r.r4007 == 0x78, "2049 lines -> 0x78");
    mis_exposure_regs(2050, 0, MIS_VTS, &r);
    CHECK(r.r4007 == 0xc4, "2050 lines -> 0xc4");
    mis_exposure_regs(99999, 200, MIS_VTS, &r);
    CHECK(((unsigned)r.r3100 << 8 | r.r3101) == 2245 && r.r3102 == 127, "clamps: the longest exposure is 2245 lines");
    /* run3 B2's records (the night base): 749 lines, code 0 -> ed 02 78 00 a0 0b */
    mis_exposure_regs(749, 0, MIS_VTS, &r);
    CHECK(r.r3101 == 0xed && r.r3100 == 0x02 && r.r4007 == 0x78 && r.r3102 == 0 && r.r401d == 0xa0 && r.r4003 == 0x0b,
          "749 lines: %02x %02x %02x", r.r3101, r.r3100, r.r4007);
    /* int_time = trunc(lines x 22.222 us), 90/90 run3 slots */
    CHECK(mis_exp_us(2245) == 49888 && mis_exp_us(749) == 16644 && mis_exp_us(120) == 2666 && mis_exp_us(163) == 3622,
          "exposure us %u %u %u", mis_exp_us(2245), mis_exp_us(749), mis_exp_us(120));
}

/* ------------------------------------------------------------------ [DN] replays */
/* a CSV row by column name (the run3 file has another order than run1/run2's) */
struct csv { char *col[40]; int n; char line[1024]; };
static int csv_split(struct csv *c)
{
    c->n = 0;
    char *s = c->line;
    s[strcspn(s, "\r\n")] = 0;
    while (c->n < 40) {
        c->col[c->n++] = s;
        char *k = strchr(s, ',');
        if (!k)
            break;
        *k = 0;
        s = k + 1;
    }
    return c->n;
}
static int csv_index(const struct csv *h, const char *name)
{
    for (int i = 0; i < h->n; i++)
        if (!strcmp(h->col[i], name))
            return i;
    return -1;
}

/* replay the vendor's [DN] lines; returns the switches; run3: terms checked too */
static int t_dn_replay(const char *path, int *lines_out)
{
    FILE *f = fopen(path, "r");
    CHECK(f != NULL, "open %s", path);
    if (!f) return -1;
    struct csv h, r;
    if (!fgets(h.line, sizeof h.line, f)) { fclose(f); return -1; }
    csv_split(&h);
    int it = csv_index(&h, "t_trace_s"), ist = csv_index(&h, "state"), il = csv_index(&h, "avg_luma"),
        irg = csv_index(&h, "RG"), ibg = csv_index(&h, "BG"), inc = csv_index(&h, "night_cnt"),
        idc = csv_index(&h, "day_cnt"), icond = csv_index(&h, "cond"), iterms = csv_index(&h, "terms");
    CHECK(it >= 0 && ist >= 0 && il >= 0 && irg >= 0 && ibg >= 0 && inc >= 0 && idc >= 0, "%s: columns", path);
    if (it < 0 || ist < 0 || il < 0 || irg < 0 || ibg < 0 || inc < 0 || idc < 0) { fclose(f); return -1; }
    struct dn_state d;
    memset(&d, 0, sizeof d);
    struct dn_params dp = { 30, 40, 0 };
    int ln = 0, started = 0, mism = 0, sw = 0, lines = 0, terms_ok = 0, terms_bad = 0;
    double last_t = 0;
    while (fgets(r.line, sizeof r.line, f)) {
        ln++;
        if (csv_split(&r) < h.n - 2)
            continue;
        double t = atof(r.col[it]), rg = atof(r.col[irg]), bg = atof(r.col[ibg]);
        int luma = atoi(r.col[il]), nc = atoi(r.col[inc]), dc = atoi(r.col[idc]);
        int vs = !strcmp(r.col[ist], "NIGHT") ? DN_NIGHT : DN_DAY;
        /* a gap of more than 10 s, or a state the replay did not produce: the app was forced (run2
           208 s / 524 s, run3 233 s) or restarted its decision (run2 662 s, run3 356 s): re-arm
           like spec 4.3 */
        if (!started || t - last_t > 10 || vs != d.state) {
            if (started && vs != d.state && t - last_t <= 10) {
                fprintf(stderr, "  %s line %d (t %.3f): vendor %s, replay %s\n", path, ln, t, r.col[ist], d.state ? "NIGHT" : "DAY");
                mism++;
            }
            dn_init(&d, vs, 0);
            d.night_cnt = nc;
            d.day_cnt = dc;
            started = 1;
        }
        if (d.night_cnt != nc || d.day_cnt != dc) {
            if (mism < 5)
                fprintf(stderr, "  %s line %d (t %.3f): counters night %d day %d, vendor %d %d\n", path, ln, t, d.night_cnt, d.day_cnt, nc, dc);
            mism++;
            d.night_cnt = nc;
            d.day_cnt = dc;
        }
        struct meas m;
        memset(&m, 0, sizeof m);
        m.y_valid = m.rgb_valid = 1;
        m.y = luma;
        m.rg = rg;
        m.bg = bg;
        int st0 = d.state;
        if (dn_tick(&d, &dp, &m, (uint64_t)(t * 1000)) >= 0)
            sw++;
        if (icond >= 0 && iterms >= 0) {        /* run3: the terms the analysis found for this tick */
            char b[64];
            int cond = st0 == DN_NIGHT ? d.last.day_cond : d.last.night_cond;
            const char *want = r.col[icond][0] ? r.col[iterms] : "-";
            if (cond == (r.col[icond][0] != 0) && (!cond || !strcmp(dn_terms_str(d.last.terms, st0, b, sizeof b), want)))
                terms_ok++;
            else if (terms_bad++ < 3)
                fprintf(stderr, "  %s line %d: cond %d terms %s, analysis '%s' '%s'\n", path, ln, cond,
                        dn_terms_str(d.last.terms, st0, b, sizeof b), r.col[icond], r.col[iterms]);
        }
        last_t = t;
        lines++;
    }
    fclose(f);
    CHECK(mism == 0, "%s: %d differences from the vendor's counters/states over %d lines", path, mism, lines);
    CHECK(lines > 50, "%s: only %d [DN] lines parsed", path, lines);
    if (icond >= 0)
        CHECK(terms_bad == 0 && terms_ok == lines, "%s: rule terms %d ok, %d differ", path, terms_ok, terms_bad);
    fprintf(stderr, "  %s: %d [DN] lines replayed, %d switches, %d differences%s\n", path, lines, sw, mism,
            icond >= 0 ? ", rule terms checked" : "");
    *lines_out = lines;
    return sw;
}

/* ------------------------------------------------------------------ scene simulation */
/* AE + D/N + IR over `secs` seconds, as isp.c runs them (the ISP gain route up to 63x, the 1/8 and 8x
 * exposure jump at a switch); `light` = luma at the longest exposure (2245 lines x 63x) without IR;
 * returns automatic switches */
struct scene { double lux_day; double ir_gain; double rg_day, bg_day; };
static const double EMAX = 2245.0 * 63.0;
/* AE parameters as isp.c makes them from the PQBin files (day / night, 60 Hz) */
static struct ae_params ae_p(int night)
{
    static const uint8_t td[10] = { 58, 58, 50, 43, 35, 28, 28, 28, 20, 20 }, tn[10] = { 20, 20, 20, 20, 20, 20, 20, 20, 20, 20 };
    static const uint32_t iso[10] = { 100, 200, 400, 800, 1600, 3200, 6400, 12800, 25600, 51200 };
    static const uint16_t sd[10] = { 8, 8, 32, 64, 128, 128, 128, 128, 128, 128 },
                          sn[10] = { 128, 128, 128, 128, 128, 128, 128, 128, 128, 128 };
    static const uint8_t od[10] = { 16, 16, 16, 32, 64, 64, 64, 64, 64, 64 }, on[10] = { 64, 64, 64, 64, 64, 64, 64, 64, 64, 64 };
    struct ae_params p;
    memset(&p, 0, sizeof p);
    p.target = night ? tn : td;
    p.iso = iso;
    p.iso_num = 10;
    p.tolerance = 2;
    p.black_delay = 8;
    p.period = AE_PERIOD;
    p.hist_slope = night ? sn : sd;
    p.hist_offset = night ? on : od;
    return p;
}
/* lat = frames from a decision to the statistics that show it (4 or 5, algo.h AE_PERIOD) */
static int simulate(const struct scene *sc, double (*light)(double t), int secs, int dwell, int lat, int *final_state)
{
    struct ae_state a;
    ae_init(&a, 2245, 1, 60);
    ae_set_route(&a, 1, 63u * 1024u);
    struct ae_params pd = ae_p(0), pn = ae_p(1);
    struct dn_state d;
    dn_init(&d, DN_DAY, 0);
    d.last_switch_ms = 0;
    struct dn_params dp = { 30, 40, dwell };
    int ir = 0, sw = 0;
    double hist_e[5];                             /* [k] = the exposure decided k + 1 frames ago */
    for (int k = 0; k < 5; k++) hist_e[k] = ae_exposure(&a);
    for (int fr = 0; fr < secs * 20; fr++) {
        double t = fr / 20.0;
        double light_now = light(t);
        double e = hist_e[lat - 1] / EMAX;        /* the exposure the statistics see */
        double vis = light_now * e, irl = ir ? sc->ir_gain * e : 0;
        double y = vis + irl;
        if (y > 255) y = 255;
        struct meas m;
        memset(&m, 0, sizeof m);
        m.y_valid = 1;
        m.y = floor(y * 256.0) / 256.0;           /* the vendor's ori / 256 */
        m.rgb_valid = 1;
        double w = (vis + irl) > 0 ? irl / (vis + irl) : 0;   /* IR share mixes the colour ratios */
        m.rg = sc->rg_day * (1 - w) + 1.09 * w;
        m.bg = sc->bg_day * (1 - w) + 1.03 * w;
        ae_step(&a, ir ? &pn : &pd, &m, NULL);
        if (fr % 2 == 0) {
            int s = dn_tick(&d, &dp, &m, (uint64_t)(t * 1000));
            if (s >= 0) {
                sw++;
                ir = s == DN_NIGHT;
                ae_scale(&a, ir ? 1.0 / 8.0 : 8.0);   /* isp.c apply_dn() */
            }
        }
        for (int k = 4; k > 0; k--) hist_e[k] = hist_e[k - 1];
        hist_e[0] = ae_exposure(&a);
    }
    *final_state = d.state;
    return sw;
}
static double l_dark(double t) { (void)t; return 4.0; }            /* the recordings' room: luma 3-4 at the limit */
static double l_bright(double t) { (void)t; return 4000.0; }
static double l_dusk(double t) { return 4000.0 * pow(10, -3.0 * t / 1800.0); }   /* 3 decades in 30 min */
static double l_dawn(double t) { return 4.0 * pow(10, 3.0 * t / 1800.0); }
static double l_lamp(double t) { return (fmod(t, 600) < 300) ? 4.0 : 600.0; }    /* a lamp: 5 min off, 5 min on */
static double l_head(double t) { return fmod(t, 120) < 2 ? 3000.0 : 4.0; }        /* headlights 2 s every 2 min */

static void t_dn_sim(void)
{
    struct scene sc = { 0, 300.0, 0.60, 0.70 };
    int st, sw;
    for (int lat = 4; lat <= 5; lat++) {
        sw = simulate(&sc, l_dark, 3600, 60, lat, &st);
        CHECK(sw == 1 && st == DN_NIGHT, "dark room 1 h: %d switches, final %d (want 1 -> night)", sw, st);
        sw = simulate(&sc, l_bright, 3600, 60, lat, &st);
        CHECK(sw == 0 && st == DN_DAY, "bright 1 h: %d switches (want 0)", sw);
        sw = simulate(&sc, l_dusk, 1800, 60, lat, &st);
        CHECK(sw == 1 && st == DN_NIGHT, "dusk: %d switches, final %d", sw, st);
        sw = simulate(&sc, l_head, 3600, 60, lat, &st);
        CHECK(sw <= 1 && st == DN_NIGHT, "headlights 1 h: %d switches, final %d", sw, st);
        sw = simulate(&sc, l_lamp, 3600, 60, lat, &st);
        CHECK(sw <= 12, "lamp on/off every 5 min for 1 h: %d switches (bounded by the 60 s dwell)", sw);
        sw = simulate(&sc, l_dawn, 1800, 60, lat, &st);
        fprintf(stderr, "  dawn ramp (latency %d): %d switches, final %s\n", lat, sw, st == DN_DAY ? "day" : "night");
    }
}

/* the review's loop: the IR LED itself makes the picture bright (luma 60, grey - an IR-reflecting
 * object near the lens), IR off = a dark room (luma 2). Without a back-off the 60 s dwell made it
 * switch every 60 s (30 IR switches in 30 minutes). `irscene` says what the camera sees per state. */
static int dn_run(struct dn_state *d, const struct dn_params *p, uint64_t *t, int secs, int (*irscene)(int state),
                  uint64_t *gaps, int maxgaps, int *ngaps, uint64_t *last)
{
    int sw = 0;
    for (int k = 0; k < secs * 10; k++, *t += 100) {
        struct meas m;
        memset(&m, 0, sizeof m);
        m.y_valid = m.rgb_valid = 1;
        if (irscene(d->state)) { m.y = 60; m.rg = 1.09; m.bg = 1.03; }   /* bright under IR, grey */
        else if (d->state == DN_NIGHT) { m.y = 18; m.rg = 1.09; m.bg = 1.03; }  /* steady IR night */
        else { m.y = 2; m.rg = 0.60; m.bg = 0.70; }                       /* dark room, IR off */
        if (dn_tick(d, p, &m, *t) >= 0) {
            if (ngaps && *ngaps < maxgaps)
                gaps[(*ngaps)++] = *t - *last;
            *last = *t;
            sw++;
        }
    }
    return sw;
}
static int ir_bright(int state) { return state == DN_NIGHT; }
static int ir_steady(int state) { (void)state; return 0; }

static void t_dn_loop(void)
{
    struct dn_state d;
    struct dn_params p = { 30, 40, 60 };
    uint64_t t = 100000, last = t, gaps[64];
    int ng = 0;
    dn_init(&d, DN_DAY, t - 60000);
    int sw = dn_run(&d, &p, &t, 1800, ir_bright, gaps, 64, &ng, &last);
    CHECK(sw <= 5, "IR loop, 30 min: %d switches (was 30 with the plain 60 s dwell; want <= 5)", sw);
    sw += dn_run(&d, &p, &t, 5400, ir_bright, gaps, 64, &ng, &last);
    CHECK(sw <= 8, "IR loop, 2 h: %d switches (want <= 8)", sw);
    int doubling = ng >= 4;
    for (int i = 2; i < ng && i < 6; i++)                     /* 60, 120, 240, 480 s ... */
        doubling &= gaps[i] >= 2 * gaps[i - 1] - 1000;
    CHECK(doubling, "IR loop: the gaps double (%llu %llu %llu %llu ms)", (unsigned long long)gaps[1],
          (unsigned long long)gaps[2], (unsigned long long)gaps[3], (unsigned long long)gaps[4]);
    CHECK(dn_dwell_now(&d, &p) == DN_DWELL_MAX_S && d.reversals >= 5, "IR loop: dwell %u s (cap %u), %u reversals",
          dn_dwell_now(&d, &p), DN_DWELL_MAX_S, d.reversals);
    /* the object goes away: a steady IR night; hours later a dawn: the switch comes once the capped
       dwell is over, and the state it ends lasted long, so the dwell is back to 60 s */
    if (d.state == DN_DAY) {
        sw = dn_run(&d, &p, &t, 3700, ir_steady, NULL, 0, NULL, &last);   /* dark: back to night */
        CHECK(sw == 1 && d.state == DN_NIGHT, "steady night after the loop: %d switches, state %d", sw, d.state);
    }
    sw = dn_run(&d, &p, &t, 3 * 3600, ir_steady, NULL, 0, NULL, &last);
    CHECK(sw == 0 && d.state == DN_NIGHT, "steady IR night 3 h: %d switches", sw);
    struct meas day;
    memset(&day, 0, sizeof day);
    day.y_valid = day.rgb_valid = 1;
    day.y = 40; day.rg = 0.9; day.bg = 0.7;                   /* dawn: colour back (BG < 0.8) */
    int k, got = -1;
    for (k = 0; k < 100 && got < 0; k++, t += 100)
        got = dn_tick(&d, &p, &day, t);
    CHECK(got == DN_DAY && k <= 41 && d.reversals == 0 && dn_dwell_now(&d, &p) == 60,
          "dawn after 3 h: switch after %d ticks, %u reversals, dwell %u s (want day, 0, 60)", k, d.reversals,
          dn_dwell_now(&d, &p));
    /* one cover / uncover (a legitimate quick pair) costs one doubling, a forced mode clears it */
    dn_init(&d, DN_DAY, t - 60000);
    struct meas dark;
    memset(&dark, 0, sizeof dark);
    dark.y_valid = dark.rgb_valid = 1;
    dark.y = 2; dark.rg = 0.6; dark.bg = 0.7;
    for (k = 0; k < 40 && dn_tick(&d, &p, &dark, t) < 0; k++, t += 100) {}
    t += 100;
    for (k = 0; k < 700 && dn_tick(&d, &p, &day, t) < 0; k++, t += 100) {}
    t += 100;
    CHECK(d.state == DN_DAY && d.reversals == 1 && dn_dwell_now(&d, &p) == 120,
          "cover + uncover: state %d, %u reversal, dwell %u (want day, 1, 120)", d.state, d.reversals, dn_dwell_now(&d, &p));
    dn_force(&d, DN_NIGHT, t);
    CHECK(d.reversals == 0 && dn_dwell_now(&d, &p) == 60 && !d.have_auto, "a forced mode clears the back-off");
    /* dwell 0 (the vendor's rule alone, the [DN] replay) never backs off */
    struct dn_params p0 = { 30, 40, 0 };
    dn_init(&d, DN_DAY, 0);
    t = 1000;
    ng = 0;
    last = t;
    sw = dn_run(&d, &p0, &t, 600, ir_bright, gaps, 64, &ng, &last);
    CHECK(sw >= 100 && dn_dwell_now(&d, &p0) == 0, "dwell 0: the vendor's 3 s / 4 s loop (%d switches in 10 min)", sw);
}

/* R8: forced night, back to auto 5 s later in run3's lit room with the IR on (B2's tick inputs:
 * luma 18, RG 0.92, BG 0.76): the vendor switched to DAY on its 40th tick, 4.0 s after the command */
static int ticks_to_switch(struct dn_state *d, const struct dn_params *p, const struct meas *m, uint64_t *t, int max)
{
    for (int k = 1; k <= max; k++, *t += 100)
        if (dn_tick(d, p, m, *t) >= 0)
            return k;
    return -1;
}
static void t_dn_rearm(void)
{
    struct dn_params p = { 30, 40, 60 };
    struct meas lit;
    memset(&lit, 0, sizeof lit);
    lit.y_valid = lit.rgb_valid = 1;
    lit.y = 18; lit.rg = 0.92; lit.bg = 0.76;
    struct dn_state d;
    uint64_t t = 1000000;
    dn_init(&d, DN_DAY, t - 60000);
    dn_force(&d, DN_NIGHT, t);                    /* isp.daynight=night */
    t += 5000;
    dn_rearm(&d, DN_NIGHT, t - 60000);            /* isp.daynight=auto: what isp.c does now */
    int k = ticks_to_switch(&d, &p, &lit, &t, 200);
    CHECK(k == 40 && d.state == DN_DAY && d.switches == 1, "auto 5 s after a forced night: DAY after %d ticks (vendor: 40)", k);
    char b[64];
    CHECK(!strcmp(dn_terms_str(d.last.terms, DN_NIGHT, b, sizeof b), "BG<0.8+BG<0.9&diff>0.1"),
          "the terms that fired: %s", b);
    /* the re-arm as it was (dn_force with the unchanged state): the forced switch's dwell held IR on */
    dn_init(&d, DN_DAY, 1000000 - 60000);
    t = 1000000;
    dn_force(&d, DN_NIGHT, t);
    t += 5000;
    dn_force(&d, DN_NIGHT, t - 60000);
    k = ticks_to_switch(&d, &p, &lit, &t, 200);
    CHECK(k < 0 || k > 500, "dn_force alone: switch after %d ticks (the dwell of the forced switch)", k);
    /* forced day in the dark, back to auto: the vendor's 30 night ticks */
    struct meas dark;
    memset(&dark, 0, sizeof dark);
    dark.y_valid = dark.rgb_valid = 1;
    dark.y = 3; dark.rg = 0.6; dark.bg = 0.7;
    dn_init(&d, DN_NIGHT, 0);
    t = 2000000;
    dn_force(&d, DN_DAY, t);
    t += 2000;
    dn_rearm(&d, DN_DAY, t - 60000);
    k = ticks_to_switch(&d, &p, &dark, &t, 200);
    CHECK(k == 30 && d.state == DN_NIGHT, "auto 2 s after a forced day in the dark: NIGHT after %d ticks (30)", k);
}

/* ------------------------------------------------------------------ AE */
static void hist_set(uint8_t *st, unsigned word, uint32_t n) { xm_wr32(st, ST_HIST + 4u * word, n); }

/* the vendor's measure on made-up histograms (stock app 0x523b90 / 0x5269dc) */
static void t_ae_luma(void)
{
    static uint8_t st[ST_SIZE];
    struct ae_params pd = ae_p(0), pn = ae_p(1), p0 = ae_p(0);
    p0.hist_slope = NULL;
    struct meas m;
    memset(st, 0, sizeof st);
    hist_set(st, 160, 1000);                         /* one level: every weighting gives it back */
    stats_measure(st, ST_SIZE, &m);
    CHECK(fabs(ae_luma(&pd, 256, st, &m) - 40) < 0.01 && fabs(ae_luma(&pn, 100, st, &m) - 40) < 0.01 &&
          ae_luma(&p0, 100, st, &m) == m.y && ae_luma(&pd, 256, NULL, &m) == m.y, "one level: %.3f %.3f %.3f",
          ae_luma(&pd, 256, st, &m), ae_luma(&pn, 100, st, &m), ae_luma(&p0, 100, st, &m));
    /* night weights w[i] = 4 + i (s 128, A 64: 4 + 64 i/64): 900 pixels at 16 (i 1, w 5), 100 at 960 (i 60,
       w 64): s1 = (5 x 14400 >> 4) + (64 x 96000 >> 4) = 4500 + 384000, s0 = (4500 >> 4) + (6400 >> 4) = 281 +
       400; 64 x 388500 / 681 = 36511 -> 142.6 (the plain mean: 27.6) */
    memset(st, 0, sizeof st);
    hist_set(st, 16, 900);
    hist_set(st, 960, 100);
    stats_measure(st, ST_SIZE, &m);
    double n = ae_luma(&pn, 100, st, &m);
    CHECK(fabs(n - 36511 / 256.0) < 1e-9 && m.ori == 64u * (900u * 16u + 100u * 960u) / 1000u, "night weights: %.4f (want %.4f), ori %u",
          n, 36511 / 256.0, m.ori);
    /* mirrored (strategy 1): w[63 - i] = 4 + i: w[1] = 66, w[60] = 7: s1 = 59400 + 42000, s0 = 3712 + 43 */
    pn.strategy = 1;
    n = ae_luma(&pn, 100, st, &m);
    CHECK(fabs(n - floor(64.0 * 101400.0 / 3755.0) / 256.0) < 1e-9, "mirrored weights: %.4f", n);
    /* the day tables between their ISO levels: 256 -> slope 15, offset 16; 245 -> 13, 16 (RUN3 A, C) */
    struct ae_params a = ae_p(0), b = ae_p(0);
    static const uint16_t s15[1] = { 15 }, s13[1] = { 13 };
    static const uint8_t o16[1] = { 16 };
    a.iso_num = b.iso_num = 1;
    a.hist_offset = b.hist_offset = o16;
    a.hist_slope = s15;
    b.hist_slope = s13;
    CHECK(ae_luma(&pd, 256, st, &m) == ae_luma(&a, 256, st, &m) && ae_luma(&pd, 245, st, &m) == ae_luma(&b, 245, st, &m) &&
          ae_luma(&pd, 256, st, &m) != ae_luma(&pd, 245, st, &m), "day tables at ISO 256 / 245: %.4f %.4f",
          ae_luma(&pd, 256, st, &m), ae_luma(&pd, 245, st, &m));
}

static void t_ae(void)
{
    struct ae_params pd = ae_p(0), pn = ae_p(1);
    /* the target: linear in ISO, rounded (RUN3_ISP 3: 56 = 14336 at ISO 256 and 245; log2 gave 55) */
    CHECK(ae_target_for(&pd, 100) == 58 && ae_target_for(&pd, 51200) == 20 && ae_target_for(&pd, 141) == 58 &&
          ae_target_for(&pd, 566) == 47 && ae_target_for(&pd, 256) == 56 && ae_target_for(&pd, 245) == 56 &&
          ae_target_for(&pn, 101) == 20 && ae_target_for(&pd, 400) == 50 && ae_target_for(&pd, 99999) == 20,
          "targets: %.2f %.2f %.2f %.2f, ISO 256 %.2f, 245 %.2f, night %.2f", ae_target_for(&pd, 100),
          ae_target_for(&pd, 51200), ae_target_for(&pd, 141), ae_target_for(&pd, 566), ae_target_for(&pd, 256),
          ae_target_for(&pd, 245), ae_target_for(&pn, 101));
    /* the route: anti-flicker steps k x 8333 us (60 Hz) / 10000 us (50 Hz), top step 2245 lines */
    struct ae_state a;
    ae_init(&a, 2245, 1, 60);
    CHECK(ae_step_lines(&a, 1) == 374 && ae_step_lines(&a, 2) == 749 && ae_step_lines(&a, 3) == 1124 &&
          ae_step_lines(&a, 5) == 1874 && ae_top_lines(&a) == 2245,
          "60 Hz steps %u %u %u %u, top %u (want 374 749 1124 1874, 2245)", ae_step_lines(&a, 1), ae_step_lines(&a, 2),
          ae_step_lines(&a, 3), ae_step_lines(&a, 5), ae_top_lines(&a));
    ae_init(&a, 2245, 1, 50);
    CHECK(ae_step_lines(&a, 1) == 450 && ae_step_lines(&a, 4) == 1800 && ae_top_lines(&a) == 2245, "50 Hz steps %u %u top %u",
          ae_step_lines(&a, 1), ae_step_lines(&a, 4), ae_top_lines(&a));
    ae_init(&a, 2245, 1, 0);
    CHECK(ae_top_lines(&a) == 2245 && ae_step_lines(&a, 1) == 0, "no anti-flicker: top %u", ae_top_lines(&a));
    /* the vendor's AE rules on run3's settled states (RUN3_ISP 3): again = the largest table entry
       <= sys_gain, ISP dgain x256 = floor(256 sys_gain / again), Q12 = 16 x, ISO = floor(100 sys_gain / 1024) */
    static const struct { uint32_t lines, sys; uint32_t want_lines; int code; uint32_t again, q12, iso; const char *what; } v[] = {
        { 2245, 2626, 2245, 41, 2624, 4096, 256, "A (lit day)" },
        { 2245, 2513, 2245, 39, 2496, 4112, 245, "C2 (auto day after night)" },
        { 749, 1040, 749, 0, 1024, 4160, 101, "B2 (forced night)" },
    };
    for (unsigned i = 0; i < sizeof v / sizeof v[0]; i++) {
        ae_init(&a, v[i].lines, 0, 60);
        ae_set_route(&a, 1, 63u * 1024u);
        ae_scale(&a, v[i].sys / 1024.0);
        CHECK(a.lines == v[i].want_lines && a.gain == v[i].sys && a.code == v[i].code && a.again == v[i].again &&
              ae_isp_dgain_q12(&a) == v[i].q12 && a.iso == v[i].iso,
              "%s: %u lines gain %u code %d again %u ISP %u ISO %u (want %u %u %d %u %u %u)", v[i].what, a.lines, a.gain,
              a.code, a.again, ae_isp_dgain_q12(&a), a.iso, v[i].want_lines, v[i].sys, v[i].code, v[i].again, v[i].q12, v[i].iso);
    }
    /* without BE slots (isp.be=none) the route is analog only: no ISP gain, gain = the code's */
    ae_init(&a, 2245, 0, 60);
    ae_set_route(&a, 0, 63u * 1024u);
    ae_scale(&a, 2513 / 1024.0);
    CHECK(a.dgain == 256 && a.gain == 2496 && a.code == 39 && a.iso == 243, "analog only: gain %u dgain %u ISO %u", a.gain,
          a.dgain, a.iso);
    /* IR flash: the scene jumps to luma 209 at the night exposure; vendor: back to ~18 within 2.1 s. With
       the real latency (4 or 5 frames) the luma comes down to the target and never falls through it */
    int fr;
    for (int lat = 4; lat <= 5; lat++) {
        ae_init(&a, 1875, 100, 60);
        ae_set_route(&a, 1, 63u * 1024u);
        double k = 209.0 / ae_exposure(&a), he[5], low = 255;   /* luma per exposure unit */
        for (int i = 0; i < 5; i++) he[i] = ae_exposure(&a);
        int settled_at = -1;
        for (fr = 0; fr < 200; fr++) {
            struct meas m;
            memset(&m, 0, sizeof m);
            m.y_valid = 1;
            m.y = fmin(255, k * he[lat - 1]);
            low = fmin(low, m.y);
            ae_step(&a, &pn, &m, NULL);
            for (int i = 4; i > 0; i--) he[i] = he[i - 1];
            he[0] = ae_exposure(&a);
            if (settled_at < 0 && fabs(m.y - 20) <= 2.5) settled_at = fr;
        }
        CHECK(settled_at >= 0 && settled_at <= 42 && low >= 17.5, "IR flash 209 -> 20 in %d frames (vendor <= 42), lowest %.1f, latency %d",
              settled_at, low, lat);
    }
    /* the delays: too bright - the next decision darkens; too dark - not before 8 frames (the vendor's
       white / black delay; until this build vf had them the wrong way round) */
    for (int dark = 0; dark <= 1; dark++) {
        ae_init(&a, 749, 0, 60);
        ae_set_route(&a, 1, 63u * 1024u);
        struct meas m;
        memset(&m, 0, sizeof m);
        m.y_valid = 1;
        m.y = 58;
        for (fr = 0; fr < 20; fr++) ae_step(&a, &pd, &m, NULL);
        double e0 = ae_exposure(&a);
        m.y = dark ? 29 : 116;
        for (fr = 1; fr < 40 && ae_exposure(&a) == e0; fr++) ae_step(&a, &pd, &m, NULL);
        CHECK(dark ? fr - 1 == 2 * AE_PERIOD && ae_exposure(&a) > e0 : fr - 1 == AE_PERIOD && ae_exposure(&a) < e0,
              "luma x %s: the exposure moved after %d frames (%.0f -> %.0f)", dark ? "1/2" : "2", fr - 1, e0, ae_exposure(&a));
    }
    /* after a switch: no decision before the new exposure and the IR-cut are in the statistics */
    ae_init(&a, 749, 0, 60);
    ae_set_route(&a, 1, 63u * 1024u);
    ae_scale(&a, 1.0 / 8.0);
    {
        struct meas m;
        memset(&m, 0, sizeof m);
        m.y_valid = 1;
        m.y = 250;
        double e0 = ae_exposure(&a);
        for (fr = 1; fr < 40 && ae_exposure(&a) == e0; fr++) ae_step(&a, &pn, &m, NULL);
        CHECK(fr - 1 == 8, "the first decision after a switch comes after %d frames (5 of latency + 3 for the IR-cut)", fr - 1);
    }
    /* dark room: the AE goes to the longest exposure and the gain cap */
    for (int hz = 50; hz <= 60; hz += 10) {
        ae_init(&a, 2245, 1, hz);
        ae_set_route(&a, 1, 63u * 1024u);
        for (fr = 0; fr < 400; fr++) {
            struct meas m;
            memset(&m, 0, sizeof m);
            m.y_valid = 1;
            m.y = 3.5;
            ae_step(&a, &pd, &m, NULL);
        }
        CHECK(a.lines == 2245 && a.code == 127 && a.gain == 63u * 1024u && ae_isp_dgain_q12(&a) == 16384,
              "dark room %d Hz: %u lines code %d gain %u ISP %u (want 2245 / 127 / 63x: ISP gain 4.0)", hz, a.lines,
              a.code, a.gain, ae_isp_dgain_q12(&a));
    }
    ae_init(&a, 2245, 1, 60);                       /* analog only: 15.75x */
    for (fr = 0; fr < 400; fr++) {
        struct meas m;
        memset(&m, 0, sizeof m);
        m.y_valid = 1;
        m.y = 3.5;
        ae_step(&a, &pd, &m, NULL);
    }
    CHECK(a.lines == 2245 && a.code == 127 && a.gain == MIS_AGAIN_MAX, "dark room, analog only: %u lines code %d", a.lines, a.code);
    /* bright: converges to 58 +- 4 at ISO 100, lines short or an anti-flicker step */
    ae_init(&a, 2245, 1, 60);
    ae_set_route(&a, 1, 63u * 1024u);
    double kb = 5.0;
    for (fr = 0; fr < 600; fr++) {
        struct meas m;
        memset(&m, 0, sizeof m);
        m.y_valid = 1;
        m.y = fmin(255, kb * ae_exposure(&a) / 100.0);
        ae_step(&a, &pd, &m, NULL);
    }
    double y = kb * ae_exposure(&a) / 100.0;
    int step = a.lines < 374 || a.lines == 2245;
    for (int i = 1; i <= 5; i++) step |= a.lines == ae_step_lines(&a, i);
    CHECK(fabs(y - 58) <= 4 && step, "bright: luma %.1f lines %u code %d", y, a.lines, a.code);
    /* no exposure is out of reach: the lines are floored and the gain carries the rest. 603 scenes whose
       ideal exposure is 1 .. 400 lines all end within the tolerance (rounded lines left 122 of them off) */
    int stuck = 0;
    for (int i = 0; i < 603; i++) {
        double ideal = pow(400.0, i / 602.0), y1 = 0;
        ae_init(&a, 2245, 1, 60);
        ae_set_route(&a, 1, 63u * 1024u);
        for (fr = 0; fr < 600; fr++) {
            struct meas m;
            memset(&m, 0, sizeof m);
            m.y_valid = 1;
            /* what the sensor and the ISP apply: lines x analog gain x ISP gain */
            y1 = m.y = fmin(255, 58.0 * a.lines * (a.again / 1024.0) * (a.dgain / 256.0) / ideal);
            ae_step(&a, &pd, &m, NULL);
        }
        stuck += fabs(y1 - ae_target_for(&pd, a.iso)) > 2;
    }
    CHECK(stuck == 0, "%d of 603 bright scenes end off the target", stuck);
    /* a live change of the cap or of the mains frequency applies at once (ae_reapply) */
    ae_init(&a, 2245, 0, 60);
    ae_set_route(&a, 1, 63u * 1024u);
    ae_scale(&a, 63.0);
    CHECK(a.gain == 63u * 1024u, "dark limit before the cap change: gain %u", a.gain);
    ae_set_route(&a, 1, 16u * 1024u);
    a.frames = AE_PERIOD - 1;                            /* the next decision must not come before the statistics show it */
    CHECK(ae_reapply(&a) == 1 && a.frames == 0 && a.gain == 16u * 1024u && a.code == 127 && a.dgain == 260, "cap 16x: gain %u code %d dgain %u",
          a.gain, a.code, a.dgain);                      /* 16384 / 16128 -> floor(260.06) */
    CHECK(ae_reapply(&a) == 0, "re-applied under the same cap: no change");
    ae_set_route(&a, 0, 63u * 1024u);                    /* analog only: 15.75x, no ISP gain */
    CHECK(ae_reapply(&a) == 1 && a.code == 127 && a.gain == MIS_AGAIN_MAX && a.dgain == 256, "analog only: gain %u dgain %u",
          a.gain, a.dgain);
    ae_init(&a, 749, 0, 60);
    ae_set_route(&a, 1, 63u * 1024u);
    ae_scale(&a, 1040.0 / 1024.0);
    ae_set_mains(&a, 50);
    CHECK(ae_reapply(&a) == 1 && a.lines == 450 && fabs(a.gain / 1024.0 * 450 - 749 * 1040.0 / 1024.0) < 5,
          "mains 60 -> 50 Hz: %u lines gain %u (the same exposure, 450-line step)", a.lines, a.gain);
    /* the switch jump: 1/8 to night, 8x back (A 5753 -> B2 761: x 7.6) */
    ae_init(&a, 2245, 0, 60);
    ae_set_route(&a, 1, 63u * 1024u);
    ae_scale(&a, 2626 / 1024.0);
    double e0 = ae_exposure(&a);
    ae_scale(&a, 1.0 / 8.0);
    CHECK(fabs(ae_exposure(&a) * 8 / e0 - 1) < 0.05 && a.frames == -AE_SWITCH_HOLD, "x 1/8: %.0f -> %.0f", e0, ae_exposure(&a));
    ae_scale(&a, 8.0);
    CHECK(fabs(ae_exposure(&a) / e0 - 1) < 0.05, "x 8 back: %.0f", ae_exposure(&a));
}

/* ------------------------------------------------------------------ run3 statistics */
struct half { char sample[16]; double t; int ori_text, target, error; uint32_t iso; int dn; char dn_state[8]; int luma;
              double rg, bg, diff, r, g, b; };
struct slot { char sample[8]; uint32_t frame, lines; int code; uint32_t again, q12, iso; };
static int load_slots(struct slot *sl, int max)
{
    char p[400];
    snprintf(p, sizeof p, "%s/tests/data/run3_slots.csv", cap_dir);
    FILE *f = fopen(p, "r");
    CHECK(f != NULL, "open %s", p);
    if (!f) return 0;
    struct csv r;
    int n = 0;
    if (!fgets(r.line, sizeof r.line, f)) { fclose(f); return 0; }
    while (n < max && fgets(r.line, sizeof r.line, f)) {
        if (csv_split(&r) != 7)
            continue;
        struct slot *x = &sl[n++];
        snprintf(x->sample, sizeof x->sample, "%s", r.col[0]);
        x->frame = (uint32_t)atoi(r.col[1]); x->lines = (uint32_t)atoi(r.col[2]); x->code = atoi(r.col[3]);
        x->again = (uint32_t)atoi(r.col[4]); x->q12 = (uint32_t)atoi(r.col[5]); x->iso = (uint32_t)atoi(r.col[6]);
    }
    fclose(f);
    return n;
}
static double slot_e(const struct slot *x) { return x->lines * (x->again / 1024.0) * (x->q12 / 4096.0); }
static int load_halves(struct half *hv, int max, uint8_t **blob)
{
    char p[400];
    snprintf(p, sizeof p, "%s/tests/data/run3_stat_halves.csv", cap_dir);
    FILE *f = fopen(p, "r");
    CHECK(f != NULL, "open %s", p);
    if (!f) return 0;
    struct csv h, r;
    int n = 0;
    if (!fgets(h.line, sizeof h.line, f)) { fclose(f); return 0; }
    csv_split(&h);
    while (n < max && fgets(r.line, sizeof r.line, f)) {
        if (csv_split(&r) != 16)
            continue;
        struct half *x = &hv[n++];
        memset(x, 0, sizeof *x);
        snprintf(x->sample, sizeof x->sample, "%s", r.col[1]);
        x->t = atof(r.col[2]);
        x->ori_text = atoi(r.col[3]);
        x->target = atoi(r.col[4]);
        x->error = atoi(r.col[5]);
        x->iso = (uint32_t)atoi(r.col[6]);
        x->dn = r.col[7][0] != 0;
        snprintf(x->dn_state, sizeof x->dn_state, "%s", r.col[8]);
        x->luma = atoi(r.col[9]);
        x->rg = atof(r.col[10]); x->bg = atof(r.col[11]); x->diff = atof(r.col[12]);
        x->r = atof(r.col[13]); x->g = atof(r.col[14]); x->b = atof(r.col[15]);
    }
    fclose(f);
    snprintf(p, sizeof p, "%s/tests/data/run3_stat_halves.bin", cap_dir);
    f = fopen(p, "rb");
    CHECK(f != NULL, "open %s", p);
    if (!f) return 0;
    *blob = malloc((size_t)n * ST_SIZE);
    size_t got = *blob ? fread(*blob, ST_SIZE, (size_t)n, f) : 0;
    fclose(f);
    CHECK(got == (size_t)n, "%s: %zu of %d halves", p, got, n);
    return got == (size_t)n ? n : 0;
}
static double r2(double x) { return floor(x * 100.0 + 0.5) / 100.0; }   /* printf %.2f of a positive value */

static void t_run3_stats(void)
{
    struct half hv[40];
    uint8_t *blob = NULL;
    int n = load_halves(hv, 40, &blob);
    CHECK(n == 36, "%d run3 statistics halves (want 36)", n);
    struct ae_params pd = ae_p(0), pn = ae_p(1);
    struct slot sl[90];
    int nsl = load_slots(sl, 90);
    CHECK(nsl == 90, "%d recorded slots (want 90)", nsl);
    int dn_ok = 0, dn_n = 0, ori_ok = 0, ori_n = 0, night_ok = 0, zone_low = 0;
    int meas_ok = 0, dec_ok = 0, b1_dark = 0, b1_hold = 0, plain_b1 = 0, tgt_ok = 0;
    double worst = 0, mworst = 0;
    for (int i = 0; i < n; i++) {
        const struct half *x = &hv[i];
        const uint8_t *st = blob + (size_t)i * ST_SIZE;
        struct meas m;
        stats_measure(st, ST_SIZE, &m);
        char ph = x->sample[0];
        int settled = ph == 'A' || x->sample[1] == '2';   /* A1 A2 B2 C2 steady; B1 / C1: AE / AWB moving */
        /* the vendor's ori_avg (status text, up to 1.5 s older than the half): within 0.5 % */
        if (settled) {
            double dv = fabs((double)m.ori - x->ori_text) / x->ori_text;
            ori_n++;
            if (dv < 0.005) ori_ok++;
            if (dv > worst) worst = dv;
            if (m.zone_y * 256.0 < 0.95 * m.ori && ph != 'B') zone_low++;    /* the zone mean is ~7.7 % lower */
        }
        /* the histogram totals 16 x 2304 x 1728 in 34 of 36 halves; C2 s0/s1 half 0 are torn copies */
        int torn = !strcmp(x->sample, "C2 s0 h0") || !strcmp(x->sample, "C2 s1 h0");
        CHECK(m.y_src == 2 && (m.hist_sum == 63700992u) != torn, "%s: histogram total %u (16 x 2304 x 1728 = 63700992)",
              x->sample, m.hist_sum);
        /* a [DN] line this half reproduces: the vendor's printed numbers, to the last digit */
        if (x->dn) {
            dn_n++;
            struct dn_eval e;
            dn_evaluate(&m, &e);
            int ok = m.cnt_src == 'C' && r2(m.r) == x->r && r2(m.g) == x->g && r2(m.b) == x->b && r2(m.rg) == x->rg &&
                     r2(m.bg) == x->bg && r2(e.diff) == x->diff && e.luma == x->luma && !e.night_cond;
            if (ok) dn_ok++;
            else
                fprintf(stderr, "  %s: luma %d RG %.2f BG %.2f diff %.2f R %.2f G %.2f B %.2f (cnt %c); [DN] %d %.2f %.2f %.2f %.2f %.2f %.2f\n",
                        x->sample, e.luma, m.rg, m.bg, e.diff, m.r, m.g, m.b, m.cnt_src, x->luma, x->rg, x->bg, x->diff, x->r, x->g, x->b);
        }
        /* forced night with the lamp: count C only (A, B = 0..1), a day condition on every half */
        if (ph == 'B' && x->sample[1] == '2') {
            struct dn_eval e;
            dn_evaluate(&m, &e);
            char b[64];
            if (m.cnt_src == 'C' && m.cnt > 9000 && m.cnt < 9400 && fabs(m.rg - 0.912) < 0.01 && fabs(m.bg - 0.752) < 0.01 &&
                e.day_cond && e.luma == 18 && !strcmp(dn_terms_str(e.terms, DN_NIGHT, b, sizeof b), "BG<0.8+BG<0.9&diff>0.1"))
                night_ok++;
            else
                fprintf(stderr, "  %s: cnt %c %u RG %.3f BG %.3f luma %d terms %s\n", x->sample, m.cnt_src, m.cnt, m.rg, m.bg,
                        e.luma, dn_terms_str(e.terms, DN_NIGHT, b, sizeof b));
        }
        /* what the vendor's AE regulates: target - error of the status text = the weighted mean, within 0.2 %;
           the target too (14336 / 5120) */
        const struct ae_params *pp = ph == 'B' ? &pn : &pd;
        double want = x->target - x->error, got = 256.0 * ae_luma(pp, x->iso, st, &m);
        tgt_ok += ae_target_for(pp, x->iso) * 256.0 == x->target;
        if (settled) {
            double dv = fabs(got - want) / want;
            if (dv < 0.002) meas_ok++;
            else fprintf(stderr, "  %s: measure %.0f, the status text's target - error %.0f\n", x->sample, got, want);
            if (dv > mworst) mworst = dv;
        }
        /* AE decides what the vendor's AE did: from the vendor's newest slot and this half, two periods of
           ae_step against the vendor's own exposure over the sample's 5 slots */
        if (nsl == 90) {
            const struct slot *s0 = &sl[i / 2 * 5], *s4 = s0 + 4;
            double r = slot_e(s4) / slot_e(s0);
            int vendor = r > 1.005 ? 1 : r < 0.995 ? -1 : 0, vf[2];
            for (int plain = 0; plain <= 1; plain++) {
                struct ae_state a;
                struct ae_params p1 = *pp;
                if (plain) p1.hist_slope = NULL;        /* as vf regulated before: the plain mean */
                ae_init(&a, s4->lines, s4->code, 60);
                ae_set_route(&a, 1, 63u * 1024u);
                ae_scale(&a, slot_e(s4) / ae_exposure(&a));
                a.frames = 0;
                double e = ae_exposure(&a);
                for (int k = 0; k < 2 * AE_PERIOD; k++)
                    ae_step(&a, &p1, &m, st);
                vf[plain] = ae_exposure(&a) > 1.005 * e ? 1 : ae_exposure(&a) < 0.995 * e ? -1 : 0;
            }
            CHECK(!strncmp(s0->sample, x->sample, 5) && !strncmp(s4->sample, x->sample, 5), "%s: slots of %s / %s", x->sample,
                  s0->sample, s4->sample);
            if (vf[0] == vendor) dec_ok++;
            else fprintf(stderr, "  %s: vf %d, the vendor %d (measure %.2f target %.1f)\n", x->sample, vf[0], vendor, got / 256, x->target / 256.0);
            if (ph == 'B' && x->sample[1] == '1') {
                b1_dark += vendor == -1 && vf[0] == -1;
                b1_hold += vendor == 0 && vf[0] == 0;
                plain_b1 += vf[1] == 1;
            }
        }
    }
    CHECK(dn_n == 12 && dn_ok == 12, "[DN] lines reproduced from the statistics: %d of %d (want 12 of 12)", dn_ok, dn_n);
    CHECK(ori_n == 24 && ori_ok == 24, "ori = the vendor's ori_avg within 0.5 %%: %d of %d (worst %.2f %%)", ori_ok, ori_n, 100 * worst);
    CHECK(night_ok == 6, "forced-night halves: count C, RG 0.91 BG 0.75, a day condition: %d of 6", night_ok);
    CHECK(zone_low == 18, "the zone mean is below the vendor's luma in the steady day halves: %d of 18", zone_low);
    CHECK(meas_ok == 24, "the AE measure = the vendor's target - error within 0.2 %%: %d of 24 steady halves (worst %.2f %%)", meas_ok,
          100 * mworst);
    CHECK(tgt_ok == 36, "the AE target = the status text's: %d of 36", tgt_ok);
    CHECK(dec_ok == 36 && b1_dark == 4 && b1_hold == 2, "AE decides as the vendor did in %d of 36 halves (B1 s0, s1 darker: %d of 4; "
          "B1 s2 hold: %d of 2)", dec_ok, b1_dark, b1_hold);
    CHECK(plain_b1 == 6, "the plain mean would have brightened B1 in %d of 6 halves", plain_b1);
    /* each recorded exposure state can be set: some exposure e gives exactly these lines, code and ISP gain */
    int reach = 0;
    for (int i = 0; i < nsl; i++) {
        int hit = 0;
        for (double f = 0.99; f < 1.02 && !hit; f += 0.00005) {
            struct ae_state a;
            ae_init(&a, sl[i].lines, sl[i].code, 60);
            ae_set_route(&a, 1, 63u * 1024u);
            ae_scale(&a, slot_e(&sl[i]) * f / ae_exposure(&a));
            hit = a.lines == sl[i].lines && a.code == sl[i].code && a.again == sl[i].again && ae_isp_dgain_q12(&a) == sl[i].q12 &&
                  a.iso == sl[i].iso;
        }
        reach += hit;
        if (!hit)
            fprintf(stderr, "  %s frame %u: %u lines code %d ISP %u cannot be set\n", sl[i].sample, sl[i].frame, sl[i].lines, sl[i].code, sl[i].q12);
    }
    CHECK(reach == 90, "%d of 90 recorded exposure states can be set", reach);
    /* B1 (the lamp in view under IR, clipping): word 1023 is part of the vendor's mean */
    if (n == 36) {
        const uint8_t *st = blob + 14u * ST_SIZE;                        /* B1 s1 h0 */
        struct meas m;
        stats_measure(st, ST_SIZE, &m);
        uint64_t s1 = 0;                              /* the mean without word 1023 (same total) */
        for (unsigned j = 0; j < 1023; j++)
            s1 += (uint64_t)xm_rd32(st, ST_HIST + 4u * j) * j;
        uint32_t without = (uint32_t)(64u * s1 / m.hist_sum);
        CHECK(!strcmp(hv[14].sample, "B1 s1 h0") && m.ori == 1248 && without == 1121 && m.hist_1023 == 123408,
              "%s: ori %u, without word 1023 %u (RUN3_DELTA: 1248 / 1121), word 1023 = %u", hv[14].sample, m.ori, without,
              m.hist_1023);
        CHECK(m.top_frac > 0.002 && m.top_frac < 0.02, "B1 clipped share %.4f", m.top_frac);
    }
    /* the vendor's switch out of the forced night (run3 356.29 -> 360.19 s): from NIGHT, re-armed, the
       real B2 statistics as the tick inputs: DAY on the 40th tick */
    if (n == 36) {
        struct dn_state d;
        struct dn_params p = { 30, 40, 60 };
        uint64_t t = 5000000;
        dn_init(&d, DN_NIGHT, t - 60000);
        dn_rearm(&d, DN_NIGHT, t - 60000);
        int k, sw = -1;
        for (k = 1; k <= 60 && sw < 0; k++, t += 100) {
            struct meas m;
            stats_measure(blob + (size_t)(18 + k % 6) * ST_SIZE, ST_SIZE, &m);
            sw = dn_tick(&d, &p, &m, t);
        }
        CHECK(sw == DN_DAY && k - 1 == 40, "B2 statistics from NIGHT: %s after %d ticks (vendor: DAY, 40)", sw == DN_DAY ? "DAY" : "-", k - 1);
        CHECK(d.last.cnt_src == 'C', "count source %c", d.last.cnt_src ? d.last.cnt_src : '-');
    }
    /* the day statistics in DAY: no night condition, ever */
    if (n == 36) {
        struct dn_state d;
        struct dn_params p = { 30, 40, 60 };
        dn_init(&d, DN_DAY, 0);
        int sw = 0;
        for (int k = 0; k < 400; k++) {
            int i = k % 24 + (k % 24 >= 12 ? 12 : 0);                     /* A1 A2 (0..11), C1 C2 (24..35) */
            struct meas m;
            stats_measure(blob + (size_t)i * ST_SIZE, ST_SIZE, &m);
            sw += dn_tick(&d, &p, &m, 100000u + 100u * (unsigned)k) >= 0;
        }
        CHECK(sw == 0 && d.night_cnt == 0, "lit day statistics: %d switches, night count %d", sw, d.night_cnt);
    }
    free(blob);
}

/* ------------------------------------------------------------------ the BE slot (isp.be=vendor) */
static int words_differ(const uint8_t *a, const uint8_t *b)
{
    int n = 0;
    for (unsigned o = 0; o < BE_SLOT_SIZE; o += 4)
        n += memcmp(a + o, b + o, 4) != 0;
    return n;
}
static int copy_file(const char *from, const char *to, long flip_at, long trunc_to)
{
    FILE *a = fopen(from, "rb"), *b = fopen(to, "wb");
    int c, ok = a && b;
    long i = 0;
    while (ok && (c = fgetc(a)) != EOF && (trunc_to < 0 || i < trunc_to)) {
        if (i == flip_at) c ^= 1;
        fputc(c, b);
        i++;
    }
    if (a) fclose(a);
    if (b) fclose(b);
    return ok ? 0 : -1;
}

static void t_be(const struct pq_tuning *day, const struct pq_tuning *night)
{
    char dd[300];
    snprintf(dd, sizeof dd, "%s/data", cap_dir);
    static struct be_base vb;
    char why[200];
    int r = be_base_load(dd, &vb, why, sizeof why);
    CHECK(r == 0, "the vendor base images in %s: %s", dd, why);
    if (r) return;
    /* the recorded slots carry no update flag and no record vf-capture would not rewrite */
    int flags = 0;
    for (int k = 0; k < 6; k++)
        flags += xm_rd32(vb.day, be_rec_off(k)) + xm_rd32(vb.night, be_rec_off(k));
    CHECK(flags == 0, "update flags in the bases: %d", flags);
    CHECK(words_differ(vb.day, vb.night) == 221, "day vs night base: %d words differ (RUN3_DELTA: 221)", words_differ(vb.day, vb.night));
    /* the day/night switch = the base swap: chroma pair, CCM enable (RUN3_ISP 4.2.5) */
    CHECK(vb.day[BE_CHROMA + 2] == 100 && vb.day[BE_CHROMA + 3] == 100 && vb.night[BE_CHROMA + 2] == 0 &&
          vb.night[BE_CHROMA + 3] == 0 && xm_rd32(vb.day, BE_CCM_EN) >> 31 == 1 && xm_rd32(vb.night, BE_CCM_EN) >> 31 == 0 &&
          !memcmp(vb.day + BE_CSC, vb.night + BE_CSC, 18),
          "base swap: chroma %u/%u -> %u/%u, CCM enable %u -> %u, CSC the same", vb.day[BE_CHROMA + 2], vb.day[BE_CHROMA + 3],
          vb.night[BE_CHROMA + 2], vb.night[BE_CHROMA + 3], xm_rd32(vb.day, BE_CCM_EN) >> 31, xm_rd32(vb.night, BE_CCM_EN) >> 31);
    /* vf-capture's composition of the vendor's own state reproduces the recorded slot byte for byte:
       A2 (2245 lines, code 41, ISP 1.0, ISO 256, WB 7472/8528, day gamma, frame 3097) and B2 (749
       lines, code 0, ISP 4160, ISO 101, WB 4864/9168, night gamma, frame 6427) */
    static uint8_t slot[BE_SLOT_SIZE];
    struct be_frame f;
    memset(&f, 0, sizeof f);
    f.base = vb.day;
    mis_exposure_regs(2245, 41, MIS_VTS, &f.regs);
    f.isp_dgain = 4096; f.wb_r = 7472; f.wb_b = 8528;
    f.gamma = day->valid ? day->gamma : NULL;
    f.vendor = 1; f.frame = 3097; f.lines = 2245; f.again = mis_again_x1024(41); f.iso = 256;
    be_compose(slot, &f);
    CHECK(day->valid && !memcmp(slot, vb.day, BE_SLOT_SIZE), "A2 recomposed: %d words differ from the recorded slot",
          words_differ(slot, vb.day));
    memset(&f, 0, sizeof f);
    f.base = vb.night;
    mis_exposure_regs(749, 0, MIS_VTS, &f.regs);
    f.isp_dgain = 4160; f.wb_r = 4864; f.wb_b = 9168;
    f.gamma = night->valid ? night->gamma : NULL;
    f.vendor = 1; f.frame = 6427; f.lines = 749; f.again = 1024; f.iso = 101;
    be_compose(slot, &f);
    CHECK(night->valid && !memcmp(slot, vb.night, BE_SLOT_SIZE), "B2 recomposed: %d words differ from the recorded slot",
          words_differ(slot, vb.night));
    /* Q12 placement (R2): the ISP gain 4 x at 0x20ac and g<<16|g at 0x38c/0x390; WB R<<16|Gr,
       B<<16|Gb at 0x374/0x378; 0 = the base's WB; counters; update flags only where asked */
    memset(&f, 0, sizeof f);
    f.base = vb.day;
    mis_exposure_regs(1124, 64, MIS_VTS, &f.regs);
    f.update = 1u << 0 | 1u << 1 | 1u << 3;
    f.isp_dgain = 4112;
    f.gamma_keep = 1;
    f.vendor = 1; f.frame = 7; f.lines = 1124; f.again = mis_again_x1024(64); f.iso = 1005;
    be_compose(slot, &f);
    int q = 1;
    for (int i = 0; i < 4; i++) q &= xm_rd32(slot, BE_SYNC_GAIN + 4u * (unsigned)i) == 4112;
    CHECK(q && xm_rd32(slot, BE_ISP_DGAIN) == 0x10101010u && xm_rd32(slot, BE_ISP_DGAIN + 4) == 0x10101010u &&
          xm_rd32(slot, BE_AE_ISP_DGAIN) == 4112 && xm_rd32(slot, BE_WB) == xm_rd32(vb.day, BE_WB) &&
          xm_rd32(slot, BE_WB + 4) == xm_rd32(vb.day, BE_WB + 4),
          "Q12 ISP gain: 0x20ac %u, 0x38c %08x 0x390 %08x; WB kept %08x", xm_rd32(slot, BE_SYNC_GAIN), xm_rd32(slot, BE_ISP_DGAIN),
          xm_rd32(slot, BE_ISP_DGAIN + 4), xm_rd32(slot, BE_WB));
    CHECK(xm_rd32(slot, BE_FRAME_NO) == 7 && xm_rd32(slot, BE_FRAME_NEXT) == 8 && xm_rd32(slot, BE_AE_INT_US) == 24977 &&
          xm_rd32(slot, BE_AE_AGAIN) == 4096 && xm_rd32(slot, BE_AE_ISO) == 1005 && xm_rd32(slot, BE_AE_DGAIN) == 1024,
          "counters / AE copies: %u %u %u us again %u ISO %u", xm_rd32(slot, BE_FRAME_NO), xm_rd32(slot, BE_FRAME_NEXT),
          xm_rd32(slot, BE_AE_INT_US), xm_rd32(slot, BE_AE_AGAIN), xm_rd32(slot, BE_AE_ISO));
    int rec_ok = 1;
    for (int k = 0; k < 6; k++) {
        unsigned o = be_rec_off(k);
        static const uint8_t want_data[6] = { 0x64, 0x04, 0x78, 64, 0xa7, 0x0a };   /* 1124 lines, code 64 */
        rec_ok &= xm_rd32(slot, o) == ((k == 0 || k == 1 || k == 3) ? 1u : 0u) && xm_rd32(slot, o + 4) == 2 &&
                  xm_rd32(slot, o + 8) == 0 && xm_rd32(slot, o + 12) == 0x60 && xm_rd32(slot, o + 16) == be_sync_regs[k] &&
                  xm_rd32(slot, o + 20) == 2 && xm_rd32(slot, o + 24) == want_data[k] && xm_rd32(slot, o + 28) == 1;
    }
    CHECK(rec_ok, "sync records: data and update flags");
    /* and nothing else: outside the per-frame fields the slot is the base */
    int other = 0;
    for (unsigned o = 0; o < BE_SLOT_SIZE; o++) {
        int dyn = (o >= 0x1898 && o < 0x196c) || (o >= 0x20ac && o < 0x20bc) || (o >= 0x038c && o < 0x0394) ||
                  (o >= 0x1858 && o < 0x185c) || (o >= 0x2120 && o < 0x2124) || (o >= 0x20c8 && o < 0x20d0) ||
                  (o >= 0x20dc && o < 0x20e0) || (o >= 0x20f4 && o < 0x20fc);
        other += !dyn && slot[o] != vb.day[o];
    }
    CHECK(other == 0, "%d bytes outside the per-frame fields differ from the base", other);
    /* WB written (awb_apply): the vendor's own words for the lit room's gains */
    f.wb_r = gain_q12(467 / 256.0);
    f.wb_b = gain_q12(533 / 256.0);
    be_compose(slot, &f);
    CHECK(xm_rd32(slot, BE_WB) == 0x1d301000u && xm_rd32(slot, BE_WB + 4) == 0x21501000u,
          "WB words %08x %08x (the vendor's 0x1d301000 0x21501000)", xm_rd32(slot, BE_WB), xm_rd32(slot, BE_WB + 4));
    /* gamma off: the enable word 0, the LUT bytes as they are */
    f.gamma = NULL;
    f.gamma_keep = 0;
    be_compose(slot, &f);
    CHECK(xm_rd32(slot, BE_GAMMA_EN) == 0 && !memcmp(slot + BE_GAMMA_LUT, vb.day + BE_GAMMA_LUT, 514), "gamma off");
    /* the base swap at a switch: the same inputs on the night base give the vendor's grey night */
    f.base = vb.night;
    f.gamma = night->valid ? night->gamma : NULL;
    be_compose(slot, &f);
    CHECK(slot[BE_CHROMA + 2] == 0 && slot[BE_CHROMA + 3] == 0 && xm_rd32(slot, BE_CCM_EN) >> 31 == 0 &&
          !memcmp(slot + BE_GAMMA_LUT, vb.night + BE_GAMMA_LUT, 514) && !memcmp(slot + BE_DRC_CURVE, vb.night + BE_DRC_CURVE, 128),
          "night base: chroma, CCM enable, the PQBin night gamma = the recorded LUT, DRC");
    /* regs / zero modes: no counters, but the AE copies and the two constants (the kernel reads them) */
    static uint8_t zero[BE_SLOT_SIZE];
    memset(zero, 0, sizeof zero);
    memset(&f, 0, sizeof f);
    f.base = zero;
    f.regs = (struct mis_regs){ 0xc5, 0x08, 0xc4, 0x01, 0xa0, 0x0b };
    f.isp_dgain = Q12_ONE;
    f.lines = 2245; f.again = mis_again_x1024(1); f.iso = 103;
    be_compose(slot, &f);
    CHECK(xm_rd32(slot, BE_SYNC_GAIN) == 4096 && xm_rd32(slot, BE_ISP_DGAIN) == 0x10001000u && xm_rd32(slot, BE_FRAME_NO) == 0 &&
          xm_rd32(slot, BE_FRAME_NEXT) == 0 && xm_rd32(slot, BE_WB) == 0 && xm_rd32(slot, BE_GAMMA_EN) == 0,
          "zero base: unity ISP gain 4096 (was 0x100 = 1/16), no counters");
    CHECK(xm_rd32(slot, 0x20c8) == 103 && xm_rd32(slot, 0x20cc) == 49888 && xm_rd32(slot, 0x20dc) == 4096 &&
          xm_rd32(slot, 0x20f4) == 1056 && xm_rd32(slot, 0x20f8) == 1024 && xm_rd32(slot, 0x210c) == 1 && xm_rd32(slot, 0x2114) == 1 &&
          xm_rd32(slot, 0x2110) == 0, "zero base: the frame information %u %u %u %u %u / %u %u", xm_rd32(slot, 0x20c8),
          xm_rd32(slot, 0x20cc), xm_rd32(slot, 0x20dc), xm_rd32(slot, 0x20f4), xm_rd32(slot, 0x20f8), xm_rd32(slot, 0x210c),
          xm_rd32(slot, 0x2114));
    /* the FE slot */
    static uint8_t fe[FE_IMAGE_SIZE];
    fe_compose(fe, sizeof fe, vb.fe, 77);
    uint8_t want[FE_IMAGE_SIZE];
    memcpy(want, vb.fe, sizeof want);
    xm_wr32(want, FE_FRAME_NO, 77);
    CHECK(!memcmp(fe, want, sizeof fe) && xm_rd32(vb.fe, FE_FRAME_NO) == 3097 && xm_rd16(vb.fe, 0x12) == 20 &&
          xm_rd32(vb.fe, 0x14) == 3013 && xm_rd32(vb.fe, 0x18) == 2250, "FE: the recorded image + frame number");
    fe_compose(fe, sizeof fe, NULL, 77);
    int nz = 0;
    for (unsigned i = 0; i < sizeof fe; i++) nz += fe[i] != 0;
    CHECK(nz == 0, "FE without a base: zeros");
    CHECK(gain_q12(304 / 256.0) == 4864 && gain_q12(573 / 256.0) == 9168 && gain_q12(0.5) == 4096 && gain_q12(20) == 65535,
          "Q12 WB gains (x256 AWB x 16)");
    /* tampered, short or missing files are refused (vf-capture then runs as isp.be=regs) */
    char td[] = "/tmp/vfc-be-XXXXXX";
    if (mkdtemp(td)) {
        char a[400], b[400];
        static const char *const names[3] = { VF_BE_DAY_FILE, VF_BE_NIGHT_FILE, VF_FE_FILE };
        for (int i = 0; i < 3; i++) {
            snprintf(a, sizeof a, "%s/%s", dd, names[i]);
            snprintf(b, sizeof b, "%s/%s", td, names[i]);
            copy_file(a, b, i == 1 ? 0x8c2 : -1, -1);          /* the night base with its chroma byte changed */
        }
        static struct be_base t;
        CHECK(be_base_load(td, &t, why, sizeof why) != 0 && strstr(why, "sha256"), "a changed byte: %s", why);
        snprintf(a, sizeof a, "%s/%s", dd, VF_BE_NIGHT_FILE);
        snprintf(b, sizeof b, "%s/%s", td, VF_BE_NIGHT_FILE);
        copy_file(a, b, -1, -1);
        snprintf(a, sizeof a, "%s/%s", dd, VF_FE_FILE);
        snprintf(b, sizeof b, "%s/%s", td, VF_FE_FILE);
        copy_file(a, b, -1, 255);
        CHECK(be_base_load(td, &t, why, sizeof why) != 0 && strstr(why, "not 256 bytes"), "a short file: %s", why);
        unlink(b);
        CHECK(be_base_load(td, &t, why, sizeof why) != 0 && strstr(why, "No such file"), "a missing file: %s", why);
        for (int i = 0; i < 2; i++) {
            snprintf(b, sizeof b, "%s/%s", td, names[i]);
            unlink(b);
        }
        rmdir(td);
    }
}

/* ------------------------------------------------------------------ AWB, stats, PQBin, table, settings */
static void t_awb(const struct pq_tuning *t)
{
    struct awb_cal c;
    awb_cal_from_pq(t, &c);
    CHECK(c.n == 7, "%d calibration points", c.n);
    static const double cts[3] = { 2856, 5000, 6500 };
    static const double rgs[3] = { 1.434, 2.137, 2.328 }, bgs[3] = { 2.723, 1.707, 1.465 };
    for (int k = 0; k < 3; k++) {
        static uint8_t st[ST_SIZE];
        memset(st, 0, sizeof st);
        xm_wr16(st, ST_ROWS, 8);
        xm_wr16(st, ST_COLS, 12);
        for (int r = 0; r < 8; r++)
            for (int z = 0; z < 12; z++) {
                unsigned o = ST_ZONES + (unsigned)r * ST_ZONE_ROW_STRIDE + (unsigned)z * 16u;
                double g = 100 * 256.0 * (0.5 + 0.08 * ((r * 12 + z) % 7));
                xm_wr32(st, o, (uint32_t)(g / rgs[k]));
                xm_wr32(st, o + 4, (uint32_t)g);
                xm_wr32(st, o + 8, (uint32_t)(g / bgs[k]));
                xm_wr32(st, o + 12, (uint32_t)g);
            }
        struct meas m;
        stats_measure(st, ST_SIZE, &m);
        struct awb_state w;
        awb_init(&w);
        for (int i = 0; i < 60; i++)
            awb_step(&w, &c, st, &m);
        CHECK(fabs(w.rgain - rgs[k]) < 0.06 && fabs(w.bgain - bgs[k]) < 0.06 && fabs((double)w.ct - cts[k]) < 250,
              "AWB at %.0f K: R %.3f B %.3f CT %u", cts[k], w.rgain, w.bgain, w.ct);
    }
}

static void t_stats(void)
{
    static uint8_t st[ST_SIZE];
    memset(st, 0, sizeof st);
    for (int i = 0; i < 256; i++)
        xm_wr32(st, ST_HIST + 16u * (unsigned)i, i == 40 ? 1000u : 0u);
    xm_wr64(st, ST_GROUP_A, 600000);
    xm_wr64(st, ST_GROUP_A + 8, 1000000);
    xm_wr64(st, ST_GROUP_A + 16, 700000);
    xm_wr32(st, ST_COUNT_B, 1000);
    struct meas m;
    stats_measure(st, ST_SIZE, &m);
    CHECK(m.y_valid && m.y_src == 2 && m.ori == 10240 && fabs(m.y - 40) < 1e-9, "histogram mean: ori %u y %.2f src %d", m.ori, m.y, m.y_src);
    CHECK(m.rgb_valid && m.cnt_src == 'B' && m.cnt == 1000 && fabs(m.rg - 0.6) < 1e-9 && fabs(m.bg - 0.7) < 1e-9 &&
          fabs(m.g - 1000) < 1e-9, "group A / count B");
    /* the clipped word 1023 and the 64-bin overflow */
    xm_wr32(st, ST_HIST + 4u * 1023u, 1000u);
    xm_wr32(st, ST_HIST64_OVF, 0x01000000u | 500u);   /* 24-bit */
    stats_measure(st, ST_SIZE, &m);
    CHECK(m.ori == (uint32_t)(64u * (160u * 1000u + 1023u * 1000u) / 2000u) && m.hist_1023 == 1000 && m.hist64_ovf == 500 &&
          fabs(m.top_frac - 0.75) < 1e-9 && (int)floor(m.y) == 147, "word 1023: ori %u top %.3f", m.ori, m.top_frac);
    xm_wr32(st, ST_COUNT_B, 0);
    stats_measure(st, ST_SIZE, &m);
    CHECK(!m.rgb_valid && !m.cnt_src, "no count -> no colour (the vendor skips the tick)");
    struct dn_eval e;
    dn_evaluate(&m, &e);
    CHECK(!e.valid, "no tick without a count");
    /* no histogram: the zone mean as a fallback (not the vendor's scale) */
    memset(st, 0, sizeof st);
    xm_wr16(st, ST_ROWS, 1);
    xm_wr16(st, ST_COLS, 1);
    xm_wr32(st, ST_ZONES, 30 * 256); xm_wr32(st, ST_ZONES + 4, 30 * 256); xm_wr32(st, ST_ZONES + 8, 30 * 256);
    xm_wr32(st, ST_ZONES + 12, 30 * 256);
    stats_measure(st, ST_SIZE, &m);
    CHECK(m.y_src == 1 && fabs(m.y - 30) < 1e-9, "zone fallback %.2f src %d", m.y, m.y_src);
}

static void t_pq(struct pq_tuning *day, struct pq_tuning *night)
{
    char p[300];
    snprintf(p, sizeof p, "%s/PQBin_day_mis4001_60HZ.bin", data_dir);
    CHECK(pq_load(p, day) == 0, "day PQBin");
    snprintf(p, sizeof p, "%s/PQBin_night_mis4001_60HZ.bin", data_dir);
    CHECK(pq_load(p, night) == 0, "night PQBin");
    CHECK(day->gamma[1] == 77 && day->gamma[512] == 2880 && day->gamma[1024] == 4095, "day gamma %u %u", day->gamma[1], day->gamma[512]);
    CHECK(night->gamma[1] == 14 && night->gamma[512] == 3380, "night gamma %u %u", night->gamma[1], night->gamma[512]);
    CHECK(day->ae_target[0] == 58 && day->ae_target[9] == 20 && night->ae_target[0] == 20 && day->iso_num == 10 &&
          day->iso[9] == 51200 && day->flicker_hz == 60, "AE tables");
    struct ae_params pd = ae_p(0), pn = ae_p(1);
    CHECK(day->ae_strategy == 0 && night->ae_strategy == 0 && !memcmp(day->hist_slope, pd.hist_slope, 20) &&
          !memcmp(day->hist_offset, pd.hist_offset, 10) && !memcmp(night->hist_slope, pn.hist_slope, 20) &&
          !memcmp(night->hist_offset, pn.hist_offset, 10) && !memcmp(day->ae_target, pd.target, 10) &&
          !memcmp(night->ae_target, pn.target, 10), "the weights of the AE measure (day %u %u %u.. / %u %u %u..)",
          day->hist_slope[0], day->hist_slope[2], day->hist_slope[3], day->hist_offset[0], day->hist_offset[2], day->hist_offset[3]);
    snprintf(p, sizeof p, "%s/PQBin_day_mis4001.bin", data_dir);
    struct pq_tuning d50;
    CHECK(pq_load(p, &d50) == 0 && d50.flicker_hz == 50, "50 Hz file");
}

static void t_table(void)
{
    char path[300];
    snprintf(path, sizeof path, "%s/data/mis4001_2304x1728_20fps.regs", cap_dir);
    G.sensor_table = path;
    CHECK(sensor_table_check() == 0, "vendor table %s", path);
    /* tampered copies */
    char tmp[] = "/tmp/vfc-table-XXXXXX";
    int fd = mkstemp(tmp);
    FILE *in = fopen(path, "r"), *out = fdopen(fd, "w");
    char line[200];
    while (in && out && fgets(line, sizeof line, in)) {
        if (!strncmp(line, "W 310d ca", 9))
            strcpy(line, "W 310d 08\n");     /* the 25 fps VTS: must be refused */
        fputs(line, out);
    }
    if (in) fclose(in);
    if (out) fclose(out);
    G.sensor_table = tmp;
    g_loglevel = 0;
    CHECK(sensor_table_check() != 0, "a changed register value is refused");
    g_loglevel = L_WARN;
    unlink(tmp);
}

static void t_conf(void)
{
    struct vfc_settings s;
    conf_defaults(&s);
    CHECK(s.main_bitrate == 3072 && s.main_qp_min == 26 && s.main_qp_max == 40 && s.main_iqp_min == 26 &&
          s.main_iqp_max == 40 && s.main_gop == 40 && s.view_bitrate == 1536 && s.view_qp_min == 26 && s.view_gop == 40,
          "owner defaults: main %d %d..%d gop %d view %d", s.main_bitrate, s.main_qp_min, s.main_qp_max, s.main_gop, s.view_bitrate);
    CHECK(s.main_native == 1 && s.daynight == DNM_AUTO && s.mains_hz == 60 && s.dn_dwell_s == 60 && s.jpeg_fps == 0 &&
          s.be == BEM_VENDOR && s.gamma == 1 && s.awb_apply == 0 && s.max_gain_x == 63,
          "other defaults (isp.be defaults to vendor so the recorded BE image is handed over before VI_START_PIPE)");
    char tmp[] = "/tmp/vfc-conf-XXXXXX";
    int fd = mkstemp(tmp);
    const char *txt = "# test\nisp.daynight=night\nvenc.main.bitrate=2048\nvenc.main.qp_min=99\nbogus=1\nnoequals\n"
                      "rtsp.port=8554\nisp.be=zero\nisp.mains_hz=50\nisp.max_gain_x=80\n";
    if (write(fd, txt, strlen(txt)) < 0) {}
    close(fd);
    int restart = 0;
    g_loglevel = 0;
    int n = conf_load(&s, tmp, &restart);
    g_loglevel = L_WARN;
    CHECK(n == 4 && s.daynight == DNM_NIGHT && s.main_bitrate == 2048 && s.main_qp_min == 26 && s.be == BEM_ZERO &&
          s.mains_hz == 50 && restart == 1 && s.max_gain_x == 63, "override: n %d dn %d br %d qp %d be %d restart %d gain %d", n,
          s.daynight, s.main_bitrate, s.main_qp_min, s.be, restart, s.max_gain_x);
    unlink(tmp);
    restart = 0;
    CHECK(conf_apply_kv(&s, "isp.be", "vendor", &restart) == 1 && s.be == BEM_VENDOR && restart == 1, "isp.be=vendor (a restart key)");
    CHECK(conf_apply_kv(&s, "isp.max_gain_x", "79", NULL) == 0 && s.max_gain_x == 79 &&
          conf_apply_kv(&s, "isp.max_gain_x", "0", NULL) < 0, "isp.max_gain_x 1..79");
    CHECK(conf_apply_kv(&s, "isp.be", "bogus", NULL) < 0 && s.be == BEM_VENDOR, "a bad isp.be is ignored");
}

int main(int argc, char **argv)
{
    if (argc != 4) {
        fprintf(stderr, "usage: test_algo <sdimage/vf/spec dir> <stock data dir> <sdimage/vf/capture dir>\n");
        return 2;
    }
    snprintf(spec_dir, sizeof spec_dir, "%s", argv[1]);
    snprintf(data_dir, sizeof data_dir, "%s", argv[2]);
    snprintf(cap_dir, sizeof cap_dir, "%s", argv[3]);
    static struct pq_tuning day, night;
    char p[400];
    t_gain();
    t_regs();
    int n1 = 0, n2 = 0, n3 = 0;
    snprintf(p, sizeof p, "%s/isp/dn_run1.csv", spec_dir);
    int s1 = t_dn_replay(p, &n1);
    snprintf(p, sizeof p, "%s/isp/dn_run2.csv", spec_dir);
    int s2 = t_dn_replay(p, &n2);
    snprintf(p, sizeof p, "%s/run3/trace/dn_ticks_run3.csv", spec_dir);
    int s3 = t_dn_replay(p, &n3);
    CHECK(s1 == 1, "run1 replay: %d switches (the vendor switched once, DAY -> NIGHT at 53.89 s)", s1);
    CHECK(s2 == 2, "run2 replay: %d switches (start and after auto at 662.5 s)", s2);
    CHECK(s3 == 1 && n3 == 3466, "run3 replay: %d switches over %d ticks (the vendor's NIGHT -> DAY at 360.19 s, 3466 ticks)", s3, n3);
    t_dn_sim();
    t_dn_loop();
    t_dn_rearm();
    t_ae_luma();
    t_ae();
    t_stats();
    t_run3_stats();
    t_pq(&day, &night);
    t_awb(&day);
    t_be(&day, &night);
    t_table();
    t_conf();
    /* the stall check (main.c): a frame stamp stored after the supervisor read the clock */
    CHECK(elapsed_ms(1000, 400) == 600, "elapsed_ms(1000, 400)");
    CHECK(elapsed_ms(1000, 1000) == 0, "elapsed_ms equal");
    CHECK(elapsed_ms(1000, 1003) == 0, "elapsed_ms: a newer stamp must give 0, not 2^64 - 3");
    printf("test_algo: %d checks, %d failures\n", checks, fails);
    return fails ? 1 : 0;
}
