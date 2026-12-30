/*
 * Nikon Zf/Z6III SDIO WiFi card (Broadcom BCM43455) model.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * This is the card on the WLSD sdhci bus. It is a partial model: enough of
 * the SDIO card, the Function 1 register window and the Broadcom backplane
 * to let Linux's sdio core enumerate the card and brcmfmac load the real
 * firmware image into the ARM CR4 TCM RAM. It does not execute the
 * downloaded firmware. Function 2 now carries a small model-side SDPCM
 * control-plane responder (not firmware execution): it parses control
 * channel frames written by brcmfmac, answers the bring-up dcmds and
 * iovars with synthetic values, queues SDPCM control responses in the
 * Function 2 read FIFO and raises the SDIO card interrupt through CCCR
 * INTx, the SDIO core intstatus register and the card-int line to SDHCI.
 * Data-channel frames are parsed and dropped. SET_VAR "escan" schedules a
 * synthetic scan-result event pair so the guest scanner completes; there is
 * still no real radio scan, association or 802.11 data path.
 *
 * The register layout and behaviour were derived from the Linux 4.14
 * sdhci-nikon and brcmfmac sources shipped for this camera; the comments
 * below name the register or driver step each piece serves.
 */

#ifndef HW_SD_NIKON_SDIO_WIFI_IMPL_H
#define HW_SD_NIKON_SDIO_WIFI_IMPL_H

#include "hw/sd/nikon-sdio-wifi.h"
#include "hw/sd/nikon-sdio-wifi-ctl.h"
#include "qemu/timer.h"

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

/* Function 2 SDPCM control-plane responder (model-side dongle emulation). */
#define NSW_F2_FIFO_SIZE        0x4000u
#define NSW_F2_TX_SIZE          0x1000u
#define NSW_SDIO_INTSTATUS_OFF  0x20u   /* struct sdpcmd_regs.intstatus */
#define NSW_SDIO_FRAME_IND      (1u << 6) /* I_HMB_SW2 / I_HMB_FRAME_IND */
#define NSW_CCCR_IENX           0x04u
#define NSW_CCCR_INTX           0x05u

/* Delay before a started scan posts its synthetic result events.  Real
 * firmware takes a channel dwell time to scan; posting instantly also races
 * userspace subscribing to the cfg80211 scan multicast group after its
 * trigger command returns (iw subscribes only in listen_events). */
#define NSW_ESCAN_DELAY_NS      (500ull * 1000ull * 1000ull)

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

    qemu_irq card_irq;          /* SDIO card interrupt level to SDHCI */

    uint8_t f2_rx_buf[NSW_F2_FIFO_SIZE];
    uint32_t f2_rx_head;
    uint32_t f2_rx_len;
    uint8_t f2_tx_buf[NSW_F2_TX_SIZE];
    uint32_t f2_tx_len;
    uint8_t card_int_level;

    QEMUTimer *escan_timer;
    bool escan_pending;
    uint8_t escan_seq;
    uint16_t escan_sync_id;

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
    uint32_t stat_f2_last_len;
    uint32_t stat_f2_last_addr;
    uint64_t stat_f2_tx_frames;
    uint64_t stat_f2_tx_bad;
    uint64_t stat_f2_rx_frames;
    uint64_t stat_f2_rx_drops;
    uint64_t stat_ctl_req;
    uint64_t stat_ctl_get;
    uint64_t stat_ctl_set;
    uint64_t stat_ctl_other;
    uint64_t stat_ctl_ok;
    uint64_t stat_ctl_err;
    uint32_t stat_ctl_last_cmd;
    uint32_t stat_ctl_last_status;
    uint32_t stat_ctl_last_len;
    uint64_t stat_irq_asserts;
    uint32_t stat_irq_level;
    char stat_last_iovar[24];
    uint32_t stat_clm_chunks;
    uint32_t stat_clm_bytes;
    uint32_t stat_clm_done;
    int32_t stat_clm_status;
    uint64_t stat_escan_req;
    uint64_t stat_escan_events;
    char stat_ctl_tail[32][48];
    uint32_t stat_ctl_tail_pos;
    uint32_t stat_ctl_tail_count;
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

