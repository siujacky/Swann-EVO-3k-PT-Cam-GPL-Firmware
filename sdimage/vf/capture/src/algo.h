/* SPDX-License-Identifier: MIT */
/*
 * algo.h - vf-capture's image algorithms, as pure functions over plain state (unit-tested in
 * tests/test_algo.c without any device):
 *   stats_measure   AE / AWB / day-night inputs from one BE statistics buffer (6088 B layout of
 *                   ISP_NIGHT_SPEC 3.5 as corrected by run3, spec/run3/RUN3_ISP.md 7)
 *   ae_step         recipe 2 (ISP_NIGHT_SPEC 7.3 + RUN3_ISP 3): the vendor's measure (the highlight-
 *                   weighted histogram mean, ae_luma), targets (linear in ISO), tolerance, delays and
 *                   route (anti-flicker steps up to 2245 lines, analog gain, the ISP digital gain for
 *                   the fraction between analog steps and above 15.75x)
 *   awb_step        recipe 3 (8.2): calibration polyline from the PQBin, gated grey zones
 *   dn_tick         recipe 4 (9.1 / 9.4): the vendor's decision rule and constants, 10 Hz, plus a
 *                   minimum dwell between automatic switches that doubles after quick reversals
 *   be_compose      one BE algorithm slot: base image + the per-frame fields (RUN3_ISP 9)
 */
#ifndef VFC_ALGO_H
#define VFC_ALGO_H

#include <stddef.h>
#include <stdint.h>

struct pq_tuning;

/* now - then for two millisecond stamps of one monotonic clock, 0 when `then` is the newer one:
 * another thread may store a stamp after this one read `now` (the stall check of main.c) */
static inline uint64_t elapsed_ms(uint64_t now, uint64_t then) { return now > then ? now - then : 0; }

/* ------------------------------------------------------------------ MIS4001 (2304x1728 @ 20 fps) */
#define MIS_VTS          2250u      /* 0x08ca: 20 fps */
#define MIS_MAX_LINES    2245u      /* the vendor's longest exposure in use: floor(49911 us route maximum /
                                       22.222 us) = 49,888 us (run3: 2245 lines in all lit-day slots) */
#define MIS_LINES_PER_S  45000u     /* 2250 lines x 20 fps = 22.222 us per line */
#define MIS_AGAIN_MAX    16128u     /* code 127 = 15.75x */
#define MIS_ADDR7        0x30u
#define MIS_ADDR8        0x60u
struct mis_regs { uint8_t r3101, r3100, r4007, r3102, r401d, r4003; };
uint32_t mis_again_x1024(int code);              /* analog gain of a code, x1024 (1.0 .. 15.75) */
int      mis_again_code(uint32_t gain_x1024);    /* largest code <= the gain */
void     mis_exposure_regs(uint32_t lines, int again_code, uint32_t vts, struct mis_regs *r);
uint32_t mis_exp_us(uint32_t lines);             /* trunc(lines x 22.222 us): 2245 -> 49888, 749 -> 16644 */

/* ------------------------------------------------------------------ statistics */
struct meas {
    int rows, cols;            /* AE zone grid the kernel formatted (0 = none) */
    int y_valid;               /* y below is usable for AE */
    int y_src;                 /* 2 histogram, 1 zone mean (no histogram), 0 none */
    uint32_t ori;              /* the vendor's "ori_avg": 64 x sum_j j*h[j] / sum h over all 1024
                                  histogram words (j = word index), 0 .. 65472 (RUN3_ISP 7.2): the [DN]
                                  luma and the status text. AE regulates another measure: ae_luma() */
    double y;                  /* ori / 256: 8-bit linear mean, the scale of the [DN] thresholds;
                                  floor(y) = the vendor's avg_luma */
    double zone_y;             /* zone mean (R + 2G + B) / 4 / 256: 7.7 % below y in run3 (status only) */
    double top_frac;           /* (hist word 1023 + 64-bin overflow) / sum h: the clipped share (an upper
                                  bound: the two counts overlap); status only */
    uint32_t hist_1023, hist64_ovf;
    int rgb_valid;             /* group-A sums usable (a count > 0, G > 0) */
    char cnt_src;              /* 'C', 'B' or 'A': the first non-zero count that divided them, 0 = none */
    uint32_t cnt;              /* its value */
    double r, g, b;            /* group-A sums / count */
    double rg, bg;             /* R/G, B/G */
    int zones_valid;           /* rows*cols > 0 with data */
    uint32_t hist_sum;
    uint64_t frame;
};
void stats_measure(const uint8_t *st, uint32_t st_size, struct meas *m);

