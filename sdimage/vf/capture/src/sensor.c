/* SPDX-License-Identifier: MIT */
/*
 * sensor.c - the MIS4001 on /dev/i2c-0 (7-bit 0x30), as the stock app drives it from user space:
 *   probe       I2C_SLAVE_FORCE 0x30, I2C_RDWR reads of 0x3000 / 0x3001 (= 0x13 0x11)  [BRINGUP 5.5]
 *   clock/reset the verified sdimage/enable_sensor sequence on /dev/sys (SYS_MOD_CTRL x5)
 *   init        the recorded register table (VENDOR DATA file in data/), then the six AE
 *               sync registers and one mirror/flip pass, each a 3-byte write()  [BRINGUP 6]
 * After init the stock app writes no sensor register from user space (exposure and gain go
 * through the kernel's sync records, ISP_NIGHT_SPEC 6.4); vf-capture does the same unless the
 * ISP runs without BE buffers (isp.be=none: no statistics, so AE never moves there; only a change of
 * the gain cap or the mains frequency would use these writes).
 *
 * The exposure/gain formulas below are the vendor driver's (ISP_NIGHT_SPEC 6.2/6.3, checked
 * instruction by instruction there); the third-party xm_sensor_i2c.c computes the same values
 * (cross-checked in ISP_NIGHT_SPEC section 11) and was used as a second reference.
 */
#include "vfc.h"
#include "../../../onvif/cctv_crypto.h"

#include <fcntl.h>
#include <sys/stat.h>

struct vfc_i2c_msg {
    uint16_t addr, flags, len;
    uint8_t *buf;
};
struct vfc_i2c_rdwr {
    struct vfc_i2c_msg *msgs;
    uint32_t nmsgs;
};
#define I2C_M_RD_ 0x0001u

#define TBL_MAX 512
struct op { uint8_t kind; uint16_t reg; uint32_t val; };   /* kind 'W' or 'S' */
static struct op tbl[TBL_MAX];
static int tbl_n, tbl_writes;
static char tbl_sha[65];

/* ------------------------------------------------------------------ the vendor data file */
static int hexval(const char *s, unsigned *out, int maxdig)
{
    unsigned v = 0;
    int n = 0;
    for (; *s && n <= maxdig; s++, n++) {
        int d = (*s >= '0' && *s <= '9') ? *s - '0' : (*s >= 'a' && *s <= 'f') ? *s - 'a' + 10 :
                (*s >= 'A' && *s <= 'F') ? *s - 'A' + 10 : -1;
        if (d < 0)
            break;
        v = v << 4 | (unsigned)d;
    }
    if (!n || n > maxdig || (*s && *s != ' ' && *s != '\n'))
        return -1;
    *out = v;
    return 0;
}

static int table_load(const char *path)
{
    FILE *f = fopen(path, "re");
    if (!f) {
        LOGE("sensor table %s: %s", path, strerror(errno));
        return -1;
    }
    char line[160];
    int want_writes = -1, in_body = 0, ended = 0, ln = 0;
    char want_sha[65] = "";
    sha256_ctx sc;
    sha256_init(&sc);
    tbl_n = tbl_writes = 0;
    while (fgets(line, sizeof line, f)) {
        ln++;
        if (line[0] == '#' || line[0] == '\n')
            continue;
        if (!in_body) {
            if (sscanf(line, "VF-SENSOR-TABLE 1 mis4001 2304 1728 20 writes=%d sha256=%64s", &want_writes,
                       want_sha) != 2) {
                LOGE("%s:%d: not a VF-SENSOR-TABLE 1 header for MIS4001 2304x1728@20", path, ln);
                fclose(f);
                return -1;
            }
            in_body = 1;
            continue;
        }
        if (!strcmp(line, "END\n") || !strcmp(line, "END")) {
            ended = 1;
            break;
        }
        sha256_update(&sc, line, strlen(line));
        unsigned a = 0, b = 0;
        if (tbl_n >= TBL_MAX)
            goto bad;
        if (line[0] == 'W' && line[1] == ' ' && hexval(line + 2, &a, 4) == 0 && line[6] == ' ' &&
            hexval(line + 7, &b, 2) == 0) {
            tbl[tbl_n++] = (struct op){ 'W', (uint16_t)a, b };
            tbl_writes++;
        } else if (line[0] == 'S' && line[1] == ' ' && sscanf(line + 2, "%u", &a) == 1 && a <= 200000) {
            tbl[tbl_n++] = (struct op){ 'S', 0, a };
        } else {
        bad:
            LOGE("%s:%d: bad line", path, ln);
            fclose(f);
            return -1;
        }
    }
    fclose(f);
    uint8_t d[32];
    sha256_final(&sc, d);
    hex_encode(d, sizeof d, tbl_sha);
    if (!ended || tbl_writes != want_writes || strcmp(tbl_sha, want_sha)) {
        LOGE("sensor table %s: %s (writes %d/%d, sha256 %.16s/%.16s)", path,
             !ended ? "no END line" : "does not match its header", tbl_writes, want_writes, tbl_sha, want_sha);
        return -1;
    }
    LOGI("sensor table %s: %d writes, sha256 %.16s (vendor data)", path, tbl_writes, tbl_sha);
    return 0;
}

