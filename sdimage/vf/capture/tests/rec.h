/* SPDX-License-Identifier: MIT */
/* rec.h - the test reference generated from the xmtrace recording (run2) by tools/gen_vseq.py */
#ifndef VFC_REC_H
#define VFC_REC_H
#include <stdint.h>
enum { REC_OPEN, REC_CLOSE, REC_IOCTL, REC_I2CSLAVE, REC_I2CRD, REC_MMAP, REC_MUNMAP };
struct rec_mask { int off, size; };
struct rec_call {
    int kind;
    const char *dev;
    uint32_t a;                 /* OPEN flags | IOCTL request | I2C register | MMAP length */
    const uint8_t *in;          /* recorded argument bytes before the call */
    int in_len;
    const uint8_t *out;         /* recorded argument bytes after the call (the kernel's reply) */
    int out_len;
    int ret;
    uint32_t b;                 /* I2C_SLAVE address | MMAP offset (phys) */
    const char *name;
    const struct rec_mask *mask; /* input bytes that differ per run (garbage, user/kernel pointers) */
    int nmask;
};
struct rec_i2c { uint16_t reg; uint8_t val; };
extern const struct rec_call rec_run2[];
extern const int rec_run2_n;
extern const struct rec_i2c rec_i2c_run2[];
extern const int rec_i2c_run2_n;
#endif
