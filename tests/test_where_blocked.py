"""Tests and safety gate for the T10 offline -d exec log analyzer."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import where_blocked as wb  # noqa: E402

TOOL = ROOT / 'tools' / 'where_blocked.py'


def trace_line(pc, cpu=0, host_ptr=0x7F0000001234, symbol='sym'):
    return (f'Trace {cpu}: 0x{host_ptr:x} '
            f'[00000000/{pc:016x}/00000000/00000000] {symbol}\n')


class WhereBlockedTests(unittest.TestCase):
    def write_json(self, root, name, data):
        path = Path(root) / name
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def test_parses_second_bracket_field_and_classifies(self):
        pcs = [0x1000, 0x2000, 0x3000, 0x1000, 0x4000, 0x1400, 0x2000, 0x3000, 0x1400, 0x4000]
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'exec.log'
            log.write_text(''.join(trace_line(pc) for pc in pcs) + 'noise line\n', encoding='utf-8')
            regions = self.write_json(directory, 'regions.json', {'regions': [
                {'name': 'kernel', 'lo': '0x1000', 'hi': '0x1800', 'kernel': True},
                {'name': 'app', 'lo': '0x2000', 'hi': '0x3800'},
            ]})
            functions = self.write_json(directory, 'functions.json', {'functions': [
                {'name': 'kern_a', 'addr': '0x1000', 'end': '0x1800'},
                {'name': 'kern_b', 'addr': '0x1400', 'end': '0x1500'},
                {'name': 'app_a', 'addr': '0x2000', 'size': '0x800'},
            ]})
            report = wb.analyze(log, wb.load_regions(regions), wb.load_functions(functions),
                                slices=5, context=2)
        self.assertEqual(report['executions'], 10)
        self.assertEqual(report['ignored_lines'], 1)
        self.assertEqual(report['distinct_blocks'], 5)
        self.assertEqual(report['frontier']['index'], 5)
        self.assertEqual(report['frontier']['pc'], '0x1400')
        self.assertEqual(report['frontier']['function'], 'kern_b')
        self.assertEqual(report['frontier']['region'], 'kernel')
        self.assertEqual([x['index'] for x in report['frontier']['before']], [3, 4])
        self.assertEqual([x['index'] for x in report['frontier']['after']], [6, 7])
        self.assertEqual(report['frontier']['before'][1]['region'], 'unclassified')
        self.assertEqual(report['frontier']['before'][1]['function'], 'unclassified')
        self.assertTrue(report['non_kernel_available'])
        self.assertEqual(report['non_kernel_frontier']['index'], 4)
        self.assertEqual(report['non_kernel_frontier']['pc'], '0x4000')
        self.assertEqual(report['non_kernel_frontier']['region'], 'unclassified')
        self.assertEqual(report['last_execution']['index'], 9)
        self.assertEqual(report['last_execution']['pc'], '0x4000')
        names = {row['name']: row for row in report['regions']}
        self.assertEqual(names['kernel']['executions'], 4)
        self.assertEqual(names['app']['executions'], 4)
        self.assertEqual(names['unclassified']['executions'], 2)
        self.assertEqual(sum(x['new_blocks'] for x in report['growth']['buckets']), 5)
        self.assertEqual(report['growth']['width'], 2)

    def test_missing_tables_mark_everything_unclassified(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'exec.log'
            log.write_text(trace_line(0x1000) + trace_line(0x2000), encoding='utf-8')
            report = wb.analyze(log, slices=2, context=1)
        self.assertFalse(report['parameters']['regions_supplied'])
        self.assertFalse(report['parameters']['functions_supplied'])
        self.assertEqual([row['name'] for row in report['regions']], ['unclassified'])
        self.assertEqual(report['frontier']['region'], 'unclassified')
        self.assertEqual(report['frontier']['function'], 'unclassified')
        self.assertFalse(report['non_kernel_available'])
        self.assertIsNone(report['non_kernel_frontier'])
        text = wb.render_text(report)
        self.assertIn('unavailable (no region has kernel=true)', text)
        self.assertIn('all unclassified', text)

    def test_json_cli_and_text_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'exec.log'
            log.write_text(''.join(trace_line(pc) for pc in (0x1000, 0x1000, 0x2000)),
                           encoding='utf-8')
            regions = self.write_json(directory, 'r.json', [
                {'name': 'app', 'lo': 0x1000, 'hi': 0x1800, 'kernel': False},
            ])
            result = subprocess.run(
                [sys.executable, '-B', str(TOOL), str(log), '--regions', str(regions),
                 '--slices', '2', '--context', '1', '--json'],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data['executions'], 3)
            self.assertEqual(data['frontier']['pc'], '0x2000')
            self.assertEqual(data['frontier']['region'], 'unclassified')
            text = subprocess.run(
                [sys.executable, '-B', str(TOOL), str(log), '--regions', str(regions),
                 '--context', '1'], capture_output=True, text=True, timeout=30)
            self.assertEqual(text.returncode, 0, text.stderr)
            self.assertIn('frontier (last first-execution of any block)', text.stdout)
            self.assertIn('non-kernel frontier: unavailable', text.stdout)

    def test_invalid_tables_and_empty_log_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'exec.log'
            log.write_text('', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'no QEMU -d exec Trace lines'):
                wb.analyze(log)
            overlap = self.write_json(directory, 'overlap.json', [
                {'name': 'a', 'lo': '0x1000', 'hi': '0x2000'},
                {'name': 'b', 'lo': '0x1800', 'hi': '0x2800'},
            ])
            with self.assertRaisesRegex(ValueError, 'overlapping regions'):
                wb.load_regions(overlap)
            reserved = self.write_json(directory, 'reserved.json', [
                {'name': 'unclassified', 'lo': '0x1000', 'hi': '0x2000'},
            ])
            with self.assertRaisesRegex(ValueError, 'other than "unclassified"'):
                wb.load_regions(reserved)
            bad_fn = self.write_json(directory, 'badfn.json', [
                {'name': 'x', 'addr': '0x1000'},
            ])
            with self.assertRaisesRegex(ValueError, 'needs end or size'):
                wb.load_functions(bad_fn)
            bad_slices = Path(directory) / 'good.log'
            bad_slices.write_text(trace_line(0x1000), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '--slices'):
                wb.analyze(bad_slices, slices=0)
            missing = subprocess.run(
                [sys.executable, '-B', str(TOOL), str(Path(directory) / 'missing.log')],
                capture_output=True, text=True, timeout=30)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn('log file not found', missing.stderr)

    def test_context_zero_keeps_frontier_and_last_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'exec.log'
            log.write_text(''.join(trace_line(pc) for pc in (0x1000, 0x2000, 0x1000)),
                           encoding='utf-8')
            report = wb.analyze(log, slices=2, context=0)
            self.assertEqual(report['frontier']['pc'], '0x2000')
            self.assertEqual(report['frontier']['before'], [])
            self.assertEqual(report['frontier']['after'], [])
            self.assertEqual(report['last_execution']['index'], 2)
            self.assertEqual(report['last_execution']['pc'], '0x1000')
            result = subprocess.run(
                [sys.executable, '-B', str(TOOL), str(log), '--context', '0', '--json'],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['last_execution']['pc'], '0x1000')

    def test_large_log_is_processed_with_bounded_state(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'big.log'
            with log.open('w', encoding='utf-8') as stream:
                for i in range(120000):
                    pc = 0x1000 + (i % 40) * 0x10
                    stream.write(trace_line(pc, host_ptr=0x7F0000000000 + i))
            report = wb.analyze(log, slices=50, context=4)
        self.assertEqual(report['executions'], 120000)
        self.assertEqual(report['distinct_blocks'], 40)
        self.assertEqual(sum(x['new_blocks'] for x in report['growth']['buckets']), 40)
        self.assertLessEqual(len(report['growth']['buckets']), 51)
        self.assertLessEqual(len(report['frontier']['after']), 4)

    def test_safety_gate_no_qemu_launch_network_or_hardcoded_addresses(self):
        source = TOOL.read_text(encoding='utf-8')
        for forbidden in ('subprocess', 'urllib', 'requests', 'socket', 'os.system',
                          'Popen', 'idasql', 'qmp', 'http://', 'https://',
                          'nikon-z63', 'nikon-zf', 'qemu-system'):
            self.assertNotIn(forbidden, source, f'forbidden token {forbidden!r} in tool source')
        long_hex = re.findall(r'0[xX][0-9a-fA-F]{5,}', source)
        self.assertEqual(long_hex, [], f'hardcoded long hex literal(s) in tool source: {long_hex}')
        imports = re.findall(r'^(?:import|from)\s+(\S+)', source, re.MULTILINE)
        self.assertEqual(set(imports), {'argparse', 'bisect', 'json', 'pathlib', 're', 'sys'})


if __name__ == '__main__':
    unittest.main()