/* ------------------------------------------------------------------ I2C */
int sensor_write(uint16_t reg, uint8_t val)
{
    uint8_t b[3] = { (uint8_t)(reg >> 8), (uint8_t)reg, val };
    ssize_t r = hw_write(G.fd_i2c, b, 3);
    if (r != 3) {
        LOGE("i2c write %04x=%02x: %s", reg, val, r < 0 ? strerror(errno) : "short");
        return -1;
    }
    return 0;
}

static int i2c_read(int fd, uint16_t reg, uint8_t *val)
{
    uint8_t w[2] = { (uint8_t)(reg >> 8), (uint8_t)reg }, rd = 0;
    struct vfc_i2c_msg m[2] = { { MIS_ADDR7, 0, 2, w }, { MIS_ADDR7, I2C_M_RD_, 1, &rd } };
    struct vfc_i2c_rdwr x = { m, 2 };
    int r = hw_ioctl(fd, I2C_RDWR_REQ, &x);
    if (r != 2)
        return r < 0 ? -errno : -EIO;
    *val = rd;
    return 0;
}

int sensor_read(uint16_t reg, uint8_t *val) { return i2c_read(G.fd_i2c, reg, val); }

/* the stock app's probe: its own fd, closed afterwards. 0 = MIS4001 found; -EAGAIN / -ENXIO /
 * -EIO = no answer (the sensor is not clocked: *needs_clock = 1); -ENODEV = another chip */
int sensor_probe(int *needs_clock)
{
    *needs_clock = 0;
    int fd = hw_open(XM_DEV_I2C, O_RDWR);
    if (fd < 0) {
        LOGE("open %s: %s", XM_DEV_I2C, strerror(errno));
        return -ENODEV;
    }
    if (hw_ioctl_val(fd, I2C_SLAVE_FORCE_REQ, MIS_ADDR7) < 0) {
        LOGE("I2C_SLAVE_FORCE 0x30: %s", strerror(errno));
        hw_close(fd);
        return -EIO;
    }
    uint8_t hi = 0, lo = 0;
    int r = i2c_read(fd, 0x3000, &hi);
    if (r == 0)
        r = i2c_read(fd, 0x3001, &lo);
    hw_close(fd);
    if (r != 0) {
        *needs_clock = 1;
        LOGW("sensor probe: no answer on i2c-0 0x30 (%s)", strerror(-r));
        return r;
    }
    if (hi != 0x13 || lo != 0x11) {
        LOGE("sensor probe: chip id %02x%02x, not a MIS4001 (1311)", hi, lo);
        return -ENODEV;
    }
    LOGI("sensor: MIS4001 (id 0x1311) on i2c-0 0x30");
    return 0;
}

/* sdimage/enable_sensor's sequence, from the recorded images: clock off, 24 MHz, on, reset
 * asserted, >= 200 us (vendor: 347 us), released. Every call must return 0. */
int sensor_clock_reset(void)
{
    static const uint8_t *const seq[5] = { VSEQ_SYS_MOD_CLK_OFF, VSEQ_SYS_MOD_CLK_24M, VSEQ_SYS_MOD_CLK_ON,
                                           VSEQ_SYS_MOD_RST_ON, VSEQ_SYS_MOD_RST_OFF };
    for (int i = 0; i < 5; i++) {
        uint8_t a[12];
        memcpy(a, seq[i], 12);
        if (i == 4)
            hw_usleep(350);
        int r = hw_ioctl(G.fd_sys, SYS_MOD_CTRL, a);
        if (r != 0) {
            LOGE("SYS_MOD_CTRL {%u, 0x%x, %u}: %s", xm_rd32(a, 0), xm_rd32(a, 4), xm_rd32(a, 8),
                 hw_strerr(r, errno));
            return -1;
        }
    }
    return 0;
}

/* table + AE seed + mirror/flip pass 1 (BRINGUP 6: 45.1222 .. 45.1996 s) */
int sensor_init(void)
{
    if (!tbl_n && table_load(G.sensor_table) != 0)
        return -1;
    for (int i = 0; i < tbl_n; i++) {
        if (tbl[i].kind == 'S')
            hw_usleep(tbl[i].val);
        else if (sensor_write(tbl[i].reg, (uint8_t)tbl[i].val) != 0)
            return -1;
    }
    G.sensor_streaming = 1;
    hw_usleep(10000);                                      /* vendor: 10.7 ms before the seed */
    /* the six registers of the sync records, seeded with the vendor's values: 2245 lines, again
       code 1 (ISP_NIGHT_SPEC 6.2) */
    static const uint16_t seed_reg[6] = { 0x3101, 0x3100, 0x4007, 0x3102, 0x401d, 0x4003 };
    static const uint8_t seed_val[6] = { 0xc5, 0x08, 0xc4, 0x01, 0xa0, 0x0b };
    for (int i = 0; i < 6; i++)
        if (sensor_write(seed_reg[i], seed_val[i]) != 0)
            return -1;
    /* mirror/flip (0x3007): read, then latch-protected write of 0 (no mirror, no flip) */
    uint8_t m = 0;
    int r = sensor_read(0x3007, &m);
    if (r != 0) {
        LOGE("i2c read 0x3007: %s", strerror(-r));
        return -1;
    }
    if (sensor_write(0x300b, 0x00) || sensor_write(0x3007, 0x00) || sensor_write(0x300b, 0x01))
        return -1;
    return 0;
}

int sensor_table_check(void) { return table_load(G.sensor_table); }
