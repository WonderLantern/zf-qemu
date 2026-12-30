/*
 * Nikon Zf/Z6III SDIO WiFi card (Broadcom BCM43455) model.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * This is the card on the WLSD sdhci bus. It is a partial model: enough of
 * the SDIO card, the Function 1 register window and the Broadcom backplane
 * to let Linux's sdio core enumerate the card and brcmfmac load the real
 * firmware image into the ARM CR4 TCM RAM. It does not execute the
 * downloaded firmware, does not implement the SDPCM Function 2 data path
 * (F2 writes are discarded and F2 reads return zero), and never raises a
 * card interrupt. brcmfmac therefore gets through chip attach and firmware
 * download but does not complete its bus preinit iovar exchange.
 *
 * The register layout and behaviour were derived from the Linux 4.14
 * sdhci-nikon and brcmfmac sources shipped for this camera; the comments
 * below name the register or driver step each piece serves.
 */

#ifndef HW_SD_NIKON_SDIO_WIFI_IMPL_H
#define HW_SD_NIKON_SDIO_WIFI_IMPL_H

#include "hw/sd/nikon-sdio-wifi.h"

#define NSW_FN0_SIZE            0x4000u
#define NSW_MISC_BASE           0x10000u
#define NSW_MISC_LIMIT          0x1001Fu
#define NSW_RAM_BASE            0x198000u
#define NSW_RAM_SIZE            0xC0000u
#define NSW_XFER_MAX            0x40000u
#define NSW_CC_BASE             0x18000000u
#define NSW_SDIO_BASE           0x18002000u
#define NSW_CR4_BASE            0x18003000u
#define NSW_D11_BASE            0x18004000u
#define NSW_EROM_BASE           0x18005000u
#define NSW_WRAP_FIRST          0x1800A000u
#define NSW_WRAP_STRIDE         0x1000u
#define NSW_WRAP_COUNT          4u

#define NSW_CC_SIZE             0x700u
#define NSW_SDIO_REGS_SIZE      0x200u
#define NSW_CR4_SIZE            0x100u
#define NSW_D11_SIZE            0x100u

typedef struct NikonSdioWifiState {
    SDState sd;

    uint8_t fn0[NSW_FN0_SIZE];
    uint8_t misc[0x20];
    uint8_t ram[NSW_RAM_SIZE];
    uint8_t xfer_buf[NSW_XFER_MAX];

    uint32_t cc[NSW_CC_SIZE / 4];
    uint32_t sdio_regs[NSW_SDIO_REGS_SIZE / 4];
    uint32_t cr4[NSW_CR4_SIZE / 4];
    uint32_t d11[NSW_D11_SIZE / 4];
    uint32_t wrap_ioctl[NSW_WRAP_COUNT];
    uint32_t wrap_reset[NSW_WRAP_COUNT];
    uint8_t boot_rstvec[4];

    bool xfer_active;
    bool xfer_write;
    bool xfer_incr;
    uint8_t xfer_fn;
    uint32_t xfer_addr;
    uint32_t xfer_len;
    uint32_t xfer_pos;

    /* Observability counters for the guest verification log. */
    uint64_t stat_cmd52_rd;
    uint64_t stat_cmd52_wr;
    uint64_t stat_cmd53_rd;
    uint64_t stat_cmd53_wr;
    uint64_t stat_rd_bytes;
    uint64_t stat_wr_bytes;
    uint64_t stat_f2_rd;
    uint64_t stat_f2_wr;
    uint64_t stat_misc_rd;
    uint64_t stat_misc_wr;
    uint64_t stat_bp_rd;
    uint64_t stat_bp_wr;
    uint64_t stat_ram_wr_bytes;
    uint32_t stat_ram_min;
    uint32_t stat_ram_max;
    uint64_t stat_boot_wr;
    uint32_t stat_boot_val;
    uint64_t stat_cc_wr;
    uint64_t stat_cr4_wr;
    uint32_t stat_cr4_last_off;
    uint32_t stat_cr4_last_val;
    uint64_t stat_wrap_wr;
    uint64_t stat_wrap_reset_wr;
    uint32_t stat_wrap_reset_idx;
    uint32_t stat_wrap_reset_val;
    uint32_t stat_wrap_ioctl_idx;
    uint32_t stat_wrap_ioctl_val;
    uint32_t stat_wrap_ioctl_mask;
    uint32_t stat_wrap_reset_mask;
    uint32_t stat_wrap_ioctl_last[NSW_WRAP_COUNT];
    uint32_t stat_wrap_reset_last[NSW_WRAP_COUNT];
    uint32_t stat_cc_last_off;
    uint32_t stat_cc_last_val;
    uint32_t stat_window_last;
} NikonSdioWifiState;

