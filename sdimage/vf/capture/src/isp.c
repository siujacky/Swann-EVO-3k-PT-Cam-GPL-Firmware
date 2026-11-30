/* SPDX-License-Identifier: MIT */
/*
 * isp.c - vf-capture's ISP thread: the stock app's per-frame protocol (ISP_NIGHT_SPEC 3.3)
 *     WAIT_FRAME_START -> GET_STAT_BUFF -> (read) -> PUT_STAT_BUFF
 *     -> GET_ALG_BUFF -> write the BE slot -> FLUSH FE, FLUSH BE -> PUT_ALG_BUFF
 * plus AE (recipe 2), AWB (recipe 3), day/night (recipe 4) and the BE slot (algo.c be_compose).
 *
 * What fills the 7 register windows of a BE slot is the closed vendor library's output. run3-lit
 * recorded it (spec/run3/RUN3_ISP.md 4, 9): in steady state the vendor writes the same image every
 * frame except a few fields. isp.be chooses the base each slot starts from:
 *   vendor  the vendor's own recorded image of the APPLIED state (day / night, VENDOR DATA files in
 *           /usr/share/vf, sha256-pinned, bebase.c); a day/night switch swaps the base (chroma pair,
 *           CCM enable, gamma, DRC, ELSC, ISO words: the vendor's grey night). The first slot goes
 *           to the kernel at bring-up, as recorded. Files missing or wrong: falls back to regs.
 *   regs    the live register values, read once (read-only /dev/mem) after the first frame start,
 *           so the kernel's per-frame copy rewrites what the hardware already holds (default until
 *           the RAM test has run vendor). No /dev/mem: the vendor images when they load, else none
 *   zero    zeroed windows (the kernel still patches the frame size and the gains)
 *   none    no BE buffer is ever handed to the kernel: a fixed-exposure diagnostic. The kernel formats
 *           statistics only with the attribute of a slot it has taken (xm_isp.ko
 *           drv_isp_stat_set_be_attr, called from drv_isp_alg_get_be_args only), so there is no AE, no
 *           AWB and no automatic day/night; the registers stay at their reset values
 * Per frame vf-capture writes (be_compose): the sensor sync block (update = 1 only on a changed
 * record), the ISP digital gain (Q12) at 0x20ac.. and 0x38c/0x390, the WB gains (Q12) at
 * 0x374/0x378 with isp.awb_apply, the gamma LUT, the AE copies (0x20c8..0x20f8, 0x210c, 0x2114: the
 * kernel reads them); in vendor mode also the frame counters (0x1858, 0x2120, FE+0x08). Everything
 * else stays as the base has it.
 */
#include "vfc.h"

#include <fcntl.h>
#include <math.h>
#include <sys/mman.h>

static struct {
    struct pq_tuning tday, tnight;
    struct ae_params ap_day, ap_night;
    struct ae_state ae;
    struct awb_cal cal;
    struct awb_state awb;
    struct dn_state dn;
    int dn_applied;             /* DN_DAY / DN_NIGHT as applied (IR + tuning + base) */
    int mode_seen;              /* settings.daynight last seen */
    int be;                     /* effective BE mode */
    int be_active;              /* we hand BE slots to the kernel */
    int ae_i2c;                 /* AE writes over /dev/i2c-0 */
    uint8_t base[BE_SLOT_SIZE]; /* regs / zero */
    int base_ready;
    struct be_base vb;          /* vendor: the recorded day / night / FE images */
    char be_note[160];          /* why the BE mode is not the one asked for, or has no AE ("" = neither) */
    uint32_t frame_no;          /* vendor: frame number of the next slot (+1 per slot handed over) */
    uint32_t wb_r, wb_b;        /* WB gains in the last slot, Q12 (0 = the base's) */
    uint32_t live_wb[2], live_dgn_en, live_dgain[2];   /* regs: the live register words (A/B) */
    struct mis_regs cur;        /* last values handed to the sensor (I2C or sync records) */
    struct mis_regs pend;       /* values for the next slot */
    int pend_valid;
    uint8_t st[ST_SIZE];        /* copy of the last statistics */
    struct meas m;
    struct vfc_settings s;
    uint64_t frames;
    uint64_t last_proc_ms;
    int zones_r, zones_c;       /* --zones: statistics grid written into the slot (0 = leave) */
    /* isp.sensor_readback: the exposure registers as the sensor has them (-1 = not read) */
    int rb_lines, rb_code, rb_match, rb_err;
    uint32_t rb_reads;
} I;

