/* SPDX-License-Identifier: GPL-2.0-or-later
 * Pure display geometry/format helpers for the Zf/Z63 scanout model.
 * Keep this header free of QEMU types so firmware-free C contracts can
 * include and exercise it directly.
 */
#ifndef HW_ARM_NIKON_Z63_SCANOUT_FORMAT_H
#define HW_ARM_NIKON_Z63_SCANOUT_FORMAT_H

#include <stdbool.h>
#include <stdint.h>

#define Z63_SCANOUT_FMT_RGBA   0
#define Z63_SCANOUT_FMT_ABGR4  2
#define Z63_SCANOUT_FMT_YUVA   6

/* The controller packs a width/height or x/y pair into one word: the first
 * in the low 16 bits, the second in bits 16..29. */
static inline void z63_disp_pair(uint32_t v, unsigned *a, unsigned *b)
{
    *a = v & 0xffff;
    *b = (v >> 16) & 0x3fff;
}

static inline unsigned z63_scanout_roi_enable(uint32_t v)
{
    return v & 0x3ff;
}

static inline unsigned z63_scanout_stride(uint32_t v)
{
    return v & 0xffff;
}

static inline bool z63_scanout_format_supported(unsigned fmt)
{
    return fmt == Z63_SCANOUT_FMT_RGBA || fmt == Z63_SCANOUT_FMT_ABGR4 ||
           fmt == Z63_SCANOUT_FMT_YUVA;
}

/* A plane address as the controller holds it, to a guest physical one;
 * 0 when it does not land in the given DRAM window.  The range check avoids
 * overflowing bus + len for absurd lengths. */
static inline uint64_t z63_scanout_bus_to_phys(uint64_t bus, uint64_t len,
                                               uint64_t dram_base,
                                               uint64_t dram_size)
{
    if (bus >> 34 == 3) {
        bus -= 0x400000000ULL;
    }
    if (bus < dram_base || bus - dram_base >= dram_size ||
        len > dram_size - (bus - dram_base)) {
        return 0;
    }
    return bus;
}

/* Format 0: bytes R, G, B, A (the selectors at +0x2210 are 03020100 for
 * this format in the Z 8 work). */
static inline uint32_t z63_fmt0_rgb(const uint8_t *p)
{
    return ((uint32_t)p[0] << 16) | ((uint32_t)p[1] << 8) | p[2];
}

/* Format 2: little-endian u16 0xABGR, four bits per channel expanded to
 * eight bits by replicating the nibble (n * 0x11). */
static inline uint32_t z63_fmt2_rgb(uint16_t v)
{
    return (((uint32_t)(v & 0xf) * 0x11) << 16) |
           (((uint32_t)((v >> 4) & 0xf) * 0x11) << 8) |
           ((uint32_t)((v >> 8) & 0xf) * 0x11);
}

/* Format 6: each matrix row is three signed bytes in Q6, one row a word. */
static inline void z63_fmt6_matrix_row(uint32_t word, int m[3])
{
    for (unsigned c = 0; c < 3; c++) {
        m[c] = (int8_t)(word >> (c * 8));
    }
}

static inline uint32_t z63_fmt6_blend(const int m[9], const uint8_t pair[4],
                                     unsigned parity, unsigned alpha,
                                     uint32_t below)
{
    int in[3] = { pair[parity], pair[2] - 128, pair[3] - 128 };
    uint32_t px = 0;

    for (unsigned r = 0; r < 3; r++) {
        int v = (m[r * 3] * in[0] + m[r * 3 + 1] * in[1] +
                 m[r * 3 + 2] * in[2] + 32) >> 6;
        unsigned b = (below >> (16 - 8 * r)) & 0xff;
        unsigned blended;

        if (v < 0) {
            v = 0;
        } else if (v > 255) {
            v = 255;
        }
        blended = (unsigned)(v * alpha + b * (255 - alpha) + 127) / 255;
        px |= (uint32_t)blended << (16 - 8 * r);
    }
    return px;
}
#endif