/* ------------------------------------------------------------------ AE */
struct ae_state {
    uint32_t lines;            /* exposure in sensor lines (1 .. MIS_MAX_LINES) */
    uint32_t gain;             /* total gain the AE asks for, x1024 (the vendor's "sys_gain") */
    int code;                  /* MIS4001 analog gain code 0..127: the largest table entry <= gain */
    uint32_t again;            /* its gain, x1024 */
    uint32_t dgain;            /* ISP digital gain x256 = floor(256 x gain / again) (RUN3_ISP 3), 256 = 1x */
    int isp_gain;              /* 1: the route uses the ISP digital gain (a BE slot carries it); 0: analog
                                  codes only (isp.be=none), gain = again */
    uint32_t max_gain;         /* cap of the total gain, x1024 (isp.max_gain_x) */
    uint32_t vts;
    int flicker_us;            /* anti-flicker step = half a mains period in whole us: 8333 (60 Hz) /
                                  10000 (50 Hz), 0 = off. Step k = trunc(k x flicker_us / 22.222 us):
                                  374 749 1124 1499 1874 at 60 Hz (run3 night: 749 lines) */
    int frames;                /* frames since the last decision (negative: held after a switch) */
    int dark_frames;           /* consecutive frames in which the picture was too dark (black delay) */
    int settled;
    double target;             /* last target */
    double luma;               /* the measure of the last decision (ae_luma) */
    uint32_t iso;              /* floor(100 x gain / 1024), with the ISP gain (RUN3_ISP 3) */
    uint32_t updates;
};
/* frames between two AE decisions: not before the statistics show the last one. The slot handed over
 * after frame start n is taken at n+1, its sensor records are written at n+2 (cfg_to_valid_delay_max 3 -
 * delay_frame_num 2 = one block later), the first frame integrated with them is n+3 (or n+4) and its
 * statistics are read at n+4 (or n+5): xm_isp.ko drv_isp_alg_req_be_args, drv_isp_sync_route,
 * drv_isp_sync_config_sensor [D]; run3 B1 shows 4 */
#define AE_PERIOD        5
/* and this much longer after a day/night switch: the IR-cut and the LED settle 100-300 ms after the
 * motor write, as the statistics see it (RUN3_TRACE 4.3) */
#define AE_SWITCH_HOLD   3
struct ae_params {
    const uint8_t *target;     /* AE compensation per ISO level (PQBin ae+0xb0) */
    const uint32_t *iso;       /* ISO levels */
    int iso_num;
    int tolerance;             /* +-2 */
    int black_delay;           /* 8 frames too dark before AE brightens (PQBin ae+0x12c); too bright: at
                                  once (white delay 0, ae+0x12e) - the stock app's 0x5271e8, 0x526c34 */
    int period;                /* a decision every N frames (AE_PERIOD) */
    int brightness;            /* -100..100 -> -1..+1 EV on the target */
    const uint16_t *hist_slope;   /* the measure's weights per ISO level (PQBin ae+0xe4, ae+0x104); NULL = */
    const uint8_t *hist_offset;   /*   the plain mean */
    int strategy;              /* PQBin ae+0xe0: 0 highlight priority, else the weights mirrored */
};
/* lines + analog code; the route starts analog only with a 15.75x cap (ae_set_route widens it) */
void ae_init(struct ae_state *a, uint32_t lines, int code, int mains_hz);
void ae_set_mains(struct ae_state *a, int mains_hz);
/* isp_gain 1: ISP digital gain for the fraction between analog steps and above 15.75x up to
 * max_gain_x1024 (total); 0: analog codes only, capped at min(max_gain, 15.75x) */
void ae_set_route(struct ae_state *a, int isp_gain, uint32_t max_gain_x1024);
uint32_t ae_step_lines(const struct ae_state *a, int k);   /* k-th anti-flicker step, lines (0 = off) */
uint32_t ae_top_lines(const struct ae_state *a);           /* the longest exposure of the route */
double ae_exposure(const struct ae_state *a);              /* lines x gain / 1024 */
static inline uint32_t ae_isp_dgain_q12(const struct ae_state *a) { return 16u * a->dgain; }
/* the PQBin target at this ISO: linear in ISO, rounded to a whole number (the vendor's 56 at ISO
 * 256 and 245, RUN3_ISP 3), then the owner's brightness */