/* Common CIS: version, Broadcom/manufacturer id, function 0 block size and
 * max transfer speed (50 MHz), end marker. */
static const uint8_t nsw_common_cis[] = {
    0x15, 0x03, 0x01, 0x00, 0x00,
    0x20, 0x04, 0xd0, 0x02, 0xbf, 0xa9,
    0x22, 0x04, 0x00, 0x00, 0x02, 0x52,
    0xff,
};

/* Per-function CIS: version, function extension with 512 byte max block
 * size and a 50 ms enable timeout, end marker. */
static const uint8_t nsw_func_cis[50] = {
    [0] = 0x15, [1] = 0x03, [2] = 0x01, [3] = 0x00, [4] = 0x00,
    [5] = 0x22, [6] = 0x2a,
    [7] = 0x01,
    [7 + 12] = 0x00, [7 + 13] = 0x02,
    [7 + 28] = 0x05, [7 + 29] = 0x00,
    [49] = 0xff,
};

/* DMP EROM descriptors: ChipCommon, SDIO device, ARM CR4, 802.11, EOT.
 * Every core carries a register slave window and a wrapper window. */
static const uint32_t nsw_erom[] = {
    0x4BF80001u, 0x2A080001u, 0x18000005u, 0x1800A085u,
    0x4BF82901u, 0x0C080001u, 0x18002005u, 0x1800B085u,
    0x4BF83E01u, 0x0A080001u, 0x18003005u, 0x1800C085u,
    0x4BF81201u, 0x32080001u, 0x18004005u, 0x1800D085u,
    0x0000000Fu,
};

static inline NikonSdioWifiState *nsw_from_sd(SDState *sd)
{
    return container_of(sd, NikonSdioWifiState, sd);
}

static void nsw_set_fn0_defaults(NikonSdioWifiState *s)
{
    memset(s->fn0, 0, sizeof(s->fn0));

    s->fn0[0x00] = 0x32;          /* SDIO 2.00, CCCR/FBR 1.20 */
    s->fn0[0x07] = 0x00;          /* bus interface, 1-bit initially */
    s->fn0[0x09] = 0x00;          /* common CIS pointer = 0x001000 */
    s->fn0[0x0a] = 0x10;
    s->fn0[0x0b] = 0x00;
    s->fn0[0x12] = 0x00;          /* power control */
    s->fn0[0x13] = 0x01;          /* speed: SHS */
    s->fn0[0xf1] = 0x00;          /* Broadcom card control */

    s->fn0[0x100] = 0x00;         /* F1 standard interface */
    s->fn0[0x109] = 0x00;         /* F1 CIS pointer = 0x001100 */
    s->fn0[0x10a] = 0x11;
    s->fn0[0x10b] = 0x00;
    s->fn0[0x110] = 0x40;         /* F1 block size = 64 */
    s->fn0[0x111] = 0x00;

    s->fn0[0x200] = 0x00;         /* F2 standard interface */
    s->fn0[0x209] = 0x00;         /* F2 CIS pointer = 0x001200 */
    s->fn0[0x20a] = 0x12;
    s->fn0[0x20b] = 0x00;
    s->fn0[0x210] = 0x00;         /* F2 block size = 512 */
    s->fn0[0x211] = 0x02;

    memcpy(s->fn0 + 0x1000, nsw_common_cis, sizeof(nsw_common_cis));
    memcpy(s->fn0 + 0x1100, nsw_func_cis, sizeof(nsw_func_cis));
    memcpy(s->fn0 + 0x1200, nsw_func_cis, sizeof(nsw_func_cis));
}

