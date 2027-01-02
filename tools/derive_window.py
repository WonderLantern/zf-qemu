#!/usr/bin/env python3
"""Derive a const-window register offset set from a Zf Ghidra SQLite export.

Pilot port of the Z63 handle_offsets/make_window idea to the Zf shared Ghidra
export, currently implementing the --const-window shape: the firmware
materialises a full window address in registers (MOV/MOVK chains) and then
accesses [base,#imm]. A forward may-analysis dataflow runs over the
instruction graph rebuilt from the Ghidra instruction text; branches and
CSEL joins are handled (not an address-order linear scan). The tool is read-
only: it opens the SQLite database in read-only mode and writes only the
explicit output files requested.

The dataflow drops registers whose definition cannot be proven (loop-indexed
bases, register-offset memory forms) and does not clear caller-saved registers
on calls, so the reported offsets are a candidate/lower-bound set rather than
a complete tripwire; verify them against the firmware before modelling.
"""
import argparse
import collections
import json
from pathlib import Path
import re
import sqlite3
import sys

IMM = r'(-?(?:0x[0-9a-f]+|[0-9]+))'
MOV_IMM = re.compile(r'^movz?\s+([wx]\d+),\s*#' + IMM + r'$')
MOVK = re.compile(r'^movk\s+([wx]\d+),\s*#' + IMM + r'(?:,\s*lsl\s*#(\d+))?$')
MOV_REG = re.compile(r'^mov\s+([wx]\d+),\s*([wx]\d+)$')
ADD_IMM = re.compile(r'^(add|sub)\s+(x\d+),\s*(x\d+),\s*#' + IMM + r'(?:,\s*lsl\s*#(\d+))?$')
ADD_REG = re.compile(r'^(add|sub)\s+(x\d+),\s*(x\d+),\s*([wx]\d+)(?:,\s*(?:lsl|uxtw|sxtw)\s*#?(\d+))?$')
CSEL = re.compile(r'^(csel|csinc|csinv|csneg)\s+([wx]\d+),\s*([wx]\d+),\s*([wx]\d+),')
MEM = re.compile(r'^(ldr|str|ldur|stur|ldrb|strb|ldrh|strh|ldp|stp|ldar|stlr)\s+(.*)$')
DEFS = re.compile(r'^[a-z][a-z0-9.]*\s+([wx]\d+)')
BRANCH = re.compile(r'^b(?:\.([a-z]+))?\s+0x([0-9a-f]+)$')
COND_BR = re.compile(r'^(cbz|cbnz|tbz|tbnz)\s+.*,\s*(0x[0-9a-f]+)$')
CALL_B = re.compile(r'^bl?\s+(?:sub_|loc_)?(0x[0-9a-f]+)$')


def reg_x(name):
    return 'X' + name.upper()[1:]


def value(text):
    return int(text, 16) if text.lower().lstrip('-').startswith('0x') else int(text)


def parse_mem(text):
    m = MEM.match(text)
    if not m:
        return None
    op, rest = m.groups()
    left = rest.find('[')
    right = rest.find(']', left)
    if left < 0 or right < 0:
        return None
    before = [p.strip() for p in rest[:left].strip().rstrip(',').split(',') if p.strip()]
    inside = [p.strip() for p in rest[left + 1:right].split(',') if p.strip()]
    after = rest[right + 1:].strip()
    if not before or not inside:
        return None
    if len(inside) > 1 and inside[1].startswith('#'):
        off = value(inside[1][1:].strip())
    elif len(inside) == 1:
        off = 0
    else:
        off = None  # register-offset forms are not tracked by this pilot
    post = None
    if after.startswith(','):
        tail = after[1:].strip().lstrip('#')
        if tail:
            try:
                post = value(tail)
            except ValueError:
                post = None
    return {'op': op, 'before': before, 'rn': reg_x(inside[0]), 'off': off, 'post': post}


