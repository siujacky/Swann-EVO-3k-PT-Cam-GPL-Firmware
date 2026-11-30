/* SPDX-License-Identifier: MIT */
/* algo.c - statistics, AE, AWB, day/night and the BE slot of vf-capture (see algo.h). No device access. */
#include "algo.h"
#include "xm.h"
#include "vfc.h"

#include <math.h>
#include <string.h>

/* ------------------------------------------------------------------ MIS4001 gain / exposure
 * vendor driver formulas, ISP_NIGHT_SPEC 6.2 / 6.3 (instruction-checked there; run3: 90/90 slots) */
uint32_t mis_again_x1024(int code)
{
    if (code < 0) code = 0;
    if (code > 127) code = 127;
    unsigned e = (unsigned)code >> 5;
    return (1024u << e) + (((unsigned)code & 31u) << (5 + e));
}

int mis_again_code(uint32_t gain_x1024)
{
    if (gain_x1024 >= mis_again_x1024(127))
        return 127;
    int best = 0;
    for (int c = 0; c < 128; c++)
        if (mis_again_x1024(c) <= gain_x1024)
            best = c;
    return best;
}

void mis_exposure_regs(uint32_t lines, int code, uint32_t vts, struct mis_regs *r)
{
    if (lines < 1) lines = 1;
    if (lines > MIS_MAX_LINES) lines = MIS_MAX_LINES;
    if (code < 0) code = 0;
    if (code > 127) code = 127;
    r->r3101 = (uint8_t)(lines & 0xff);
    r->r3100 = (uint8_t)(lines >> 8);
    r->r4007 = (lines > 200 && lines + 200 < vts) ? 0x78 : 0xc4;
    r->r3102 = (uint8_t)code;
    r->r401d = code > 31 ? 0xa7 : 0xa0;
    r->r4003 = code > 31 ? 0x0a : 0x0b;
}

uint32_t mis_exp_us(uint32_t lines) { return (uint32_t)((uint64_t)lines * 1000000u / MIS_LINES_PER_S); }

/* ------------------------------------------------------------------ statistics (RUN3_ISP 7) */
void stats_measure(const uint8_t *st, uint32_t st_size, struct meas *m)
{
    memset(m, 0, sizeof *m);
    if (!st || st_size < ST_SIZE)
        return;
    m->frame = xm_rd64(st, ST_FRAME);
    int rows = xm_rd16(st, ST_ROWS), cols = xm_rd16(st, ST_COLS);
    if (rows > ST_ZONE_MAX_ROWS || cols > ST_ZONE_MAX_COLS)
        rows = cols = 0;
    m->rows = rows;
    m->cols = cols;
    if (rows > 0 && cols > 0) {
        double sum = 0;
        int nz = 0;
        for (int r = 0; r < rows; r++)
            for (int c = 0; c < cols; c++) {
                unsigned o = ST_ZONES + (unsigned)r * ST_ZONE_ROW_STRIDE + (unsigned)c * 16u;
                uint32_t c0 = xm_rd32(st, o), c1 = xm_rd32(st, o + 4), c2 = xm_rd32(st, o + 8),
                         c3 = xm_rd32(st, o + 12);
                sum += ((double)c0 + c1 + c2 + c3) / 4.0 / 256.0;
                if (c0 | c1 | c2 | c3)
                    nz++;
            }
        if (nz > 0) {
            m->zone_y = sum / (rows * cols);
            m->zones_valid = 1;
        }
    }
    /* the vendor's AE luma: the index-weighted mean of all 1024 words (bins at 4*i and the clipped
       word 1023): ori_avg = 64 x sum j*h[j] / sum h; avg_luma = floor(ori / 256) [V] */
    uint64_t s0 = 0, s1 = 0;
    for (unsigned j = 0; j < ST_HIST_WORDS; j++) {
        uint32_t h = xm_rd32(st, ST_HIST + 4u * j);
        s0 += h;
        s1 += (uint64_t)h * j;
    }
    m->hist_sum = s0 > 0xffffffffu ? 0xffffffffu : (uint32_t)s0;
    m->hist_1023 = xm_rd32(st, ST_HIST + 4u * 1023u);
    m->hist64_ovf = xm_rd32(st, ST_HIST64_OVF) & 0xffffffu;
    if (s0 > 0) {
        m->ori = (uint32_t)(64u * s1 / s0);
        m->y = m->ori / 256.0;
        m->y_valid = 1;
        m->y_src = 2;
        m->top_frac = ((double)m->hist_1023 + m->hist64_ovf) / (double)s0;
    } else if (m->zones_valid) {               /* no histogram: the zone mean (not the vendor's scale) */
        m->y = m->zone_y;
        m->ori = (uint32_t)(m->y * 256.0);
        m->y_valid = 1;
        m->y_src = 1;
    }
    /* day/night inputs: group-A sums / the first non-zero count of C, B, A [V] */
    uint64_t R = xm_rd64(st, ST_GROUP_A), Gs = xm_rd64(st, ST_GROUP_A + 8), B = xm_rd64(st, ST_GROUP_A + 16);
    static const struct { unsigned off; char name; } cnts[3] = { { ST_COUNT_C, 'C' }, { ST_COUNT_B, 'B' }, { ST_COUNT_A, 'A' } };
    uint32_t cnt = 0;
    for (int k = 0; k < 3 && !cnt; k++)
        if ((cnt = xm_rd32(st, cnts[k].off) & 0x3fffffu) != 0)
            m->cnt_src = cnts[k].name;
    m->cnt = cnt;
    if (cnt) {
        m->r = (double)R / cnt;
        m->g = (double)Gs / cnt;
        m->b = (double)B / cnt;
        if (m->g > 1e-6) {
            m->rgb_valid = 1;
            m->rg = m->r / m->g;
            m->bg = m->b / m->g;
        }
    }
}