static void nsw_reset_state(NikonSdioWifiState *s)
{
    unsigned i;

    nsw_set_fn0_defaults(s);
    memset(s->misc, 0, sizeof(s->misc));
    memset(s->ram, 0, sizeof(s->ram));
    memset(s->cc, 0, sizeof(s->cc));
    memset(s->sdio_regs, 0, sizeof(s->sdio_regs));
    memset(s->cr4, 0, sizeof(s->cr4));
    memset(s->d11, 0, sizeof(s->d11));
    for (i = 0; i < NSW_WRAP_COUNT; i++) {
        s->wrap_ioctl[i] = 0x1;   /* CLK on, not in reset */
        s->wrap_reset[i] = 0x0;
    }
    memset(s->boot_rstvec, 0, sizeof(s->boot_rstvec));

    /* ChipCommon: BCM4345 rev 6, AI backplane, PMU capability. */
    s->cc[0x00 / 4] = 0x10064345u;
    s->cc[0x04 / 4] = 0x10000000u;   /* CC_CAP_PMU */
    s->cc[0xac / 4] = 0x0;
    s->cc[0xfc / 4] = NSW_EROM_BASE;
    s->cc[0x600 / 4] = 0x0;          /* pmucontrol */
    s->cc[0x604 / 4] = 0x10;         /* pmurev 16, no save/restore */
    s->cc[0x64c / 4] = 0x0;
    s->cc[0x670 / 4] = 0x0;

    s->xfer_active = false;
    s->xfer_write = false;
    s->xfer_incr = false;
    s->xfer_fn = 0;
    s->xfer_addr = 0;
    s->xfer_len = 0;
    s->xfer_pos = 0;

    s->stat_cmd52_rd = 0;
    s->stat_cmd52_wr = 0;
    s->stat_cmd53_rd = 0;
    s->stat_cmd53_wr = 0;
    s->stat_rd_bytes = 0;
    s->stat_wr_bytes = 0;
    s->stat_f2_rd = 0;
    s->stat_f2_wr = 0;
    s->stat_misc_rd = 0;
    s->stat_misc_wr = 0;
    s->stat_bp_rd = 0;
    s->stat_bp_wr = 0;
    s->stat_ram_wr_bytes = 0;
    s->stat_ram_min = 0;
    s->stat_ram_max = 0;
    s->stat_boot_wr = 0;
    s->stat_boot_val = 0;
    s->stat_cc_wr = 0;
    s->stat_cr4_wr = 0;
    s->stat_cr4_last_off = 0;
    s->stat_cr4_last_val = 0;
    s->stat_wrap_wr = 0;
    s->stat_wrap_reset_wr = 0;
    s->stat_wrap_reset_idx = 0;
    s->stat_wrap_reset_val = 0;
    s->stat_wrap_ioctl_idx = 0;
    s->stat_wrap_ioctl_val = 0;
    s->stat_wrap_ioctl_mask = 0;
    s->stat_wrap_reset_mask = 0;
    for (i = 0; i < NSW_WRAP_COUNT; i++) {
        s->stat_wrap_ioctl_last[i] = 0;
        s->stat_wrap_reset_last[i] = 0;
    }
    s->stat_cc_last_off = 0;
    s->stat_cc_last_val = 0;
    s->stat_window_last = 0;
}

static uint8_t nsw_misc_read8(const NikonSdioWifiState *s, uint32_t off)
{
    uint8_t req;
    uint8_t val;

    switch (off) {
    case 0x0e: /* CHIPCLKCSR */
        req = s->misc[0x0e] & 0x3f;
        val = req;
        if (req & (0x10 | 0x02)) {
            val |= 0xc0;        /* ALP_AVAIL and HT_AVAIL */
        } else if (req & (0x08 | 0x01)) {
            val |= 0x40;        /* ALP_AVAIL only */
        }
        return val;
    case 0x1f: /* SLEEPCSR */
        val = s->misc[0x1f] & 0x03;
        if (val & 0x01) {
            val |= 0x02;        /* DEVON follows KSO */
        }
        return val;
    default:
        return s->misc[off];
    }
}

static void nsw_misc_write8(NikonSdioWifiState *s, uint32_t off, uint8_t val)
{
    if (off == 0x0e) {
        s->misc[off] = val & 0x3f;
    } else if (off == 0x1f) {
        s->misc[off] = val & 0x03;
    } else {
        s->misc[off] = val;
    }
}

static uint32_t nsw_window(const NikonSdioWifiState *s)
{
    return (((uint32_t)(s->misc[0x0a] & 0x80)) << 8) |
           ((uint32_t)s->misc[0x0b] << 16) |
           ((uint32_t)s->misc[0x0c] << 24);
}