def branch_successors(text, address, index):
    b = BRANCH.match(text)
    if b:
        target = int(b.group(2), 16)
        if b.group(1) is None:
            return [target] if target in index else []
        out = [target] if target in index else []
        nxt = address + 4
        if nxt in index:
            out.append(nxt)
        return out
    c = COND_BR.match(text)
    if c:
        target = int(c.group(2), 16)
        out = [target] if target in index else []
        nxt = address + 4
        if nxt in index:
            out.append(nxt)
        return out
    if text.startswith(('bl ', 'bl.')):
        nxt = address + 4
        return [nxt] if nxt in index else []
    if text.startswith(('b ', 'b.')) and CALL_B.match(text):
        nxt = address + 4
        return [nxt] if nxt in index else []
    if re.match(r'^(ret|br|brk|hlt|svc|hvc|smc)\b', text):
        return []
    nxt = address + 4
    return [nxt] if nxt in index else []


def join(older, newer):
    out = []
    for da, db in zip(older, newer):
        merged = dict(da)
        for key, val in db.items():
            if key in merged:
                if isinstance(val, frozenset):
                    merged[key] = merged[key] | val
                elif merged[key] != val:
                    del merged[key]
            else:
                merged[key] = val
        out.append(merged)
    return tuple(out)


def analyze_function(fid, items, window, limit):
    lo_w, hi_w = window
    addresses = [a for a, _ in items]
    index = {a: i for i, a in enumerate(addresses)}
    text_by_addr = {a: t for a, t in items}
    hits = collections.defaultdict(set)
    entry = addresses[0]
    state = {entry: ({}, {})}
    work = [entry]
    seen = collections.Counter()
    while work:
        address = work.pop()
        seen[address] += 1
        if seen[address] > 64:
            continue
        base, const = state[address]
        base = dict(base)
        const = dict(const)
        text = text_by_addr[address]
        mem = parse_mem(text)
        handled = False
        if mem and mem['off'] is not None:
            handled = True
            op, rn, off, post = mem['op'], mem['rn'], mem['off'], mem['post']
            if rn in base:
                kind = 'w' if op.startswith('s') else 'r'
                for b in base[rn]:
                    total = b + off
                    if 0 <= total < limit:
                        hits[total].add((fid, address, kind))
                if post is not None:
                    base[rn] = frozenset(b + post for b in base[rn])
            if op.startswith('l'):
                for reg in mem['before']:
                    if re.match(r'^[wx]\d+$', reg):
                        base.pop(reg_x(reg), None)
                        const.pop(reg_x(reg), None)
        if not handled:
            m = MOV_IMM.match(text)
            if m:
                reg = reg_x(m.group(1))
                const[reg] = value(m.group(2))
                base.pop(reg, None)
                handled = True
            m = MOVK.match(text)
            if not handled and m:
                reg = reg_x(m.group(1))
                imm, shift = value(m.group(2)), int(m.group(3) or 0)
                if reg in const:
                    const[reg] = (const[reg] & ~(0xffff << shift)) | (imm << shift)
                base.pop(reg, None)
                handled = True
            m = MOV_REG.match(text)
            if not handled and m:
                dst, src = reg_x(m.group(1)), reg_x(m.group(2))
                for d in (base, const):
                    if src in d:
                        d[dst] = d[src]
                    else:
                        d.pop(dst, None)
                handled = True
            m = ADD_IMM.match(text)
            if not handled and m:
                op, dst, src, imm, shift = m.groups()
                dst, src = reg_x(dst), reg_x(src)
                k = value(imm) << (int(shift) if shift else 0)
                if op == 'sub':
                    k = -k
                if src in base:
                    base[dst] = frozenset(b + k for b in base[src])
                else:
                    base.pop(dst, None)
                if src in const:
                    const[dst] = const[src] + k
                else:
                    const.pop(dst, None)
                handled = True
            m = ADD_REG.match(text)
            if not handled and m:
                op, dst, rn, rm, shift = m.groups()
                dst, rn, rm = reg_x(dst), reg_x(rn), reg_x(rm)
                k = None
                if rm in const:
                    k = const[rm] << (int(shift) if shift else 0)
                    if op == 'sub':
                        k = -k
                if rn in base and k is not None:
                    base[dst] = frozenset(b + k for b in base[rn])
                elif rm in base and rn in const and op == 'add':
                    base[dst] = frozenset(b + const[rn] for b in base[rm])
                else:
                    base.pop(dst, None)
                const.pop(dst, None)
                handled = True
            m = CSEL.match(text)
            if not handled and m:
                dst, rn, rm = reg_x(m.group(2)), reg_x(m.group(3)), reg_x(m.group(4))
                if rn in base and rm in base:
                    base[dst] = base[rn] | base[rm]
                else:
                    base.pop(dst, None)
                const.pop(dst, None)
                handled = True
        if not handled:
            m = DEFS.match(text)
            if m:
                reg = reg_x(m.group(1))
                base.pop(reg, None)
                const.pop(reg, None)
        if lo_w <= hi_w:
            for reg, val in list(const.items()):
                if lo_w <= val < hi_w:
                    off = val - lo_w
                    hits[off].add((fid, address, 'c'))
                    base[reg] = frozenset({off})
        out = (base, const)
        for target in branch_successors(text, address, index):
            if target not in index:
                continue
            if target in state:
                merged = join(state[target], out)
                if merged != state[target]:
                    state[target] = merged
                    work.append(target)
            else:
                state[target] = out
                work.append(target)
    return hits


