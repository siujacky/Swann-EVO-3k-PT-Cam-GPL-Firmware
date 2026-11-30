/* SPDX-License-Identifier: MIT */
#ifndef RAW_SENSOR_I2C_H
#define RAW_SENSOR_I2C_H

#include <stdint.h>

struct mis_sensor {
    int fd_i2c;
    int fd_sys;
    uint32_t exp_lines;
    uint8_t  gain_code;
    uint16_t vts;
    int      ir_night;
    int      streaming;
};

/* MIS4001 gain code (0..127) <-> fixed-point Q10 (1024 = 1.0x) */
uint32_t mis_gain_x1024(int code);

/* Probe MIS4001 ID (0x1311), optionally clock/reset via SYS_MOD_CTRL, load register table */
int mis_sensor_init(struct mis_sensor *s, int fd_sys, const char *regs_path);
void mis_sensor_close(struct mis_sensor *s);

/* Live sensor controls (work directly over /dev/i2c-0 without /dev/isp!) */
int mis_sensor_set_vts(struct mis_sensor *s, uint16_t vts);
int mis_sensor_set_exposure_gain(struct mis_sensor *s, uint32_t lines, int gain_code);
int mis_sensor_set_ir(struct mis_sensor *s, int night);

#endif /* RAW_SENSOR_I2C_H */
