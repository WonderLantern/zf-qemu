"""Firmware-free checks for tools/derive_window.py using synthetic SQLite data."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('derive_window', ROOT / 'tools' / 'derive_window.py')
derive_window = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(derive_window)


def make_db(path, rows):
    conn = sqlite3.connect(str(path))
    conn.execute('CREATE TABLE instructions(address TEXT PRIMARY KEY, '
                 'bytes_hex TEXT, function_entry TEXT, instruction TEXT)')
    for address, entry, text in rows:
        conn.execute('INSERT INTO instructions VALUES (?,?,?,?)',
                     (format(address, '08x'), '', entry, text))
    conn.commit()
    conn.close()


class DeriveTests(unittest.TestCase):
    def test_const_window_materialised_offsets_and_csel_join(self):
        rows = [
            (0x40001000, '40001000', 'mov x8,#0x0'),
            (0x40001004, '40001000', 'movk x8,#0x1544, LSL #16'),
            (0x40001008, '40001000', 'movk x8,#0x0, LSL #32'),
            (0x4000100c, '40001000', 'movk x8,#0x0, LSL #48'),
            (0x40001010, '40001000', 'str wzr,[x8]'),
            (0x40001014, '40001000', 'ldr w9,[x8, #0x4]'),
            (0x40001018, '40001000', 'str w9,[x8, #0x300]'),
            (0x4000101c, '40001000', 'ret'),
            # second function: branch/CSEL select between +0x20 and +0x30
            (0x40001100, '40001100', 'mov x8,#0x15440000'),
            (0x40001104, '40001100', 'cmp w1,#0x1'),
            (0x40001108, '40001100', 'b.eq 0x40001120'),
            (0x4000110c, '40001100', 'add x10,x8,#0x20'),
            (0x40001110, '40001100', 'b 0x40001128'),
            (0x40001120, '40001100', 'add x10,x8,#0x30'),
            (0x40001124, '40001100', 'b 0x40001128'),
            (0x40001128, '40001100', 'add x11,x8,#0x40'),
            (0x4000112c, '40001100', 'csel x12,x10,x11,eq'),
            (0x40001130, '40001100', 'str w2,[x12]'),
            (0x40001134, '40001100', 'ldr w3,[x8, #0x44]'),
            (0x40001138, '40001100', 'ret'),
            # unrelated window base must not contribute
            (0x40001200, '40001200', 'mov x8,#0x0'),
            (0x40001204, '40001200', 'movk x8,#0x280, LSL #16'),
            (0x40001208, '40001200', 'str wzr,[x8, #0x10]'),
            (0x4000120c, '40001200', 'ret'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'search.sqlite'
            make_db(db, rows)
            report = derive_window.derive(db, 0x40001000, 0x40001300, (0x15440000, 0x15450000))
        self.assertEqual(report['mode'], 'const-window')
        self.assertEqual(report['functions'], 3)
        self.assertEqual(set(report['offsets']), {'0x0', '0x4', '0x20', '0x30', '0x40', '0x44', '0x300'})
        self.assertIn('w', report['offsets']['0x20']['kinds'])
        self.assertIn('r', report['offsets']['0x44']['kinds'])
        self.assertIn('0x40001100', report['offsets']['0x20']['funcs'])
        self.assertIn('0x40001100', report['offsets']['0x30']['funcs'])
        self.assertNotIn('0x10', report['offsets'])

    def test_orphan_instructions_grouped_only_when_enabled(self):
        rows = [
            (0x40002000, '', 'mov x8,#0x0'),
            (0x40002004, '', 'movk x8,#0x1544, LSL #16'),
            (0x40002008, '', 'str w0,[x8, #0x18]'),
            (0x4000200c, '', 'ret'),
            (0x40002010, '40002010', 'ret'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'search.sqlite'
            make_db(db, rows)
            with_orphans = derive_window.derive(db, 0x40002000, 0x40002100, (0x15440000, 0x15450000))
            without = derive_window.derive(db, 0x40002000, 0x40002100, (0x15440000, 0x15450000),
                                           include_orphans=False)
        self.assertIn('0x18', with_orphans['offsets'])
        self.assertEqual(with_orphans['orphans'], ['orphan:40002000'])
        self.assertNotIn('0x18', without['offsets'])
        self.assertEqual(without['orphans'], [])

    def test_cli_json_and_header_and_refuses_overwrite(self):
        rows = [
            (0x40003000, '40003000', 'mov x8,#0x0'),
            (0x40003004, '40003000', 'movk x8,#0x1544, LSL #16'),
            (0x40003008, '40003000', 'str wzr,[x8]'),
            (0x4000300c, '40003000', 'str wzr,[x8, #0x308]'),
            (0x40003010, '40003000', 'ldr w9,[x8, #0x30c]'),
            (0x40003014, '40003000', 'ldrb w9,[x8, #0x30d]'),
            (0x40003018, '40003000', 'ret'),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / 'search.sqlite'
            make_db(db, rows)
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'derive_window.py'),
                                   '--sqlite', str(db), '--range', '0x40003000', '0x40003100',
                                   '--const-window', '0x15440000', '0x15450000', '--json'],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(set(report['offsets']), {'0x0', '0x308', '0x30c', '0x30d'})
            self.assertIn('c', report['offsets']['0x0']['kinds'])
            self.assertIn('w', report['offsets']['0x308']['kinds'])
            header = root / 'window.h'
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'derive_window.py'),
                                   '--sqlite', str(db), '--range', '0x40003000', '0x40003100',
                                   '--const-window', '0x15440000', '0x15450000',
                                   '--header', str(header), '--name', 'ENGINE1544', '--macro', 'ZF_ENGINE1544'],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            text = header.read_text()
            self.assertIn('#define ZF_ENGINE1544_BASE    0x15440000ULL', text)
            self.assertIn('static const uint16_t engine1544_offsets[]', text)
            self.assertIn('0x0308,', text)
            self.assertIn('0x0000,', text)
            self.assertIn('unaligned offsets were excluded', text)
            self.assertIn('0x30d', text)
            self.assertIn('candidate/lower bound', text)
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'derive_window.py'),
                                   '--sqlite', str(db), '--range', '0x40003000', '0x40003100',
                                   '--const-window', '0x15440000', '0x15450000',
                                   '--header', str(header)], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)

    def test_bad_ranges_and_empty_range_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'search.sqlite'
            make_db(db, [])
            with self.assertRaises(ValueError):
                derive_window.derive(db, 0x40003000, 0x40003100, (0x15450000, 0x15440000))
            with self.assertRaises(ValueError):
                derive_window.derive(db, 0x40003000, 0x40003000, (0x15440000, 0x15450000))
            with self.assertRaises(ValueError):
                derive_window.derive(db, 0x40003000, 0x40003100, (0x15440000, 0x15450000))


if __name__ == '__main__':
    unittest.main()