def load_functions(conn, lo, hi, include_orphans=True):
    lo_s, hi_s = format(lo, '08x'), format(hi, '08x')
    rows = conn.execute(
        'SELECT address,function_entry,instruction FROM instructions '
        'WHERE address>=? AND address<? ORDER BY address', (lo_s, hi_s)).fetchall()
    functions = collections.defaultdict(list)
    orphans = []
    for address, entry, text in rows:
        addr = int(address, 16)
        norm = ' '.join(text.lower().split())
        if entry:
            functions[entry].append((addr, norm))
        else:
            orphans.append((addr, norm))
    if include_orphans and orphans:
        group = []
        last = None
        for addr, text in orphans:
            if last is not None and addr != last + 4:
                functions['orphan:%08x' % group[0][0]] = group
                group = []
            group.append((addr, text))
            last = addr
        if group:
            functions['orphan:%08x' % group[0][0]] = group
    return functions


def derive(sqlite_path, lo, hi, window, limit=None, include_orphans=True):
    lo_w, hi_w = window
    if hi <= lo:
        raise ValueError('code range end must be greater than start')
    if hi_w <= lo_w:
        raise ValueError('const-window end must be greater than start')
    if limit is None:
        limit = hi_w - lo_w
    if limit <= 0:
        raise ValueError('limit must be positive')
    uri = 'file:' + str(Path(sqlite_path)) + '?mode=ro'
    conn = sqlite3.connect(uri, uri=True)
    try:
        functions = load_functions(conn, lo, hi, include_orphans)
    finally:
        conn.close()
    if not functions:
        raise ValueError('no instructions in the requested code range')
    hits = collections.defaultdict(set)
    function_count = 0
    for fid, items in sorted(functions.items()):
        if not items:
            continue
        function_count += 1
        for off, values in analyze_function(fid, items, window, limit).items():
            hits[off].update(values)
    offsets = {}
    for off in sorted(hits):
        entries = hits[off]
        offsets[hex(off)] = {
            'kinds': sorted({kind for _, _, kind in entries}),
            'funcs': sorted({fid if fid.startswith('orphan:') else hex(int(fid, 16))
                             for fid, _, _ in entries}),
        }
    return {
        'mode': 'const-window',
        'const_window': [hex(lo_w), hex(hi_w)],
        'code_range': [hex(lo), hex(hi)],
        'limit': limit,
        'functions': function_count,
        'orphans': sorted(fid for fid in functions if fid.startswith('orphan:')),
        'offsets': offsets,
    }