static const uint8_t def_day[10] = { 58, 58, 50, 43, 35, 28, 28, 28, 20, 20 };   /* ISP_NIGHT_SPEC 7.1 */
static const uint8_t def_night[10] = { 20, 20, 20, 20, 20, 20, 20, 20, 20, 20 };
static const uint32_t def_iso[10] = { 100, 200, 400, 800, 1600, 3200, 6400, 12800, 25600, 51200 };
static const uint16_t def_slope_day[10] = { 8, 8, 32, 64, 128, 128, 128, 128, 128, 128 };
static const uint16_t def_slope_night[10] = { 128, 128, 128, 128, 128, 128, 128, 128, 128, 128 };
static const uint8_t def_offset_day[10] = { 16, 16, 16, 32, 64, 64, 64, 64, 64, 64 };
static const uint8_t def_offset_night[10] = { 64, 64, 64, 64, 64, 64, 64, 64, 64, 64 };

void isp_set_zones(int r, int c) { I.zones_r = r; I.zones_c = c; }

const char *be_mode_name(int be)
{
    return be == BEM_VENDOR ? "vendor" : be == BEM_REGS ? "regs" : be == BEM_ZERO ? "zero" : "none";
}

static void params_from(struct ae_params *p, const struct pq_tuning *t, int night)
{
    memset(p, 0, sizeof *p);
    if (t->valid) {
        p->target = t->ae_target;
        p->iso = t->iso;
        p->iso_num = t->iso_num;
        p->hist_slope = t->hist_slope;
        p->hist_offset = t->hist_offset;
        p->strategy = t->ae_strategy;
    } else {
        p->target = night ? def_night : def_day;
        p->iso = def_iso;
        p->iso_num = 10;
        p->hist_slope = night ? def_slope_night : def_slope_day;
        p->hist_offset = night ? def_offset_night : def_offset_day;
    }
    p->tolerance = 2;
    p->black_delay = 8;
    p->period = AE_PERIOD;
}

static void load_tuning(int mains_hz)
{
    char p[160];
    const char *sfx = mains_hz == 50 ? "" : "_60HZ";
    snprintf(p, sizeof p, "%s/PQBin_day_mis4001%s.bin", G.data_dir, sfx);
    pq_load(p, &I.tday);
    snprintf(p, sizeof p, "%s/PQBin_night_mis4001%s.bin", G.data_dir, sfx);
    pq_load(p, &I.tnight);
    if (!I.tday.valid || !I.tnight.valid)
        LOGW("PQBin tuning missing: built-in AE targets (ISP_NIGHT_SPEC 7.1), no gamma LUT");
    params_from(&I.ap_day, &I.tday, 0);
    params_from(&I.ap_night, &I.tnight, 1);
    awb_cal_from_pq(&I.tday, &I.cal);
}

static void set_route(void)
{
    /* the ISP digital gain travels in the BE slot: without slots (none) AE has the analog codes only */
    ae_set_route(&I.ae, I.be != BEM_NONE, (uint32_t)I.s.max_gain_x * 1024u);
}

static void be_note(const char *text)
{
    snprintf(I.be_note, sizeof I.be_note, "%s", text);
    for (char *c = I.be_note; *c; c++)            /* it goes into the status JSON as a string */
        if (*c == '"' || *c == '\\' || (unsigned char)*c < 0x20)
            *c = '_';
}

/* the AWB starts from the WB the day image itself has (4277 K lamp light), not from 5000 K */
static void awb_from_base(void)
{
    I.awb.rgain = (xm_rd32(I.vb.day, BE_WB) >> 16) / (double)Q12_ONE;
    I.awb.bgain = (xm_rd32(I.vb.day, BE_WB + 4) >> 16) / (double)Q12_ONE;
    I.awb.ct = 4277;
}

static const char no_stat[] = "no per-frame BE slot (bring-up slot only): fixed exposure, no AE, no AWB, no automatic day/night";

