#!/usr/bin/env python3
"""Offline analyzer for an existing QEMU `-d exec` log.

Safety boundary:
- reads one existing log file line by line (never loads the whole file);
- never starts QEMU or any other process and opens no network connection;
- uses no built-in address map: regions and functions come only from the
  explicit JSON files passed with --regions / --functions;
- anything not covered by a supplied table is reported as "unclassified".

Regions JSON (also accepts a bare list):
    {"regions": [{"name": "kernel", "lo": "0x...", "hi": "0x...", "kernel": true},
                 {"name": "app", "lo": "0x...", "hi": "0x..."}]}
"lo"/"hi" accept integers or 0x-prefixed strings; ranges are [lo, hi).
"kernel": true marks ranges excluded from the non-kernel frontier.  If no
region carries kernel: true, the non-kernel frontier is reported unavailable.

Functions JSON (also accepts a bare list):
    {"functions": [{"name": "foo", "addr": "0x...", "end": "0x..."},
                   {"name": "bar", "addr": "0x...", "size": "0x..."}]}
"addr"/"start" is the function start; "end" or "size" defines its extent.
"""
import argparse
import bisect
import json
from pathlib import Path
import re
import sys

TRACE = re.compile(
    r'^Trace\s+\d+:\s+(?:0x)?[0-9a-fA-F]+\s+\[([0-9a-fA-F]+)/([0-9a-fA-F]+)/')


def _int_value(value, field):
    if isinstance(value, bool):
        raise ValueError(f'{field} must be an integer or hex string, not bool')
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip(), 0)
        except ValueError:
            raise ValueError(f'{field}: invalid integer {value!r}') from None
    raise ValueError(f'{field} must be an integer or hex string')


class RegionMap:
    def __init__(self, entries, supplied=True):
        clean = []
        for i, item in enumerate(entries):
            if not isinstance(item, dict):
                raise ValueError(f'regions[{i}] must be an object')
            name = item.get('name')
            if not isinstance(name, str) or not name or name == 'unclassified':
                raise ValueError(f'regions[{i}].name must be a non-empty name other than "unclassified"')
            lo = _int_value(item.get('lo'), f'regions[{i}].lo')
            hi = _int_value(item.get('hi'), f'regions[{i}].hi')
            if lo >= hi:
                raise ValueError(f'regions[{i}] ({name}): lo must be below hi')
            kernel = item.get('kernel', False)
            if not isinstance(kernel, bool):
                raise ValueError(f'regions[{i}].kernel must be true or false')
            clean.append({'name': name, 'lo': lo, 'hi': hi, 'kernel': kernel})
        clean.sort(key=lambda r: (r['lo'], r['hi']))
        for a, b in zip(clean, clean[1:]):
            if b['lo'] < a['hi']:
                raise ValueError(f'overlapping regions: {a["name"]} and {b["name"]}')
        self.entries = clean
        self.supplied = supplied
        self.starts = [r['lo'] for r in clean]
        self.has_kernel = any(r['kernel'] for r in clean)

    def classify(self, pc):
        if not self.entries:
            return None
        i = bisect.bisect_right(self.starts, pc) - 1
        if i >= 0:
            region = self.entries[i]
            if region['lo'] <= pc < region['hi']:
                return region
        return None


class FunctionMap:
    def __init__(self, entries, supplied=True):
        clean = []
        for i, item in enumerate(entries):
            if not isinstance(item, dict):
                raise ValueError(f'functions[{i}] must be an object')
            name = item.get('name')
            if not isinstance(name, str) or not name:
                raise ValueError(f'functions[{i}].name must be a non-empty string')
            start_value = item.get('addr', item.get('start'))
            start = _int_value(start_value, f'functions[{i}].addr')
            if 'end' in item:
                end = _int_value(item.get('end'), f'functions[{i}].end')
            elif 'size' in item:
                size = _int_value(item.get('size'), f'functions[{i}].size')
                end = start + size
            else:
                raise ValueError(f'functions[{i}] needs end or size')
            if end <= start:
                raise ValueError(f'functions[{i}] ({name}): end must be above addr')
            clean.append({'name': name, 'addr': start, 'end': end})
        clean.sort(key=lambda r: (r['addr'], r['end']))
        self.entries = clean
        self.supplied = supplied
        self.starts = [r['addr'] for r in clean]

    def name_of(self, pc):
        if not self.entries:
            return None
        i = bisect.bisect_right(self.starts, pc) - 1
        # The closest start at or below pc is the best candidate; if it does
        # not cover pc, walk back over any earlier overlapping entry.
        while i >= 0:
            entry = self.entries[i]
            if entry['addr'] <= pc < entry['end']:
                return entry['name']
            if entry['end'] <= pc:
                break
            i -= 1
        return None