static uint32_t nsw_bp_read32(const NikonSdioWifiState *s, uint32_t addr)
{
    uint32_t off;
    uint32_t delta;
    uint32_t idx;

    if (addr < 4) {
        return (uint32_t)s->boot_rstvec[0] |
               ((uint32_t)s->boot_rstvec[1] << 8) |
               ((uint32_t)s->boot_rstvec[2] << 16) |
               ((uint32_t)s->boot_rstvec[3] << 24);
    }
    if (addr >= NSW_RAM_BASE && addr - NSW_RAM_BASE <= NSW_RAM_SIZE - 4) {
        off = addr - NSW_RAM_BASE;
        return (uint32_t)s->ram[off] |
               ((uint32_t)s->ram[off + 1] << 8) |
               ((uint32_t)s->ram[off + 2] << 16) |
               ((uint32_t)s->ram[off + 3] << 24);
    }
    if (addr >= NSW_CC_BASE && addr - NSW_CC_BASE <= NSW_CC_SIZE - 4) {
        return s->cc[(addr - NSW_CC_BASE) >> 2];
    }
    if (addr >= NSW_SDIO_BASE &&
        addr - NSW_SDIO_BASE <= NSW_SDIO_REGS_SIZE - 4) {
        return s->sdio_regs[(addr - NSW_SDIO_BASE) >> 2];
    }
    if (addr >= NSW_CR4_BASE && addr - NSW_CR4_BASE <= NSW_CR4_SIZE - 4) {
        off = addr - NSW_CR4_BASE;
        if (off == 0x04) {
            return 0x00000003u;  /* 3 x 256 KiB banks */
        }
        if (off == 0x44) {
            return 0x0000001fu;  /* 32 x 8 KiB per bank */
        }
        return s->cr4[off >> 2];
    }
    if (addr >= NSW_D11_BASE && addr - NSW_D11_BASE <= NSW_D11_SIZE - 4) {
        return s->d11[(addr - NSW_D11_BASE) >> 2];
    }
    if (addr >= NSW_EROM_BASE &&
        addr - NSW_EROM_BASE <= sizeof(nsw_erom) - 4) {
        return nsw_erom[(addr - NSW_EROM_BASE) >> 2];
    }
    if (addr >= NSW_WRAP_FIRST &&
        addr - NSW_WRAP_FIRST < NSW_WRAP_COUNT * NSW_WRAP_STRIDE) {
        delta = addr - NSW_WRAP_FIRST;
        idx = delta / NSW_WRAP_STRIDE;
        off = delta % NSW_WRAP_STRIDE;
        if (off == 0x408) {
            return s->wrap_ioctl[idx];
        }
        if (off == 0x800) {
            return s->wrap_reset[idx];
        }
        return 0;
    }
    return 0;
}

static void nsw_bp_write32(NikonSdioWifiState *s, uint32_t addr, uint32_t val)
{
    uint32_t off;
    uint32_t delta;
    uint32_t idx;

    if (addr < 4) {
        unsigned i;
        for (i = 0; i < 4; i++) {
            if (addr + i < 4) {
                s->boot_rstvec[addr + i] = (uint8_t)(val >> (i * 8));
            }
        }
        s->stat_boot_wr++;
        s->stat_boot_val = (uint32_t)s->boot_rstvec[0] |
                           ((uint32_t)s->boot_rstvec[1] << 8) |
                           ((uint32_t)s->boot_rstvec[2] << 16) |
                           ((uint32_t)s->boot_rstvec[3] << 24);
        return;
    }
    if (addr >= NSW_RAM_BASE && addr - NSW_RAM_BASE <= NSW_RAM_SIZE - 4) {
        off = addr - NSW_RAM_BASE;
        s->ram[off] = (uint8_t)val;
        s->ram[off + 1] = (uint8_t)(val >> 8);
        s->ram[off + 2] = (uint8_t)(val >> 16);
        s->ram[off + 3] = (uint8_t)(val >> 24);
        if (s->stat_ram_wr_bytes == 0 || off < s->stat_ram_min) {
            s->stat_ram_min = off;
        }
        if (off + 4 > s->stat_ram_max) {
            s->stat_ram_max = off + 4;
        }
        s->stat_ram_wr_bytes += 4;
        return;
    }
    if (addr >= NSW_CC_BASE && addr - NSW_CC_BASE <= NSW_CC_SIZE - 4) {
        off = addr - NSW_CC_BASE;
        switch (off) {
        case 0x00: /* chipid */
        case 0x04: /* capabilities */
        case 0xac: /* capabilities_ext */
        case 0xfc: /* eromptr */
        case 0x604: /* pmucapabilities */
            return;
        default:
            s->stat_cc_wr++;
            s->stat_cc_last_off = off;
            s->stat_cc_last_val = val;
            s->cc[off >> 2] = val;
            return;
        }
    }
    if (addr >= NSW_SDIO_BASE &&
        addr - NSW_SDIO_BASE <= NSW_SDIO_REGS_SIZE - 4) {
        off = addr - NSW_SDIO_BASE;
        if (off == 0x20) {
            s->sdio_regs[off >> 2] &= ~val;  /* intstatus is W1C */
        } else {
            s->sdio_regs[off >> 2] = val;
        }
        return;
    }
    if (addr >= NSW_CR4_BASE && addr - NSW_CR4_BASE <= NSW_CR4_SIZE - 4) {
        off = addr - NSW_CR4_BASE;
        if (off == 0x04 || off == 0x44) {
            return;
        }
        s->stat_cr4_wr++;
        s->stat_cr4_last_off = off;
        s->stat_cr4_last_val = val;
        s->cr4[off >> 2] = val;
        return;
    }
    if (addr >= NSW_D11_BASE && addr - NSW_D11_BASE <= NSW_D11_SIZE - 4) {
        s->d11[(addr - NSW_D11_BASE) >> 2] = val;
        return;
    }
    if (addr >= NSW_WRAP_FIRST &&
        addr - NSW_WRAP_FIRST < NSW_WRAP_COUNT * NSW_WRAP_STRIDE) {
        delta = addr - NSW_WRAP_FIRST;
        idx = delta / NSW_WRAP_STRIDE;
        off = delta % NSW_WRAP_STRIDE;
        if (off == 0x408) {
            s->stat_wrap_wr++;
            s->stat_wrap_ioctl_idx = idx;
            s->stat_wrap_ioctl_val = val;
            s->stat_wrap_ioctl_mask |= 1u << idx;
            s->stat_wrap_ioctl_last[idx] = val;
            s->wrap_ioctl[idx] = val;
        } else if (off == 0x800) {
            s->stat_wrap_wr++;
            s->stat_wrap_reset_wr++;
            s->stat_wrap_reset_idx = idx;
            s->stat_wrap_reset_val = val;
            s->stat_wrap_reset_mask |= 1u << idx;
            s->stat_wrap_reset_last[idx] = val;
            s->wrap_reset[idx] = val;
        }
        return;
    }
}