int isp_prepare(void)
{
    conf_snapshot(&I.s);
    I.be = I.s.be;
    I.be_note[0] = 0;
    if (I.be == BEM_VENDOR) {
        char why[160];
        if (be_base_load(G.vendor_dir, &I.vb, why, sizeof why) != 0) {
            be_note(why);
            LOGW("isp.be=vendor: %s - running as isp.be=regs", why);
            I.be = BEM_REGS;
        }
    }
    I.be_active = I.be == BEM_ZERO || I.be == BEM_VENDOR;   /* regs: from the first frame start on */
    I.ae_i2c = 0;
    load_tuning(I.s.mains_hz);
    ae_init(&I.ae, 2245, 1, I.s.mains_hz);        /* the AE seed of sensor_init() */
    set_route();
    I.cur = (struct mis_regs){ 0xc5, 0x08, 0xc4, 0x01, 0xa0, 0x0b };
    awb_init(&I.awb);
    if (I.be == BEM_VENDOR)
        awb_from_base();
    if (I.be == BEM_NONE) {
        be_note(no_stat);
        LOGW("isp.be=none: %s (a diagnostic)", no_stat);
    }
    I.dn_applied = I.s.daynight == DNM_NIGHT ? DN_NIGHT : DN_DAY;
    dn_init(&I.dn, I.dn_applied, now_ms() - (uint64_t)I.s.dn_dwell_s * 1000u);
    I.mode_seen = I.s.daynight;
    I.rb_lines = I.rb_code = I.rb_match = -1;
    I.frame_no = 0;
    memset(I.base, 0, sizeof I.base);             /* clean base for the mandatory bring-up slot in every mode */
    if (I.be == BEM_ZERO) {
        I.base_ready = 1;
    } else if (I.be == BEM_VENDOR) {
        I.base_ready = 1;
        LOGI("isp.be=vendor: %s, %s, %s (VENDOR DATA, sha256 %.16s %.16s %.16s)", VF_BE_DAY_FILE, VF_BE_NIGHT_FILE,
             VF_FE_FILE, be_base_sha256(0), be_base_sha256(1), be_base_sha256(2));
    }
    char ae[72];
    snprintf(ae, sizeof ae, I.be == BEM_NONE ? "off (fixed exposure)" : "via sync records (gain up to %dx with the ISP digital gain)",
             I.s.max_gain_x);
    LOGI("ISP: BE image %s, AE %s, gamma %s, AWB gains %s", be_mode_name(I.be), ae, I.s.gamma ? "on" : "off",
         I.s.awb_apply ? "applied (BE 0x374/0x378)" : "computed only");
    return 0;
}

/* ------------------------------------------------------------------ BE slot contents */
static void compose_slot(uint8_t *slot)
{
    struct be_frame f;
    memset(&f, 0, sizeof f);
    f.base = I.be == BEM_VENDOR ? (I.dn_applied == DN_NIGHT ? I.vb.night : I.vb.day) : I.base;
    struct mis_regs n = I.pend_valid ? I.pend : I.cur;
    const uint8_t nv[6] = { n.r3101, n.r3100, n.r4007, n.r3102, n.r401d, n.r4003 };
    const uint8_t ov[6] = { I.cur.r3101, I.cur.r3100, I.cur.r4007, I.cur.r3102, I.cur.r401d, I.cur.r4003 };
    f.regs = n;
    for (int k = 0; k < 6; k++)
        if (I.pend_valid && nv[k] != ov[k])
            f.update |= 1u << k;                  /* only a changed record: the vendor's rule (72/72) */
    if (I.pend_valid) {
        I.cur = n;
        I.pend_valid = 0;
    }
    f.isp_dgain = ae_isp_dgain_q12(&I.ae);
    /* WB (Q12) at 0x374/0x378 with isp.awb_apply: the AWB's gains by day, 1.0 at night (vf's IR
       balance; the night picture is grey either way); without it the base's words stay */
    I.wb_r = I.wb_b = 0;
    if (I.s.awb_apply) {
        I.wb_r = I.dn_applied == DN_DAY ? gain_q12(I.awb.rgain) : Q12_ONE;
        I.wb_b = I.dn_applied == DN_DAY ? gain_q12(I.awb.bgain) : Q12_ONE;
    }
    f.wb_r = I.wb_r;
    f.wb_b = I.wb_b;
    const struct pq_tuning *t = I.dn_applied == DN_NIGHT ? &I.tnight : &I.tday;
    if (I.s.gamma && t->valid)
        f.gamma = t->gamma;                       /* = the vendor base's LUT in vendor mode [V] */
    else if (I.s.gamma && I.be == BEM_VENDOR)
        f.gamma_keep = 1;                         /* no PQBin: the base's LUT as recorded */
    f.lines = (uint32_t)n.r3100 << 8 | n.r3101;
    f.again = mis_again_x1024(n.r3102);
    f.iso = I.ae.iso;
    if (I.be == BEM_VENDOR) {
        f.vendor = 1;
        f.frame = I.frame_no;
    }
    f.zones_r = I.zones_r;
    f.zones_c = I.zones_c;
    be_compose(slot, &f);
}

