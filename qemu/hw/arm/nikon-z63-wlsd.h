/*
 * Nikon Z 6III -- the SDIO host Linux uses for the wireless module.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 *
 * Linux's device tree has `sdhci@0x17830000` (compatible "nikon,xxx-sdhci",
 * 0x300 bytes, SPI 97-99, 4-bit, fixed 1.8 V, non-removable) with a Broadcom
 * SDIO child, and the boot's S01-create-devices skips it on purpose; the
 * camera applications load sdhci-nikon.ko once they run, which they first
 * did when the MCU peer let the start-up proceed. The RTOS never touches
 * this block.
 *
 * The register file is an SDHCI one. sdhci-nikon.ko is a thin wrapper
 * around the kernel's SDHCI core; on the standard set it names only Power
 * Control (+0x29), Clock (+0x2c), Interrupt Status (+0x30) and Host
 * Control 2 (+0x3e), and leaves the rest to the core. So the standard
 * 0x100 bytes are QEMU's own generic SDHCI (hw/sd/sdhci.c, spec 3.00, its
 * default capabilities), with a BCM43455 SDIO WiFi card (nikon-sdio-wifi)
 * on its bus. That card model is partial: it answers enumeration,
 * CCCR/FBR/CIS, the Function 1 register window and the Broadcom backplane,
 * and provides the 768 KiB ARM CR4 TCM RAM that brcmfmac downloads the
 * firmware image into. In the Linux guest brcmfmac binds, reads the
 * ChipCommon ID (BCM4345/6), downloads the real cyfmac43455-sdio.bin/.txt
 * image into RAM, writes the boot vector and resets/activates CR4; it then
 * stops at the first Function 2 iovar because SDPCM is not modelled (the
 * card never raises a card interrupt, F2 writes are discarded and F2 reads
 * return zero). The downloaded firmware is not executed. See
 * hw/sd/nikon-sdio-wifi.h for the boundary and hw/sd/sd.c (included
 * implementation) for the Linux driver steps each register serves. The
 * capability word is QEMU's default, a declared choice.
 *
 * sdhci-nikon.ko quotes its dma-offset property (two records: DRAM
 * 0xa00000000 -> 0x40000000 and BUFFER_EXT 0x840000000 -> 0x80000000) and
 * translates every ADMA descriptor address with nikon_phys_to_dma(). The
 * SDHCI therefore gets a dma IOMMU view below that maps the two 32-bit
 * windows back before QEMU's ADMA engine touches system memory. Without
 * it the first CMD53 data transfer traps as an unmodelled read.
 *
 * The vendor words above the standard set are storage, and only the ones
 * sdhci-nikon.ko names (host->ioaddr is held at host+0x18):
 *
 *   +0x108 +0x114   read and written (set_clock / voltage switch)
 *   +0x124          written
 *   +0x200 = 0, +0x20c = 0x3f, +0x208 = 8, +0x210 = 6, +0x230 = 1
 *                   written in that order by sdhci_nikon_probe, 0xad0..0xb28
 *
 * which is the same vendor layout the RTOS's SD host at 0x17820000 has
 * (nikon-z63-storage.h): the same IP. Anything else above +0x100 stops.
 */

#ifndef HW_ARM_NIKON_Z63_WLSD_H
#define HW_ARM_NIKON_Z63_WLSD_H

#include "qemu/osdep.h"
#include "system/memory.h"
#include "qemu/module.h"
#include "hw/sd/sd.h"
#include "hw/sd/sdhci.h"
#include "hw/sd/nikon-sdio-wifi.h"

/* The WLSD host is a 32-bit ADMA master behind Nikon's dma-offset swiotlb
 * (drivers/mmc/host/sdhci.c: nikon_phys_to_dma).  The Zf device tree's
 * dma-offset property for sdhci@0x17830000 maps DRAM at 0xa00000000 to
 * 0x40000000..0x80000000 and BUFFER_EXT at 0x840000000 to
 * 0x80000000..0x100000000.  Without translating the descriptor address back,
 * the first CMD53 data transfer traps in the unmodeled memory region. */
#define TYPE_WLSD_DMA "nikon-z63-wlsd-dma"

typedef struct WlsdDma {
    IOMMUMemoryRegion parent;
    uint64_t mapped, rejected, accesses;
} WlsdDma;