/* ------------------------------------------------------------------ AE (ISP_NIGHT_SPEC 7.3, RUN3_ISP 3) */
void ae_set_mains(struct ae_state *a, int mains_hz)
{
    /* half a mains period in whole microseconds: the vendor's steps are k x 8333 us (60 Hz) -> 749 lines
       for k = 2 in run3's night (16,644 us), k x 10000 us (50 Hz) */
    a->flicker_us = mains_hz == 50 ? 10000 : mains_hz == 60 ? 8333 : 0;
}

void ae_init(struct ae_state *a, uint32_t lines, int code, int mains_hz)
{
    memset(a, 0, sizeof *a);
    a->lines = lines;
    a->code = code;
    a->again = mis_again_x1024(code);
    a->gain = a->again;
    a->dgain = 256;
    a->max_gain = MIS_AGAIN_MAX;
    a->vts = MIS_VTS;
    a->iso = (uint32_t)(100ull * a->gain / 1024u);
    ae_set_mains(a, mains_hz);
}

void ae_set_route(struct ae_state *a, int isp_gain, uint32_t max_gain_x1024)
{
    a->isp_gain = isp_gain != 0;
    a->max_gain = max_gain_x1024 < 1024 ? 1024 : max_gain_x1024;
}

/* a per-ISO table (u8 or u16) at this ISO, as the vendor interpolates (stock app 0x523b04): linear in
 * ISO between two levels, the change rounded half up; held outside the list */
static uint32_t iso_lut(const struct ae_params *p, const uint8_t *t8, const uint16_t *t16, uint32_t iso)
{
    int n = p->iso_num, k = 1;
    if (iso <= p->iso[0] || n < 2)
        return t8 ? t8[0] : t16[0];
    if (iso >= p->iso[n - 1])
        return t8 ? t8[n - 1] : t16[n - 1];
    while (p->iso[k] < iso)
        k++;
    uint32_t y0 = t8 ? t8[k - 1] : t16[k - 1], y1 = t8 ? t8[k] : t16[k];
    uint32_t x = iso - p->iso[k - 1], dx = p->iso[k] - p->iso[k - 1];     /* 0 < x <= dx */
    uint32_t d = (uint32_t)(((uint64_t)(y1 > y0 ? y1 - y0 : y0 - y1) * x + dx / 2) / dx);
    return y1 > y0 ? y0 + d : y0 - d;
}

uint32_t ae_step_lines(const struct ae_state *a, int k)
{
    if (a->flicker_us <= 0 || k < 1)
        return 0;
    return (uint32_t)((uint64_t)(unsigned)k * (unsigned)a->flicker_us * MIS_LINES_PER_S / 1000000u);
}

