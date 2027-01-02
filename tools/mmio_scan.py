#!/usr/bin/env python3
"""Rank Zf EG image references to SoC MMIO pages (offline static analysis).

Adapted from WonderLantern/z63-qemu z63-tools/mmio_scan.py
(GPL-2.0-or-later).  The scanner decodes AArch64 MOVZ/MOVK runs, ADRP and
literal-pool loads for absolute addresses in the peripheral band; counts are
per 4 KiB page and per materialisation site.  The board address map is parsed
from a board C file so the gap list follows modelled regions.

Limits (stated in the source, not a census):
- A count measures how often an absolute address is built, not how often the
  block is used; a base kept in a struct shows up once.
- Initialised .data pointers are only visible when --data/--data-base are
  supplied (for example a Zf SOLID_RWDATA region file).
- Treat output as a ranking of leads; an unlisted page is not necessarily
  unused.
"""
import argparse
import bisect
import collections
import json
import pathlib
import re
import struct
import sys

DEFAULT_IMAGE_BASE = 0x40160000
DEFAULT_BAND = (0x08000000, 0x20000000)


def parse_range(text):
    try:
        lo, hi = text.split(':', 1)
        return int(lo, 0), int(hi, 0)
    except Exception as exc:
        raise argparse.ArgumentTypeError('expected LO:HI') from exc


def parse_text_range(text):
    try:
        offset, length = text.split(':', 1)
        offset = int(offset, 0)
        length = int(length, 0)
    except Exception as exc:
        raise argparse.ArgumentTypeError('expected OFFSET:LENGTH') from exc
    if offset < 0 or length < 0:
        raise argparse.ArgumentTypeError('range values must be non-negative')
    return offset, length


def _board_files(paths):
    if isinstance(paths, (str, pathlib.Path)):
        paths = [paths]
    for item in paths:
        path = pathlib.Path(item)
        if path.is_dir():
            for child in sorted(path.glob('nikon-*.h')) + sorted(path.glob('nikon-*.c')):
                yield child
        else:
            yield path


def board_regions(paths, band):
    """Return sorted (name, base) pairs for board address constants in band."""
    defs = {}
    picked = []
    for path in _board_files(paths):
        text = path.read_text(encoding='utf-8')
        for m in re.finditer(r'#define\s+(\w+)\s+(0x[0-9a-fA-F]+)(?:ULL|UL|U)?\b', text):
            defs[m.group(1)] = int(m.group(2), 16)
        for m in re.finditer(r'#define\s+(\w+)\s+\(([^)]*)\)', text):
            expr = m.group(2).replace('MiB', '*1048576').replace('KiB', '*1024')
            try:
                defs[m.group(1)] = int(eval(expr, {'__builtins__': {}}, dict(defs)))
            except Exception:
                pass
        for n, v in list(defs.items()):
            if band[0] <= v < band[1] and ('BASE' in n or 'MAGIC' in n or 'ENTRY' in n):
                picked.append((v, n))
        for m in re.finditer(r'(\w+)\s*\[[^\]]*\]\s*=\s*\{([^}]*)\}', text):
            name = m.group(1)
            for hexv in re.findall(r'0x[0-9a-fA-F]{6,9}', m.group(2)):
                v = int(hexv, 16)
                if band[0] <= v < band[1]:
                    picked.append((v, name + '[]'))
    # Re-emit definitions whose value came from a later file's constant.
    for n, v in list(defs.items()):
        if band[0] <= v < band[1] and ('BASE' in n or 'MAGIC' in n or 'ENTRY' in n):
            picked.append((v, n))
    return [(n, v) for v, n in sorted(set(picked))]


def data_pointers(path, data_base, band):
    """page -> {VA holding an aligned 64-bit pointer into that page}."""
    d = pathlib.Path(path).read_bytes()
    out = collections.defaultdict(set)
    for pos in range(0, len(d) - 7, 8):
        v = struct.unpack_from('<Q', d, pos)[0]
        if band[0] <= v < band[1] and v % 4 == 0:
            out[v & ~0xfff].add(data_base + pos)
    return out


