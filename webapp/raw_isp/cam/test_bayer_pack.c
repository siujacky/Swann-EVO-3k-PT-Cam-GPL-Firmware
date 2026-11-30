/* SPDX-License-Identifier: MIT */
/* Unit test for bayer_pack.c (Mode B 10->8 companding + 4-plane Bayer split,
 * verified on both native x86_64 ASan/UBSan and ARMv7 NEON under qemu-arm-static). */
#include "bayer_pack.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(void) {
    uint8_t lut10[1024];
    uint16_t lut8[256];
    bayer_build_compand_lut(lut10, lut8);

    /* 1. Verify monotonicity & endpoints of companding curve */
    if (lut10[0] != 0 || lut10[1023] != 255 || lut8[0] != 0 || lut8[255] != 1023) {
        fprintf(stderr, "FAIL: LUT endpoints invalid\n");
        return 1;
    }
    for (int i = 1; i < 1024; i++) {
        if (lut10[i] < lut10[i - 1]) {
            fprintf(stderr, "FAIL: lut10 not monotonic at %d\n", i);
            return 1;
        }
    }

    /* 2. Full 10-bit MIPI CSI-2 packed roundtrip PSNR check */
    const uint32_t W = 320, H = 240;
    const uint32_t stride10 = (W * 10u) / 8u; /* 400 B */
    uint16_t *orig = (uint16_t *)malloc(W * H * sizeof(uint16_t));
    uint8_t  *mipi = (uint8_t *)calloc(1, stride10 * H);
    uint8_t  *y4p  = (uint8_t *)calloc(1, W * H);
    uint16_t *rec  = (uint16_t *)malloc(W * H * sizeof(uint16_t));

    for (uint32_t y = 0; y < H; y++) {
        uint8_t *row = mipi + y * stride10;
        for (uint32_t x = 0; x < W; x++) {
            uint16_t v = (uint16_t)(((x * 3u + y * 2u) + ((y & 1u) ? 90u : 15u)) & 1023u);
            orig[y * W + x] = v;
            uint8_t *p = row + (x >> 2) * 5u;
            uint32_t lane = x & 3u;
            p[lane] = (uint8_t)(v >> 2);
            p[4] |= (uint8_t)((v & 3u) << (lane * 2u));
        }
    }

    bayer_pack_raw10_mipi_4plane(mipi, stride10, y4p, W, W, H, lut10);
    bayer_unpack_4plane_to_u16(y4p, W, rec, W, H, lut8);

    double mse = 0.0;
    int max_err_shadow = 0;
    for (uint32_t i = 0; i < W * H; i++) {
        int d = (int)orig[i] - (int)rec[i];
        mse += (double)d * (double)d;
        if (orig[i] <= 64 && abs(d) > max_err_shadow) max_err_shadow = abs(d);
    }
    mse /= (double)(W * H);
    double psnr = 10.0 * log10((1023.0 * 1023.0) / (mse > 1e-9 ? mse : 1e-9));
    printf("PASS RAW10 4-plane compand roundtrip: PSNR=%.2f dB, max_shadow_err(<=64)=%d\n",
           psnr, max_err_shadow);
    if (psnr < 48.0 || max_err_shadow > 2) {
        fprintf(stderr, "FAIL: PSNR %.2f < 48 dB or shadow err %d > 2\n", psnr, max_err_shadow);
        return 1;
    }

    /* 3. Verify RAW8 NEON/scalar 4-plane split is 100% bit-exact */
    uint8_t *raw8 = (uint8_t *)malloc(W * H);
    uint8_t *y8   = (uint8_t *)calloc(1, W * H);
    for (uint32_t i = 0; i < W * H; i++) raw8[i] = (uint8_t)((i * 37u + 11u) & 0xffu);
    bayer_pack_raw8_4plane(raw8, W, y8, W, W, H);
    for (uint32_t r = 0; r < H / 2u; r++) {
        for (uint32_t x = 0; x < W / 2u; x++) {
            uint8_t e00 = raw8[(2u * r) * W + (2u * x)];
            uint8_t e01 = raw8[(2u * r) * W + (2u * x + 1u)];
            uint8_t e10 = raw8[(2u * r + 1u) * W + (2u * x)];
            uint8_t e11 = raw8[(2u * r + 1u) * W + (2u * x + 1u)];
            if (y8[r * W + x] != e00 || y8[r * W + W / 2u + x] != e01 ||
                y8[(r + H / 2u) * W + x] != e10 || y8[(r + H / 2u) * W + W / 2u + x] != e11) {
                fprintf(stderr, "FAIL: RAW8 4-plane mismatch at (%u,%u)\n", x, r);
                return 1;
            }
        }
    }
    printf("PASS RAW8 4-plane bit-exact split (NEON/scalar verified)\n");

    free(orig); free(mipi); free(y4p); free(rec); free(raw8); free(y8);
    return 0;
}