def _load_json_items(path, key):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if isinstance(data, dict):
        items = data.get(key)
    else:
        items = data
    if not isinstance(items, list):
        raise ValueError(f'{path}: expected a JSON list or an object with a "{key}" list')
    return items


def load_regions(path):
    return RegionMap(_load_json_items(path, 'regions'), supplied=True)


def load_functions(path):
    return FunctionMap(_load_json_items(path, 'functions'), supplied=True)


def _describe(index, pc, regions, functions):
    region = regions.classify(pc)
    return {
        'index': index,
        'pc': '0x%x' % pc,
        'region': region['name'] if region else 'unclassified',
        'function': functions.name_of(pc) or 'unclassified',
    }


def analyze(path, regions=None, functions=None, slices=50, context=14):
    if slices < 1 or slices > 1000:
        raise ValueError('--slices must be between 1 and 1000')
    if context < 0:
        raise ValueError('--context must be zero or positive')
    regions = regions or RegionMap([], supplied=False)
    functions = functions or FunctionMap([], supplied=False)
    path = Path(path)
    if not path.is_file():
        raise ValueError(f'log file not found or not a regular file: {path}')
    size = path.stat().st_size
    if slices < 1:
        raise ValueError('slices must be positive')

    total = 0
    ignored = 0
    last_pc = None
    seen = set()
    new_indices = []
    region_stats = {}
    overall = {'index': None, 'pc': None, 'before': [], 'after': []}
    non_kernel = {'index': None, 'pc': None, 'before': [], 'after': []}
    ring = []

    def touch_region(label, index, pc, is_new):
        stat = region_stats.get(label)
        if stat is None:
            stat = {'first': index, 'last': index, 'executions': 0,
                    'blocks': set(), 'last_new_block': None}
            region_stats[label] = stat
        stat['last'] = index
        stat['executions'] += 1
        stat['blocks'].add(pc)
        if is_new:
            stat['last_new_block'] = index

    def new_capture(cap, index, pc):
        cap['index'] = index
        cap['pc'] = pc
        cap['before'] = list(ring)
        cap['after'] = []

    def grow_capture(cap, index, pc):
        if cap['index'] is not None and index > cap['index'] and len(cap['after']) < context:
            cap['after'].append((index, pc))

    with path.open('r', encoding='utf-8', errors='replace') as stream:
        for line in stream:
            match = TRACE.match(line)
            if match is None:
                ignored += 1
                continue
            pc = int(match.group(2), 16)
            last_pc = pc
            index = total
            total += 1
            is_new = pc not in seen
            if is_new:
                seen.add(pc)
                new_indices.append(index)
            region = regions.classify(pc)
            label = region['name'] if region else None
            touch_region(label, index, pc, is_new)
            in_kernel = bool(region and region['kernel'])
            if is_new:
                new_capture(overall, index, pc)
                if regions.has_kernel and not in_kernel:
                    new_capture(non_kernel, index, pc)
            else:
                grow_capture(overall, index, pc)
                if regions.has_kernel and not in_kernel:
                    grow_capture(non_kernel, index, pc)
            ring.append((index, pc))
            if len(ring) > context:
                del ring[0]

    if total == 0:
        raise ValueError(f'no QEMU -d exec Trace lines found in {path}')
    width = max(1, (total + slices - 1) // slices)
    buckets = [0] * ((total + width - 1) // width)
    for index in new_indices:
        buckets[index // width] += 1
    growth = [{'start': i * width, 'new_blocks': count}
              for i, count in enumerate(buckets)]

    def frontier_report(cap):
        if cap['index'] is None:
            return None
        info = _describe(cap['index'], cap['pc'], regions, functions)
        info['before'] = [_describe(i, pc, regions, functions)
                          for i, pc in cap['before']]
        info['after'] = [_describe(i, pc, regions, functions)
                         for i, pc in cap['after']]
        return info

    region_rows = []
    for label, stat in region_stats.items():
        region_rows.append({
            'name': label if label is not None else 'unclassified',
            'first': stat['first'],
            'last': stat['last'],
            'executions': stat['executions'],
            'distinct_blocks': len(stat['blocks']),
            'last_new_block': stat['last_new_block'],
        })
    last_index = total - 1
    report = {
        'log': {'path': str(path), 'bytes': size},
        'parameters': {'slices': slices, 'context': context,
                       'regions_supplied': regions.supplied,
                       'functions_supplied': functions.supplied},
        'executions': total,
        'distinct_blocks': len(seen),
        'ignored_lines': ignored,
        'regions': region_rows,
        'growth': {'width': width, 'buckets': growth},
        'frontier': frontier_report(overall),
        'non_kernel_available': regions.has_kernel,
        'non_kernel_frontier': frontier_report(non_kernel) if regions.has_kernel else None,
        'last_execution': _describe(last_index, last_pc, regions, functions),
    }
    return report


def render_text(report):
    lines = []
    info = report['log']
    lines.append(f"log: {info['path']} ({info['bytes']} bytes)")
    lines.append(f"executions: {report['executions']}  distinct blocks: {report['distinct_blocks']}  "
                 f"ignored lines: {report['ignored_lines']}")
    params = report['parameters']
    lines.append(f"regions table: {'yes' if params['regions_supplied'] else 'no (all unclassified)'}  "
                 f"functions table: {'yes' if params['functions_supplied'] else 'no (all unclassified)'}")
    lines.append('')
    lines.append('%-20s %10s %10s %12s %8s %10s' % ('region', 'first', 'last', 'executions', 'blocks', 'last-new'))
    for row in report['regions']:
        new = '-' if row['last_new_block'] is None else str(row['last_new_block'])
        lines.append('%-20s %10d %10d %12d %8d %10s' % (
            row['name'], row['first'], row['last'], row['executions'],
            row['distinct_blocks'], new))
    lines.append('')
    lines.append('new blocks per %d executions:' % report['growth']['width'])
    for bucket in report['growth']['buckets']:
        if bucket['new_blocks']:
            bar = '#' * min(60, bucket['new_blocks'])
            lines.append('  %8d  %-5d %s' % (bucket['start'], bucket['new_blocks'], bar))

    def show_frontier(title, frontier):
        lines.append('')
        if not frontier:
            lines.append(f'{title}: unavailable')
            return
        lines.append(f"{title}: #{frontier['index']} {frontier['pc']}  "
                     f"region={frontier['region']}  function={frontier['function']}")
        context = frontier['before'] + [frontier] + frontier['after']
        if not context:
            return
        lines.append('%-8s %-18s %-18s %-30s %s' % ('index', 'pc', 'region', 'function', 'marker'))
        for item in context:
            marker = '<== frontier' if (item['index'] == frontier['index'] and
                                        item['pc'] == frontier['pc']) else ''
            lines.append('%-8d %-18s %-18s %-30s %s' % (
                item['index'], item['pc'], item['region'], item['function'], marker))

    show_frontier('frontier (last first-execution of any block)', report['frontier'])
    if report['non_kernel_available']:
        show_frontier('non-kernel frontier', report['non_kernel_frontier'])
    else:
        lines.append('')
        lines.append('non-kernel frontier: unavailable (no region has kernel=true)')
    last = report['last_execution']
    lines.append('')
    lines.append(f"last execution: #{last['index']} {last['pc']}  "
                 f"region={last['region']}  function={last['function']}")
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(
        description='Analyze an existing QEMU -d exec log offline (streaming, no QEMU launch).')
    parser.add_argument('log', type=Path, help='existing QEMU -d exec log file')
    parser.add_argument('--regions', type=Path, help='explicit regions JSON table')
    parser.add_argument('--functions', type=Path, help='explicit functions JSON table')
    parser.add_argument('--slices', type=int, default=50,
                        help='approximate number of growth buckets (1..1000, default 50)')
    parser.add_argument('--context', type=int, default=14,
                        help='executions before/after the frontier to print (default 14)')
    parser.add_argument('--json', action='store_true', help='print a JSON report instead of text')
    args = parser.parse_args()
    try:
        regions = load_regions(args.regions) if args.regions else None
        functions = load_functions(args.functions) if args.functions else None
        report = analyze(args.log, regions, functions, args.slices, args.context)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.exit(1, f'where_blocked: {exc}\n')
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render_text(report))


if __name__ == '__main__':
    main()