uint32_t ae_top_lines(const struct ae_state *a)
{
    if (a->flicker_us <= 0)
        return MIS_MAX_LINES;
    uint32_t top = 0;
    for (int k = 1; k < 64; k++) {
        uint32_t l = ae_step_lines(a, k);
        if (l > MIS_MAX_LINES)
            /* the next step lies past the longest exposure: when it is at most 1 % longer, the longest
               exposure itself is the top step (2249 / 2250 vs 2245 lines at 60 / 50 Hz: the vendor runs
               2245 lines with anti_flick 1, run3 A/C) */
            return (uint64_t)l * 100u <= (uint64_t)MIS_MAX_LINES * 101u || !top ? MIS_MAX_LINES : top;
        top = l;
    }
    return top;
}

double ae_exposure(const struct ae_state *a) { return (double)a->lines * a->gain / 1024.0; }

static uint32_t ae_cap(const struct ae_state *a)
{
    uint32_t g = a->max_gain < 1024 ? 1024 : a->max_gain;
    return a->isp_gain ? g : (g < MIS_AGAIN_MAX ? g : MIS_AGAIN_MAX);
}

static int ae_apply(struct ae_state *a, double e)
{
    uint32_t top = ae_top_lines(a), gmax = ae_cap(a);
    double emax = (double)top * gmax / 1024.0;
    if (e < 1) e = 1;
    if (e > emax) e = emax;
    uint32_t lines;
    if (e >= top) {
        lines = top;
    } else {
        lines = (uint32_t)e;      /* floor, as the vendor: the gain (e / lines >= 1) carries the fraction */
        uint32_t s1 = ae_step_lines(a, 1);
        if (s1 > 0 && lines >= s1 && lines < top) {       /* the longest anti-flicker step <= lines */
            uint32_t q = s1;
            for (int k = 2; k < 64; k++) {
                uint32_t l = ae_step_lines(a, k);
                if (l > lines)
                    break;
                q = l;
            }
            lines = q;
        }
    }
    uint32_t gain = (uint32_t)(e / lines * 1024.0 + 0.5);
    if (gain < 1024) gain = 1024;
    if (gain > gmax) gain = gmax;
    int code = mis_again_code(gain);
    uint32_t again = mis_again_x1024(code), dgain = 256;
    if (a->isp_gain)
        dgain = (uint32_t)(256ull * gain / again);    /* floor: C2 2513 / 2496 -> 257 (Q12 4112) [D] */
    else
        gain = again;                                 /* analog only: what the sensor applies */
    int changed = lines != a->lines || code != a->code || dgain != a->dgain;
    a->lines = lines;
    a->code = code;
    a->again = again;
    a->dgain = dgain;
    a->gain = gain;
    a->iso = (uint32_t)(100ull * gain / 1024u);
    if (changed)
        a->updates++;
    return changed;
}

int ae_reapply(struct ae_state *a)
{
    int changed = ae_apply(a, ae_exposure(a));
    if (changed)
        a->frames = 0;                                 /* the new exposure reaches the statistics later */
    return changed;
}

void ae_scale(struct ae_state *a, double f)
{
    ae_apply(a, ae_exposure(a) * f);
    a->frames = -AE_SWITCH_HOLD;                       /* and the IR-cut takes its time on top */
    a->dark_frames = 0;
}

double ae_target_for(const struct ae_params *p, uint32_t iso)
{
    double t = 40;
    if (p->target && p->iso && p->iso_num >= 1)
        t = iso_lut(p, p->target, NULL, iso);          /* ISO 256 and 245: 56, the vendor's 14336 */
    t *= pow(2.0, p->brightness / 100.0);
    if (t < 4) t = 4;
    if (t > 200) t = 200;
    return t;
}

double ae_luma(const struct ae_params *p, uint32_t iso, const uint8_t *st, const struct meas *m)
{
    if (!st || m->y_src != 2 || !p->hist_slope || !p->hist_offset || !p->iso || p->iso_num < 1)
        return m->y;
    /* the vendor's arithmetic, its single precision and its shifts included (0x523b90, 0x5269dc) */
    double e = iso_lut(p, NULL, p->hist_slope, iso) / 128.0;
    float a = (float)iso_lut(p, p->hist_offset, NULL, iso);
    uint32_t w[64];
    for (int i = 0; i < 64; i++)
        w[p->strategy ? 63 - i : i] = (uint32_t)fmaf(a, (float)pow(i / 64.0, e), 4.0f);
    uint64_t s0 = 0, s1 = 0;
    for (unsigned j = 0; j < ST_HIST_WORDS; j++) {
        uint64_t h = xm_rd32(st, ST_HIST + 4u * j);
        s0 += (w[j >> 4] * h) >> 4;
        s1 += (w[j >> 4] * (h * j)) >> 4;
    }
    if (!s0)
        return m->y;
    uint64_t v = 64u * s1 / s0;
    return (double)(v > 65535u ? 65535u : v) / 256.0;
}