/* GET_ALG_BUFF -> slot -> flush FE + BE -> PUT_ALG_BUFF. The slot is written only when the
 * kernel's answer points into the buffers it announced; the 32 bytes always go back. */
static int put_slot(void)
{
    uint8_t a[32];
    memset(a, 0, sizeof a);
    int r = hw_ioctl(G.fd_isp, ISP_GET_ALG_BUFF, a);
    if (r != 0) {
        atomic_fetch_add(&G.isp_errors, 1);
        LOGW("ISP_GET_ALG_BUFF: %s", hw_strerr(r, errno));
        return -1;
    }
    uint64_t bp = xm_rd64(a, 8), fp = xm_rd64(a, 24);
    int ok = bp >= G.be_phys && bp < G.be_phys + (uint64_t)G.be_slot * G.be_slots &&
             (bp - G.be_phys) % G.be_slot == 0 && fp == G.fe_phys;
    if (ok) {
        uint8_t *slot = G.be_va + (bp - G.be_phys);
        compose_slot(slot);
        /* the FE slot: the vendor's image with the frame number (vendor), else zeros; the kernel's
           FE copy is a stub (hal_isp_alg_get_fe_ctrl_args), so no FE byte reaches a register */
        fe_compose(G.fe_va, G.fe_size, I.be == BEM_VENDOR ? I.vb.fe : NULL, I.frame_no);
        if (I.be == BEM_VENDOR)
            I.frame_no++;
        mmz_flush((uint32_t)fp, G.fe_va, G.fe_size);
        mmz_flush((uint32_t)bp, slot, G.be_slot);
    } else {
        LOGW("ISP_GET_ALG_BUFF: BE 0x%llx / FE 0x%llx outside the announced buffers: slot left alone",
             (unsigned long long)bp, (unsigned long long)fp);
    }
    r = hw_ioctl(G.fd_isp, ISP_PUT_ALG_BUFF, a);
    if (r != 0) {
        atomic_fetch_add(&G.isp_errors, 1);
        LOGW("ISP_PUT_ALG_BUFF: %s", hw_strerr(r, errno));
        return -1;
    }
    return 0;
}

int isp_initial_buffers(void)
{
    /* Mandatory before VI_START_PIPE in ALL modes (vf-vi-crash): in online mode xm_vi.ko
       hal_vi_viproc_online_config calls drv_isp_alg_get_be_args / drv_isp_update_be_args;
       without a queued BE slot be_phys is 0, drv_isp_update_be_args returns -EINVAL without
       clearing the kmalloc'd be_ctrl_args, and xm_vi.ko ignores the error and dereferences
       heap garbage (Oops at hal_vi_vicap_dvp_as_tg_close+0x402). All 6 sync records have
       update = 0 here so nothing reaches the sensor before its register table. */
    if (put_slot() != 0)
        return -1;
    vfc_kmsg("isp_initial_buffers: put_slot ok (be=%s)", be_mode_name(I.be));
    int r = hw_ioctl_val(G.fd_isp, ISP_LOCK, 0);
    if (r == 0)
        r = hw_ioctl_val(G.fd_isp, ISP_UNLOCK, 0);
    if (r != 0) {
        LOGE("ISP_LOCK/UNLOCK: %s", hw_strerr(r, errno));
        return -1;
    }
    return 0;
}

/* regs mode: the 7 windows as the hardware holds them now (32-bit reads, read-only mapping) */
static int read_regs(void)
{
    int fd = hw_open("/dev/mem", O_RDONLY | O_SYNC);
    if (fd < 0) {
        LOGW("isp.be=regs: /dev/mem: %s", strerror(errno));
        return -1;
    }
    void *p = hw_mmap(BE_REG_SPAN, PROT_READ, MAP_SHARED, fd, BE_REG_BASE);
    if (p == MAP_FAILED) {
        LOGW("isp.be=regs: mmap of the BE registers 0x%08x: %s", BE_REG_BASE, strerror(errno));
        hw_close(fd);
        return -1;
    }
    memset(I.base, 0, sizeof I.base);
    uint32_t nz = 0;
    for (int w = 0; w < 7; w++) {
        const volatile uint32_t *src = (const volatile uint32_t *)((const uint8_t *)p + (be_windows[w].reg - BE_REG_BASE));
        for (uint32_t i = 0; i < be_windows[w].len / 4u; i++) {
            uint32_t v = src[i];
            xm_wr32(I.base, be_windows[w].off + 4u * i, v);
            nz += v != 0;
        }
    }
    hw_munmap(p, BE_REG_SPAN);
    hw_close(fd);
    /* A/B material: the words the vendor base has at 0x800008ff (stat window), 0x1d301000 /
       0x21501000 (WB), 1 (DGN enable), 0x10001000 (ISP gain); unity is the constant Q12 4096 now */
    I.live_wb[0] = xm_rd32(I.base, BE_WB);
    I.live_wb[1] = xm_rd32(I.base, BE_WB + 4);
    I.live_dgn_en = xm_rd32(I.base, BE_DGN_EN);
    I.live_dgain[0] = xm_rd32(I.base, BE_ISP_DGAIN);
    I.live_dgain[1] = xm_rd32(I.base, BE_ISP_DGAIN + 4);
    LOGI("isp.be=regs: %u of 1283 register words non-zero; stat window %08x, WB %08x %08x, DGN enable %u, "
         "ISP gain %08x %08x", nz, xm_rd32(I.base, 0x00e4), I.live_wb[0], I.live_wb[1], I.live_dgn_en,
         I.live_dgain[0], I.live_dgain[1]);
    I.base_ready = 1;
    return 0;
}

