#!/usr/bin/env python3
"""Make a local DEBUG copy of the Zf LI container with the serial console enabled.

The LI NISI container stores its first device tree in the table entry at
offset 0x40 (unit, unit count, byte size). In that tree the serial@f000000
node carries `console = "disabled"`; removing that one property lets the
Linux UART probe use the console. This tool changes only that one line in
that DTB, updates the DTB size field, and keeps every other byte of the
container unchanged (including the historic container trailer, which is NOT
recomputed). The output is a local debug artifact, never a flashable update
package. Requires dtc on PATH.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

DTB_MAGIC = b'\xd0\x0d\xfe\xed'
DEFAULT_NODE = 'serial@f000000'
DISABLED_LINE = 'console = "disabled";'
DTB_ENTRY_OFFSET = 0x40
DTB_SIZE_OFFSET = 0x48


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def dtc_convert(mode, data):
    with tempfile.TemporaryDirectory() as tmp:
        if mode == 'dtb2dts':
            src = Path(tmp) / 'in.dtb'
            dst = Path(tmp) / 'out.dts'
            src.write_bytes(data)
            args = ['dtc', '-q', '-I', 'dtb', '-O', 'dts', str(src), '-o', str(dst)]
        elif mode == 'dts2dtb':
            src = Path(tmp) / 'in.dts'
            dst = Path(tmp) / 'out.dtb'
            src.write_bytes(data)
            args = ['dtc', '-q', '-I', 'dts', '-O', 'dtb', str(src), '-o', str(dst)]
        else:
            raise ValueError('unknown dtc conversion mode')
        subprocess.run(args, check=True, capture_output=True)
        return dst.read_bytes()


def find_node_block(lines, node):
    header = node + ' {'
    starts = [i for i, line in enumerate(lines) if line.strip() == header]
    if len(starts) != 1:
        raise ValueError('node %r: expected exactly one node block, found %d' % (node, len(starts)))
    start = starts[0]
    indent = lines[start][:len(lines[start]) - len(lines[start].lstrip())]
    closing = indent + '};'
    for index in range(start + 1, len(lines)):
        if lines[index] == closing:
            return start, index, indent
        if index > start + 1 and lines[index].startswith(indent) and not lines[index].startswith(indent + '\t') \
                and lines[index].rstrip().endswith('{'):
            raise ValueError('node %r: malformed block before closing line' % node)
    raise ValueError('node %r: closing line not found' % node)


def build_debug_li(data, node):
    if len(data) < 0x50 or data[:4] != b'NISI':
        raise ValueError('not a NISI LI container')
    if struct.unpack_from('<I', data, 0x10)[0] != 4:
        raise ValueError('unsupported NISI layout (field at 0x10 is not 4)')
    unit, count, size = struct.unpack_from('<III', data, DTB_ENTRY_OFFSET)
    if not unit or not count or not size:
        raise ValueError('first DTB table entry is empty')
    if size > count * 2048:
        raise ValueError('first DTB size exceeds its reserved units')
    if unit * 2048 + count * 2048 > len(data):
        raise ValueError('first DTB table entry lies outside the container')
    blob = bytes(data[unit * 2048:unit * 2048 + size])
    if not blob.startswith(DTB_MAGIC):
        raise ValueError('first DTB entry does not start with a DTB magic')
    dts_bytes = dtc_convert('dtb2dts', blob)
    dts = dts_bytes.decode('utf-8', errors='surrogateescape')
    lines = dts.splitlines()
    start, end, _indent = find_node_block(lines, node)
    matches = [i for i in range(start + 1, end) if lines[i].strip() == DISABLED_LINE]
    if len(matches) != 1:
        raise ValueError('node %r: expected exactly one %s line, found %d' %
                         (node, DISABLED_LINE, len(matches)))
    removed_index = matches[0]
    removed_line = lines[removed_index]
    new_lines = lines[:removed_index] + lines[removed_index + 1:]
    new_dts = '\n'.join(new_lines) + '\n'
    new_blob = dtc_convert('dts2dtb', new_dts.encode('utf-8', errors='surrogateescape'))
    if not new_blob.startswith(DTB_MAGIC):
        raise ValueError('rebuilt DTB is invalid')
    if len(new_blob) > count * 2048:
        raise ValueError('rebuilt DTB no longer fits its %d reserved units' % count)
    check_dts = dtc_convert('dtb2dts', new_blob).decode('utf-8', errors='surrogateescape')
    check_lines = check_dts.splitlines()
    check_start, check_end, _ = find_node_block(check_lines, node)
    if any(line.strip() == DISABLED_LINE for line in check_lines[check_start + 1:check_end]):
        raise ValueError('rebuilt DTB still carries %s in node %r' % (DISABLED_LINE, node))
    out = bytearray(data)
    out[unit * 2048:(unit + count) * 2048] = new_blob + bytes(count * 2048 - len(new_blob))
    struct.pack_into('<I', out, DTB_SIZE_OFFSET, len(new_blob))
    if bytes(out[:DTB_SIZE_OFFSET]) != data[:DTB_SIZE_OFFSET] or \
            bytes(out[DTB_SIZE_OFFSET + 4:unit * 2048]) != data[DTB_SIZE_OFFSET + 4:unit * 2048] or \
            bytes(out[(unit + count) * 2048:]) != data[(unit + count) * 2048:]:
        raise RuntimeError('internal error: bytes outside the first DTB area changed')
    details = {
        'node': node,
        'removed_line': removed_line.strip(),
        'dtb_entry_offset': hex(DTB_ENTRY_OFFSET),
        'dtb_unit': unit,
        'dtb_count': count,
        'dtb_bytes': [size, len(new_blob)],
        'dtb_sha256': [sha256(blob), sha256(new_blob)],
        'dts_sha256': [sha256(dts_bytes), sha256(new_dts.encode('utf-8', errors='surrogateescape'))],
        'changed_bytes': sum(1 for a, b in zip(data, out) if a != b),
    }
    return bytes(out), details


def write_debug_li(source, output, node=DEFAULT_NODE):
    src_path = Path(source)
    dst_path = Path(output)
    if src_path.resolve() == dst_path.resolve():
        raise ValueError('output must differ from source')
    receipt_path = Path(str(dst_path) + '.json')
    if dst_path.exists():
        raise FileExistsError('output already exists: %s' % dst_path)
    if receipt_path.exists():
        raise FileExistsError('receipt already exists: %s' % receipt_path)
    data = src_path.read_bytes()
    out, details = build_debug_li(data, node)
    receipt = {
        'debug': True,
        'what': 'LI component debug copy: removed %r from the %s node of the first DTB '
                '(table entry at 0x40); nothing else changed' % (DISABLED_LINE, node),
        'source': str(src_path),
        'source_sha256': sha256(data),
        'output': str(dst_path),
        'output_sha256': sha256(out),
        'tool_sha256': sha256(Path(__file__).read_bytes()),
        'update_package': False,
        'notice': 'Local debug copy only; the historic container trailer is preserved '
                  'unchanged (not recomputed), so this is not a valid flashable update package.',
    }
    receipt.update(details)
    with open(dst_path, 'xb') as stream:
        stream.write(out)
    try:
        with open(receipt_path, 'x', encoding='utf-8') as stream:
            stream.write(json.dumps(receipt, indent=1) + '\n')
    except FileExistsError:
        dst_path.unlink()
        raise
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', help='original NISI LI container')
    parser.add_argument('output', help='new debug copy to create (never overwritten)')
    parser.add_argument('--node', default=DEFAULT_NODE,
                        help='DTB node carrying console = "disabled" (default: %(default)s)')
    args = parser.parse_args()
    try:
        receipt = write_debug_li(args.source, args.output, args.node)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
    print(json.dumps(receipt, indent=1))


if __name__ == '__main__':
    main()