static uint64_t wlsd_dma_page_size(IOMMUMemoryRegion *mr)
{
    return 64;
}

static IOMMUTLBEntry wlsd_dma_translate(IOMMUMemoryRegion *mr, hwaddr addr,
                                        IOMMUAccessFlags flags, int index)
{
    WlsdDma *view = container_of(mr, WlsdDma, parent);
    hwaddr page = addr & ~(hwaddr)63;
    IOMMUTLBEntry entry = {
        .target_as = &address_space_memory,
        .iova = page,
        .addr_mask = 63,
        .perm = IOMMU_NONE,
    };

    view->accesses++;
    if (page >= 0x40000000 && page < 0x80000000) {
        entry.translated_addr = 0xa00000000ULL + (page - 0x40000000ULL);
    } else if (page >= 0x80000000 && page < 0x100000000ULL) {
        entry.translated_addr = 0x840000000ULL + (page - 0x80000000ULL);
    } else {
        view->rejected++;
        return entry;
    }
    entry.perm = IOMMU_RW;
    view->mapped++;
    return entry;
}

static void wlsd_dma_class_init(ObjectClass *klass, const void *data)
{
    IOMMUMemoryRegionClass *imrc = IOMMU_MEMORY_REGION_CLASS(klass);

    imrc->translate = wlsd_dma_translate;
    imrc->get_min_page_size = wlsd_dma_page_size;
}

static const TypeInfo wlsd_dma_type = {
    .name = TYPE_WLSD_DMA,
    .parent = TYPE_IOMMU_MEMORY_REGION,
    .instance_size = sizeof(WlsdDma),
    .class_init = wlsd_dma_class_init,
};

static void wlsd_dma_register_types(void)
{
    type_register_static(&wlsd_dma_type);
}
type_init(wlsd_dma_register_types)

#define Z63_WLSD_BASE       0x17830000ULL
#define Z63_WLSD_STD        0x100
#define Z63_WLSD_VENDOR     0x200   /* +0x100 .. +0x2ff */
#define Z63_WLSD_SPI        97      /* first of the node's three lines */

/* Relative to +0x100. */
static const uint16_t z63_wlsd_vendor_offsets[] = {
    0x008, 0x014, 0x024, 0x100, 0x108, 0x10c, 0x110, 0x130,
};

static void z63_wlsd_init(Object *owner, MemoryRegion *sysmem,
                          DeviceState *gic, Z63RegWindow *vendor)
{
    DeviceState *sd = qdev_new(TYPE_SYSBUS_SDHCI);
    WlsdDma *view = g_new0(WlsdDma, 1);

    memory_region_init_iommu(view, sizeof(*view), TYPE_WLSD_DMA,
                             owner, "wlsd-sdio-dma", UINT64_MAX);
    object_property_add_child(owner, "wlsd-sdio-host", OBJECT(sd));
    object_property_set_link(OBJECT(sd), "dma", OBJECT(view), &error_fatal);
    qdev_prop_set_uint8(sd, "sd-spec-version", 3);
    sysbus_realize_and_unref(SYS_BUS_DEVICE(sd), &error_fatal);
    sysbus_mmio_map(SYS_BUS_DEVICE(sd), 0, Z63_WLSD_BASE);
    sysbus_connect_irq(SYS_BUS_DEVICE(sd), 0,
                       qdev_get_gpio_in(gic, Z63_GIC_SPI(Z63_WLSD_SPI)));
    DeviceState *card = qdev_new(TYPE_NIKON_SDIO_WIFI);
    qdev_realize_and_unref(card, qdev_get_child_bus(sd, "sd-bus"),
                           &error_fatal);
    qdev_connect_gpio_out(card, 0,
                          qdev_get_gpio_in_named(sd, "card-int", 0));
    sdbus_set_inserted(&SYSBUS_SDHCI(sd)->sdbus, true);
    z63_regwindow_init(owner, sysmem, vendor, "WLSD-VENDOR",
                       Z63_WLSD_BASE + Z63_WLSD_STD, Z63_WLSD_VENDOR,
                       z63_wlsd_vendor_offsets,
                       ARRAY_SIZE(z63_wlsd_vendor_offsets));
}

#endif /* HW_ARM_NIKON_Z63_WLSD_H */