int ae_step(struct ae_state *a, const struct ae_params *p, const struct meas *m, const uint8_t *st)
{
    a->frames++;
    if (!m->y_valid)
        return 0;
    double t = ae_target_for(p, a->iso);
    a->target = t;
    if (a->frames < (p->period > 0 ? p->period : 1))
        return 0;
    a->frames = 0;
    double y = ae_luma(p, a->iso, st, m);
    a->luma = y;
    if (fabs(y - t) <= p->tolerance) {
        a->settled = 1;
        a->dark_frames = 0;
        return 0;
    }
    a->settled = 0;
    double f = pow(t / (y > 1.0 ? y : 1.0), 0.6);
    if (f < 0.5) f = 0.5;
    if (f > 2.0) f = 2.0;
    if (f > 1.0) {                                /* too dark: the vendor's black delay (8 frames) */
        a->dark_frames += p->period > 0 ? p->period : 1;
        if (a->dark_frames < p->black_delay)
            return 0;
    } else {
        a->dark_frames = 0;                       /* too bright: at once (white delay 0) */
    }
    return ae_apply(a, ae_exposure(a) * f);
}

/* ------------------------------------------------------------------ AWB (ISP_NIGHT_SPEC 8.2) */
void awb_cal_from_pq(const struct pq_tuning *t, struct awb_cal *c)
{
    memset(c, 0, sizeof *c);
    if (!t || !t->valid)
        return;
    int n = t->awb_n > 8 ? 8 : t->awb_n;
    for (int i = 0; i < n; i++) {
        if (!t->awb_r[i] || !t->awb_b[i])
            continue;
        int k = c->n++;
        c->ct[k] = t->awb_ct[i];
        c->r[k] = t->awb_r[i] / 256.0;
        c->b[k] = t->awb_b[i] / 256.0;
    }
    for (int i = 1; i < c->n; i++)                /* insertion sort by CT */
        for (int j = i; j > 0 && c->ct[j] < c->ct[j - 1]; j--) {
            double x;
            x = c->ct[j]; c->ct[j] = c->ct[j - 1]; c->ct[j - 1] = x;
            x = c->r[j]; c->r[j] = c->r[j - 1]; c->r[j - 1] = x;
            x = c->b[j]; c->b[j] = c->b[j - 1]; c->b[j - 1] = x;
        }
}

void awb_init(struct awb_state *w)
{
    memset(w, 0, sizeof *w);
    w->rgain = 2.137;                             /* the 5000 K calibration point */
    w->bgain = 1.707;
    w->ct = 5000;
}

uint32_t gain_q12(double g)
{
    double q = g * Q12_ONE + 0.5;
    return q < Q12_ONE ? Q12_ONE : q > 65535.0 ? 65535u : (uint32_t)q;
}

/* nearest point of the polyline through the calibration points in raw (r, b) = (1/R, 1/B) space;
 * returns the distance, *t_seg = segment index + fraction */
static double awb_project(const struct awb_cal *c, double r, double b, double *pr, double *pb, double *ct)
{
    double best = 1e9;
    for (int i = 0; i + 1 < c->n; i++) {
        double x0 = 1.0 / c->r[i], y0 = 1.0 / c->b[i], x1 = 1.0 / c->r[i + 1], y1 = 1.0 / c->b[i + 1];
        double dx = x1 - x0, dy = y1 - y0, l2 = dx * dx + dy * dy;
        double t = l2 > 0 ? ((r - x0) * dx + (b - y0) * dy) / l2 : 0;
        if (t < 0) t = 0;
        if (t > 1) t = 1;
        double px = x0 + t * dx, py = y0 + t * dy;
        double d = sqrt((r - px) * (r - px) + (b - py) * (b - py));
        if (d < best) {
            best = d;
            *pr = px;
            *pb = py;
            *ct = c->ct[i] + t * (c->ct[i + 1] - c->ct[i]);
        }
    }
    return best;
}

