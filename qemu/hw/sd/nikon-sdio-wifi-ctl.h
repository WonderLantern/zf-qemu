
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
#include <string.h>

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

/* Broadcom event and escan result wire builders.  The layout mirrors the
 * Linux brcmfmac SDIO receive path (v5.4 backport used by the guest):
 *   SDPCM hw+sw header (12) + BCDC header (4) + eth header (14) +
 *   brcm_ethhdr (10) + brcmf_event_msg_be (48, big-endian fields) +
 *   event payload.
 * The synthetic scan result carries one BSS record (128-byte fixed part
 * plus 25 bytes of IEs) in BRCMF_E_ESCAN_RESULT (69). */
#define NSW_SDPCM_HDRLEN          12u
#define NSW_SDPCM_EVENT_CHANNEL   1u
#define NSW_BCDC_HDRLEN           4u
#define NSW_EVENT_HDRLEN          72u /* eth + brcm_ethhdr + event_msg_be */
#define NSW_EVENT_FRAME_HDRLEN    (NSW_SDPCM_HDRLEN + NSW_BCDC_HDRLEN + \
                                   NSW_EVENT_HDRLEN)
#define NSW_BSS_INFO_LEN          128u
#define NSW_ESCAN_FIXED_LEN       12u
#define NSW_BSS_INFO_VERSION      109u
#define NSW_EVENT_CODE_ESCAN_RESULT 69u
#define NSW_EVENT_STATUS_SUCCESS  0u
#define NSW_EVENT_STATUS_PARTIAL  8u