static uint8_t nsw_bp_read8(const NikonSdioWifiState *s, uint32_t addr)
{
    uint32_t word;

    if (addr < 4) {
        return s->boot_rstvec[addr];
    }
    if (addr >= NSW_RAM_BASE && addr - NSW_RAM_BASE < NSW_RAM_SIZE) {
        return s->ram[addr - NSW_RAM_BASE];
    }
    word = nsw_bp_read32(s, addr & ~3u);
    return (uint8_t)(word >> ((addr & 3u) * 8));
}

static void nsw_bp_write8(NikonSdioWifiState *s, uint32_t addr, uint8_t val)
{
    uint32_t word;
    uint32_t shift;
    uint32_t off;

    if (addr < 4) {
        s->boot_rstvec[addr] = val;
        s->stat_boot_wr++;
        s->stat_boot_val = (uint32_t)s->boot_rstvec[0] |
                           ((uint32_t)s->boot_rstvec[1] << 8) |
                           ((uint32_t)s->boot_rstvec[2] << 16) |
                           ((uint32_t)s->boot_rstvec[3] << 24);
        return;
    }
    if (addr >= NSW_RAM_BASE && addr - NSW_RAM_BASE < NSW_RAM_SIZE) {
        off = addr - NSW_RAM_BASE;
        s->ram[off] = val;
        if (s->stat_ram_wr_bytes == 0 || off < s->stat_ram_min) {
            s->stat_ram_min = off;
        }
        if (off + 1 > s->stat_ram_max) {
            s->stat_ram_max = off + 1;
        }
        s->stat_ram_wr_bytes++;
        return;
    }
    shift = (addr & 3u) * 8;
    word = nsw_bp_read32(s, addr & ~3u);
    word = (word & ~(0xffu << shift)) | ((uint32_t)val << shift);
    nsw_bp_write32(s, addr & ~3u, word);
}

static uint8_t nsw_fn0_read8(const NikonSdioWifiState *s, uint32_t addr)
{
    if (addr >= sizeof(s->fn0)) {
        return 0;
    }
    switch (addr) {
    case 0x03: /* IORx */
        return s->fn0[0x02] & 0x06;
    case 0x08: /* CAPS: SMB and 4BLS */
        return 0x82;
    default:
        return s->fn0[addr];
    }
}

static void nsw_fn0_write8(NikonSdioWifiState *s, uint32_t addr, uint8_t val)
{
    if (addr >= sizeof(s->fn0)) {
        return;
    }
    switch (addr) {
    case 0x00: /* CCCR version */
    case 0x01: /* SD version */
    case 0x03: /* IORx */
    case 0x05: /* INTx */
    case 0x08: /* CAPS */
    case 0x09: /* common CIS pointer */
    case 0x0a:
    case 0x0b:
        return;
    case 0x02: /* IOEx */
        s->fn0[0x02] = val & 0x06;
        return;
    case 0x06: /* ABORT */
        if (val & 0x08) {
            s->fn0[0x02] = 0;
            s->fn0[0x04] = 0;
            s->fn0[0x05] = 0;
        }
        return;
    default:
        break;
    }
    if (addr >= 0x1000) {
        return;               /* CIS is read-only */
    }
    s->fn0[addr] = val;
}

static uint8_t nsw_fn1_read8(NikonSdioWifiState *s, uint32_t addr)
{
    if (addr >= NSW_MISC_BASE) {
        if (addr <= NSW_MISC_LIMIT) {
            s->stat_misc_rd++;
            return nsw_misc_read8(s, addr - NSW_MISC_BASE);
        }
        return 0;
    }
    s->stat_bp_rd++;
    s->stat_window_last = nsw_window(s);
    return nsw_bp_read8(s, nsw_window(s) + (addr & 0x7fffu));
}