int awb_step(struct awb_state *w, const struct awb_cal *c, const uint8_t *st, const struct meas *m)
{
    if (c->n < 2)
        return 0;
    double sr = 0, sb = 0;
    int used = 0, total = 0;
    if (m->zones_valid && st) {
        for (int r = 0; r < m->rows; r++)
            for (int k = 0; k < m->cols; k++) {
                unsigned o = ST_ZONES + (unsigned)r * ST_ZONE_ROW_STRIDE + (unsigned)k * 16u;
                double c0 = xm_rd32(st, o), c1 = xm_rd32(st, o + 4), c2 = xm_rd32(st, o + 8),
                       c3 = xm_rd32(st, o + 12);
                total++;
                double g = (c1 + c3) / 2.0, y = (c0 + c1 + c2 + c3) / 4.0 / 256.0;
                if (g <= 0 || y < 8 || y > 230)
                    continue;
                double rr = c0 / g, bb = c2 / g, pr, pb, ct;
                if (awb_project(c, rr, bb, &pr, &pb, &ct) > 0.08)
                    continue;
                sr += rr;
                sb += bb;
                used++;
            }
        w->valid_zones = total;
        w->used_zones = used;
        if (total == 0 || used * 25 < total)      /* fewer than 4 % grey zones: hold */
            return 0;
    } else if (m->rgb_valid) {                    /* no zone grid: the group-A sums as one sample */
        double pr, pb, ct;
        if (awb_project(c, m->rg, m->bg, &pr, &pb, &ct) > 0.16)
            return 0;
        sr = m->rg;
        sb = m->bg;
        used = 1;
    } else {
        return 0;
    }
    double pr = 1, pb = 1, ct = 5000;
    awb_project(c, sr / used, sb / used, &pr, &pb, &ct);
    double R = 1.0 / pr, B = 1.0 / pb;
    w->rgain += 0.15 * (R - w->rgain);
    w->bgain += 0.15 * (B - w->bgain);
    if (w->rgain < 1.1) w->rgain = 1.1;
    if (w->rgain > 2.6) w->rgain = 2.6;
    if (w->bgain < 1.3) w->bgain = 1.3;
    if (w->bgain > 3.5) w->bgain = 3.5;
    w->ct = (uint32_t)(w->ct + 0.15 * (ct - w->ct));
    w->runs++;
    return 1;
}

/* ------------------------------------------------------------------ day / night (9.1, 9.4) */
void dn_evaluate(const struct meas *m, struct dn_eval *e)
{
    memset(e, 0, sizeof *e);
    e->cnt_src = m->cnt_src;
    e->cnt = m->cnt;
    if (!m->rgb_valid || !m->y_valid)
        return;                                   /* the vendor skips ticks without statistics */
    e->valid = 1;
    e->luma = (int)floor(m->y);                   /* avg_luma = floor(ori_avg / 256) [V] */
    e->rg = m->rg;
    e->bg = m->bg;
    e->diff = fabs(m->rg - m->bg);
    unsigned t = 0;
    if (e->luma > 49) t |= DN_T_BRIGHT;           /* cmp #49; movgt [D] */
    if (e->bg < 0.8) t |= DN_T_BG08;
    if (e->bg < 0.9 && e->diff > 0.1) t |= DN_T_BG09D;
    if (e->luma <= 20) t |= DN_T_DARK;
    if (e->luma <= 3) t |= DN_T_VDARK;
    if (e->bg > 0.65 && e->diff < 0.14) t |= DN_T_GREY;
    if (e->rg > 1.3 && e->bg > 0.48 && e->diff > 0.55) t |= DN_T_RED;
    e->terms = t;
    e->day_cond = (t & (DN_T_BRIGHT | DN_T_BG08 | DN_T_BG09D)) != 0;
    e->night_cond = (t & DN_T_DARK) && (t & (DN_T_VDARK | DN_T_GREY | DN_T_RED));
}

const char *dn_terms_str(unsigned terms, int state, char *buf, size_t n)
{
    static const struct { unsigned bit; const char *name; int night; } nm[] = {
        { DN_T_BRIGHT, "bright", 0 }, { DN_T_BG08, "BG<0.8", 0 }, { DN_T_BG09D, "BG<0.9&diff>0.1", 0 },
        { DN_T_DARK, "dark", 1 }, { DN_T_VDARK, "very_dark", 1 }, { DN_T_GREY, "grey", 1 }, { DN_T_RED, "red", 1 },
    };
    size_t o = 0;
    if (n)
        buf[0] = 0;
    /* in NIGHT the rule looks for a day condition, in DAY for a night one */
    for (unsigned i = 0; i < sizeof nm / sizeof nm[0]; i++)
        if ((terms & nm[i].bit) && nm[i].night == (state == DN_DAY)) {
            int k = snprintf(buf + o, n > o ? n - o : 0, "%s%s", o ? "+" : "", nm[i].name);
            if (k > 0)
                o += (size_t)k;
        }
    if (!o && n > 1)
        snprintf(buf, n, "-");
    return buf;
}

