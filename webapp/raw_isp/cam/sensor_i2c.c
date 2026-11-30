/* SPDX-License-Identifier: MIT */
/*
 * sensor_i2c.c - Direct userspace I2C control for MIS4001 (0x30 on /dev/i2c-0)
 * and IR-cut/LED control (/dev/stepper0), bypassing xm_isp.ko completely.
 */
#include "sensor_i2c.h"
#include "hw_iface.h"
#include "raw_xm.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>

struct raw_i2c_msg {
    uint16_t addr, flags, len;
    uint8_t *buf;
};
struct raw_i2c_rdwr {
    struct raw_i2c_msg *msgs;
    uint32_t nmsgs;
};
#define RAW_I2C_M_RD 0x0001u

uint32_t mis_gain_x1024(int code) {
    if (code < 0) code = 0;
    if (code > 127) code = 127;
    unsigned e = (unsigned)code >> 5;
    return (1024u << e) + (((unsigned)code & 31u) << (5 + e));
}

static int i2c_write_reg(int fd, uint16_t reg, uint8_t val) {
    uint8_t b[3] = { (uint8_t)(reg >> 8), (uint8_t)reg, val };
    return hw_write(fd, b, 3) == 3 ? 0 : -1;
}

static int i2c_read_reg(int fd, uint16_t reg, uint8_t *val) {
    uint8_t w[2] = { (uint8_t)(reg >> 8), (uint8_t)reg };
    uint8_t rd = 0;
    struct raw_i2c_msg msgs[2] = {
        { MIS4001_ADDR7, 0, 2, w },
        { MIS4001_ADDR7, RAW_I2C_M_RD, 1, &rd },
    };
    struct raw_i2c_rdwr x = { msgs, 2 };
    int r = hw_ioctl(fd, RAW_I2C_RDWR, &x);
    if (r != 2) return -1;
    *val = rd;
    return 0;
}

static int sensor_clock_reset(int fd_sys) {
    static const uint32_t seq[5][3] = {
        { 0x09u, 0x3cu, 0u },          /* sensor clk off */
        { 0x09u, 0x3du, 24000000u },   /* 24 MHz */
        { 0x09u, 0x3cu, 1u },          /* sensor clk on */
        { 0x3fu, 0x79u, 1u },          /* reset assert */
        { 0x3fu, 0x79u, 0u },          /* reset release */
    };
    for (int i = 0; i < 5; i++) {
        uint8_t a[12];
        raw_wr32(a, 0, seq[i][0]);
        raw_wr32(a, 4, seq[i][1]);
        raw_wr32(a, 8, seq[i][2]);
        if (i == 4) hw_usleep(350);
        if (hw_ioctl(fd_sys, RAW_SYS_MOD_CTRL, a) != 0)
            return -1;
    }
    return 0;
}

static int load_and_apply_regs(int fd_i2c, const char *path) {
    if (!path || !path[0]) return 0; /* mock or pre-initialized mode */
    FILE *f = fopen(path, "r");
    if (!f) {
        fprintf(stderr, "sensor: cannot open regs table %s: %s\n", path, strerror(errno));
        return -1;
    }
    char line[192];
    int writes = 0;
    while (fgets(line, sizeof line, f)) {
        if (line[0] == '#' || line[0] == '\n' || line[0] == '\r') continue;
        if (!strncmp(line, "VF-SENSOR-TABLE", 15)) continue;
        if (!strncmp(line, "END", 3)) break;
        if (line[0] == 'S' && line[1] == ' ') {
            unsigned us = 0;
            if (sscanf(line + 2, "%u", &us) == 1 && us <= 250000u)
                hw_usleep(us);
        } else if (line[0] == 'W' && line[1] == ' ') {
            unsigned reg = 0, val = 0;
            if (sscanf(line + 2, "%x %x", &reg, &val) == 2 && reg <= 0xffffu && val <= 0xffu) {
                if (i2c_write_reg(fd_i2c, (uint16_t)reg, (uint8_t)val) != 0) {
                    fclose(f);
                    return -1;
                }
                writes++;
            }
        }
    }
    fclose(f);
    fprintf(stderr, "sensor: applied %d MIS4001 register writes from %s\n", writes, path);
    return 0;
}