static void nsw_fn1_write8(NikonSdioWifiState *s, uint32_t addr, uint8_t val)
{
    if (addr >= NSW_MISC_BASE) {
        if (addr <= NSW_MISC_LIMIT) {
            s->stat_misc_wr++;
            nsw_misc_write8(s, addr - NSW_MISC_BASE, val);
        }
        return;
    }
    s->stat_bp_wr++;
    s->stat_window_last = nsw_window(s);
    nsw_bp_write8(s, nsw_window(s) + (addr & 0x7fffu), val);
}

static uint8_t nsw_xfer_read8(NikonSdioWifiState *s, uint32_t addr)
{
    switch (s->xfer_fn) {
    case 0:
        return nsw_fn0_read8(s, addr);
    case 1:
        return nsw_fn1_read8(s, addr);
    default:
        return 0;
    }
}

static void nsw_xfer_write8(NikonSdioWifiState *s, uint32_t addr, uint8_t val)
{
    switch (s->xfer_fn) {
    case 0:
        nsw_fn0_write8(s, addr, val);
        break;
    case 1:
        nsw_fn1_write8(s, addr, val);
        break;
    default:
        break;                /* F2 SDPCM path is not modelled */
    }
}

static void nsw_apply_write(NikonSdioWifiState *s)
{
    uint32_t i;

    for (i = 0; i < s->xfer_len; i++) {
        uint32_t addr = (s->xfer_addr + (s->xfer_incr ? i : 0)) & 0x1ffffu;
        nsw_xfer_write8(s, addr, s->xfer_buf[i]);
    }
}

static void nsw_put_be32(uint8_t *resp, uint32_t val)
{
    resp[0] = (uint8_t)(val >> 24);
    resp[1] = (uint8_t)(val >> 16);
    resp[2] = (uint8_t)(val >> 8);
    resp[3] = (uint8_t)val;
}

static void nsw_r5(uint8_t *resp, uint8_t flags, uint8_t data)
{
    nsw_put_be32(resp, ((uint32_t)flags << 8) | data);
}

static size_t nsw_cmd52(NikonSdioWifiState *s, uint32_t arg, uint8_t *resp)
{
    bool write = (arg >> 31) & 1;
    uint8_t fn = (arg >> 28) & 0x7;
    uint32_t addr = (arg >> 9) & 0x1ffff;
    uint8_t data = arg & 0xff;
    uint8_t out = 0;

    if (fn > 2) {
        nsw_r5(resp, 0x02, 0);       /* R5_FUNCTION_NUMBER */
        return 4;
    }
    if (fn != 0 && !(s->fn0[0x02] & (1u << fn))) {
        nsw_r5(resp, 0x08, 0);       /* R5_ERROR: function disabled */
        return 4;
    }
    if (write) {
        s->stat_cmd52_wr++;
        s->stat_wr_bytes++;
        if (fn == 2) {
            s->stat_f2_wr++;
        } else if (fn == 0) {
            nsw_fn0_write8(s, addr, data);
        } else if (fn == 1) {
            nsw_fn1_write8(s, addr, data);
        }
        nsw_r5(resp, 0, data);
    } else {
        s->stat_cmd52_rd++;
        s->stat_rd_bytes++;
        if (fn == 2) {
            s->stat_f2_rd++;
        } else if (fn == 0) {
            out = nsw_fn0_read8(s, addr);
        } else if (fn == 1) {
            out = nsw_fn1_read8(s, addr);
        }
        nsw_r5(resp, 0, out);
    }
    return 4;
}

static size_t nsw_cmd53(NikonSdioWifiState *s, uint32_t arg, uint8_t *resp)
{
    bool write = (arg >> 31) & 1;
    uint8_t fn = (arg >> 28) & 0x7;
    bool block = (arg >> 27) & 1;
    bool incr = (arg >> 26) & 1;
    uint32_t addr = (arg >> 9) & 0x1ffff;
    uint32_t count = arg & 0x1ff;
    uint32_t total;
    uint32_t i;

    if (fn > 2) {
        nsw_r5(resp, 0x02, 0);
        return 4;
    }
    if (fn != 0 && !(s->fn0[0x02] & (1u << fn))) {
        nsw_r5(resp, 0x08, 0);
        return 4;
    }
    if (block) {
        uint32_t blksz = 512;
        if (fn == 1) {
            blksz = s->fn0[0x110] | ((uint32_t)s->fn0[0x111] << 8);
        } else if (fn == 2) {
            blksz = s->fn0[0x210] | ((uint32_t)s->fn0[0x211] << 8);
        }
        if (blksz == 0) {
            blksz = 512;
        }
        total = (count ? count : 512u) * blksz;
    } else {
        total = count ? count : 512u;
    }
    if (total > sizeof(s->xfer_buf)) {
        nsw_r5(resp, 0x08, 0);
        return 4;
    }

    s->xfer_active = true;
    s->xfer_write = write;
    s->xfer_incr = incr;
    s->xfer_fn = fn;
    s->xfer_addr = addr;
    s->xfer_len = total;
    s->xfer_pos = 0;

    if (write) {
        s->stat_cmd53_wr++;
        s->stat_wr_bytes += total;
        if (fn == 2) {
            s->stat_f2_wr++;
        }
    } else {
        s->stat_cmd53_rd++;
        s->stat_rd_bytes += total;
        if (fn == 2) {
            s->stat_f2_rd++;
        }
    }

    if (!write) {
        for (i = 0; i < total; i++) {
            uint32_t a = (addr + (incr ? i : 0)) & 0x1ffffu;
            s->xfer_buf[i] = nsw_xfer_read8(s, a);
        }
    }
    nsw_r5(resp, 0, 0);
    return 4;
}