void dn_init(struct dn_state *d, int state, uint64_t now_ms)
{
    memset(d, 0, sizeof *d);
    d->state = state;
    d->last_switch_ms = now_ms;
}

void dn_force(struct dn_state *d, int state, uint64_t now_ms)
{
    if (d->state != state)
        d->last_switch_ms = now_ms;
    d->state = state;
    d->night_cnt = d->day_cnt = 0;
    d->have_auto = 0;
    d->dwell_eff_s = 0;
    d->reversals = 0;
}

void dn_rearm(struct dn_state *d, int state, uint64_t since_ms)
{
    dn_force(d, state, since_ms);
    d->last_switch_ms = since_ms;
}

uint32_t dn_dwell_now(const struct dn_state *d, const struct dn_params *p)
{
    uint32_t base = p->dwell_s > 0 ? (uint32_t)p->dwell_s : 0u;
    return d->dwell_eff_s > base ? d->dwell_eff_s : base;
}

/* an automatic switch at now_ms: a reversal when the state it ends did not last twice the dwell */
static void dn_backoff(struct dn_state *d, const struct dn_params *p, uint64_t now_ms)
{
    uint32_t base = p->dwell_s > 0 ? (uint32_t)p->dwell_s : 0u, eff = dn_dwell_now(d, p);
    if (base && d->have_auto && now_ms - d->last_auto_ms < 2ull * eff * 1000u) {
        d->reversals++;
        d->dwell_eff_s = 2u * eff > DN_DWELL_MAX_S ? DN_DWELL_MAX_S : 2u * eff;
    } else {
        d->reversals = 0;
        d->dwell_eff_s = 0;
    }
    d->have_auto = 1;
    d->last_auto_ms = now_ms;
}

int dn_tick(struct dn_state *d, const struct dn_params *p, const struct meas *m, uint64_t now_ms)
{
    d->ticks++;
    dn_evaluate(m, &d->last);
    if (!d->last.valid)
        return -1;                                /* the vendor skips ticks without statistics */
    d->valid_ticks++;
    /* unsigned difference on purpose: callers start with last_switch_ms = now - dwell (wraps) */
    int dwell_ok = now_ms - d->last_switch_ms >= (uint64_t)dn_dwell_now(d, p) * 1000u;
    if (d->state == DN_DAY) {
        if (d->last.night_cond) {
            if (d->night_cnt < 1000000) d->night_cnt++;
            d->day_cnt = 0;
        } else {
            d->night_cnt = 0;
        }
        if (d->night_cnt >= p->night_count && dwell_ok) {
            d->state = DN_NIGHT;
            d->night_cnt = d->day_cnt = 0;
            d->last_switch_ms = now_ms;
            d->switches++;
            dn_backoff(d, p, now_ms);
            return DN_NIGHT;
        }
    } else {
        if (d->last.day_cond) {
            if (d->day_cnt < 1000000) d->day_cnt++;
            d->night_cnt = 0;
        } else {
            d->day_cnt = 0;
        }
        if (d->day_cnt >= p->day_count && dwell_ok) {
            d->state = DN_DAY;
            d->night_cnt = d->day_cnt = 0;
            d->last_switch_ms = now_ms;
            d->switches++;
            dn_backoff(d, p, now_ms);
            return DN_DAY;
        }
    }
    return -1;
}

/* ------------------------------------------------------------------ BE slot (RUN3_ISP 9) */
const uint16_t be_sync_regs[6] = { 0x3101, 0x3100, 0x4007, 0x3102, 0x401d, 0x4003 };

