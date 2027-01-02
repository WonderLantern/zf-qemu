#!/usr/bin/env python3
"""Attach to an existing Zf run's gdb.sock and probe the Cortex-M4 MCU.

The M4 (mcu-image=) is QEMU gdbstub process 2 beside the A53 process 1.
This tool sends vAttach;2 only, sets explicit Thumb software breakpoints
(Z1,addr,2), reports each hit's registers (r0..r12/lr/sp/pc), optionally
walks the stack for Thumb return addresses inside an explicit caller-supplied
code range, and detaches.  It never starts QEMU, writes registers/memory, or
uses built-in addresses; the RSP client is reused from tools/gdb_probe.py.
"""
import argparse
import json
from pathlib import Path
import re
import socket
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gdb_probe import Rsp, read_mem


def fmt32(value):
    return '0x%08x' % value


def parse_m4_regs(hexstr):
    raw = bytes.fromhex(hexstr)
    if len(raw) < 64:
        raise ValueError('M4 g packet shorter than 64 bytes (%d)' % len(raw))
    values = struct.unpack('<16I', raw[:64])
    regs = {'r%d' % index: fmt32(values[index]) for index in range(13)}
    regs['sp'] = fmt32(values[13])
    regs['lr'] = fmt32(values[14])
    regs['pc'] = fmt32(values[15])
    return regs


def walk_stack(hexstr, code_lo, code_hi, limit=32):
    raw = bytes.fromhex(hexstr)
    found = []
    for offset in range(0, len(raw) - 3, 4):
        word = struct.unpack_from('<I', raw, offset)[0]
        if not (word & 1):
            continue
        target = word - 1
        if code_lo <= target < code_hi:
            found.append({'offset': offset, 'raw': fmt32(word), 'target': fmt32(target)})
            if len(found) >= limit:
                break
    return found


def process_id(tid):
    match = re.match(r'p([0-9a-fA-F]+)\.', tid or '')
    return int(match.group(1), 16) if match else None


def parse_mem_specs(specs):
    out = []
    for spec in specs:
        if ':' not in spec:
            raise ValueError('--mem wants ADDR:LEN')
        addr, length = spec.split(':', 1)
        try:
            out.append((int(addr, 0), int(length, 0)))
        except ValueError:
            raise ValueError('--mem wants numeric ADDR:LEN') from None
    return out