/* ------------------------------------------------------------------ algorithms */
static void apply_dn(int dn, const char *why)
{
    int start = !strcmp(why, "start");
    if (dn == I.dn_applied && !start)
        return;
    if (!start && I.s.ae == AEM_AUTO && I.m.y_valid && I.be != BEM_NONE) {
        /* the exposure jump of a switch: the IR LED floods the scene (run3: 7.2-7.6x between the
           settled lit-room states), so AE starts from 1/8 (to night) / 8x (to day). Not without
           statistics or in fixed-exposure none mode: nothing would ever correct it */
        ae_scale(&I.ae, dn == DN_NIGHT ? 1.0 / 8.0 : 8.0);
        mis_exposure_regs(I.ae.lines, I.ae.code, MIS_VTS, &I.pend);
        I.pend_valid = 1;
    }
    I.dn_applied = dn;                            /* the next slot uses this state's base */
    motor_ir(dn == DN_NIGHT);
    LOGI("day/night: %s (%s)%s", dn == DN_NIGHT ? "NIGHT - IR on" : "DAY - IR off", why,
         I.be != BEM_VENDOR ? "" : dn == DN_NIGHT ? ", the vendor's night image (grey)" : ", the vendor's day image");
    vf_ev_emit(&G.ev, VF_EV_DAYNIGHT, "state=%s reason=%s", dn == DN_NIGHT ? "night" : "day", why);
}

static void run_algorithms(void)
{
    const struct ae_params *ap0 = I.dn_applied == DN_NIGHT ? &I.ap_night : &I.ap_day;
    struct ae_params ap = *ap0;
    ap.brightness = I.s.brightness;
    /* AE (fixed exposure in isp.be=none diagnostic mode) */
    if (I.be != BEM_NONE && I.s.ae == AEM_AUTO && ae_step(&I.ae, &ap, &I.m, I.st)) {
        mis_exposure_regs(I.ae.lines, I.ae.code, MIS_VTS, &I.pend);
        I.pend_valid = 1;
    }
    /* AWB: every 4th frame, day only. Its state keeps the day's gains through the night (the first DAY
       slot needs them; a held AWB would never get them back): 1.0 goes into the night slots only */
    if (I.be != BEM_NONE && I.dn_applied == DN_DAY && !I.s.awb_hold && I.frames % 4 == 0)
        awb_step(&I.awb, &I.cal, I.st, &I.m);
    /* day/night: forced modes from the settings, the vendor's rule at 10 Hz in auto */
    if (I.s.daynight != I.mode_seen) {
        I.mode_seen = I.s.daynight;
        if (I.s.daynight == DNM_AUTO)             /* re-arm from the applied state, dwell satisfied */
            dn_rearm(&I.dn, I.dn_applied, now_ms() - (uint64_t)I.s.dn_dwell_s * 1000u);
    }
    if (I.s.daynight == DNM_DAY || I.s.daynight == DNM_NIGHT) {
        int want = I.s.daynight == DNM_NIGHT ? DN_NIGHT : DN_DAY;
        if (want != I.dn_applied) {
            dn_force(&I.dn, want, now_ms());
            apply_dn(want, "manual");
        }
        if (I.frames % 2 == 0)
            dn_evaluate(&I.m, &I.dn.last);        /* the inputs for the status only, never to decide */
    } else if (I.be != BEM_NONE && I.frames % 2 == 0) {
        struct dn_params dp = { 30, 40, I.s.dn_dwell_s };
        int sw = dn_tick(&I.dn, &dp, &I.m, now_ms());
        if (sw >= 0) {
            apply_dn(sw, "auto");
            if (I.dn.reversals)
                LOGW("day/night: %u quick reversal(s) in a row (the IR light may make the scene bright, e.g. "
                     "something near the lens): the next automatic switch waits at least %u s",
                     I.dn.reversals, dn_dwell_now(&I.dn, &dp));
        }
    }
}