double ae_target_for(const struct ae_params *p, uint32_t iso);
/* what the vendor's AE regulates to the target: the histogram mean weighted by
 *     w[j >> 4], w[i] = trunc(4 + A (i/64)^(s/128)),  s = hist_slope, A = hist_offset at this ISO
 * (stock app 0x523b90 and 0x5269dc, the error at 0x526ba4; run3: = target - error of its status text
 * within 0.2 % in 24 of 24 steady halves). 8-bit scale. st = the statistics buffer m was measured
 * from; without a histogram (or the weights) it is m->y */
double ae_luma(const struct ae_params *p, uint32_t iso, const uint8_t *st, const struct meas *m);
/* one frame; returns 1 when lines, analog code or ISP gain changed */
int ae_step(struct ae_state *a, const struct ae_params *p, const struct meas *m, const uint8_t *st);
/* the current exposure again, under the current route (after ae_set_route / ae_set_mains: the cap or
 * the anti-flicker steps changed); returns 1 when lines, code or ISP gain changed (the period restarts) */
int ae_reapply(struct ae_state *a);
/* scale the exposure by f: 1/8 at a switch to night (the IR LED floods the scene), 8 back to day
 * (run3: 7.2-7.6x between the settled lit-room states); the next decision comes AE_SWITCH_HOLD frames
 * + one period later */
void ae_scale(struct ae_state *a, double f);

/* ------------------------------------------------------------------ AWB */
struct awb_state {
    double rgain, bgain;       /* WB gains (G = 1) */
    uint32_t ct;               /* colour temperature estimate, K */
    int valid_zones, used_zones;
    uint32_t runs;
};
struct awb_cal {
    int n;
    double ct[8], r[8], b[8]; /* WB gains of the calibration points (G = 1), sorted by ct */
};
void awb_cal_from_pq(const struct pq_tuning *t, struct awb_cal *c);
void awb_init(struct awb_state *w);
/* one run over the zones (or the group-A sums when there are no zones); returns 1 if updated */
int awb_step(struct awb_state *w, const struct awb_cal *c, const uint8_t *st, const struct meas *m);
/* a gain as the BE's WB words carry it: Q12 (4096 = 1.0), clamped 4096 .. 65535 */
uint32_t gain_q12(double g);

/* ------------------------------------------------------------------ day / night
 * The minimum dwell alone does not stop a loop: when the IR LED itself makes the picture "bright"
 * (an IR-reflecting object near the lens, or AE not holding the night target), NIGHT -> DAY ->
 * NIGHT repeats as soon as each dwell ends. So an automatic switch that comes less than twice the
 * current dwell after the previous automatic switch (the previous state did not last) counts as a
 * reversal and doubles the dwell for the next one, up to DN_DWELL_MAX_S; a state that lasted
 * longer brings the dwell back to isp.dn_dwell_s. Dwell 0 (the [DN] replay) never backs off. */
#define DN_DWELL_MAX_S 3600u
enum { DN_DAY = 0, DN_NIGHT = 1 };
/* the terms of the vendor's rule (ISP_NIGHT_SPEC 9.1), as dn_eval.terms bits */
#define DN_T_BRIGHT  0x01u     /* luma >= 50                                  (day condition)   */
#define DN_T_BG08    0x02u     /* BG < 0.8                                    (day condition)   */
#define DN_T_BG09D   0x04u     /* BG < 0.9 and diff > 0.1                     (day condition)   */
#define DN_T_DARK    0x08u     /* luma <= 20                                  (night: required) */
#define DN_T_VDARK   0x10u     /* luma <= 3                                   (night condition) */
#define DN_T_GREY    0x20u     /* BG > 0.65 and diff < 0.14                   (night condition) */
#define DN_T_RED     0x40u     /* RG > 1.3 and BG > 0.48 and diff > 0.55      (night condition) */
struct dn_eval {               /* the inputs of one tick, as the vendor computes them */
    int valid;                 /* statistics usable (else the vendor skips the tick) */
    int luma;                  /* floor(y) = the vendor's avg_luma */
    double rg, bg, diff;
    unsigned terms;            /* DN_T_* */
    int day_cond, night_cond;  /* the switch condition NIGHT -> DAY / DAY -> NIGHT holds on this tick */
    char cnt_src;              /* 'C' / 'B' / 'A' (meas.cnt_src) */
    uint32_t cnt;
};
void dn_evaluate(const struct meas *m, struct dn_eval *e);
/* the terms of the condition `state` looks for, joined with + as in spec/run3/trace/dn_ticks_run3.csv
 * ("BG<0.8+BG<0.9&diff>0.1", "dark+grey", "-" = none) */