static size_t nsw_do_command(SDState *sd, SDRequest *req,
                             uint8_t *resp, size_t respsz)
{
    NikonSdioWifiState *s = nsw_from_sd(sd);

    if (respsz < 4) {
        return 0;
    }
    s->xfer_active = false;

    switch (req->cmd) {
    case 0: /* GO_IDLE_STATE: clear function enables */
        s->fn0[0x02] = 0;
        s->fn0[0x04] = 0;
        s->fn0[0x05] = 0;
        return 0;
    case 3: /* SEND_RELATIVE_ADDR: R6, RCA 1 */
        nsw_put_be32(resp, 0x00010500u);
        return 4;
    case 5: /* SDIO_SEND_OP_COND: R4, 2 functions, 3.3 V, no 1.8 V */
        nsw_put_be32(resp, 0xa0ff8000u);
        return 4;
    case 7: /* SELECT_CARD: R1b card status */
    case 13: /* SEND_STATUS: R1 card status */
    case 12: /* STOP_TRANSMISSION: R1b */
        nsw_put_be32(resp, 0x00000900u);
        return 4;
    case 8: /* SD_SEND_IF_COND: an SDIO-only card does not answer */
        return 0;
    case 52:
        return nsw_cmd52(s, req->arg, resp);
    case 53:
        return nsw_cmd53(s, req->arg, resp);
    default:
        return 0;
    }
}

static void nsw_write_byte(SDState *sd, uint8_t value)
{
    NikonSdioWifiState *s = nsw_from_sd(sd);

    if (!s->xfer_active || !s->xfer_write) {
        return;
    }
    if (s->xfer_pos >= s->xfer_len) {
        return;
    }
    s->xfer_buf[s->xfer_pos++] = value;
    if (s->xfer_pos == s->xfer_len) {
        nsw_apply_write(s);
        s->xfer_active = false;
    }
}

static uint8_t nsw_read_byte(SDState *sd)
{
    NikonSdioWifiState *s = nsw_from_sd(sd);

    if (!s->xfer_active || s->xfer_write || s->xfer_pos >= s->xfer_len) {
        return 0;
    }
    return s->xfer_buf[s->xfer_pos++];
}

static bool nsw_receive_ready(SDState *sd)
{
    NikonSdioWifiState *s = nsw_from_sd(sd);

    return s->xfer_active && s->xfer_write;
}

static bool nsw_data_ready(SDState *sd)
{
    NikonSdioWifiState *s = nsw_from_sd(sd);

    return s->xfer_active && !s->xfer_write;
}

static void nsw_set_voltage(SDState *sd, uint16_t millivolts)
{
    (void)sd;
    (void)millivolts;
}

static uint8_t nsw_get_dat_lines(SDState *sd)
{
    (void)sd;
    return 0x0f;
}

static bool nsw_get_cmd_line(SDState *sd)
{
    (void)sd;
    return true;
}

static bool nsw_get_inserted(SDState *sd)
{
    (void)sd;
    return true;
}

static bool nsw_get_readonly(SDState *sd)
{
    (void)sd;
    return false;
}

static void nsw_reset(DeviceState *dev)
{
    SDState *sd = SDMMC_COMMON(dev);

    nsw_reset_state(nsw_from_sd(sd));
}

static void nsw_realize(DeviceState *dev, Error **errp)
{
    SDState *sd = SDMMC_COMMON(dev);

    sd->spec_version = SD_PHY_SPECv3_01_VERS;
    nsw_reset_state(nsw_from_sd(sd));
    sd_realize(dev, errp);
}

