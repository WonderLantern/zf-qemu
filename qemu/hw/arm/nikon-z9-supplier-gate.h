/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Admission predicate for the engine 0x1542 video supplier word.
 *
 * Zf C3.01 builds this word as a packed field: a 7-bit feature mask in
 * bits 8..14 plus two low state bits (10b while enabling). Observations
 * from replay and EG disassembly: 0x202 during setup, 0xA02 at recording
 * start (mask 0x0A) and 0x202 again afterwards; the settled value is 0x2.
 * The 0x3802/0x3801 words seen around preview/stop transitions carry mask
 * 0x38 (word bit 9 clear) and are written when this gate is not gating
 * frames. Accept the settled word and any word whose feature mask carries
 * bit 1 (word bit 9); reject other unbound values here. */
#ifndef NIKON_Z9_SUPPLIER_GATE_H
#define NIKON_Z9_SUPPLIER_GATE_H

#include <stdbool.h>
#include <stdint.h>

static inline bool nikon_z9_supplier_gate_accepts(uint32_t word)
{
    return word == 0x2u || (word & 0x200u) != 0;
}

#endif
