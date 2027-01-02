#!/usr/bin/env python3
"""Read-only Zf RTOS task-table inspector.

Reads a saved memory snapshot (--kernel/--objects) or exports one contiguous
memory region from an existing QEMU run through QMP human-monitor-command
pmemsave (--run), then decodes the Zf task-table layout: 256 TCB slots at
0xa04b7ef00 with stride 120 (queue head/tail at +0/+8, TINIB pointer at +16,
raw status u64 at +24), TINIB +8 points to an 80-byte object (u64 id at +0,
u64 entry at +8, u32 priority at +16, u32 stack at +20, u32 core at +24,
ASCII name at +29). The object-sanity checks are heuristics; raw stack/status
values carry no semantic labels. The guest is never modified or paused.
"""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile

TCB_BASE = 0xA04B7EF00
TCB_STRIDE = 120
TCB_COUNT = 256
TCB_QUEUE_HEAD = 0
TCB_QUEUE_TAIL = 8
TCB_TINIB = 16
TCB_STATUS = 24
TINIB_OBJECT = 8
OBJECT_BYTES = 80
OBJECT_NAME = 29
KERNEL_BASE = 0xA04B7EF00
KERNEL_BYTES = 128 * 1024
OBJECTS_BASE = 0xA02F00000
OBJECTS_BYTES = 1024 * 1024
LIVE_BASE = OBJECTS_BASE
LIVE_BYTES = KERNEL_BASE + KERNEL_BYTES - LIVE_BASE
ENTRY_MIN = 0x40160000
ENTRY_MAX = 0x45000000


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


class Region:
    def __init__(self, base, data, label=None, path=None):
        self.base = base
        self.data = data
        self.label = label
        self.path = str(path) if path is not None else None

    @property
    def size(self):
        return len(self.data)

    def contains(self, addr, length):
        return self.base <= addr and addr + length <= self.base + self.size

    def read(self, addr, length):
        if not self.contains(addr, length):
            return None
        start = addr - self.base
        return self.data[start:start + length]


def load_region(path, base, label=None):
    path = Path(path)
    return Region(base, path.read_bytes(), label=label, path=path)


def read_bytes(regions, addr, length):
    for region in regions:
        if region.contains(addr, length):
            return region.read(addr, length)
    return None


def read_u64(regions, addr):
    data = read_bytes(regions, addr, 8)
    return struct.unpack('<Q', data)[0] if data is not None else None


def parse_tasks(regions, tcb_base=TCB_BASE, stride=TCB_STRIDE, count=TCB_COUNT):
    rows = []
    skipped = []
    invalid = []
    for index in range(count):
        tcb = tcb_base + stride * index
        header = read_bytes(regions, tcb, 32)
        if header is None:
            skipped.append({'index': index, 'tcb': hex(tcb), 'reason': 'tcb_outside_regions'})
            continue
        queue_head, queue_tail, tinib, status = struct.unpack('<QQQQ', header)
        if tinib == 0 or read_bytes(regions, tinib + TINIB_OBJECT, 8) is None:
            skipped.append({'index': index, 'tcb': hex(tcb), 'reason': 'tinib_outside_regions'})
            continue
        row = {
            'index': index,
            'tcb': hex(tcb),
            'tinib': hex(tinib),
            'status': hex(status),
            'queue': [hex(queue_head), hex(queue_tail)],
        }
        obj = read_u64(regions, tinib + TINIB_OBJECT)
        if obj is not None:
            row['object'] = hex(obj)
            record = read_bytes(regions, obj, OBJECT_BYTES)
            if record is not None:
                tid, entry, priority, stack, core = struct.unpack_from('<QQIII', record)
                raw_name = record[OBJECT_NAME:].split(b'\0', 1)[0]
                errors = []
                if tid != index + 2:
                    errors.append('id %d != index+2' % tid)
                if not ENTRY_MIN <= entry < ENTRY_MAX:
                    errors.append('entry 0x%x outside heuristic range' % entry)
                if priority >= 256:
                    errors.append('priority %d >= 256' % priority)
                if core >= 4:
                    errors.append('core %d >= 4' % core)
                if not raw_name or not all(32 <= byte < 127 for byte in raw_name):
                    errors.append('name is empty or not printable ASCII')
                if errors:
                    invalid.append({'index': index, 'object': hex(obj), 'errors': errors})
                else:
                    row.update({
                        'name': raw_name.decode('ascii'),
                        'id': tid,
                        'entry': hex(entry),
                        'priority': priority,
                        'stack': stack,
                        'core': core,
                    })
        rows.append(row)
    resolved = sum(1 for row in rows if 'name' in row)
    return {
        'layout': {
            'tcb_base': hex(tcb_base),
            'tcb_stride': stride,
            'tcb_count': count,
            'tcb_queue_head_offset': TCB_QUEUE_HEAD,
            'tcb_queue_tail_offset': TCB_QUEUE_TAIL,
            'tcb_tinib_offset': TCB_TINIB,
            'tcb_status_offset': TCB_STATUS,
            'tinib_object_offset': TINIB_OBJECT,
            'object_bytes': OBJECT_BYTES,
            'object_name_offset': OBJECT_NAME,
        },
        'heuristic': True,
        'slots_scanned': count,
        'rows': rows,
        'resolved': resolved,
        'unresolved': len(rows) - resolved,
        'invalid_objects': invalid,
        'skipped_slots': skipped,
    }


def qmp_send(stream, name, arguments=None):
    request = {'execute': name}
    if arguments is not None:
        request['arguments'] = arguments
    stream.write((json.dumps(request) + '\n').encode('utf-8'))
    while True:
        line = stream.readline()
        if not line:
            raise ConnectionError('QMP connection closed')
        reply = json.loads(line)
        if 'event' not in reply:
            break
    if 'error' in reply:
        raise RuntimeError('QMP %s failed: %s' % (name, reply['error']))
    return reply.get('return')


