#include <stdint.h>
#include <stdbool.h>
#include <assert.h>
#include <stdio.h>
#include "../qemu/hw/arm/nikon-z9-supplier-gate.h"

int main(void)
{
    /* Observed Zf C3.01 supplier words admitted by the gate: 0x202 setup,
     * 0x200 setup, 0xA02 recording start, 0x2 settled. The 0x3802/0x3801
     * preview/stop words carry mask 0x38 (bit 9 clear) and are not admitted
     * by this predicate. */
    assert(nikon_z9_supplier_gate_accepts(0x2u));
    assert(nikon_z9_supplier_gate_accepts(0x200u));
    assert(nikon_z9_supplier_gate_accepts(0x202u));
    assert(nikon_z9_supplier_gate_accepts(0xa02u));
    assert(!nikon_z9_supplier_gate_accepts(0u));
    assert(!nikon_z9_supplier_gate_accepts(0x1u));
    assert(!nikon_z9_supplier_gate_accepts(0x102u));
    assert(!nikon_z9_supplier_gate_accepts(0x400u));
    assert(!nikon_z9_supplier_gate_accepts(0x802u));
    assert(!nikon_z9_supplier_gate_accepts(0x3802u));
    assert(!nikon_z9_supplier_gate_accepts(0x3801u));
    for (unsigned mask = 0; mask < 0x80; mask++) {
        uint32_t word = (mask << 8) | 2u;
        assert(nikon_z9_supplier_gate_accepts(word) ==
               (mask == 0 || (mask & 2u) != 0));
    }
    puts("PASS: packed video supplier words accepted only with mask bit 1 or settled 0x2");
    return 0;
}