void be_compose(uint8_t *slot, const struct be_frame *f)
{
    memcpy(slot, f->base, BE_SLOT_SIZE);
    /* the sensor sync block (ISP_NIGHT_SPEC 6.2; every field a u32, RUN3_ISP 5): valid, bus I2C 0,
       dev 0, delay max 3, 6 records {update, delay 2, cfg_pos 0, dev 0x60, reg, 2, data, 1}. All of it
       is rewritten, so no recorded record (and no recorded update flag) reaches the kernel. */
    xm_wr32(slot, BE_SYNC, 1);
    xm_wr32(slot, BE_SYNC_REGS + 0, 0);
    xm_wr32(slot, BE_SYNC_REGS + 4, 0);
    xm_wr32(slot, BE_SYNC_REGS + 8, 3);
    xm_wr32(slot, BE_SYNC_REGS + 12, BE_SYNC_RECS);
    const uint8_t data[6] = { f->regs.r3101, f->regs.r3100, f->regs.r4007, f->regs.r3102, f->regs.r401d, f->regs.r4003 };
    for (int k = 0; k < BE_SYNC_RECS; k++) {
        unsigned o = be_rec_off(k);
        xm_wr32(slot, o + 0, (f->update >> k) & 1u);
        xm_wr32(slot, o + 4, 2);                      /* delay_frame_num */
        xm_wr32(slot, o + 8, 0);                      /* cfg_pos */
        xm_wr32(slot, o + 12, MIS_ADDR8);             /* 8-bit form, the kernel shifts it */
        xm_wr32(slot, o + 16, be_sync_regs[k]);
        xm_wr32(slot, o + 20, 2);
        xm_wr32(slot, o + 24, data[k]);
        xm_wr32(slot, o + 28, 1);
    }
    /* ISP digital gain, Q12, 4 equal values: sync +0x814..+0x820 (the kernel copies them into
       0x38c/0x390 two frames later) and 0x38c/0x390 as the vendor's newest slots carry them */
    uint32_t g = f->isp_dgain & 0xffffu;
    for (unsigned i = 0; i < 4; i++)
        xm_wr32(slot, BE_SYNC_GAIN + 4u * i, g);
    xm_wr32(slot, BE_ISP_DGAIN, g << 16 | g);
    xm_wr32(slot, BE_ISP_DGAIN + 4, g << 16 | g);
    /* WB, Q12: R<<16 | Gr, B<<16 | Gb */
    if (f->wb_r && f->wb_b) {
        xm_wr32(slot, BE_WB, (f->wb_r & 0xffffu) << 16 | Q12_ONE);
        xm_wr32(slot, BE_WB + 4, (f->wb_b & 0xffffu) << 16 | Q12_ONE);
    }
    /* gamma: 257 nodes = every 4th node of the PQBin's 1025-node curve [V] */
    if (f->gamma) {
        xm_wr32(slot, BE_GAMMA_EN, 1);
        for (int i = 0; i < BE_GAMMA_NODES; i++)
            xm_wr16(slot, BE_GAMMA_LUT + 2u * (unsigned)i, f->gamma[4 * i]);
    } else if (!f->gamma_keep) {
        xm_wr32(slot, BE_GAMMA_EN, 0);
    }
    /* the frame information: the kernel reads it out of every slot, whatever the base (xm.h) */
    xm_wr32(slot, BE_AE_ISO, f->iso);
    xm_wr32(slot, BE_AE_INT_US, mis_exp_us(f->lines));
    xm_wr32(slot, BE_AE_ISP_DGAIN, g);
    xm_wr32(slot, BE_AE_AGAIN, f->again);
    xm_wr32(slot, BE_AE_DGAIN, 1024);
    xm_wr32(slot, BE_FI_ONE, 1);
    xm_wr32(slot, BE_FI_W92, 1);
    if (f->vendor) {
        xm_wr32(slot, BE_FRAME_NO, f->frame);
        xm_wr32(slot, BE_FRAME_NEXT, f->frame + 1u);
    }
    if (f->zones_r > 0 && f->zones_c > 0) {
        xm_wr16(slot, BE_STAT_ATTR + 8, (uint16_t)f->zones_r);
        xm_wr16(slot, BE_STAT_ATTR + 10, (uint16_t)f->zones_c);
    }
}

void fe_compose(uint8_t *fe, uint32_t size, const uint8_t *base, uint32_t frame)
{
    memset(fe, 0, size);
    if (!base)
        return;
    memcpy(fe, base, size < FE_IMAGE_SIZE ? size : FE_IMAGE_SIZE);
    if (size >= FE_FRAME_NO + 4)
        xm_wr32(fe, FE_FRAME_NO, frame);
}