def render_text(report):
    lines = [
        '%d distinct offsets materialised in [%s,%s) below %#x, from %d functions in [%s,%s)' % (
            len(report['offsets']), report['const_window'][0], report['const_window'][1],
            report['limit'], report['functions'], report['code_range'][0], report['code_range'][1]),
    ]
    if report['orphans']:
        lines.append('orphan instruction groups: ' + ', '.join(report['orphans']))
    for off, value in report['offsets'].items():
        lines.append('  +%-8s %-4s %d fn' % (off, ''.join(value['kinds']), len(value['funcs'])))
    return '\n'.join(lines)


def render_header(report, name, macro, base, note=''):
    all_offsets = sorted(int(k, 16) for k in report['offsets'])
    aligned = [o for o in all_offsets if not (o & 3)]
    unaligned = [o for o in all_offsets if o & 3]
    guard = 'HW_ARM_' + macro.upper() + '_H'
    lname = name.lower().replace('-', '_')
    rows = []
    for i in range(0, len(aligned), 8):
        rows.append('    ' + ' '.join('0x%04x,' % o for o in aligned[i:i + 8]))
    highest = ('0x%x' % aligned[-1]) if aligned else 'none'
    lines = [
        '/*',
        ' * %s window at %#x.' % (name, base),
        ' *',
        ' * SPDX-License-Identifier: GPL-2.0-or-later',
        ' *',
        ' * Generated by tools/derive_window.py (const-window pilot) from Ghidra',
        ' * export instructions in [%s, %s).' % (report['code_range'][0], report['code_range'][1]),
        ' * %d offsets, highest %s, from %d functions.' % (len(aligned), highest, report['functions']),
    ]
    if unaligned:
        lines.append(' * %d unaligned offsets were excluded: %s' % (
            len(unaligned), ', '.join('0x%x' % o for o in unaligned)))
    if note:
        lines.append(' * ' + note)
    lines += [
        ' *',
        ' * The offset set is a firmware-derived candidate/lower bound, not a complete',
        ' * tripwire: register definitions that cannot be proven are dropped (for',
        ' * example loop-indexed bases and register-offset forms), and no device',
        ' * semantics are claimed. Verify against the firmware before modelling.',
        ' */',
        '',
        '#ifndef ' + guard,
        '#define ' + guard,
        '',
        '#define %s_BASE    %#xULL' % (macro, base),
        '',
        'static const uint16_t %s_offsets[] = {' % lname,
        *rows,
        '};',
        '',
        '#endif /* %s */' % guard,
        '',
    ]
    return '\n'.join(lines)


def write_new(path, text):
    with open(path, 'x', encoding='utf-8') as stream:
        stream.write(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sqlite', required=True, help='Ghidra search-index SQLite database')
    parser.add_argument('--range', nargs=2, metavar=('LO', 'HI'), required=True,
                        help='code address range (end exclusive)')
    parser.add_argument('--const-window', nargs=2, metavar=('LO', 'HI'), required=True,
                        help='register window address range (end exclusive)')
    parser.add_argument('--limit', type=lambda v: int(v, 0), default=None)
    parser.add_argument('--no-orphans', action='store_true',
                        help='ignore instructions without a function_entry')
    parser.add_argument('--json', action='store_true', help='print the report as JSON')
    parser.add_argument('--offset-json', metavar='NEW_FILE')
    parser.add_argument('--header', metavar='NEW_FILE')
    parser.add_argument('--name', default='window')
    parser.add_argument('--macro', default='ZF_WINDOW')
    parser.add_argument('--base', type=lambda v: int(v, 0), default=None)
    parser.add_argument('--note', default='')
    args = parser.parse_args()
    try:
        lo, hi = (int(v, 0) for v in args.range)
        wlo, whi = (int(v, 0) for v in args.const_window)
        report = derive(args.sqlite, lo, hi, (wlo, whi), args.limit, not args.no_orphans)
        if args.offset_json:
            write_new(args.offset_json, json.dumps(report['offsets'], indent=1) + '\n')
        if args.header:
            base = args.base if args.base is not None else wlo
            write_new(args.header, render_header(report, args.name, args.macro, base, args.note))
    except (OSError, ValueError, sqlite3.Error) as exc:
        sys.exit(str(exc))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_text(report))


if __name__ == '__main__':
    main()
