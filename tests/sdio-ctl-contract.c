
#include <stdint.h>
#include <stdbool.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../qemu/hw/sd/nikon-sdio-wifi-ctl.h"

int main(void)
{
    uint8_t buf[1024];
    uint8_t frame[512];
    uint32_t n;
    uint32_t flen;
    NswClmChunk clm;

    /* F2 control response read span mirrors brcmf_sdio_read_control(). */
    assert(nsw_f2_read_span(1) == 64);
    assert(nsw_f2_read_span(64) == 64);
    assert(nsw_f2_read_span(65) == 72);
    assert(nsw_f2_read_span(72) == 72);
    assert(nsw_f2_read_span(64 + 512) == 64 + 512);
    assert(nsw_f2_read_span(64 + 513) == 64 + 1024);
    assert(nsw_f2_read_span(64 + 1024) == 64 + 1024);
    assert(nsw_f2_read_span(64 + 1025) == 64 + 1536);
    assert(nsw_f2_read_span(1052) == 1088); /* largest queued response */

    /* Synthetic chanspec list: 2G 1-13 + 5G 25 x 20 MHz, 2G/5G 40 MHz
     * sidebands, and 5G 80 MHz entries. */
    memset(buf, 0xAA, sizeof(buf));
    n = nsw_chanspecs_build(buf, sizeof(buf), 0);
    assert(n == 4 + 86 * 4);
    assert(nsw_le32_get(buf) == 86);
    assert(nsw_le32_get(buf + 4) == 0x1001);          /* 2G ch1 20 MHz */
    assert(nsw_le32_get(buf + 4 + 12 * 4) == 0x100d); /* 2G ch13 20 MHz */
    assert(nsw_le32_get(buf + 4 + 13 * 4) == 0xd024); /* 5G ch36 20 MHz */
    assert(nsw_le32_get(buf + 4 + 37 * 4) == 0xd0a5); /* 5G ch165 20 MHz */
    assert(nsw_le32_get(buf + 4 + 38 * 4) == 0x1803); /* 2G 40 MHz */
    assert(nsw_le32_get(buf + 4 + 39 * 4) == 0x1903);
    assert(nsw_le32_get(buf + 4 + 80 * 4) == 0xe02a); /* 5G 80 MHz ch42 */
    assert(nsw_le32_get(buf + 4 + 85 * 4) == 0xe09b); /* 5G 80 MHz ch155 */

    assert(nsw_chanspecs_build(buf, sizeof(buf), 0x1800) == 4 + 18 * 4);
    assert(nsw_le32_get(buf) == 18);
    for (n = 0; n < 18; n++) {
        uint32_t c = nsw_le32_get(buf + 4 + n * 4);
        assert((c & 0xc000u) == 0);
        assert((c & 0x3800u) == 0x1800u);
    }
    assert(nsw_chanspecs_build(buf, sizeof(buf), 0xe000) == 4 + 6 * 4);
    assert(nsw_le32_get(buf) == 6);
    assert(nsw_le32_get(buf + 4) == 0xe02a);
    assert(nsw_chanspecs_build(buf, sizeof(buf), 0x1000) == 4 + 13 * 4);
    assert(nsw_le32_get(buf) == 13);
    assert(nsw_chanspecs_build(buf, sizeof(buf), 0xd000) == 4 + 25 * 4);
    assert(nsw_le32_get(buf) == 25);
    assert(nsw_chanspecs_build(buf, 12, 0) == 12);
    assert(nsw_le32_get(buf) == 2);
    assert(nsw_chanspecs_build(buf, 4, 0) == 4);
    assert(nsw_le32_get(buf) == 0);

    /* CLM download chunk header parsing. */
    memset(buf, 0, 16);
    nsw_le16_put(buf, 0x1006); /* v1 | DL_BEGIN | DL_END */
    nsw_le16_put(buf + 2, 2);
    nsw_le32_put(buf + 4, 15);
    nsw_le32_put(buf + 8, 0);
    assert(nsw_clm_dload_parse(buf, 12 + 15, &clm));
    assert(clm.begin && clm.end && clm.bytes == 15);
    nsw_le16_put(buf, 0x1000);
    assert(nsw_clm_dload_parse(buf, 12 + 15, &clm));
    assert(!clm.begin && !clm.end && clm.bytes == 15);
    assert(!nsw_clm_dload_parse(buf, 11, &clm));
    assert(!nsw_clm_dload_parse(buf, 12 + 14, &clm)); /* len exceeds chunk */
    nsw_le16_put(buf, 0x2006);
    assert(!nsw_clm_dload_parse(buf, 12 + 15, &clm));
    nsw_le16_put(buf, 0x1006);
    nsw_le16_put(buf + 2, 1);
    assert(!nsw_clm_dload_parse(buf, 12 + 15, &clm));


    /* Synthetic escan result: one BSS record, 128-byte fixed part + 25 IEs */
    memset(buf, 0xAA, sizeof(buf));
    n = nsw_escan_result_build(buf, sizeof(buf), 0x1234);
    assert(n == 12 + 128 + 25);
    assert(n == 165);
    assert(nsw_le32_get(buf) == 165);         /* buflen */
    assert(nsw_le32_get(buf + 4) == 1);       /* version */
    assert(nsw_le16_get(buf + 8) == 0x1234);  /* sync_id echoed */
    assert(nsw_le16_get(buf + 10) == 1);      /* bss_count */
    {
        const uint8_t *bi = buf + 12;
        assert(nsw_le32_get(bi) == 109);      /* BRCMF_BSS_INFO_VERSION */
        assert(nsw_le32_get(bi + 4) == 153);  /* bss length = 128 + 25 */
        assert(memcmp(bi + 8, "\x02\x1a\x2b\x3c\x4d\x5e", 6) == 0);
        assert(nsw_le16_get(bi + 14) == 100); /* beacon_period */
        assert(nsw_le16_get(bi + 16) == 0x0001); /* capability ESS */
        assert(bi[18] == 10);
        assert(memcmp(bi + 19, "zf-qemu-ap", 10) == 0);
        assert(nsw_le32_get(bi + 52) == 8);   /* rateset.count */
        assert(bi[56] == 0x82 && bi[63] == 0x24);
        assert(nsw_le16_get(bi + 72) == 0x1001); /* chanspec 2G ch1 */
        assert(bi[76] == 2);                  /* dtim_period */
        assert(nsw_le16_get(bi + 78) == 0xffd3); /* RSSI -45 */
        assert((int8_t)bi[80] == -90);        /* phy_noise */
        assert(bi[88] == 1);                  /* ctl_ch */
        assert(nsw_le16_get(bi + 116) == 128); /* ie_offset */
        assert(nsw_le32_get(bi + 120) == 25); /* ie_length */
        assert(nsw_le16_get(bi + 124) == 45); /* SNR */
        assert(bi[128] == 0 && bi[129] == 10);
        assert(memcmp(bi + 130, "zf-qemu-ap", 10) == 0);
        assert(bi[140] == 1 && bi[141] == 8);
        assert(bi[142] == 0x82 && bi[149] == 0x24);
        assert(bi[150] == 3 && bi[151] == 1 && bi[152] == 1);
    }
    assert(nsw_escan_result_build(buf, 164, 0x1234) == 0);
    assert(nsw_escan_result_build(buf, 165, 0) == 165);

    /* SDPCM event-channel frame: 12 header + 4 BCDC + 14 eth + 10 brcm +
     * 48 event_msg_be = 88 bytes before the escan payload. */
    memset(buf, 0xAA, sizeof(buf));
    n = nsw_escan_result_build(buf, sizeof(buf), 0x1234);
    flen = nsw_event_frame_build(frame, sizeof(frame), 0x2a, 0x3a, 69, 8,
                                 buf, n);
    assert(flen == 88 + 165);
    assert(flen == 253);
    assert(nsw_f2_read_span(flen) == 256);
    assert(nsw_le16_get(frame) == 253);
    assert(nsw_le16_get(frame + 2) == (uint16_t)~253);
    assert(frame[4] == 0x2a && frame[5] == 1 && frame[6] == 0 && frame[7] == 12);
    assert(frame[8] == 0 && frame[9] == 0x3a && frame[10] == 0 && frame[11] == 0);
    assert(frame[12] == 0x20 && frame[13] == 0 && frame[14] == 0 && frame[15] == 0);
    assert(memcmp(frame + 16, "\x02\x00\x00\x00\x00\x01", 6) == 0);
    assert(memcmp(frame + 22, "\x02\x1a\x2b\x3c\x4d\x5e", 6) == 0);
    assert(frame[28] == 0x88 && frame[29] == 0x6c); /* ETH_P_LINK_CTL */
    assert(frame[30] == 0 && frame[31] == 1);        /* brcm subtype */
    assert(frame[34] == 0);
    assert(frame[35] == 0x00 && frame[36] == 0x10 && frame[37] == 0x18);
    assert(frame[38] == 0 && frame[39] == 1);        /* usr_subtype event */
    assert(frame[40] == 0 && frame[41] == 2);        /* msg version BE16 */
    assert(frame[44] == 0 && frame[45] == 0 && frame[46] == 0 && frame[47] == 69);
    assert(frame[48] == 0 && frame[49] == 0 && frame[50] == 0 && frame[51] == 8);
    assert(frame[60] == 0 && frame[61] == 0 && frame[62] == 0 && frame[63] == 165);
    assert(memcmp(frame + 64, "\x02\x1a\x2b\x3c\x4d\x5e", 6) == 0);
    assert(memcmp(frame + 70, "wlan0", 5) == 0);
    assert(frame[86] == 0 && frame[87] == 0);
    assert(memcmp(frame + 88, buf, n) == 0);

    /* Success completion event with no payload. */
    flen = nsw_event_frame_build(frame, sizeof(frame), 0x2b, 0x3a, 69, 0,
                                 NULL, 0);
    assert(flen == 88);
    assert(nsw_f2_read_span(flen) == 88);
    assert(nsw_le16_get(frame) == 88);
    assert(frame[5] == 1 && frame[7] == 12);
    assert(frame[47] == 69 && frame[51] == 0);
    assert(frame[60] == 0 && frame[61] == 0 && frame[62] == 0 && frame[63] == 0);
    assert(nsw_event_frame_build(frame, 87, 0x2b, 0x3a, 69, 0, NULL, 0) == 0);
    assert(nsw_event_frame_build(frame, sizeof(frame), 0x2b, 0x3a, 69, 0,
                                 NULL, 0x10000) == 0);
    puts("PASS: SDIO F2 read span, chanspec list, CLM parsing and escan event frames");
    return 0;
}