static char *nsw_stats_get(Object *obj, Error **errp)
{
    NikonSdioWifiState *s = nsw_from_sd(SDMMC_COMMON(obj));

    return g_strdup_printf(
        "{\"cmd52_rd\":%" PRIu64 ",\"cmd52_wr\":%" PRIu64
        ",\"cmd53_rd\":%" PRIu64 ",\"cmd53_wr\":%" PRIu64
        ",\"rd_bytes\":%" PRIu64 ",\"wr_bytes\":%" PRIu64
        ",\"f2_rd\":%" PRIu64 ",\"f2_wr\":%" PRIu64
        ",\"misc_rd\":%" PRIu64 ",\"misc_wr\":%" PRIu64
        ",\"bp_rd\":%" PRIu64 ",\"bp_wr\":%" PRIu64
        ",\"ram_wr_bytes\":%" PRIu64
        ",\"ram_wr_first\":%" PRIu32 ",\"ram_wr_last\":%" PRIu32
        ",\"boot_wr\":%" PRIu64 ",\"boot_val\":%" PRIu32
        ",\"cc_wr\":%" PRIu64
        ",\"cr4_wr\":%" PRIu64 ",\"cr4_last_off\":%" PRIu32
        ",\"cr4_last_val\":%" PRIu32
        ",\"wrap_wr\":%" PRIu64 ",\"wrap_reset_wr\":%" PRIu64
        ",\"wrap_reset_idx\":%" PRIu32 ",\"wrap_reset_val\":%" PRIu32
        ",\"wrap_ioctl_idx\":%" PRIu32 ",\"wrap_ioctl_val\":%" PRIu32
        ",\"wrap_ioctl_mask\":%" PRIu32
        ",\"wrap_reset_mask\":%" PRIu32
        ",\"wrap_ioctl_last\":[%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 "]"
        ",\"wrap_reset_last\":[%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 "]"
        ",\"cc_last_off\":%" PRIu32 ",\"cc_last_val\":%" PRIu32
        ",\"window_last\":%" PRIu32 "}",
        s->stat_cmd52_rd, s->stat_cmd52_wr,
        s->stat_cmd53_rd, s->stat_cmd53_wr,
        s->stat_rd_bytes, s->stat_wr_bytes,
        s->stat_f2_rd, s->stat_f2_wr,
        s->stat_misc_rd, s->stat_misc_wr,
        s->stat_bp_rd, s->stat_bp_wr,
        s->stat_ram_wr_bytes,
        s->stat_ram_min, s->stat_ram_max,
        s->stat_boot_wr, s->stat_boot_val,
        s->stat_cc_wr,
        s->stat_cr4_wr, s->stat_cr4_last_off, s->stat_cr4_last_val,
        s->stat_wrap_wr, s->stat_wrap_reset_wr,
        s->stat_wrap_reset_idx, s->stat_wrap_reset_val,
        s->stat_wrap_ioctl_idx, s->stat_wrap_ioctl_val,
        s->stat_wrap_ioctl_mask, s->stat_wrap_reset_mask,
        s->stat_wrap_ioctl_last[0], s->stat_wrap_ioctl_last[1],
        s->stat_wrap_ioctl_last[2], s->stat_wrap_ioctl_last[3],
        s->stat_wrap_reset_last[0], s->stat_wrap_reset_last[1],
        s->stat_wrap_reset_last[2], s->stat_wrap_reset_last[3],
        s->stat_cc_last_off, s->stat_cc_last_val,
        s->stat_window_last);
}

static void nsw_instance_init(Object *obj)
{
    SDState *sd = SDMMC_COMMON(obj);

    nsw_reset_state(nsw_from_sd(sd));
    object_property_add_str(obj, "sdio-stats", nsw_stats_get, NULL);
}

static void nsw_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    SDCardClass *sc = SDMMC_COMMON_CLASS(klass);

    dc->desc = "Nikon SDIO WiFi (Broadcom BCM43455)";
    dc->realize = nsw_realize;
    dc->vmsd = NULL;
    device_class_set_legacy_reset(dc, nsw_reset);

    sc->do_command = nsw_do_command;
    sc->write_byte = nsw_write_byte;
    sc->read_byte = nsw_read_byte;
    sc->receive_ready = nsw_receive_ready;
    sc->data_ready = nsw_data_ready;
    sc->set_voltage = nsw_set_voltage;
    sc->get_dat_lines = nsw_get_dat_lines;
    sc->get_cmd_line = nsw_get_cmd_line;
    sc->get_inserted = nsw_get_inserted;
    sc->get_readonly = nsw_get_readonly;
}

static const TypeInfo nikon_sdio_wifi_types[] = {
    {
        .name = TYPE_NIKON_SDIO_WIFI,
        .parent = TYPE_SD_CARD,
        .instance_size = sizeof(NikonSdioWifiState),
        .instance_init = nsw_instance_init,
        .class_init = nsw_class_init,
    },
};

DEFINE_TYPES(nikon_sdio_wifi_types)

#endif /* HW_SD_NIKON_SDIO_WIFI_IMPL_H */
