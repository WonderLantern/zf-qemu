/* Firmware-free display geometry/format contract for the scanout pure
 * helpers; no QEMU or firmware required.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include <assert.h>
#include <stdint.h>
#include "../qemu/hw/arm/nikon-z63-scanout-format.h"

int main(void)
{
    /* Width/height and x/y pairs: low 16 bits + bits 16..29. */
    unsigned a, b;
    z63_disp_pair(0x02aa0400u, &a, &b);
    assert(a == 1024 && b == 682);
    z63_disp_pair(0xffffffffu, &a, &b);
    assert(a == 0xffff && b == 0x3fff);
    z63_disp_pair(0, &a, &b);
    assert(a == 0 && b == 0);

    /* ROI enable bits 0..9 and primary stride low 16 bits. */
    assert(z63_scanout_roi_enable(0x3ff) == 0x3ff);
    assert(z63_scanout_roi_enable(0x400) == 0);
    assert(z63_scanout_roi_enable(0xffffffffu) == 0x3ff);
    assert(z63_scanout_stride(0x12345678u) == 0x5678);
    assert(z63_scanout_stride(0xffff0000u) == 0);

    /* Only formats 0, 2 and 6 are established. */
    assert(z63_scanout_format_supported(0));
    assert(z63_scanout_format_supported(2));
    assert(z63_scanout_format_supported(6));
    for (unsigned fmt = 0; fmt < 16; fmt++) {
        if (fmt != 0 && fmt != 2 && fmt != 6) {
            assert(!z63_scanout_format_supported(fmt));
        }
    }

    /* Bus addresses with top bits 11 subtract 0x400000000; then the range
     * must stay inside the 1 GiB DRAM window [0xa00000000, 0xa40000000). */
    const uint64_t base = 0xa00000000ULL, size = 1024ULL * 1024 * 1024;
    assert(z63_scanout_bus_to_phys(0xa00000000ULL, 0x100, base, size) == 0xa00000000ULL);
    assert(z63_scanout_bus_to_phys(0xa3fffffffULL, 1, base, size) == 0xa3fffffffULL);
    assert(z63_scanout_bus_to_phys(0xa3fffffffULL, 2, base, size) == 0);
    assert(z63_scanout_bus_to_phys(0xa40000000ULL, 1, base, size) == 0);
    assert(z63_scanout_bus_to_phys(0x9fffffffeULL, 2, base, size) == 0);
    assert(z63_scanout_bus_to_phys(0xe00000000ULL, 0x100, base, size) == 0xa00000000ULL);
    assert(z63_scanout_bus_to_phys(0xe1e8fe400ULL, 0x1000, base, size) == 0xa1e8fe400ULL);
    assert(z63_scanout_bus_to_phys(0xe1ea53400ULL, 0x1000, base, size) == 0xa1ea53400ULL);
    assert(z63_scanout_bus_to_phys(0xc00000000ULL, 0x10, base, size) == 0);
    assert(z63_scanout_bus_to_phys(0xe40000000ULL, 0x10, base, size) == 0);
    assert(z63_scanout_bus_to_phys(0xa00000000ULL, 0x40000000ULL, base, size) == 0xa00000000ULL);
    assert(z63_scanout_bus_to_phys(0xa00000000ULL, 0x40000001ULL, base, size) == 0);
    assert(z63_scanout_bus_to_phys(0xa00000000ULL, UINT64_MAX, base, size) == 0);

    /* Format 0: R, G, B in bytes 0..2. */
    const uint8_t rgba[4] = { 0x12, 0x34, 0x56, 0x78 };
    assert(z63_fmt0_rgb(rgba) == 0x123456);

    /* Format 2: nibbles expand n * 0x11 into R/G/B. */
    assert(z63_fmt2_rgb(0x0000) == 0x000000);
    assert(z63_fmt2_rgb(0x0fff) == 0xffffff);
    assert(z63_fmt2_rgb(0x000f) == 0xff0000);
    assert(z63_fmt2_rgb(0x0f00) == 0x0000ff);
    assert(z63_fmt2_rgb(0x0123) == 0x332211);

    /* Format 6 matrix unpack: firmware rows 0x005a0040, 0x00d2ea40,
     * 0x00007140 -> [64, 0, 90], [64, -22, -46], [64, 113, 0]. */
    int m[9];
    z63_fmt6_matrix_row(0x005a0040u, &m[0]);
    z63_fmt6_matrix_row(0x00d2ea40u, &m[3]);
    z63_fmt6_matrix_row(0x00007140u, &m[6]);
    assert(m[0] == 64 && m[1] == 0 && m[2] == 90);
    assert(m[3] == 64 && m[4] == -22 && m[5] == -46);
    assert(m[6] == 64 && m[7] == 113 && m[8] == 0);

    /* Y0/Y1 share U,V; neutral U=V=128 reproduces Y as grey. */
    const uint8_t pair[4] = { 100, 200, 128, 128 };
    assert(z63_fmt6_blend(m, pair, 0, 255, 0) == 0x646464);
    assert(z63_fmt6_blend(m, pair, 1, 255, 0) == 0xc8c8c8);

    /* BT.601 matrix result for Y=100, U=150, V=200, opaque over black. */
    const uint8_t color[4] = { 100, 100, 150, 200 };
    assert(z63_fmt6_blend(m, color, 0, 255, 0) == 0xc9298b);

    /* Alpha blends over the existing pixel; a=0 keeps it, a=255 replaces. */
    assert(z63_fmt6_blend(m, pair, 0, 0, 0x112233) == 0x112233);
    assert(z63_fmt6_blend(m, pair, 0, 128, 0x112233) == 0x3b434c);

    /* Clamp low and high matrix results. */
    const int lo[9] = { -128, 0, 0, -128, 0, 0, -128, 0, 0 };
    const int hi[9] = { 127, 0, 0, 127, 0, 0, 127, 0, 0 };
    const uint8_t white_y[4] = { 255, 255, 128, 128 };
    assert(z63_fmt6_blend(lo, pair, 0, 255, 0) == 0x000000);
    assert(z63_fmt6_blend(hi, white_y, 0, 255, 0) == 0xffffff);
    return 0;
}