def sites(path, image_base, band, text_range=None):
    """page -> {code VA where an address materialisation starts}."""
    d = pathlib.Path(path).read_bytes()
    lo, hi = text_range if text_range is not None else (0, len(d))
    hi = min(hi, len(d))
    out = collections.defaultdict(set)
    wide = {}
    start = {}
    pending = {}
    for off in range(lo, max(lo, hi - 3), 4):
        w = struct.unpack_from('<I', d, off)[0]
        va = image_base + off
        value = None
        rd = None
        if (w & 0x7f800000) == 0x52800000:                 # MOVZ
            rd = w & 0x1f
            wide[rd] = ((w >> 5) & 0xffff) << (16 * ((w >> 21) & 3))
            start[rd] = va
            value = wide[rd]
        elif (w & 0x7f800000) == 0x72800000:               # MOVK
            rd = w & 0x1f
            shift = 16 * ((w >> 21) & 3)
            wide[rd] = (wide.get(rd, 0) & ~(0xffff << shift)) | \
                       (((w >> 5) & 0xffff) << shift)
            start.setdefault(rd, va)
            value = wide[rd]
        elif (w & 0x9f000000) == 0x90000000:               # ADRP
            rd = w & 0x1f
            imm = (((w >> 5) & 0x7ffff) << 2) | ((w >> 29) & 3)
            if imm >> 20:
                imm -= 1 << 21
            wide[rd] = (va & ~0xfff) + imm * 4096
            start[rd] = va
            value = wide[rd]
        elif (w & 0xff000000) == 0x58000000:               # LDR X literal
            rd = w & 0x1f
            imm = (w >> 5) & 0x7ffff
            if imm >> 18:
                imm -= 1 << 19
            pool = va + imm * 4 - image_base
            if 0 <= pool + 8 <= len(d):
                value = struct.unpack_from('<Q', d, pool)[0]
                start[rd] = va
        elif (w & 0xff000000) == 0x18000000:               # LDR W literal
            rd = w & 0x1f
            imm = (w >> 5) & 0x7ffff
            if imm >> 18:
                imm -= 1 << 19
            pool = va + imm * 4 - image_base
            if 0 <= pool + 4 <= len(d):
                value = struct.unpack_from('<I', d, pool)[0]
                start[rd] = va
        if value is not None:
            pending[rd] = (value, start.get(rd, va))
        elif rd is not None:
            pending.pop(rd, None)
        for reg, (v, site) in list(pending.items()):
            if reg == rd:
                continue
            if band[0] <= v < band[1] and v % 4 == 0:
                out[v & ~0xfff].add(site)
            pending.pop(reg)
    for reg, (v, site) in pending.items():
        if band[0] <= v < band[1] and v % 4 == 0:
            out[v & ~0xfff].add(site)
    return out


def covered(page, regions, bases, span):
    i = bisect.bisect_right(bases, page) - 1
    if i < 0 or page - bases[i] > span:
        return None
    name, base = regions[i]
    return name if base & ~0xfff == page else name + '+'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('image')
    ap.add_argument('--board', action='append', default=None,
                    help='board C/header file or directory (repeatable; default '
                         'qemu/hw/arm, parsing nikon-*.h and nikon-*.c)')
    ap.add_argument('--image-base', type=lambda s: int(s, 0), default=DEFAULT_IMAGE_BASE)
    ap.add_argument('--band', type=parse_range, default=DEFAULT_BAND)
    ap.add_argument('--text', type=parse_text_range, default=None,
                    help='code file OFFSET:LENGTH (default: whole image)')
    ap.add_argument('--data', default=None,
                    help='initialised data file (for example a SOLID_RWDATA region)')
    ap.add_argument('--data-base', type=lambda s: int(s, 0), default=0xa02800000,
                    help='VA corresponding to offset 0 of --data')
    ap.add_argument('--span', type=lambda s: int(s, 0), default=0x100000,
                    help='how far above a board base a page still counts as covered')
    ap.add_argument('--top', type=int, default=40)
    ap.add_argument('--json', dest='json_path')
    args = ap.parse_args(argv)
    if not args.band[0] < args.band[1]:
        ap.error('--band LO must be below HI')
    if args.top < 1:
        ap.error('--top must be >= 1')
    try:
        regions = board_regions(args.board or ['qemu/hw/arm'], args.band)
    except OSError as exc:
        ap.error(f'cannot read board source: {exc}')
    bases = [b for _n, b in regions]
    text_range = None
    if args.text is not None:
        text_offset, text_length = args.text
        text_range = (text_offset, text_offset + text_length)
    pages = sites(args.image, args.image_base, args.band, text_range)
    pointers = data_pointers(args.data, args.data_base, args.band) if args.data else {}
    rows = sorted(((len(r), p, covered(p, regions, bases, args.span))
                   for p, r in pages.items()), reverse=True)
    pointer_only = sorted(p for p in pointers if p not in pages)
    gaps = [r for r in rows if r[2] is None]
    print('board regions in the band : %d' % len(regions))
    print('MMIO pages referenced     : %d' % len(rows))
    print('covered by a region       : %d' % (len(rows) - len(gaps)))
    print('not covered               : %d' % len(gaps))
    print('\n%-7s %-13s %s' % ('sites', 'page', 'nearest board region'))
    for n, page, name in rows[:args.top]:
        print('%-7d %#011x %s' % (n, page, name or '-'))
    if args.data:
        print('\npages reached only through an initialised .data pointer, so '
              'invisible to the text scan: %d' % len(pointer_only))
        for page in pointer_only[:args.top]:
            holders = sorted(pointers[page])
            print('%-7s %#011x %-22s held at %s'
                  % ('ptr', page, covered(page, regions, bases, args.span) or '-',
                     ', '.join('%#x' % h for h in holders[:3])))
    if args.json_path:
        payload = {
            'image': str(args.image),
            'image_base': hex(args.image_base),
            'band': [hex(args.band[0]), hex(args.band[1])],
            'text_range': list(args.text) if args.text else None,
            'data': str(args.data) if args.data else None,
            'data_base': hex(args.data_base) if args.data else None,
            'regions': [{'name': n, 'base': hex(b)} for n, b in regions],
            'pages': [{'page': hex(p), 'sites': n, 'region': c} for n, p, c in rows],
            'pointer_only': [{'page': hex(p),
                              'region': covered(p, regions, bases, args.span),
                              'held_at': ['%#x' % h for h in sorted(pointers[p])]}
                             for p in pointer_only],
        }
        pathlib.Path(args.json_path).write_text(json.dumps(payload, indent=1) + '\n',
                                                 encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
