/* SPDX-License-Identifier: MIT */
/*
 * pqbin.c - read the stock PQBin tuning files (/mnt/data/PQBin_{day,night}_mis4001[_60HZ].bin)
 * for the few tables vf-capture uses: the gamma curve, the AE target and the weights of the AE measure
 * per ISO, the ISO levels, the anti-flicker frequency and the AWB light calibration (ISP_NIGHT_SPEC
 * section 5).
 *
 * Container parsing follows the third-party xm_pqbin.c parser ("rtsp replacement/src/
 * xm_capture/xm_pqbin.c": 0x14 descriptors of 32 bytes, zero terminator, payloads back to
 * back, exact size), which ISP_NIGHT_SPEC section 11 found CORRECT on all four MIS4001 files.
 * Its xm_pqbin_apply_isp_vreg() is NOT reused: the isp section is an attribute dump, not a
 * register image. Offsets of the tables: ISP_NIGHT_SPEC 5.2 / 5.4, ae_vreg_fields.csv,
 * awb_vreg.json (all VERIFIED on the files).
 */
#include "vfc.h"

#define PQ_MAX_FILE (256u * 1024u)
#define ISP_GAMMA_OFF 0x12740u    /* u32 3, u32 iso[16], u16 table[3][1025] */

static uint32_t le32(const uint8_t *p) { return (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static uint16_t le16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }

int pq_load(const char *path, struct pq_tuning *t)
{
    memset(t, 0, sizeof *t);
    static uint8_t buf[PQ_MAX_FILE];
    FILE *f = fopen(path, "rb");
    if (!f) {
        LOGW("PQBin %s: %s", path, strerror(errno));
        return -1;
    }
    size_t n = fread(buf, 1, sizeof buf, f);
    int big = fgetc(f) != EOF;
    fclose(f);
    if (big || n < 0x94 || memcmp(buf, "ISP_BIN", 8) != 0) {
        LOGW("PQBin %s: not an ISP_BIN file", path);
        return -1;
    }
    const uint8_t *sec_isp = NULL, *sec_awb = NULL, *sec_ae = NULL;
    uint32_t sz_isp = 0, sz_awb = 0, sz_ae = 0;
    size_t d = 0x14, pay;
    uint32_t sizes[4], ids[4];
    int cnt = 0;
    while (cnt < 4 && d + 32 <= n) {
        uint32_t id = le32(buf + d);
        if (!id) {
            d += 32;
            break;
        }
        ids[cnt] = id;
        sizes[cnt] = le32(buf + d + 8);
        if (!sizes[cnt] || sizes[cnt] > n)
            return -1;
        cnt++;
        d += 32;
    }
    pay = d;
    for (int i = 0; i < cnt; i++) {
        if (pay > n || sizes[i] > n - pay)
            return -1;
        const uint8_t *p = buf + pay;
        if (ids[i] == 0x00584d00u) { sec_isp = p; sz_isp = sizes[i]; }
        if (ids[i] == 0x00584d01u) { sec_awb = p; sz_awb = sizes[i]; }
        if (ids[i] == 0x00584d02u) { sec_ae = p; sz_ae = sizes[i]; }
        pay += sizes[i];
    }
    if (pay != n || !sec_isp || !sec_awb || !sec_ae || sz_isp < ISP_GAMMA_OFF + 4 + 64 + 2050 ||
        sz_ae < 0x120 || sz_awb < 0x1e + 7 * 6) {
        LOGW("PQBin %s: sections missing or too short", path);
        return -1;
    }
    const uint8_t *g = sec_isp + ISP_GAMMA_OFF + 4 + 64;
    for (int i = 0; i < 1025; i++)
        t->gamma[i] = le16(g + 2 * i) & 0x0fffu;
    memcpy(t->ae_target, sec_ae + 0xb0, 16);
    for (int i = 0; i < 16; i++)
        t->iso[i] = le32(sec_ae + 0x70 + 4 * i);
    t->iso_num = sec_ae[0x6d] <= 16 ? sec_ae[0x6d] : 10;
    t->ae_strategy = (int)le32(sec_ae + 0xe0);
    for (int i = 0; i < 16; i++)
        t->hist_slope[i] = le16(sec_ae + 0xe4 + 2 * i);
    memcpy(t->hist_offset, sec_ae + 0x104, 16);
    t->flicker_hz = (int)le32(sec_ae + 0x11c);
    int an = le16(sec_awb + 0x1c);
    if (an > 8) an = 8;
    t->awb_n = an;
    for (int i = 0; i < an; i++) {
        t->awb_ct[i] = le16(sec_awb + 0x1e + 6 * i);
        t->awb_r[i] = le16(sec_awb + 0x20 + 6 * i);
        t->awb_b[i] = le16(sec_awb + 0x22 + 6 * i);
    }
    /* sanity: a gamma curve rises from 0 to 4095, AE targets are 8-bit means */
    if (t->gamma[0] > 64 || t->gamma[1024] < 3000 || t->ae_target[0] == 0 || t->iso_num < 1) {
        LOGW("PQBin %s: tables do not look like MIS4001 tuning", path);
        return -1;
    }
    t->valid = 1;
    LOGI("PQBin %s: gamma[1]=%u gamma[512]=%u, AE target %u..%u over %d ISO levels, flicker %d Hz, %d AWB points",
         path, t->gamma[1], t->gamma[512], t->ae_target[0], t->ae_target[t->iso_num - 1], t->iso_num,
         t->flicker_hz, t->awb_n);
    return 0;
}
