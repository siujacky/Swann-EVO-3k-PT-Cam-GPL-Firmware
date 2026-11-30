/* SPDX-License-Identifier: MIT */
/*
 * bayer_pack.h - Mode B high-FPS ISP-bypass packing:
 *   10-bit linear RAW Bayer -> perceptual/sqrt 10->8 companding + 2x2 de-interleave
 *   into four contiguous (W/2 x H/2) monochrome channel quadrants:
 *
 *       +-------------+-------------+
 *       |  Plane (0,0)|  Plane (0,1)|    each quadrant is smooth & spatially
 *       |   (e.g. R)  |  (e.g. Gr)  |    correlated, so hardware H.264 / MJPEG
 *       +-------------+-------------+    achieves 15x-35x compression with zero
 *       |  Plane (1,0)|  Plane (1,1)|    checkerboard artifacts!
 *       |  (e.g. Gb)  |   (e.g. B)  |
 *       +-------------+-------------+
 */
#ifndef RAW_BAYER_PACK_H
#define RAW_BAYER_PACK_H

#include <stdint.h>

/* Build the canonical 10-bit -> 8-bit piecewise-linear/sqrt companding LUT
 * (exact match with webapp/raw_isp/pc/bayer_codec.py!) */
void bayer_build_compand_lut(uint8_t lut10to8[1024], uint16_t lut8to10[256]);

/* Pack MIPI CSI-2 RAW10 (5 bytes per 4 pixels: [p0>>2, p1>>2, p2>>2, p3>>2, lsbs])
 * into 4-quadrant 8-bit companded Y plane (width W, height H, output stride dst_stride >= W).
 * W must be a multiple of 4, H must be even. */
void bayer_pack_raw10_mipi_4plane(
    const uint8_t *src, uint32_t src_stride,
    uint8_t *dst_y, uint32_t dst_stride,
    uint32_t width, uint32_t height,
    const uint8_t lut10to8[1024]);

/* Pack iPRO8500RV11AL VICAP offline RAW10 (12-bit LE packed: 3 bytes per 2 pixels,
 * 10-bit sample left-aligned in bits [11:2], stride >= width * 3 / 2) into 4-quadrant 8-bit Y plane. */
void bayer_pack_raw10_pack12le_4plane(
    const uint8_t *src, uint32_t src_stride,
    uint8_t *dst_y, uint32_t dst_stride,
    uint32_t width, uint32_t height,
    const uint8_t lut10to8[1024]);

/* Pack RAW8 (1 byte/pixel) into 4-quadrant 8-bit Y plane (NEON accelerated on ARMv7).
 * W must be a multiple of 16 (or even; scalar tail handled cleanly). */
void bayer_pack_raw8_4plane(
    const uint8_t *src, uint32_t src_stride,
    uint8_t *dst_y, uint32_t dst_stride,
    uint32_t width, uint32_t height);

/* Unpack 4-quadrant 8-bit Y plane back to 16-bit linear Bayer (for C self-test verification). */
void bayer_unpack_4plane_to_u16(
    const uint8_t *src_y, uint32_t src_stride,
    uint16_t *dst_bayer, uint32_t width, uint32_t height,
    const uint16_t lut8to10[256]);

#endif /* RAW_BAYER_PACK_H */