static inline void nsw_be16_put(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

static inline void nsw_be32_put(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

/* Build one synthetic BSS wrapped in struct brcmf_escan_result_le:
 * buflen, version=1, sync_id (echoed), bss_count=1, then a
 * struct brcmf_bss_info_le (version 109, length 128 + IE bytes) describing
 * an open 2.4 GHz ESS named "zf-qemu-ap" on channel 1 with IE bytes for
 * SSID, Supported Rates and DS Parameter Set.  Returns the byte count or
 * 0 when maxlen is too small. */
static inline uint32_t nsw_escan_result_build(uint8_t *out, uint32_t maxlen,
                                              uint16_t sync_id)
{
    static const uint8_t bssid[6] = { 0x02, 0x1a, 0x2b, 0x3c, 0x4d, 0x5e };
    static const uint8_t ssid[10] = {
        'z', 'f', '-', 'q', 'e', 'm', 'u', '-', 'a', 'p'
    };
    static const uint8_t rates[8] = {
        0x82, 0x84, 0x8b, 0x96, 0x0c, 0x12, 0x18, 0x24
    };
    const uint32_t ie_len = 2u + sizeof(ssid) + 2u + sizeof(rates) + 3u;
    const uint32_t bss_len = NSW_BSS_INFO_LEN + ie_len;
    const uint32_t result_len = NSW_ESCAN_FIXED_LEN + bss_len;
    uint8_t *bi;
    uint32_t off;

    if (maxlen < result_len) {
        return 0;
    }
    memset(out, 0, result_len);
    /* struct brcmf_escan_result_le */
    nsw_le32_put(out + 0, result_len);
    nsw_le32_put(out + 4, 1u);
    nsw_le16_put(out + 8, sync_id);
    nsw_le16_put(out + 10, 1u);
    bi = out + NSW_ESCAN_FIXED_LEN;
    /* struct brcmf_bss_info_le (offsets verified against the arm64 layout) */
    nsw_le32_put(bi + 0, NSW_BSS_INFO_VERSION);
    nsw_le32_put(bi + 4, bss_len);
    memcpy(bi + 8, bssid, sizeof(bssid));
    nsw_le16_put(bi + 14, 100u);                    /* beacon_period */
    nsw_le16_put(bi + 16, 0x0001u);                 /* capability: ESS */
    bi[18] = (uint8_t)sizeof(ssid);
    memcpy(bi + 19, ssid, sizeof(ssid));
    nsw_le32_put(bi + 52, (uint32_t)sizeof(rates)); /* rateset.count */
    memcpy(bi + 56, rates, sizeof(rates));
    nsw_le16_put(bi + 72, 0x1001u);   /* chanspec: 2G channel 1, 20 MHz */
    bi[76] = 2u;                      /* dtim_period */
    nsw_le16_put(bi + 78, (uint16_t)(int16_t)-45);  /* RSSI in dBm */
    bi[80] = (uint8_t)(int8_t)-90;    /* phy_noise */
    bi[88] = 1u;                      /* ctl_ch */
    nsw_le16_put(bi + 116, (uint16_t)NSW_BSS_INFO_LEN); /* ie_offset */
    nsw_le32_put(bi + 120, ie_len);
    nsw_le16_put(bi + 124, 45u);      /* SNR */
    off = NSW_BSS_INFO_LEN;
    bi[off++] = 0u;                   /* SSID IE */
    bi[off++] = (uint8_t)sizeof(ssid);
    memcpy(bi + off, ssid, sizeof(ssid));
    off += sizeof(ssid);
    bi[off++] = 1u;                   /* Supported Rates IE */
    bi[off++] = (uint8_t)sizeof(rates);
    memcpy(bi + off, rates, sizeof(rates));
    off += sizeof(rates);
    bi[off++] = 3u;                   /* DS Parameter Set IE */
    bi[off++] = 1u;
    bi[off++] = 1u;                   /* channel 1 */
    return result_len;
}

/* Build one SDPCM event-channel frame carrying a Broadcom firmware event
 * (struct brcmf_event + payload).  seq/window are the SDPCM sequence byte
 * and tx window advertised in the software header.  Returns the frame
 * length (header 88 + payload_len) or 0 when it does not fit. */
static inline uint32_t nsw_event_frame_build(uint8_t *frame, uint32_t maxlen,
                                             uint8_t seq, uint8_t window,
                                             uint32_t event_code,
                                             uint32_t status,
                                             const uint8_t *payload,
                                             uint32_t payload_len)
{
    static const uint8_t ifaddr[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x01 };
    static const uint8_t bssid[6] = { 0x02, 0x1a, 0x2b, 0x3c, 0x4d, 0x5e };
    static const char ifname[] = "wlan0";
    uint32_t frame_len;

    if (payload_len > 0xFFFFu) {
        return 0;
    }
    frame_len = NSW_EVENT_FRAME_HDRLEN + payload_len;
    if (frame_len > maxlen) {
        return 0;
    }
    memset(frame, 0, frame_len);
    /* SDPCM header: little-endian length and complement, channel 1 */
    nsw_le16_put(frame + 0, (uint16_t)frame_len);
    nsw_le16_put(frame + 2, (uint16_t)~frame_len);
    frame[4] = seq;
    frame[5] = NSW_SDPCM_EVENT_CHANNEL;
    frame[6] = 0u;                    /* next frame length = 16 * 0 */
    frame[7] = NSW_SDPCM_HDRLEN;      /* data offset */
    frame[8] = 0u;                    /* flow-control bits */
    frame[9] = window;                /* tx sequence window */
    /* BCDC header: protocol version 2, ifidx 0, no fws header bytes */
    frame[12] = 0x20u;
    /* Ethernet header */
    memcpy(frame + 16, ifaddr, sizeof(ifaddr));
    memcpy(frame + 22, bssid, sizeof(bssid));
    frame[28] = 0x88u;
    frame[29] = 0x6cu;                /* ETH_P_LINK_CTL, big-endian */
    /* struct brcm_ethhdr */
    frame[31] = 0x01u;                /* subtype */
    frame[36] = 0x10u;                /* Broadcom OUI 00:10:18 */
    frame[37] = 0x18u;
    frame[39] = 0x01u;                /* BCMILCP_BCM_SUBTYPE_EVENT */
    /* struct brcmf_event_msg_be */
    nsw_be16_put(frame + 40, 2u);     /* version */
    nsw_be32_put(frame + 44, event_code);
    nsw_be32_put(frame + 48, status);
    nsw_be32_put(frame + 60, payload_len);
    memcpy(frame + 64, bssid, sizeof(bssid)); /* addr */
    memcpy(frame + 70, ifname, sizeof(ifname) - 1);
    /* ifidx (86) and bsscfgidx (87) remain zero */
    if (payload_len) {
        memcpy(frame + NSW_EVENT_FRAME_HDRLEN, payload, payload_len);
    }
    return frame_len;
}

#endif /* HW_SD_NIKON_SDIO_WIFI_CTL_H */