int mis_sensor_init(struct mis_sensor *s, int fd_sys, const char *regs_path) {
    memset(s, 0, sizeof *s);
    s->fd_i2c = -1;
    s->fd_sys = fd_sys;
    s->vts = MIS4001_DEFAULT_VTS;
    s->exp_lines = 1000u;
    s->gain_code = 1u;

    if (sensor_clock_reset(fd_sys) != 0) {
        fprintf(stderr, "sensor: clock/reset failed\n");
        return -1;
    }
    hw_usleep(2000);

    s->fd_i2c = hw_open(RAW_DEV_I2C, O_RDWR);
    if (s->fd_i2c < 0) {
        fprintf(stderr, "sensor: open %s failed: %s\n", RAW_DEV_I2C, strerror(errno));
        return -1;
    }
    if (hw_ioctl_val(s->fd_i2c, RAW_I2C_SLAVE_FORCE, MIS4001_ADDR7) < 0) {
        fprintf(stderr, "sensor: I2C_SLAVE_FORCE 0x30 failed\n");
        return -1;
    }

    uint8_t id_hi = 0, id_lo = 0;
    if (i2c_read_reg(s->fd_i2c, 0x3000u, &id_hi) != 0 ||
        i2c_read_reg(s->fd_i2c, 0x3001u, &id_lo) != 0) {
        fprintf(stderr, "sensor: failed reading chip ID 0x3000/0x3001\n");
        return -1;
    }
    if (id_hi != 0x13u || id_lo != 0x11u) {
        fprintf(stderr, "sensor: unexpected chip ID 0x%02x%02x (expected 0x1311 MIS4001)\n", id_hi, id_lo);
        return -1;
    }
    fprintf(stderr, "sensor: MIS4001 verified (ID 0x1311)\n");

    if (load_and_apply_regs(s->fd_i2c, regs_path) != 0)
        return -1;

    hw_usleep(10000);
    s->streaming = 1;

    /* Apply initial exposure/gain and clear mirror/flip cleanly */
    if (mis_sensor_set_exposure_gain(s, s->exp_lines, s->gain_code) != 0)
        return -1;
    (void)i2c_write_reg(s->fd_i2c, 0x300bu, 0x00u);
    (void)i2c_write_reg(s->fd_i2c, 0x3007u, 0x00u);
    (void)i2c_write_reg(s->fd_i2c, 0x300bu, 0x01u);
    return 0;
}

void mis_sensor_close(struct mis_sensor *s) {
    if (s->fd_i2c >= 0) {
        if (s->streaming) {
            /* Put sensor in standby cleanly on exit */
            (void)i2c_write_reg(s->fd_i2c, 0x3006u, 0x02u);
            s->streaming = 0;
        }
        hw_close(s->fd_i2c);
        s->fd_i2c = -1;
    }
}

int mis_sensor_set_vts(struct mis_sensor *s, uint16_t vts) {
    if (s->fd_i2c < 0) return -1;
    if (vts < 1800u) vts = 1800u;     /* max 25 fps */
    if (vts > 60000u) vts = 60000u;   /* min ~0.75 fps */
    if (i2c_write_reg(s->fd_i2c, 0x310cu, (uint8_t)(vts >> 8)) != 0 ||
        i2c_write_reg(s->fd_i2c, 0x310du, (uint8_t)(vts & 0xffu)) != 0)
        return -1;
    s->vts = vts;
    /* Clamp exposure if VTS shrank */
    if (s->exp_lines > (uint32_t)vts - 4u)
        return mis_sensor_set_exposure_gain(s, (uint32_t)vts - 4u, s->gain_code);
    return 0;
}

int mis_sensor_set_exposure_gain(struct mis_sensor *s, uint32_t lines, int gain_code) {
    if (s->fd_i2c < 0) return -1;
    uint32_t max_lines = s->vts > 5u ? (uint32_t)s->vts - 4u : 2246u;
    if (lines < 1u) lines = 1u;
    if (lines > max_lines) lines = max_lines;
    if (gain_code < 0) gain_code = 0;
    if (gain_code > 127) gain_code = 127;

    uint8_t r3101 = (uint8_t)(lines & 0xffu);
    uint8_t r3100 = (uint8_t)((lines >> 8) & 0xffu);
    uint8_t r4007 = (lines > 200u && lines + 200u < s->vts) ? 0x78u : 0xc4u;
    uint8_t r3102 = (uint8_t)gain_code;
    uint8_t r401d = gain_code > 31 ? 0xa7u : 0xa0u;
    uint8_t r4003 = gain_code > 31 ? 0x0au : 0x0bu;

    /* Group latch hold (0x300b=0 -> writes -> 0x300b=1) for tear-free atomic frame update */
    (void)i2c_write_reg(s->fd_i2c, 0x300bu, 0x00u);
    int err = 0;
    err |= i2c_write_reg(s->fd_i2c, 0x3101u, r3101);
    err |= i2c_write_reg(s->fd_i2c, 0x3100u, r3100);
    err |= i2c_write_reg(s->fd_i2c, 0x4007u, r4007);
    err |= i2c_write_reg(s->fd_i2c, 0x3102u, r3102);
    err |= i2c_write_reg(s->fd_i2c, 0x401du, r401d);
    err |= i2c_write_reg(s->fd_i2c, 0x4003u, r4003);
    (void)i2c_write_reg(s->fd_i2c, 0x300bu, 0x01u);
    if (err != 0) return -1;

    s->exp_lines = lines;
    s->gain_code = (uint8_t)gain_code;
    return 0;
}

int mis_sensor_set_ir(struct mis_sensor *s, int night) {
    int fd = hw_open(RAW_DEV_MOTOR, O_WRONLY);
    if (fd < 0) return -1;
    const char *cmd = night ? "6 1\n" : "6 0\n";
    ssize_t w = hw_write(fd, cmd, 4);
    hw_close(fd);
    if (w != 4) return -1;
    s->ir_night = night ? 1 : 0;
    return 0;
}
