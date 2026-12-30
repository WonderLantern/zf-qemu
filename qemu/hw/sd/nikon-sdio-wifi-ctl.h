
/*
 * Pure control-plane helpers for the Nikon Zf/Z6III SDIO WiFi card model.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * No QEMU or GLib dependencies: tests/sdio-ctl-contract.c compiles this
 * header directly. The framing constants mirror Linux brcmfmac
 * (drivers/net/wireless/broadcom/brcm80211/brcmfmac): BRCMF_FIRSTREAD is
 * 64 bytes, bcmsdh.c sets the Function 2 block size to 512 bytes
 * (SDIO_FUNC2_BLOCKSIZE), and sd_head_align is 8 on arm64.
 */

#ifndef HW_SD_NIKON_SDIO_WIFI_CTL_H
#define HW_SD_NIKON_SDIO_WIFI_CTL_H

#include <stdbool.h>
#include <stdint.h>

#define NSW_F2_FIRSTREAD 64u
#define NSW_F2_BLOCKSIZE 512u
#define NSW_F2_ALIGN     8u

static inline uint16_t nsw_le16_get(const uint8_t *p)
{
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static inline uint32_t nsw_le32_get(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static inline void nsw_le16_put(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static inline void nsw_le32_put(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

/* Bytes the host consumes from the F2 FIFO for one control response frame.
 * brcmf_sdio_readframes() always reads BRCMF_FIRSTREAD (64) bytes first.
 * brcmf_sdio_read_control() then reads the rest, rounding it up to the F2
 * block size (512) when it is longer than one block and the padding is
 * smaller than a block (roundup = min(512, blocksize) = 512), otherwise
 * to head_align (8). The driver also bounds the result by maxctl, which is
 * far above the card model's 1088-byte response buffer. */
static inline uint32_t nsw_f2_read_span(uint32_t len)
{
    uint32_t rdlen;

    if (len <= NSW_F2_FIRSTREAD) {
        return NSW_F2_FIRSTREAD;
    }
    rdlen = len - NSW_F2_FIRSTREAD;
    if (rdlen > NSW_F2_BLOCKSIZE) {
        uint32_t pad = NSW_F2_BLOCKSIZE - (rdlen % NSW_F2_BLOCKSIZE);
        if (pad < NSW_F2_BLOCKSIZE) {
            rdlen += pad;
        }
    } else if (rdlen % NSW_F2_ALIGN) {
        rdlen += NSW_F2_ALIGN - (rdlen % NSW_F2_ALIGN);
    }
    return NSW_F2_FIRSTREAD + rdlen;
}

/* Synthetic chanspec list for the 11ac (d11 io type 2) decoder:
 * 2G channels 1-13 and 5G non-relay channels as 20 MHz entries, both 40 MHz
 * primary positions for each 40 MHz block, and one 80 MHz entry per block.
 * A non-zero query (low 16 bits of the request data) filters by band and
 * bandwidth; brcmf_enable_bw40_2g() queries 0x1800. */
static inline void nsw_chanspec_add(uint8_t *out, uint32_t max_entries,
                                    uint32_t *count, uint16_t chspec,
                                    uint16_t query)
{
    if (query != 0 &&
        ((chspec & 0xC000u) != (query & 0xC000u) ||
         (chspec & 0x3800u) != (query & 0x3800u))) {
        return;
    }
    if (*count >= max_entries) {
        return;
    }
    nsw_le32_put(out + 4 + (*count) * 4, chspec);
    (*count)++;
}

static inline uint32_t nsw_chanspecs_build(uint8_t *out, uint32_t maxlen,
                                           uint16_t query)
{
    static const uint8_t ch2g[] = {
        1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13
    };
    static const uint8_t ch5g[] = {
        36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116,
        120, 124, 128, 132, 136, 140, 144, 149, 153, 157, 161, 165
    };
    static const uint8_t c2g40[] = { 3, 4, 5, 6, 7, 8, 9, 10, 11 };
    static const uint8_t c5g40[] = {
        38, 46, 54, 62, 102, 110, 118, 126, 134, 142, 151, 159
    };
    static const uint8_t c5g80[] = { 42, 58, 106, 122, 138, 155 };
    uint32_t max_entries = maxlen > 4 ? (maxlen - 4) / 4 : 0;
    uint32_t n = 0, i;

    if (max_entries > 255) {
        max_entries = 255;
    }
    for (i = 0; i < sizeof(ch2g); i++) {
        nsw_chanspec_add(out, max_entries, &n,
                         (uint16_t)(0x1000u | ch2g[i]), query);
    }
    for (i = 0; i < sizeof(ch5g); i++) {
        nsw_chanspec_add(out, max_entries, &n,
                         (uint16_t)(0xD000u | ch5g[i]), query);
    }
    for (i = 0; i < sizeof(c2g40); i++) {
        nsw_chanspec_add(out, max_entries, &n,
                         (uint16_t)(0x1800u | c2g40[i]), query);
        nsw_chanspec_add(out, max_entries, &n,
                         (uint16_t)(0x1900u | c2g40[i]), query);
    }
    for (i = 0; i < sizeof(c5g40); i++) {
        nsw_chanspec_add(out, max_entries, &n,
                         (uint16_t)(0xD800u | c5g40[i]), query);
        nsw_chanspec_add(out, max_entries, &n,
                         (uint16_t)(0xD900u | c5g40[i]), query);
    }
    for (i = 0; i < sizeof(c5g80); i++) {
        nsw_chanspec_add(out, max_entries, &n,
                         (uint16_t)(0xE000u | c5g80[i]), query);
    }
    nsw_le32_put(out, n);
    return 4 + n * 4;
}

/* struct brcmf_dload_data_le: flag, type, len, crc, then chunk bytes.
 * flag high nibble 0x1000 selects the v1 handler, bit1 is DL_BEGIN and
 * bit2 is DL_END; type 2 is CLM. */
typedef struct NswClmChunk {
    bool begin;
    bool end;
    uint32_t bytes;
} NswClmChunk;

static inline bool nsw_clm_dload_parse(const uint8_t *val, uint32_t vlen,
                                       NswClmChunk *out)
{
    uint16_t dflag, dtype;
    uint32_t dlen;

    if (vlen < 12) {
        return false;
    }
    dflag = nsw_le16_get(val);
    dtype = nsw_le16_get(val + 2);
    dlen = nsw_le32_get(val + 4);
    if ((dflag & 0xF000u) != 0x1000u || dtype != 2u || dlen > vlen - 12) {
        return false;
    }
    out->begin = (dflag & 0x0002u) != 0;
    out->end = (dflag & 0x0004u) != 0;
    out->bytes = dlen;
    return true;
}

#endif /* HW_SD_NIKON_SDIO_WIFI_CTL_H */
