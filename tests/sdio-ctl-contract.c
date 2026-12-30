
#include <stdint.h>
#include <stdbool.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "../qemu/hw/sd/nikon-sdio-wifi-ctl.h"

int main(void)
{
    uint8_t buf[1024];
    uint32_t n;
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

    puts("PASS: SDIO F2 read span, chanspec list and CLM chunk parsing");
    return 0;
}