/* isp.sensor_readback (a test aid, off by default): once a second, read the six AE registers'
 * exposure part (0x3100/0x3101 lines, 0x3102 gain code) back from the sensor over /dev/i2c-0 and
 * compare them with what vf-capture last handed over (sync records or I2C). The stock app never
 * reads them at run time; a register read has no side effect on the MIS4001. */
static void sensor_readback(void)
{
    uint8_t h = 0, l = 0, g = 0;
    I.rb_reads++;
    if (sensor_read(0x3100, &h) || sensor_read(0x3101, &l) || sensor_read(0x3102, &g)) {
        I.rb_err++;
        I.rb_lines = I.rb_code = I.rb_match = -1;
        return;
    }
    I.rb_lines = h << 8 | l;
    I.rb_code = g;
    I.rb_match = I.rb_lines == (I.cur.r3100 << 8 | I.cur.r3101) && I.rb_code == I.cur.r3102;
}

static void i2c_ae_write(void)
{
    if (!I.pend_valid)
        return;
    const struct mis_regs *n = &I.pend;
    /* all six back to back right after the frame start, as the kernel writes cfg_pos-0 records */
    if (sensor_write(0x3101, n->r3101) || sensor_write(0x3100, n->r3100) || sensor_write(0x4007, n->r4007) ||
        sensor_write(0x3102, n->r3102) || sensor_write(0x401d, n->r401d) || sensor_write(0x4003, n->r4003))
        atomic_fetch_add(&G.isp_errors, 1);
    I.cur = *n;
    I.pend_valid = 0;
}

static void write_proc(void)
{
    /* the vendor library refreshes its /proc/umap/isp text every 1.5 s between ISP_LOCK and
       ISP_UNLOCK; vf-capture puts its own state there (readable with cat /proc/umap/isp) */
    if (!G.proc_va || G.proc_size < 256)
        return;
    if (hw_ioctl_val(G.fd_isp, ISP_LOCK, 0) != 0)
        return;
    char terms[64];
    int n = snprintf((char *)G.proc_va, G.proc_size,
                     "vf-capture %s ISP state\nframes %llu dn %s ir %d be %s frame_no %u\n"
                     "ae lines %u again_code %d isp_dgain %u iso %u target %.1f measure %.2f ori %u y %.2f (src %d) settled %d\n"
                     "awb r %.3f b %.3f ct %u zones %d/%d wb %u %u\ndn luma %d rg %.2f bg %.2f diff %.2f cnt %c %u "
                     "night_cnt %d day_cnt %d terms %s\n",
                     VFC_VERSION, (unsigned long long)I.frames, I.dn_applied == DN_NIGHT ? "night" : "day",
                     atomic_load(&g_ir_state), be_mode_name(I.be), I.frame_no, I.ae.lines, I.ae.code,
                     ae_isp_dgain_q12(&I.ae), I.ae.iso, I.ae.target, I.ae.luma, I.m.ori, I.m.y, I.m.y_src, I.ae.settled,
                     I.awb.rgain, I.awb.bgain, I.awb.ct, I.awb.used_zones, I.awb.valid_zones, I.wb_r, I.wb_b,
                     I.dn.last.luma, I.dn.last.rg, I.dn.last.bg, I.dn.last.diff, I.dn.last.cnt_src ? I.dn.last.cnt_src : '-',
                     I.dn.last.cnt, I.dn.night_cnt, I.dn.day_cnt,
                     dn_terms_str(I.dn.last.terms, I.dn_applied, terms, sizeof terms));
    if (n > 0)
        mmz_flush((uint32_t)G.proc_phys, G.proc_va, (uint32_t)(n + 1 < (int)G.proc_size ? n + 1 : (int)G.proc_size));
    hw_ioctl_val(G.fd_isp, ISP_UNLOCK, 0);
}