const char *dn_terms_str(unsigned terms, int state, char *buf, size_t n);
struct dn_state {
    int state;                 /* DN_DAY / DN_NIGHT (the applied state) */
    int night_cnt, day_cnt;
    uint64_t last_switch_ms;   /* last automatic or forced switch */
    uint32_t ticks, valid_ticks, switches;
    struct dn_eval last;       /* the last tick's inputs (also computed in forced modes: status only) */
    /* back-off */
    int have_auto;             /* an automatic switch happened since dn_init / dn_force */
    uint64_t last_auto_ms;     /* its time */
    uint32_t dwell_eff_s;      /* dwell before the next automatic switch (0 = isp.dn_dwell_s) */
    uint32_t reversals;        /* quick reversals in a row (0 = none) */
};
struct dn_params {
    int night_count;           /* 30 ticks = 3.0 s */
    int day_count;             /* 40 ticks = 4.0 s */
    int dwell_s;               /* minimum time between automatic switches (vf_ctl isp.dn_dwell_s) */
};
void dn_init(struct dn_state *d, int state, uint64_t now_ms);
/* one 100 ms tick in auto mode; returns the new state when it switches, else -1 */
int dn_tick(struct dn_state *d, const struct dn_params *p, const struct meas *m, uint64_t now_ms);
/* forced mode applied: counters reset, the state follows the applied mode (spec 4.3); the owner
 * stepped in, so the back-off starts over. last_switch_ms moves only when the state changes. */
void dn_force(struct dn_state *d, int state, uint64_t now_ms);
/* back to auto from a forced mode: as dn_force, and the dwell counts from `since_ms` whatever the
 * state (callers pass now - dwell: satisfied at once). The vendor re-arms from the applied state and
 * switched after its own 40 ticks, 4.0 s after the auto command (RUN3_TRACE 4.2); dn_force alone
 * kept the dwell of the forced switch when the state did not change. */
void dn_rearm(struct dn_state *d, int state, uint64_t since_ms);
/* the dwell the next automatic switch has to wait for, s */
uint32_t dn_dwell_now(const struct dn_state *d, const struct dn_params *p);

/* ------------------------------------------------------------------ BE algorithm slot
 * be_compose() writes one slot the way the vendor's library does (RUN3_ISP 9): the base image (the
 * vendor's recorded image of the applied day/night state, the live registers, or zeros), then the
 * fields vf-capture owns: the sensor sync block (valid, header, 6 records: data, update = 1 only on
 * a changed record), the ISP digital gain (0x20ac..0x20b8, 0x38c/0x390), the WB gains when asked
 * (0x374/0x378), the gamma LUT, the AE copies (0x20c8 .. 0x20f8 and the constants 0x210c / 0x2114: the
 * kernel hands them on as the frame's information) and in vendor mode the frame counters (0x1858,
 * 0x2120). Nothing else is touched: CCM, CSC, ELSC, DRC, chroma, the static windows and the statistics
 * attribute stay as the base has them. */
struct be_frame {
    const uint8_t *base;       /* BE_SLOT_SIZE bytes */
    struct mis_regs regs;      /* sync record data */
    unsigned update;           /* bit k: record k's update flag */
    uint32_t isp_dgain;        /* Q12 */
    uint32_t wb_r, wb_b;       /* Q12 WB gains for 0x374/0x378 (Gr = Gb = 1.0); 0 = keep the base's words */
    const uint16_t *gamma;     /* a 1025-node 12-bit curve: every 4th node into the LUT; NULL = LUT off
                                  (gamma_keep: leave the base's LUT and enable as they are) */
    int gamma_keep;
    int vendor;                /* write the frame counters */
    uint32_t frame;
    uint32_t lines, again, iso; /* the AE copies */
    int zones_r, zones_c;      /* -z: a statistics grid into the attribute (0 = leave the base's) */
};
void be_compose(uint8_t *slot, const struct be_frame *f);
/* the sync record of register reg in slot (k = 0..5) */
static inline unsigned be_rec_off(int k) { return 0x189cu + 16u + (unsigned)k * 32u; }
extern const uint16_t be_sync_regs[6];   /* 0x3101 0x3100 0x4007 0x3102 0x401d 0x4003 */
/* the FE slot: the vendor's image with the frame number at +0x08 (base NULL: zeros, no number) */
void fe_compose(uint8_t *fe, uint32_t size, const uint8_t *base, uint32_t frame);

#endif