/* Drive CCCR INTx and the card-interrupt line from the SDIO core host
 * interrupt status.  Function 1 carries the backplane/host interrupt
 * (I_HMB_FRAME_IND); the line is asserted while the function is enabled in
 * CCCR IENx (master bit 0 plus function 1 bit 1) and cleared when the host
 * acknowledges intstatus with a write-one. */
static void nsw_update_card_irq(NikonSdioWifiState *s)
{
    bool pending = (s->sdio_regs[NSW_SDIO_INTSTATUS_OFF >> 2] &
                    NSW_SDIO_FRAME_IND) != 0;
    bool enabled = (s->fn0[NSW_CCCR_IENX] & 0x01u) &&
                   (s->fn0[NSW_CCCR_IENX] & 0x02u);
    bool level = pending && enabled;

    s->fn0[NSW_CCCR_INTX] = pending ? 0x02u : 0x00u;
    if (level != (s->card_int_level != 0)) {
        s->card_int_level = level ? 1u : 0u;
        if (level) {
            s->stat_irq_asserts++;
        }
        if (s->card_irq) {
            qemu_set_irq(s->card_irq, level ? 1 : 0);
        }
    }
    s->stat_irq_level = s->card_int_level;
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
    s->f2_rx_head = 0;
    s->f2_rx_len = 0;
    s->f2_tx_len = 0;
    s->escan_pending = false;
    s->escan_seq = 0;
    s->escan_sync_id = 0;
    if (s->escan_timer) {
        timer_del(s->escan_timer);
    }
    s->stat_f2_last_len = 0;
    s->stat_f2_last_addr = 0;
    s->stat_f2_tx_frames = 0;
    s->stat_f2_tx_bad = 0;
    s->stat_f2_rx_frames = 0;
    s->stat_f2_rx_drops = 0;
    s->stat_ctl_req = 0;
    s->stat_ctl_get = 0;
    s->stat_ctl_set = 0;
    s->stat_ctl_other = 0;
    s->stat_ctl_ok = 0;
    s->stat_ctl_err = 0;
    s->stat_ctl_last_cmd = 0;
    s->stat_ctl_last_status = 0;
    s->stat_ctl_last_len = 0;
    s->stat_irq_asserts = 0;
    s->stat_irq_level = 0;
    s->stat_last_iovar[0] = '\0';
    s->stat_clm_chunks = 0;
    s->stat_clm_bytes = 0;
    s->stat_clm_done = 0;
    s->stat_clm_status = -23;
    for (i = 0; i < 32; i++) {
        s->stat_ctl_tail[i][0] = '\0';
    }
    s->stat_ctl_tail_pos = 0;
    s->stat_ctl_tail_count = 0;
    if (s->card_irq && s->card_int_level) {
        qemu_set_irq(s->card_irq, 0);
    }
    s->card_int_level = 0;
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
            nsw_update_card_irq(s);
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
    if (addr >= NSW_SDIO_BASE + NSW_SDIO_INTSTATUS_OFF &&
        addr < NSW_SDIO_BASE + NSW_SDIO_INTSTATUS_OFF + 4) {
        off = addr - NSW_SDIO_BASE;
        s->sdio_regs[off >> 2] &=
            ~((uint32_t)val << ((off & 3u) * 8));
        nsw_update_card_irq(s);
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
    case 0x04: /* IENx */
        s->fn0[0x04] = val;
        nsw_update_card_irq(s);
        return;
    case 0x06: /* ABORT */
        if (val & 0x08) {
            s->fn0[0x02] = 0;
            s->fn0[0x04] = 0;
            s->fn0[0x05] = 0;
            nsw_update_card_irq(s);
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

/* ---- Function 2 SDPCM control-plane responder --------------------------
 *
 * Model-side dongle emulation, not execution of the downloaded firmware.
 * brcmfmac writes SDPCM frames to Function 2 and reads frames back from the
 * same Function 2 FIFO address.  The model parses control-channel (0)
 * frames, answers the bring-up dcmds/iovars with synthetic values, queues
 * one SDPCM control response in the F2 read FIFO and asserts the SDIO card
 * interrupt through the SDIO core intstatus register and CCCR INTx.
 * SET_VAR "escan" additionally schedules one synthetic
 * BRCMF_E_ESCAN_RESULT partial result (one BSS) and one success completion
 * event on SDPCM event channel (1) after NSW_ESCAN_DELAY_NS, so the guest
 * scanner can complete against model data.
 * Data-channel frames are parsed and dropped.
 */

static uint8_t nsw_f2_read_byte(NikonSdioWifiState *s)
{
    uint8_t v;

    if (s->f2_rx_len == 0) {
        return 0;
    }
    v = s->f2_rx_buf[s->f2_rx_head];
    s->f2_rx_head++;
    s->f2_rx_len--;
    if (s->f2_rx_len == 0) {
        s->f2_rx_head = 0;
    }
    return v;
}

static bool nsw_f2_rx_push(NikonSdioWifiState *s, const uint8_t *buf,
                           uint32_t len)
{
    if (len == 0 || len > sizeof(s->f2_rx_buf)) {
        s->stat_f2_rx_drops++;
        return false;
    }
    if (s->f2_rx_head + s->f2_rx_len + len > sizeof(s->f2_rx_buf)) {
        memmove(s->f2_rx_buf, s->f2_rx_buf + s->f2_rx_head, s->f2_rx_len);
        s->f2_rx_head = 0;
    }
    if (s->f2_rx_head + s->f2_rx_len + len > sizeof(s->f2_rx_buf)) {
        s->stat_f2_rx_drops++;
        return false;
    }
    memcpy(s->f2_rx_buf + s->f2_rx_head + s->f2_rx_len, buf, len);
    s->f2_rx_len += len;
    return true;
}

static void nsw_f2_send_control(NikonSdioWifiState *s, uint8_t seq,
                                uint32_t cmd, uint32_t req_flags,
                                const uint8_t *data, uint32_t datalen,
                                int32_t status, bool error)
{
    uint8_t buf[1088];
    uint32_t frame_len;
    uint32_t span;
    uint32_t flags;

    if (datalen > 1024) {
        datalen = 0;
    }
    frame_len = 12 + 16 + datalen;
    span = nsw_f2_read_span(frame_len);
    if (span > sizeof(buf)) {
        return;
    }
    memset(buf, 0, span);
    nsw_le16_put(buf + 0, (uint16_t)frame_len);
    nsw_le16_put(buf + 2, (uint16_t)~frame_len);
    buf[4] = seq;
    buf[5] = 0;                   /* channel 0: control */
    buf[6] = 0;                   /* next frame length */
    buf[7] = 12;                  /* data offset */
    buf[8] = 0;                   /* flow-control bits */
    buf[9] = (uint8_t)(seq + 16); /* tx sequence window */
    buf[10] = 0;
    buf[11] = 0;
    nsw_le32_put(buf + 12, cmd);
    nsw_le32_put(buf + 16, datalen);
    flags = (req_flags & 0xFFFFF002u) | (error ? 0x01u : 0u);
    nsw_le32_put(buf + 20, flags);
    nsw_le32_put(buf + 24, (uint32_t)status);
    if (datalen) {
        memcpy(buf + 28, data, datalen);
    }
    if (!nsw_f2_rx_push(s, buf, span)) {
        return;
    }
    s->stat_f2_rx_frames++;
    s->sdio_regs[NSW_SDIO_INTSTATUS_OFF >> 2] |= NSW_SDIO_FRAME_IND;
    nsw_update_card_irq(s);
}

/* Queue the synthetic scan result after the escan control response.  Both
 * event frames are zero-padded to the span brcmf_sdio_readframes() consumes
 * (64-byte first read plus aligned remainder), so the next SDPCM header
 * starts exactly where the driver expects it. */
static void nsw_f2_send_escan_events(NikonSdioWifiState *s, uint8_t seq,
                                     uint16_t sync_id)
{
    uint8_t payload[256];
    uint8_t frame[512];
    uint32_t plen, flen, span;
    uint8_t window = (uint8_t)(seq + 16u);
    bool queued = false;

    plen = nsw_escan_result_build(payload, sizeof(payload), sync_id);
    if (plen != 0) {
        flen = nsw_event_frame_build(frame, sizeof(frame),
                                     (uint8_t)(seq + 1u), window,
                                     NSW_EVENT_CODE_ESCAN_RESULT,
                                     NSW_EVENT_STATUS_PARTIAL,
                                     payload, plen);
        if (flen != 0) {
            span = nsw_f2_read_span(flen);
            if (span <= sizeof(frame)) {
                memset(frame + flen, 0, span - flen);
                if (nsw_f2_rx_push(s, frame, span)) {
                    s->stat_f2_rx_frames++;
                    s->stat_escan_events++;
                    queued = true;
                }
            }
        }
    }
    flen = nsw_event_frame_build(frame, sizeof(frame),
                                 (uint8_t)(seq + 2u), window,
                                 NSW_EVENT_CODE_ESCAN_RESULT,
                                 NSW_EVENT_STATUS_SUCCESS, NULL, 0);
    if (flen != 0) {
        span = nsw_f2_read_span(flen);
        if (span <= sizeof(frame)) {
            memset(frame + flen, 0, span - flen);
            if (nsw_f2_rx_push(s, frame, span)) {
                s->stat_f2_rx_frames++;
                s->stat_escan_events++;
                queued = true;
            }
        }
    }
    if (queued) {
        s->sdio_regs[NSW_SDIO_INTSTATUS_OFF >> 2] |= NSW_SDIO_FRAME_IND;
        nsw_update_card_irq(s);
    }
}

static void nsw_f2_escan_timer_cb(void *opaque)
{
    NikonSdioWifiState *s = opaque;

    if (!s->escan_pending) {
        return;
    }
    s->escan_pending = false;
    nsw_f2_send_escan_events(s, s->escan_seq, s->escan_sync_id);
}

static void nsw_f2_queue_escan(NikonSdioWifiState *s, uint8_t seq,
                               uint16_t sync_id)
{
    if (!s->escan_timer) {
        nsw_f2_send_escan_events(s, seq, sync_id);
        return;
    }
    s->escan_pending = true;
    s->escan_seq = seq;
    s->escan_sync_id = sync_id;
    timer_mod(s->escan_timer,
              qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + NSW_ESCAN_DELAY_NS);
}

static void nsw_ctl_tail_add(NikonSdioWifiState *s, uint32_t cmd,
                             const char *name, int32_t status)
{
    char entry[48];

    g_snprintf(entry, sizeof(entry), "%" PRIu32 " %s %" PRId32,
               cmd, (name && name[0]) ? name : "-", status);
    g_strlcpy(s->stat_ctl_tail[s->stat_ctl_tail_pos], entry,
              sizeof(s->stat_ctl_tail[0]));
    s->stat_ctl_tail_pos = (s->stat_ctl_tail_pos + 1) % 32;
    if (s->stat_ctl_tail_count < 32) {
        s->stat_ctl_tail_count++;
    }
}

static void nsw_ctl_tail_json(const NikonSdioWifiState *s, char *buf,
                              size_t buflen)
{
    uint32_t i, n = s->stat_ctl_tail_count;
    size_t used = 0;

    buf[0] = '\0';
    for (i = 0; i < n; i++) {
        uint32_t slot = (s->stat_ctl_tail_pos + 32 - n + i) % 32;
        int w = g_snprintf(buf + used, buflen - used, "%s\"%s\"",
                           i ? "," : "", s->stat_ctl_tail[slot]);
        if (w < 0 || (size_t)w >= buflen - used) {
            break;
        }
        used += (size_t)w;
    }
}

static void nsw_f2_control(NikonSdioWifiState *s, uint8_t seq,
                           const uint8_t *p, uint32_t plen)
{
    uint8_t out[1024];
    uint32_t outlen = 0;
    uint32_t cmd, flags;
    int32_t fw_status = 0;
    bool error = false;
    const uint8_t *pay;
    uint32_t avail;
    char rec_name[24] = "-";
    bool escan_started = false;
    uint16_t escan_sync_id = 0;

    if (plen < 16) {
        return;
    }
    cmd = nsw_le32_get(p);
    flags = nsw_le32_get(p + 8);
    pay = p + 16;
    avail = plen - 16;

    s->stat_ctl_req++;
    s->stat_ctl_last_cmd = cmd;
    s->stat_ctl_last_len = 0;

    if (cmd == 262 || cmd == 263) {     /* BRCMF_C_GET_VAR / SET_VAR */
        uint32_t nlen = 0;
        char name[48];

        while (nlen < avail && nlen < sizeof(name) - 1 && pay[nlen] != 0) {
            nlen++;
        }
        if (nlen == 0 || nlen >= avail || pay[nlen] != 0) {
            error = true;
            fw_status = -23;
        } else {
            uint32_t i;
            const uint8_t *val = pay + nlen + 1;
            uint32_t vlen = avail - nlen - 1;

            for (i = 0; i < nlen; i++) {
                uint8_t c = pay[i];
                name[i] = (c >= 0x20 && c < 0x7f && c != '"' && c != '\\') ?
                          (char)c : '?';
            }
            name[nlen] = '\0';
            {
                uint32_t rl = nlen < sizeof(rec_name) - 1 ?
                              nlen : (uint32_t)sizeof(rec_name) - 1;
                memcpy(rec_name, name, rl);
                rec_name[rl] = '\0';
            }
            i = nlen < sizeof(s->stat_last_iovar) - 1 ?
                nlen : (uint32_t)sizeof(s->stat_last_iovar) - 1;
            memcpy(s->stat_last_iovar, name, i);
            s->stat_last_iovar[i] = '\0';

            if (cmd == 262) {
                s->stat_ctl_get++;
                if (!strcmp(name, "clmload_status")) {
                    if (vlen >= 4) {
                        nsw_le32_put(out, (uint32_t)s->stat_clm_status);
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "cur_etheraddr")) {
                    static const uint8_t mac[6] =
                        { 0x02, 0x00, 0x00, 0x00, 0x00, 0x01 };
                    if (vlen >= sizeof(mac)) {
                        memcpy(out, mac, sizeof(mac));
                        outlen = sizeof(mac);
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "ver")) {
                    static const char v[] =
                        "wl0: Jul  1 2025 00:00:00 version 7.45.229 zfqemu";
                    uint32_t n = sizeof(v) < sizeof(out) ?
                                 sizeof(v) : sizeof(out);
                    memcpy(out, v, n);
                    outlen = n;
                } else if (!strcmp(name, "clmver")) {
                    static const char v[] = "CLM version: zf-qemu-model";
                    uint32_t n = sizeof(v) < sizeof(out) ?
                                 sizeof(v) : sizeof(out);
                    memcpy(out, v, n);
                    outlen = n;
                } else if (!strcmp(name, "event_msgs")) {
                    outlen = vlen < sizeof(out) ? vlen : sizeof(out);
                    memset(out, 0, outlen);
                } else if (!strcmp(name, "vhtmode")) {
                    if (vlen >= 4) {
                        nsw_le32_put(out, 0);
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "nmode")) {
                    if (vlen >= 4) {
                        nsw_le32_put(out, 1);
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "bw_cap")) {
                    /* query carries the band (WLC_BAND_5G=1, 2G=2) in the
                     * value slot; answer with supported bandwidth bits. */
                    uint32_t band = vlen >= 4 ? nsw_le32_get(val) : 0;
                    if (vlen >= 4 && band == 2) {
                        nsw_le32_put(out, 0x3);   /* 2G: 20+40 MHz */
                        outlen = 4;
                    } else if (vlen >= 4 && band == 1) {
                        nsw_le32_put(out, 0x7);   /* 5G: 20+40+80 MHz */
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "rxchain")) {
                    if (vlen >= 4) {
                        nsw_le32_put(out, 1);
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "chanspecs")) {
                    uint32_t maxlen = vlen < sizeof(out) ? vlen
                                                         : sizeof(out);
                    if (vlen >= 4) {
                        uint16_t query = vlen >= 2 ?
                                         nsw_le16_get(val) : 0;
                        outlen = nsw_chanspecs_build(out, maxlen, query);
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "per_chan_info")) {
                    if (vlen >= 4) {
                        nsw_le32_put(out, 0);
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "chanspec")) {
                    if (vlen >= 4) {
                        /* current channel: 2G channel 1, 20 MHz */
                        nsw_le32_put(out, 0x1001u);
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "qtxpower")) {
                    if (vlen >= 4) {
                        nsw_le32_put(out, 0x50u);   /* 20 dBm in 1/4 dBm */
                        outlen = 4;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "cap")) {
                    outlen = 0;
                    if (vlen > 0) {
                        out[0] = 0;
                        outlen = 1;
                    }
                } else {
                    error = true;
                    fw_status = -23;
                }
            } else {
                s->stat_ctl_set++;
                if (!strcmp(name, "clmload")) {
                    /* struct brcmf_dload_data_le: flag, type, len, crc,
                     * then chunk bytes; flag 0x1000 = handler v1,
                     * bit1 = DL_BEGIN, bit2 = DL_END, type 2 = CLM. */
                    NswClmChunk clm;
                    if (nsw_clm_dload_parse(val, vlen, &clm)) {
                        if (clm.begin) {
                            s->stat_clm_chunks = 0;
                            s->stat_clm_bytes = 0;
                            s->stat_clm_done = 0;
                            s->stat_clm_status = -23;
                        }
                        s->stat_clm_chunks++;
                        s->stat_clm_bytes += clm.bytes;
                        if (clm.end) {
                            s->stat_clm_done = 1;
                            s->stat_clm_status = 0;
                        }
                    } else {
                        s->stat_clm_done = 0;
                        s->stat_clm_status = -23;
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "escan")) {
                    /* struct brcmf_escan_params_le: version (le32),
                     * action (le16), sync_id (le16), scan params.  Every
                     * SET starts a synthetic scan whose result is queued
                     * NSW_ESCAN_DELAY_NS after the control response. */
                    if (vlen >= 8) {
                        escan_started = true;
                        escan_sync_id = nsw_le16_get(val + 6);
                        s->stat_escan_req++;
                    } else {
                        error = true;
                        fw_status = -23;
                    }
                } else if (!strcmp(name, "bus:txglom") ||
                    !strcmp(name, "bus:txglomalign") ||
                    !strcmp(name, "mpc") ||
                    !strcmp(name, "join_pref") ||
                    !strcmp(name, "event_msgs") ||
                    !strcmp(name, "apsta") ||
                    !strcmp(name, "bw_cap") ||
                    !strcmp(name, "obss_coex") ||
                    !strcmp(name, "pkt_filter_add") ||
                    !strcmp(name, "bcn_timeout") ||
                    !strcmp(name, "roam_off") ||
                    !strcmp(name, "arp_ol") ||
                    !strcmp(name, "arpoe") ||
                    !strcmp(name, "ndoe") ||
                    !strcmp(name, "qtxpower") ||
                    !strcmp(name, "mcast_list") ||
                    !strcmp(name, "allmulti") ||
                    !strcmp(name, "txbf")) {
                    /* accepted; the model keeps no state for these */
                } else {
                    /* includes bus:rxglom: keep txglom disabled */
                    error = true;
                    fw_status = -23;
                }
            }
        }
    } else if (cmd == 1) {
        /* BRCMF_C_GET_VERSION: D11 io type, 2 = 11ac (BRCMU_D11AC_IOTYPE) */
        s->stat_ctl_other++;
        nsw_le32_put(out, 2);
        outlen = 4;
    } else if (cmd == 140) {
        /* BRCMF_C_GET_BANDLIST: count 2, then WLC_BAND_2G(2), WLC_BAND_5G(1) */
        s->stat_ctl_other++;
        nsw_le32_put(out, 2);
        nsw_le32_put(out + 4, 2);
        nsw_le32_put(out + 8, 1);
        outlen = 12;
    } else if (cmd == 98) {
        /* BRCMF_C_GET_REVINFO: struct brcmf_rev_info_le (17 le32).
         * Synthetic values; only vendorid/deviceid are set, the rest is
         * cosmetic debugfs data and the chip name comes from ChipCommon. */
        s->stat_ctl_other++;
        memset(out, 0, 68);
        nsw_le32_put(out, 0x14e4u);
        nsw_le32_put(out + 4, 0xa9bfu);
        outlen = 68;
    } else if (cmd == 2 || cmd == 10 || cmd == 20 || cmd == 50 ||
               cmd == 55 || cmd == 57 || cmd == 86 || cmd == 185 ||
               cmd == 187 || cmd == 219 || cmd == 258) {
        /* Accepted set dcmds: 2 BRCMF_C_UP, 10 SET_PROMISC,
         * 20 SET_INFRA, 50 SCAN abort, 55 SET_ROAM_TRIGGER,
         * 57 SET_ROAM_DELTA, 86 SET_PM, 185 SET_SCAN_CHANNEL_TIME,
         * 187 SET_SCAN_UNASSOC_TIME, 219 SET_FAKEFRAG,
         * 258 SET_SCAN_PASSIVE_TIME */
        s->stat_ctl_other++;
    } else {
        s->stat_ctl_other++;
        error = true;
        fw_status = -23;
    }

    if (error) {
        outlen = 0;
        s->stat_ctl_err++;
        s->stat_ctl_last_status = (uint32_t)fw_status;
    } else {
        s->stat_ctl_ok++;
        s->stat_ctl_last_status = 0;
    }
    s->stat_ctl_last_len = outlen;
    nsw_ctl_tail_add(s, cmd, rec_name, error ? fw_status : 0);
    nsw_f2_send_control(s, seq, cmd, flags, out, outlen,
                        error ? fw_status : 0, error);
    if (escan_started && !error) {
        nsw_f2_queue_escan(s, seq, escan_sync_id);
    }
}

static void nsw_f2_tx_parse(NikonSdioWifiState *s)
{
    uint32_t pos = 0;

    while (s->f2_tx_len - pos >= 4) {
        const uint8_t *b = s->f2_tx_buf + pos;
        uint16_t len = nsw_le16_get(b);
        uint16_t chk = nsw_le16_get(b + 2);
        uint32_t word0, chan, doff;

        if (len == 0 && chk == 0) {
            pos++;                      /* alignment or tail padding */
            continue;
        }
        if (chk != (uint16_t)~len || len < 12 || len > 2048) {
            pos++;                      /* resync over stray padding */
            continue;
        }
        word0 = nsw_le32_get(b + 4);
        chan = (word0 >> 8) & 0xf;
        doff = (word0 >> 24) & 0xff;
        if (chan > 3 || doff < 12 || doff > len) {
            pos++;
            continue;
        }
        if (s->f2_tx_len - pos < len) {
            break;                      /* wait for the rest of the frame */
        }
        s->stat_f2_tx_frames++;
        if (chan == 0 && len - doff >= 16) {
            nsw_f2_control(s, b[4], b + doff, len - doff);
        }
        pos += len;
    }
    if (pos > 0) {
        memmove(s->f2_tx_buf, s->f2_tx_buf + pos, s->f2_tx_len - pos);
        s->f2_tx_len -= pos;
    }
}

static void nsw_f2_tx_append(NikonSdioWifiState *s, const uint8_t *buf,
                             uint32_t len)
{
    if (len > sizeof(s->f2_tx_buf) ||
        s->f2_tx_len + len > sizeof(s->f2_tx_buf)) {
        s->stat_f2_tx_bad++;
        s->f2_tx_len = 0;
        return;
    }
    memcpy(s->f2_tx_buf + s->f2_tx_len, buf, len);
    s->f2_tx_len += len;
    nsw_f2_tx_parse(s);
}

static uint8_t nsw_xfer_read8(NikonSdioWifiState *s, uint32_t addr)
{
    switch (s->xfer_fn) {
    case 0:
        return nsw_fn0_read8(s, addr);
    case 1:
        return nsw_fn1_read8(s, addr);
    case 2:
        return nsw_f2_read_byte(s);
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

    if (s->xfer_fn == 2) {
        nsw_f2_tx_append(s, s->xfer_buf, s->xfer_len);
        return;
    }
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
            s->stat_f2_last_len = total;
            s->stat_f2_last_addr = addr;
        }
    } else {
        s->stat_cmd53_rd++;
        s->stat_rd_bytes += total;
        if (fn == 2) {
            s->stat_f2_rd++;
            s->stat_f2_last_len = total;
            s->stat_f2_last_addr = addr;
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
        nsw_update_card_irq(s);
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
    char tail[1800];

    nsw_ctl_tail_json(s, tail, sizeof(tail));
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
        ",\"window_last\":%" PRIu32
        ",\"f2_last_len\":%" PRIu32 ",\"f2_last_addr\":%" PRIu32
        ",\"f2_tx_frames\":%" PRIu64 ",\"f2_tx_bad\":%" PRIu64
        ",\"f2_rx_frames\":%" PRIu64 ",\"f2_rx_drops\":%" PRIu64
        ",\"ctl_req\":%" PRIu64 ",\"ctl_get\":%" PRIu64
        ",\"ctl_set\":%" PRIu64 ",\"ctl_other\":%" PRIu64
        ",\"ctl_ok\":%" PRIu64 ",\"ctl_err\":%" PRIu64
        ",\"ctl_last_cmd\":%" PRIu32 ",\"ctl_last_status\":%" PRIu32
        ",\"ctl_last_len\":%" PRIu32 ",\"last_iovar\":\"%s\""
        ",\"ctl_tail\":[%s]"
        ",\"clm_chunks\":%" PRIu32 ",\"clm_bytes\":%" PRIu32
        ",\"clm_done\":%" PRIu32 ",\"clm_status\":%" PRId32
        ",\"escan_req\":%" PRIu64 ",\"escan_events\":%" PRIu64
        ",\"irq_asserts\":%" PRIu64 ",\"irq_level\":%" PRIu32 "}",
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
        s->stat_window_last,
        s->stat_f2_last_len, s->stat_f2_last_addr,
        s->stat_f2_tx_frames, s->stat_f2_tx_bad,
        s->stat_f2_rx_frames, s->stat_f2_rx_drops,
        s->stat_ctl_req, s->stat_ctl_get,
        s->stat_ctl_set, s->stat_ctl_other,
        s->stat_ctl_ok, s->stat_ctl_err,
        s->stat_ctl_last_cmd, s->stat_ctl_last_status,
        s->stat_ctl_last_len, s->stat_last_iovar, tail,
        s->stat_clm_chunks, s->stat_clm_bytes,
        s->stat_clm_done, s->stat_clm_status,
        s->stat_escan_req, s->stat_escan_events,
        s->stat_irq_asserts, s->stat_irq_level);
}

static void nsw_instance_init(Object *obj)
{
    SDState *sd = SDMMC_COMMON(obj);
    NikonSdioWifiState *s = nsw_from_sd(sd);

    nsw_reset_state(s);
    s->escan_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL,
                                  nsw_f2_escan_timer_cb, s);
    qdev_init_gpio_out(DEVICE(obj), &s->card_irq, 1);
    object_property_add_str(obj, "sdio-stats", nsw_stats_get, NULL);
}

static void nsw_instance_finalize(Object *obj)
{
    SDState *sd = SDMMC_COMMON(obj);
    NikonSdioWifiState *s = nsw_from_sd(sd);

    timer_free(s->escan_timer);
    s->escan_timer = NULL;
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
        .instance_finalize = nsw_instance_finalize,
        .class_init = nsw_class_init,
    },
};

DEFINE_TYPES(nikon_sdio_wifi_types)

#endif /* HW_SD_NIKON_SDIO_WIFI_IMPL_H */