static void status_part(void)
{
    char b[sizeof G.isp_json], terms[64];
    struct dn_params dp = { 30, 40, I.s.dn_dwell_s };
    const struct dn_eval *e = &I.dn.last;
    char src[2] = { e->cnt_src ? e->cnt_src : '-', 0 };
    snprintf(b, sizeof b,
             "{\"be\":\"%s\",\"be_active\":%d,\"be_note\":\"%s\",\"frames\":%llu,\"timeouts\":%u,\"errors\":%u,"
             "\"frame_no\":%u,\"dn\":\"%s\",\"dn_mode\":\"%s\",\"ir\":%d,\"luma\":%.2f,\"ori\":%u,\"zone_luma\":%.1f,"
             "\"y_src\":%d,\"zones\":\"%dx%d\",\"hist_sum\":%u,\"top_frac\":%.4f,\"rgb_valid\":%d,\"rg\":%.3f,\"bg\":%.3f,"
             "\"exp_lines\":%u,\"exp_us\":%u,\"again_x1024\":%u,\"isp_dgain\":%u,\"gain_x1024\":%u,\"iso\":%u,"
             "\"max_gain_x\":%d,\"ae_target\":%.1f,\"ae_luma\":%.2f,\"ae_settled\":%d,\"ae_updates\":%u,"
             "\"awb_r\":%.3f,\"awb_b\":%.3f,\"ct\":%u,\"awb_zones\":%d,\"wb_r\":%u,\"wb_b\":%u,"
             "\"dn_ticks\":%u,\"dn_valid\":%u,\"night_cnt\":%d,\"day_cnt\":%d,\"dn_luma\":%d,\"dn_rg\":%.3f,"
             "\"dn_bg\":%.3f,\"dn_diff\":%.3f,\"dn_cnt_src\":\"%s\",\"dn_cnt\":%u,\"dn_terms\":\"%s\",\"dn_day_cond\":%d,"
             "\"dn_night_cond\":%d,\"dn_switches\":%u,\"dn_dwell_s\":%u,\"dn_reversals\":%u,\"gamma\":%d,\"awb_apply\":%d,"
             "\"live_wb\":\"%08x %08x\",\"live_dgn_en\":%u,\"live_isp_dgain\":\"%08x %08x\","
             "\"be_phys\":\"0x%08x\",\"fe_phys\":\"0x%08x\","
             "\"handed_lines\":%u,\"handed_code\":%u,\"sensor_lines\":%d,"
             "\"sensor_code\":%d,\"sensor_match\":%d,\"sensor_reads\":%u,\"sensor_read_errors\":%u}",
             be_mode_name(I.be), I.be_active, I.be_note, (unsigned long long)I.frames, atomic_load(&G.isp_timeouts),
             atomic_load(&G.isp_errors), I.frame_no, I.dn_applied == DN_NIGHT ? "night" : "day",
             I.s.daynight == DNM_AUTO ? "auto" : I.s.daynight == DNM_DAY ? "day" : "night", atomic_load(&g_ir_state),
             I.m.y, I.m.ori, I.m.zone_y, I.m.y_src, I.m.rows, I.m.cols, I.m.hist_sum, I.m.top_frac, I.m.rgb_valid,
             I.m.rg, I.m.bg, I.ae.lines, mis_exp_us(I.ae.lines), I.ae.again, ae_isp_dgain_q12(&I.ae), I.ae.gain,
             I.ae.iso, I.s.max_gain_x, I.ae.target, I.ae.luma, I.ae.settled, I.ae.updates, I.awb.rgain, I.awb.bgain, I.awb.ct,
             I.awb.used_zones, I.wb_r, I.wb_b, I.dn.ticks, I.dn.valid_ticks, I.dn.night_cnt, I.dn.day_cnt, e->luma,
             e->rg, e->bg, e->diff, src, e->cnt, dn_terms_str(e->terms, I.dn_applied, terms, sizeof terms),
             e->day_cond, e->night_cond, I.dn.switches, dn_dwell_now(&I.dn, &dp), I.dn.reversals, I.s.gamma,
             I.s.awb_apply, I.live_wb[0], I.live_wb[1], I.live_dgn_en, I.live_dgain[0], I.live_dgain[1],
             (uint32_t)G.be_phys, (uint32_t)G.fe_phys,
             (unsigned)(I.cur.r3100 << 8 | I.cur.r3101), (unsigned)I.cur.r3102, I.rb_lines, I.rb_code, I.rb_match,
             I.rb_reads, I.rb_err);
    pthread_mutex_lock(&G.isp_json_lock);
    memcpy(G.isp_json, b, sizeof b);
    pthread_mutex_unlock(&G.isp_json_lock);
}

/* isp.be=regs without /dev/mem: the vendor's recorded images when they load; only without those no BE
 * slot at all - and then nothing measures the picture, which is said aloud (log E, be_note) */