def dump_from_run(run_dir, dump_dir=None, base=LIVE_BASE, size=LIVE_BYTES):
    run_dir = Path(run_dir)
    sock_path = run_dir / 'qmp.sock'
    if not sock_path.exists():
        raise FileNotFoundError('QMP socket not found: %s' % sock_path)
    if dump_dir is None:
        out = Path(tempfile.mkdtemp(prefix='zf-tasks-'))
    else:
        out = Path(dump_dir)
        out.mkdir(parents=True, exist_ok=False)
    out = out.resolve()
    target = out / 'task-memory.bin'
    if '"' in str(target) or '\n' in str(target):
        raise ValueError('dump path must not contain quotes or newlines')
    if target.parent != out:
        raise ValueError('dump path escapes dump directory')
    connection = socket.socket(socket.AF_UNIX)
    connection.settimeout(15)
    try:
        connection.connect(str(sock_path))
        stream = connection.makefile('rwb', buffering=0)
        greeting = stream.readline()
        if not greeting:
            raise ConnectionError('QMP greeting missing')
        qmp_send(stream, 'qmp_capabilities')
        status = qmp_send(stream, 'query-status') or {}
        running = bool(status.get('running', status.get('status') == 'running'))
        reply = qmp_send(stream, 'human-monitor-command', {
            'command-line': 'pmemsave 0x%x %d "%s"' % (base, size, target),
        })
        if not isinstance(reply, str) or reply.strip():
            raise RuntimeError('pmemsave failed: %s' % (reply,))
        if not target.is_file() or target.stat().st_size != size:
            raise RuntimeError('pmemsave output missing or wrong size')
    finally:
        connection.close()
    return {
        'region': Region(base, target.read_bytes(), label='task-memory', path=target),
        'dump_dir': str(out),
        'dump_path': str(target),
        'dump_bytes': size,
        'dump_sha256': sha256(target),
        'vm_status': status.get('status'),
        'vm_running': running,
        'consistent': not running,
    }


def render_text(report, source, dump_dir=None):
    lines = []
    lines.append('source: %s' % source)
    if dump_dir:
        lines.append('dump: %s (contains guest memory; delete after use)' % dump_dir)
    lines.append('slots: %d scanned, %d resolved, %d unresolved, %d invalid, %d skipped' % (
        report['slots_scanned'], report['resolved'], report['unresolved'],
        len(report['invalid_objects']), len(report['skipped_slots'])))
    lines.append('%-5s %-12s %4s %-11s %4s %4s %-10s %-12s' % (
        'index', 'name', 'id', 'entry', 'pri', 'core', 'status', 'tcb'))
    for row in report['rows']:
        if 'name' not in row:
            continue
        lines.append('%-5d %-12s %4d %-11s %4d %4d %-10s %-12s' % (
            row['index'], row['name'], row['id'], row['entry'], row['priority'],
            row['core'], row['status'], row['tcb']))
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--run', metavar='RUN_DIR', help='existing run directory with qmp.sock')
    source.add_argument('--kernel', metavar='FILE', help='saved kernel window (128 KiB from TCB base)')
    parser.add_argument('--objects', metavar='FILE', help='saved object window (1 MiB from object base)')
    parser.add_argument('--dump-dir', metavar='NEW_DIR', help='new directory for the --run memory export')
    parser.add_argument('--tcb-base', type=lambda value: int(value, 0), default=TCB_BASE)
    parser.add_argument('--stride', type=int, default=TCB_STRIDE)
    parser.add_argument('--count', type=int, default=TCB_COUNT)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    if args.kernel and not args.objects:
        parser.error('--kernel requires --objects')
    if args.objects and not args.kernel:
        parser.error('--objects requires --kernel')
    if args.dump_dir and not args.run:
        parser.error('--dump-dir requires --run')
    if args.stride <= 0 or args.count <= 0 or args.tcb_base < 0:
        parser.error('stride/count must be positive and tcb-base non-negative')
    dump_dir = None
    try:
        if args.run:
            dumped = dump_from_run(args.run, args.dump_dir)
            dump_dir = dumped['dump_dir']
            regions = [dumped['region']]
            source_info = {
                'mode': 'run',
                'run': str(args.run),
                'vm_status': dumped['vm_status'],
                'vm_running': dumped['vm_running'],
                'consistent': dumped['consistent'],
                'dump_dir': dumped['dump_dir'],
                'dump': {'bytes': dumped['dump_bytes'], 'sha256': dumped['dump_sha256']},
            }
            source_label = 'run %s (consistent=%s)' % (args.run, dumped['consistent'])
        else:
            kernel = load_region(args.kernel, KERNEL_BASE, 'kernel')
            objects = load_region(args.objects, OBJECTS_BASE, 'objects')
            regions = [kernel, objects]
            source_info = {
                'mode': 'files',
                'consistent': None,
                'files': {
                    'kernel': {'bytes': kernel.size, 'sha256': sha256(args.kernel), 'base': hex(KERNEL_BASE)},
                    'objects': {'bytes': objects.size, 'sha256': sha256(args.objects), 'base': hex(OBJECTS_BASE)},
                },
            }
            source_label = 'files %s + %s' % (args.kernel, args.objects)
        report = parse_tasks(regions, args.tcb_base, args.stride, args.count)
        report['source'] = source_info
    except (OSError, ValueError, RuntimeError, ConnectionError, struct.error) as exc:
        sys.exit(str(exc))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_text(report, source_label, dump_dir))


if __name__ == '__main__':
    main()
