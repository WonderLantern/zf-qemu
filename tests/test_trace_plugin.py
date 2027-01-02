"""Firmware-free checks for the optional read-only trace plugin (QEMU plugin API v5)."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest

from zf_qemu import runtime

ROOT = Path(__file__).resolve().parents[1]
QEMU = ROOT / '.cache' / 'build' / 'qemu-system-aarch64'
SOURCES = (ROOT / '.cache' / 'source', ROOT / '.cache' / 'source-evf')
PLUGIN_SOURCE = ROOT / 'plugins' / 'zftrace.c'
GUEST = """
.section .text
.global _start
_start:
    ldr x0, =0x40100000
    mov x1, #0x1234
1:  bl sample
    add x1, x1, #1
    b 1b
.global sample
sample:
    str x1, [x0]
    ldr x2, [x0]
    ret
.ltorg
"""


def plugin_header():
    for source in SOURCES:
        for relative in ('include/plugins/qemu-plugin.h', 'include/qemu/qemu-plugin.h'):
            candidate = source / relative
            if candidate.is_file():
                return source, candidate
    return None, None


def skip_reason():
    if not QEMU.is_file() or not os.access(QEMU, os.X_OK):
        return 'local QEMU build is missing'
    source, header = plugin_header()
    if header is None:
        return 'QEMU source tree with qemu-plugin.h is missing'
    for tool in ('aarch64-linux-gnu-gcc', 'aarch64-linux-gnu-nm', 'cc', 'pkg-config'):
        if not shutil.which(tool):
            return tool + ' is not installed'
    if subprocess.run(['pkg-config', '--exists', 'glib-2.0']).returncode:
        return 'GLib development files are missing'
    return None


SKIP = skip_reason()


def compile_guest(directory):
    source = directory / 'guest.S'
    source.write_text(GUEST)
    elf = directory / 'guest.elf'
    subprocess.run(
        ['aarch64-linux-gnu-gcc', '-nostdlib', '-static', '-Wl,-Ttext=0x40080000',
         '-Wl,-e,_start', str(source), '-o', str(elf)],
        check=True, capture_output=True, text=True)
    symbols = {}
    for line in subprocess.check_output(['aarch64-linux-gnu-nm', '-n', str(elf)], text=True).splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] in ('T', 't'):
            symbols[parts[2]] = int(parts[0], 16)
    return elf, symbols['_start'], symbols['sample']


def write_m4_guest(directory):
    """Minimal ARMv7-M ELF for mps2-an386, built without a cross toolchain.

    Vector table: initial SP 0x20001000, reset 0x8 with the Thumb bit set.
    Code: 0x8 movs r0,#0x11; 0xA movs r1,#0x22; 0xC b 0x8 (0xE7FC).
    """
    image = struct.pack('<IIHHH', 0x20001000, 0x00000009, 0x2011, 0x2122, 0xE7FC)
    header = struct.pack(
        '<16sHHIIIIIHHHHHH',
        b'\x7fELF' + bytes([1, 1, 1, 0]) + bytes(8),
        2, 40, 1, 0x9, 52, 0, 0x05000000, 52, 32, 1, 0, 0, 0)
    segment = struct.pack('<IIIIIIII', 1, 0x100, 0, 0, len(image), len(image), 5, 0x100)
    guest = directory / 'm4.elf'
    guest.write_bytes(header + segment + bytes(0x100 - len(header) - len(segment)) + image)
    return guest


class Qmp:
    def __init__(self, path):
        self.connection = socket.socket(socket.AF_UNIX)
        self.connection.settimeout(10)
        self.connection.connect(str(path))
        self.stream = self.connection.makefile('rwb', buffering=0)
        self.stream.readline()

    def command(self, name, arguments=None):
        request = {'execute': name}
        if arguments is not None:
            request['arguments'] = arguments
        self.stream.write((json.dumps(request) + '\n').encode())
        while True:
            line = self.stream.readline()
            if not line:
                raise ConnectionError('QMP connection closed')
            reply = json.loads(line)
            if 'event' not in reply:
                break
        if 'error' in reply:
            raise RuntimeError(reply['error'])
        return reply.get('return')

    def close(self):
        self.stream.close()
        self.connection.close()


def base_command(guest):
    return [str(QEMU), '-M', 'virt', '-cpu', 'cortex-a53', '-smp', '1', '-m', '128M',
            '-kernel', str(guest), '-display', 'none', '-serial', 'none', '-monitor', 'none',
            '-nic', 'none', '-no-reboot', '-S']


def m4_command(guest):
    return [str(QEMU), '-M', 'mps2-an386', '-cpu', 'cortex-m4', '-kernel', str(guest),
            '-display', 'none', '-serial', 'none', '-monitor', 'none', '-no-reboot', '-S']


def run_with_plugin(directory, guest, spec, seconds=0.35, m4=False):
    directory.mkdir(parents=True, exist_ok=True)
    socket_path = directory / 'qmp.sock'
    log = directory / 'qemu.log'
    base = m4_command(guest) if m4 else base_command(guest)
    command = base + ['-qmp', f'unix:{socket_path},server=on,wait=off', '-plugin', spec]
    with log.open('wb') as stream:
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 10
        while not socket_path.exists():
            if process.poll() is not None:
                raise AssertionError('QEMU exited before QMP was ready: ' + log.read_text(errors='replace'))
            if time.monotonic() > deadline:
                raise AssertionError('QMP socket did not appear')
            time.sleep(0.02)
        qmp = Qmp(socket_path)
        try:
            qmp.command('qmp_capabilities')
            qmp.command('cont')
            time.sleep(seconds)
            qmp.command('stop')
            time.sleep(0.05)
            qmp.command('quit')
        finally:
            qmp.close()
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    return process.returncode, log


def parse_trace(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@unittest.skipIf(SKIP, SKIP)
class TracePluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='zf-trace-test-')
        cls.root = Path(cls.temp.name)
        cls.guest, cls.start_sym, cls.sample = compile_guest(cls.root)
        cls.m4_guest = write_m4_guest(cls.root)
        source, _header = plugin_header()
        cls.plugin = cls.root / 'zftrace.so'
        subprocess.run(
            [sys.executable, str(ROOT / 'plugins' / 'build.py'),
             '--qemu-source', str(source), '--output', str(cls.plugin)],
            check=True, capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_build_script_refuses_to_overwrite_existing_output(self):
        source, _header = plugin_header()
        result = subprocess.run(
            [sys.executable, str(ROOT / 'plugins' / 'build.py'),
             '--qemu-source', str(source), '--output', str(self.plugin)],
            capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('never overwritten', result.stderr)

    def test_call_and_store_records_follow_limit_and_per_site(self):
        case = self.root / 'call-store'
        trace = case / 'trace.jsonl'
        spec = (f'{self.plugin},out={trace},cpu=0,calls=0x{self.sample:x},'
                f'lo=0x40100000,hi=0x40100008,pclo=0x{self.sample:x},pchi=0x{self.sample + 0x20:x},'
                'per_site=2,limit=8')
        code, log = run_with_plugin(case, self.guest, spec)
        self.assertEqual(code, 0, log.read_text(errors='replace'))
        rows = parse_trace(trace)
        start, events, summary = rows[0], rows[1:-1], rows[-1]
        self.assertEqual(start['event'], 'start')
        self.assertEqual(start['clock'], 'host_monotonic_us')
        self.assertEqual((start['calls'], start['mcalls'], start['watch'], start['access'], start['app_log']),
                         (1, 0, True, 'write', False))
        self.assertEqual((start['limit'], start['per_site']), (8, 2))
        self.assertEqual(summary['event'], 'summary')
        self.assertEqual(summary['emitted'], len(events))
        self.assertLessEqual(len(events), 8)
        self.assertGreater(summary['suppressed'], 0)
        self.assertGreaterEqual(summary['sites'], 2)
        calls = [event for event in events if event['event'] == 'call']
        stores = [event for event in events if event['event'] == 'store']
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(stores), 2)
        self.assertNotIn('read', [event['event'] for event in events])
        self.assertEqual(calls[0]['pc'], f'0x{self.sample:x}')
        self.assertEqual(calls[0]['cpu'], 0)
        self.assertEqual(calls[0]['arch'], 'aarch64')
        self.assertEqual(calls[0]['args'], ['0x40100000', '0x1234', '0x0', '0x0'])
        self.assertEqual(calls[0]['link'], f'0x{self.start_sym + 0xc:x}')
        self.assertEqual(stores[0]['address'], '0x40100000')
        self.assertEqual(stores[0]['size'], 8)
        self.assertEqual(int(stores[0]['value'], 16), 0x1234)
        self.assertEqual(int(stores[1]['value'], 16), 0x1235)

    def test_read_access_records_loaded_values_only(self):
        case = self.root / 'read'
        trace = case / 'trace.jsonl'
        spec = (f'{self.plugin},out={trace},cpu=0,access=read,'
                f'lo=0x40100000,hi=0x40100008,pclo=0x{self.sample:x},pchi=0x{self.sample + 0x20:x},'
                'per_site=2,limit=8')
        code, log = run_with_plugin(case, self.guest, spec)
        self.assertEqual(code, 0, log.read_text(errors='replace'))
        rows = parse_trace(trace)
        start, events = rows[0], rows[1:-1]
        self.assertEqual((start['watch'], start['access']), (True, 'read'))
        self.assertEqual([event['event'] for event in events], ['read', 'read'])
        self.assertEqual([int(event['value'], 16) for event in events], [0x1234, 0x1235])
        self.assertTrue(all(event['address'] == '0x40100000' and event['size'] == 8 for event in events))

    def test_app_log_register_schema(self):
        case = self.root / 'app-log'
        trace = case / 'trace.jsonl'
        spec = f'{self.plugin},out={trace},cpu=0,app_log=0x{self.sample:x},per_site=2,limit=8'
        code, log = run_with_plugin(case, self.guest, spec)
        self.assertEqual(code, 0, log.read_text(errors='replace'))
        rows = parse_trace(trace)
        start, events = rows[0], rows[1:-1]
        self.assertEqual((start['calls'], start['watch'], start['app_log']), (0, False, True))
        self.assertEqual([event['event'] for event in events], ['app_log', 'app_log'])
        first = events[0]
        self.assertTrue(first['abi_available'])
        self.assertEqual(first['object'], '0x40100000')
        self.assertEqual(first['selector'], 0x1234)
        self.assertEqual(len(first['payload']), 3)
        self.assertEqual(first['link'], f'0x{self.start_sym + 0xc:x}')
        self.assertIsNone(first['module_id'])
        self.assertEqual(first['module_id_source'], 'not_read')

    def test_mcalls_skips_aarch64_vcpu_and_normalizes_odd_address(self):
        case = self.root / 'mcalls-aarch64'
        trace = case / 'trace.jsonl'
        # Odd input is the Thumb form; mcalls masks bit 0 and must never fire on
        # the AArch64 vCPU whose numeric address matches after masking.
        spec = f'{self.plugin},out={trace},cpu=0,mcalls=0x{self.sample + 1:x},per_site=2,limit=4'
        code, log = run_with_plugin(case, self.guest, spec)
        self.assertEqual(code, 0, log.read_text(errors='replace'))
        rows = parse_trace(trace)
        start, events, summary = rows[0], rows[1:-1], rows[-1]
        self.assertEqual((start['calls'], start['mcalls']), (1, 1))
        self.assertEqual(events, [])
        self.assertEqual(summary['emitted'], 0)

    def test_m4_mcalls_matches_thumb_instruction_and_reports_arch(self):
        case = self.root / 'mcalls-m4'
        trace = case / 'trace.jsonl'
        spec = f'{self.plugin},out={trace},cpu=0,mcalls=0x8,per_site=2,limit=4'
        code, log = run_with_plugin(case, self.m4_guest, spec, m4=True)
        self.assertEqual(code, 0, log.read_text(errors='replace'))
        rows = parse_trace(trace)
        start, events, summary = rows[0], rows[1:-1], rows[-1]
        self.assertEqual((start['calls'], start['mcalls']), (1, 1))
        self.assertEqual([event['event'] for event in events], ['call', 'call'])
        self.assertEqual({(event['pc'], event['arch'], event['cpu']) for event in events},
                         {('0x8', 'm4', 0)})
        self.assertEqual(len(events[0]['args']), 4)
        # Callbacks observe registers at instruction entry: after one loop
        # iteration r0/r1 hold the values stored by 0x8/0xA.
        self.assertEqual(events[1]['args'][:2], ['0x11', '0x22'])
        self.assertEqual(events[0]['link'], '0xffffffff')
        self.assertEqual(summary['sites'], 1)

    def test_m4_mcalls_normalizes_thumb_bit_and_accepts_several_addresses(self):
        case = self.root / 'mcalls-m4-multi'
        trace = case / 'trace.jsonl'
        # 0x9 is 0x8 with the Thumb bit set; 0xA is the second instruction.
        spec = f'{self.plugin},out={trace},cpu=0,mcalls=0x9:0xA,per_site=2,limit=8'
        code, log = run_with_plugin(case, self.m4_guest, spec, m4=True)
        self.assertEqual(code, 0, log.read_text(errors='replace'))
        rows = parse_trace(trace)
        start, events = rows[0], rows[1:-1]
        self.assertEqual((start['calls'], start['mcalls']), (2, 2))
        self.assertTrue(all(event['arch'] == 'm4' for event in events))
        self.assertEqual({event['pc'] for event in events}, {'0x8', '0xa'})

    def test_m4_plain_calls_uses_aligned_thumb_vaddr_with_arm_arch(self):
        case = self.root / 'calls-m4'
        trace = case / 'trace.jsonl'
        # Observed on mps2-an386: qemu_plugin_insn_vaddr() reports the aligned
        # Thumb address (0x8), so the exact-match calls= option also matches.
        spec = f'{self.plugin},out={trace},cpu=0,calls=0x8,per_site=1,limit=2'
        code, log = run_with_plugin(case, self.m4_guest, spec, m4=True)
        self.assertEqual(code, 0, log.read_text(errors='replace'))
        rows = parse_trace(trace)
        start, events = rows[0], rows[1:-1]
        self.assertEqual((start['calls'], start['mcalls']), (1, 0))
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]['pc'], events[0]['arch']), ('0x8', 'arm'))

    def test_invalid_plugin_configurations_are_rejected(self):
        case = self.root / 'reject'
        case.mkdir()
        existing = case / 'existing.jsonl'
        existing.write_text('keep')
        new_output = case / 'new.jsonl'
        calls = f'calls=0x{self.sample:x}'
        cases = {
            'existing-output': f'{self.plugin},out={existing},{calls}',
            'unknown-option': f'{self.plugin},out={new_output},bogus=1',
            'missing-out': f'{self.plugin},{calls}',
            'odd-call': f'{self.plugin},out={new_output},calls=0x{self.sample + 1:x}',
            'duplicate-option': f'{self.plugin},out={new_output},out={case / "other.jsonl"},{calls}',
            'incomplete-watch': f'{self.plugin},out={new_output},lo=0x40100000,hi=0x40100008',
            'access-without-watch': f'{self.plugin},out={new_output},access=read',
            'bad-access': f'{self.plugin},out={new_output},access=sideways,{calls}',
            'odd-app-log': f'{self.plugin},out={new_output},app_log=0x{self.sample + 1:x}',
            'zero-limit': f'{self.plugin},out={new_output},{calls},limit=0',
            'zero-mcall': f'{self.plugin},out={new_output},mcalls=0x0',
            'thumb-bit-only-mcall': f'{self.plugin},out={new_output},mcalls=0x1',
            'duplicate-mcall-oddeven': f'{self.plugin},out={new_output},mcalls=0x{self.sample:x}:0x{self.sample + 1:x}',
            'cross-call-mcall': f'{self.plugin},out={new_output},calls=0x{self.sample:x},mcalls=0x{self.sample:x}',
            'cross-mcall-call': f'{self.plugin},out={new_output},mcalls=0x{self.sample:x},calls=0x{self.sample:x}',
            'duplicate-mcall-option': f'{self.plugin},out={new_output},mcalls=0x{self.sample:x},mcalls=0x{self.sample + 2:x}',
            'malformed-mcall': f'{self.plugin},out={new_output},mcalls=abc',
        }
        for name, spec in cases.items():
            with self.subTest(name=name):
                result = subprocess.run(base_command(self.guest) + ['-plugin', spec],
                                        capture_output=True, text=True, timeout=15)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Could not load plugin', result.stderr)
                self.assertFalse(new_output.exists())
                self.assertEqual(existing.read_text(), 'keep')

    def test_plugin_source_stays_read_only(self):
        source = PLUGIN_SOURCE.read_text(encoding='utf-8')
        self.assertIn('QEMU_PLUGIN_VERSION < 5', source)
        self.assertIn('qemu_plugin_mem_get_value', source)
        for forbidden in ('qemu_plugin_write_register', 'qemu_plugin_write_memory_vaddr',
                          'qemu_plugin_write_memory_hwaddr'):
            self.assertNotIn(forbidden, source)


class PluginSpecValidationTests(unittest.TestCase):
    def make_config(self, root):
        inputs = {name: root / name for name in runtime.REQUIRED}
        return runtime.Configuration(inputs, Path('/bin/true'), Path('/bin/true'), root / 'state', {})

    def test_runtime_appends_plugin_and_records_hash_and_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            plugin = root / 'zftrace.so'
            plugin.write_bytes(b'synthetic plugin fixture')
            spec = f'{plugin},out=/tmp/trace.jsonl,limit=10,access=both'
            plan = config.plan(root / 'run', {}, root / 'sensor', [], [spec])
            command = plan['command']
            index = command.index('-plugin')
            self.assertEqual(command[index + 1], f'{plugin.resolve()},out=/tmp/trace.jsonl,limit=10,access=both')
            record = plan['manifest']['plugins'][0]
            self.assertEqual(record['path'], str(plugin.resolve()))
            self.assertEqual(record['bytes'], len(b'synthetic plugin fixture'))
            self.assertEqual(record['sha256'], hashlib.sha256(b'synthetic plugin fixture').hexdigest())
            self.assertEqual(record['options'], ['out=/tmp/trace.jsonl', 'limit=10', 'access=both'])
            default = config.plan(root / 'run', {}, root / 'sensor', [])
            self.assertNotIn('-plugin', default['command'])
            self.assertNotIn('plugins', default['manifest'])

    def test_runtime_accepts_trace_gate_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            plugin = root / 'zftrace.so'
            plugin.write_bytes(b'fixture')
            spec = f'{plugin},out=/tmp/a,funcs=/tmp/f.txt,after=0x40080000,afterx0=7,cap=2'
            plan = config.plan(root / 'run', {}, root / 'sensor', [], [spec])
            record = plan['manifest']['plugins'][0]
            self.assertEqual(record['options'],
                             ['out=/tmp/a', 'funcs=/tmp/f.txt', 'after=0x40080000',
                              'afterx0=7', 'cap=2'])

    def test_runtime_accepts_mcalls_option(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            plugin = root / 'zftrace.so'
            plugin.write_bytes(b'fixture')
            spec = f'{plugin},out=/tmp/a,mcalls=0x40000008:0x4000000A'
            plan = config.plan(root / 'run', {}, root / 'sensor', [], [spec])
            record = plan['manifest']['plugins'][0]
            self.assertEqual(record['options'],
                             ['out=/tmp/a', 'mcalls=0x40000008:0x4000000A'])

    def test_runtime_rejects_malformed_plugin_specs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            plugin = root / 'zftrace.so'
            plugin.write_bytes(b'fixture')
            for spec in (str(root / 'missing.so') + ',out=/tmp/a',
                         f'{plugin},bogus=1',
                         f'{plugin},out=/tmp/a,out=/tmp/b',
                         f'{plugin},out=/tmp/a\n,limit=2',
                         f'{plugin},out=',
                         f'{plugin},access=sideways',
                         f'{plugin},noequals'):
                with self.subTest(spec=spec), self.assertRaises(ValueError):
                    config.plan(root / 'run', {}, root / 'sensor', [], [spec])


if __name__ == '__main__':
    unittest.main()