static void regs_fallback(void)
{
    char why[160];
    if (be_base_load(G.vendor_dir, &I.vb, why, sizeof why) == 0) {
        be_note("isp.be=regs: no register access, running as vendor");
        LOGW("isp.be=regs not possible: running as isp.be=vendor (the recorded images)");
        I.be = BEM_VENDOR;
        I.base_ready = I.be_active = 1;
        awb_from_base();
        return;
    }
    be_note(no_stat);
    LOGE("isp.be=regs not possible, the vendor images neither (%s): %s", why, no_stat);
    I.be = BEM_NONE;
    I.be_active = 0;
    I.ae_i2c = 0;
    set_route();
}

/* ------------------------------------------------------------------ the thread */
void *isp_thread(void *arg)
{
    (void)arg;
    hw_role("isp");
    unsigned last_gen = 0;
    int started = 0;
    apply_dn(I.dn_applied, "start");             /* the vendor's start-up DAY (6 0) at 50.92 s */
    while (!atomic_load(&G.stop)) {
        int r = hw_ioctl_val(G.fd_isp, ISP_WAIT_FRAME_START, ISP_WAIT_FRAME_START_ARG);
        if (r != 0) {
            if ((uint32_t)r == ISP_FRAME_TIMEOUT)
                atomic_fetch_add(&G.isp_timeouts, 1);
            else {
                atomic_fetch_add(&G.isp_errors, 1);
                LOGW("ISP_WAIT_FRAME_START: %s", hw_strerr(r, errno));
                hw_usleep(50000);                 /* never spin on a failing wait */
            }
            continue;
        }
        I.frames++;
        atomic_fetch_add(&G.isp_frames, 1);
        if (!started) {
            started = 1;
            LOGI("ISP: first frame start");
            if (I.be == BEM_REGS) {
                if (read_regs() == 0)
                    I.be_active = 1;
                else
                    regs_fallback();
            }
        }
        if (I.ae_i2c)
            i2c_ae_write();                       /* the decision of the previous frame */
        /* statistics */
        uint8_t a[32];
        memset(a, 0, sizeof a);
        r = hw_ioctl(G.fd_isp, ISP_GET_STAT_BUFF, a);
        if (r == 0) {
            uint64_t sp = xm_rd64(a, 8);
            if (sp >= G.st_phys && sp + ST_SIZE <= G.st_phys + (uint64_t)G.st_size * G.st_n) {
                memcpy(I.st, G.st_va + (sp - G.st_phys), ST_SIZE);
                stats_measure(I.st, ST_SIZE, &I.m);
            } else {
                memset(&I.m, 0, sizeof I.m);
            }
            if ((r = hw_ioctl(G.fd_isp, ISP_PUT_STAT_BUFF, a)) != 0) {
                atomic_fetch_add(&G.isp_errors, 1);
                LOGW("ISP_PUT_STAT_BUFF: %s", hw_strerr(r, errno));
            }
        } else {
            atomic_fetch_add(&G.isp_errors, 1);
            memset(&I.m, 0, sizeof I.m);
        }
        /* settings */
        pthread_mutex_lock(&G.lock);
        if (G.set.gen != last_gen) {
            last_gen = G.set.gen;
            int hz = I.s.mains_hz, mg = I.s.max_gain_x;
            I.s = G.set;
            I.s.be = I.be;
            if (I.s.max_gain_x != mg)
                set_route();
            if (I.s.mains_hz != hz) {
                ae_set_mains(&I.ae, I.s.mains_hz);
                pthread_mutex_unlock(&G.lock);
                load_tuning(I.s.mains_hz);
                pthread_mutex_lock(&G.lock);
            }
            if ((I.s.max_gain_x != mg || I.s.mains_hz != hz) && ae_reapply(&I.ae)) {
                mis_exposure_regs(I.ae.lines, I.ae.code, MIS_VTS, &I.pend);   /* the new cap / anti-flicker steps */
                I.pend_valid = 1;
            }
        }
        pthread_mutex_unlock(&G.lock);
        run_algorithms();
        if (I.be_active && I.base_ready)
            put_slot();
        if (I.s.sensor_readback && atomic_load(&G.up) && I.frames % 20 == 10)
            sensor_readback();                    /* after the bring-up's own sensor writes only */
        if (now_ms() - I.last_proc_ms >= 1500) {
            I.last_proc_ms = now_ms();
            write_proc();
        }
        if (I.frames % 10 == 1)
            status_part();
    }
    status_part();
    return NULL;
}