def main():
    parser = argparse.ArgumentParser(
        description='Probe the mcu-image Cortex-M4 in a running Zf QEMU run (gdb.sock, process 2).')
    parser.add_argument('--run', required=True, type=Path, help='run directory containing gdb.sock')
    parser.add_argument('--bp', action='append', required=True,
                        help='Thumb breakpoint address (repeatable; passed as Z1,addr,2)')
    parser.add_argument('--seconds', type=float, default=30.0)
    parser.add_argument('--max', type=int, default=4)
    parser.add_argument('--attach-timeout', type=float, default=30.0)
    parser.add_argument('--light', action='store_true', help='report only pc/r0-r3/lr/sp per hit')
    parser.add_argument('--stack', type=int, default=512,
                        help='bytes of stack to scan when --code-lo/--code-hi are given (0 disables)')
    parser.add_argument('--code-lo', type=lambda x: int(x, 0),
                        help='explicit code-range start for Thumb stack-return filtering')
    parser.add_argument('--code-hi', type=lambda x: int(x, 0),
                        help='explicit code-range end for Thumb stack-return filtering')
    parser.add_argument('--mem', action='append', default=[], metavar='ADDR:LEN',
                        help='memory to dump at each hit (repeatable)')
    parser.add_argument('--out', type=Path, help='write JSONL rows to this file instead of stdout')
    args = parser.parse_args()
    if args.seconds <= 0 or args.attach_timeout < 0 or args.max < 1:
        parser.error('seconds/max must be positive and attach-timeout non-negative')
    if args.stack < 0:
        parser.error('--stack must be zero or positive')
    if (args.code_lo is None) != (args.code_hi is None):
        parser.error('--code-lo and --code-hi must be given together')
    if args.code_lo is not None and args.code_lo >= args.code_hi:
        parser.error('--code-lo must be below --code-hi')
    try:
        bps = [int(value, 0) for value in args.bp]
        mem_specs = parse_mem_specs(args.mem)
    except ValueError as exc:
        parser.error(str(exc))
    if any(not 0 <= bp < (1 << 32) for bp in bps):
        parser.error('--bp addresses must fit in 32 bits')
    sock_path = args.run / 'gdb.sock'
    deadline_wait = time.monotonic() + args.attach_timeout
    while not sock_path.exists() and time.monotonic() < deadline_wait:
        time.sleep(0.05)
    if not sock_path.exists():
        print(json.dumps({'kind': 'error', 'msg': 'gdb.sock missing', 'path': str(sock_path)},
                         ensure_ascii=False))
        return 2
    emits = []

    def emit(row):
        emits.append(row)
        if args.out is None:
            print(json.dumps(row, ensure_ascii=False), flush=True)

    r = Rsp(str(sock_path), timeout=30.0)
    attached = False
    tid = None
    added = []
    rc = 1
    try:
        r.request('qSupported:multiprocess+;swbreak+;hwbreak+')
        stop = r.request('vAttach;2')
        if not stop or stop.startswith('E'):
            emit({'kind': 'error', 'msg': 'vAttach;2 failed', 'reply': stop})
            return 2
        attached = True
        match = re.search(r'thread:([^;]+);', stop)
        tid = match.group(1) if match else 'p02.05'
        if process_id(tid) != 2:
            emit({'kind': 'error', 'msg': 'vAttach;2 did not select process 2', 'tid': tid,
                  'reply': stop})
            return 2
        emit({'kind': 'attach', 'tid': tid, 'reply': stop})
        r.request('Hg' + tid)
        r.request('Hc' + tid)
        for bp in bps:
            reply = r.request('Z1,%x,2' % bp)
            emit({'kind': 'bp_add', 'addr': '0x%x' % bp, 'reply': reply})
            if reply == 'OK':
                added.append(bp)
        if not added:
            emit({'kind': 'error', 'msg': 'no breakpoint accepted'})
            return 2
        r.send_raw('vCont;c')
        deadline = time.monotonic() + args.seconds
        hits = 0
        while hits < args.max:
            remain = deadline - time.monotonic()
            if remain <= 0:
                emit({'kind': 'timeout'})
                break
            try:
                pkt = r.recv_packet(timeout=remain)
            except (socket.timeout, TimeoutError):
                emit({'kind': 'timeout'})
                break
            if pkt.startswith(('W', 'X')):
                emit({'kind': 'exit', 'pkt': pkt})
                break
            if pkt.startswith('E') or not pkt.startswith(('S', 'T')):
                emit({'kind': 'other', 'pkt': pkt})
                r.send_raw('vCont;c')
                continue
            match = re.search(r'thread:([^;]+);', pkt)
            stop_tid = match.group(1) if match else tid
            if process_id(stop_tid) != 2:
                r.send_raw('vCont;c')
                continue
            tid = stop_tid
            r.request('Hg' + tid)
            r.request('Hc' + tid)
            regs = parse_m4_regs(r.request('g'))
            pc = int(regs['pc'], 16)
            if pc not in added:
                emit({'kind': 'stop_other', 'pc': regs['pc'], 'pkt': pkt})
                r.send_raw('vCont;c')
                continue
            hits += 1
            row = {'kind': 'hit', 'n': hits, 'tid': tid, 'pc': regs['pc'],
                   'r0': regs['r0'], 'r1': regs['r1'], 'r2': regs['r2'], 'r3': regs['r3'],
                   'lr': regs['lr'], 'sp': regs['sp']}
            if not args.light:
                for name in ['r4', 'r5', 'r6', 'r7', 'r8', 'r9', 'r10', 'r11', 'r12']:
                    row[name] = regs[name]
                if args.stack > 0 and args.code_lo is not None:
                    mem = read_mem(r, int(regs['sp'], 16) & ~3, args.stack)
                    if 'hex' in mem:
                        row['stack_code_words'] = walk_stack(mem['hex'], args.code_lo, args.code_hi)
                    else:
                        row['stack_error'] = mem.get('err')
                elif args.stack > 0:
                    row['stack_note'] = 'no --code-lo/--code-hi; stack not scanned'
                if mem_specs:
                    row['mem'] = []
                    for addr, length in mem_specs:
                        item = {'addr': '0x%x' % addr, 'len': length}
                        item.update(read_mem(r, addr, length))
                        row['mem'].append(item)
            emit(row)
            for bp in added:
                r.request('z1,%x,2' % bp)
            r.request('Hc' + tid)
            r.send_raw('vCont;s:' + tid)
            try:
                r.recv_packet(timeout=10)
            except Exception:
                pass
            for bp in added:
                r.request('Z1,%x,2' % bp)
            r.send_raw('vCont;c')
        rc = 0 if any(row.get('kind') == 'hit' for row in emits) else 1
    except Exception as exc:
        emit({'kind': 'error', 'err': repr(exc)})
        rc = 1
    finally:
        if attached:
            try:
                r.s.sendall(b'\x03')
                try:
                    r.recv_packet(timeout=2)
                except Exception:
                    pass
            except Exception:
                pass
            for bp in added:
                try:
                    r.request('z1,%x,2' % bp)
                except Exception:
                    pass
            for command in ('D;2', 'D;1'):
                try:
                    r.request(command)
                except Exception:
                    pass
        try:
            r.s.close()
        except Exception:
            pass
        if args.out is not None:
            args.out.write_text('\n'.join(json.dumps(row, ensure_ascii=False) for row in emits) + '\n',
                                encoding='utf-8')
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
