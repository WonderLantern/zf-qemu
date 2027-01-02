"""Firmware-free checks for tools/li_debug_console.py (requires dtc)."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('li_debug_console', ROOT / 'tools' / 'li_debug_console.py')
li_debug_console = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(li_debug_console)

SKIP = None if shutil.which('dtc') else 'dtc is not installed'


def make_dtb(dts):
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / 'in.dts'
        dst = Path(tmp) / 'out.dtb'
        src.write_text(dts)
        subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', str(src), '-o', str(dst)],
                       check=True, capture_output=True)
        return dst.read_bytes()


def make_container(directory, node='serial@f000000'):
    dts = '''/dts-v1/;
/ {
    chosen {
        bootargs = "console=ttyS0,115200 rdinit=/sbin/init keepinitrd";
        stdout-path = "/%s";
    };
    %s {
        compatible = "test,uart";
        console = "disabled";
        status = "okay";
    };
    sibling@1 {
        value = <0x1234>;
    };
};
''' % (node, node)
    blob = make_dtb(dts)
    unit = 4
    count = (len(blob) + 2047) // 2048 + 1
    total_units = unit + count + 4
    data = bytearray(total_units * 2048 + 2)
    data[:4] = b'NISI'
    struct.pack_into('<I', data, 0x10, 4)
    struct.pack_into('<III', data, 0x40, unit, count, len(blob))
    data[unit * 2048:unit * 2048 + len(blob)] = blob
    # marker bytes after the first DTB area and the historic container trailer
    data[(unit + count) * 2048] = 0x5A
    data[-2:] = b'\xab\xcd'
    path = Path(directory) / 'source.li'
    path.write_bytes(bytes(data))
    return path, data, blob, unit, count


@unittest.skipIf(SKIP, SKIP)
class LiDebugConsoleTests(unittest.TestCase):
    def test_removes_console_property_and_writes_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, original, blob, unit, count = make_container(tmp)
            output = Path(tmp) / 'debug.li'
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'li_debug_console.py'),
                                   str(source), str(output)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            printed = json.loads(proc.stdout)
            receipt = json.loads(Path(str(output) + '.json').read_text())
            self.assertEqual(printed, receipt)
            self.assertTrue(receipt['debug'])
            self.assertFalse(receipt['update_package'])
            self.assertEqual(receipt['node'], 'serial@f000000')
            self.assertEqual(receipt['source_sha256'], hashlib.sha256(original).hexdigest())
            data = output.read_bytes()
            self.assertEqual(receipt['output_sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual(len(data), len(original))
            self.assertEqual(data[-2:], b'\xab\xcd')
            self.assertEqual(data[:0x48], original[:0x48])
            self.assertEqual(data[0x4c:unit * 2048], original[0x4c:unit * 2048])
            self.assertEqual(data[(unit + count) * 2048:], original[(unit + count) * 2048:])
            new_size = struct.unpack_from('<I', data, 0x48)[0]
            self.assertEqual(receipt['dtb_bytes'], [len(blob), new_size])
            dts = li_debug_console.dtc_convert('dtb2dts', data[unit * 2048:unit * 2048 + new_size]).decode()
            node_start = dts.index('serial@f000000 {')
            node_end = dts.index('\n\t};', node_start)
            block = dts[node_start:node_end]
            self.assertNotIn('console = "disabled";', block)
            self.assertIn('bootargs = "console=ttyS0,115200 rdinit=/sbin/init keepinitrd";', dts)
            self.assertIn('sibling@1', dts)
            self.assertEqual(receipt['removed_line'], 'console = "disabled";')
            self.assertEqual(receipt['tool_sha256'],
                             hashlib.sha256((ROOT / 'tools' / 'li_debug_console.py').read_bytes()).hexdigest())

    def test_refuses_existing_output_and_existing_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, original, _blob, _unit, _count = make_container(tmp)
            output = Path(tmp) / 'debug.li'
            output.write_bytes(b'keep')
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'li_debug_console.py'),
                                   str(source), str(output)], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(output.read_bytes(), b'keep')
            self.assertFalse(Path(str(output) + '.json').exists())
            output.unlink()
            Path(str(output) + '.json').write_text('keep-receipt')
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'li_debug_console.py'),
                                   str(source), str(output)], capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(output.exists())
            self.assertEqual(Path(str(output) + '.json').read_text(), 'keep-receipt')

    def test_custom_node_parameter(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, _original, _blob, unit, _count = make_container(tmp, node='uart@1234')
            output = Path(tmp) / 'debug.li'
            proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'li_debug_console.py'),
                                   str(source), str(output), '--node', 'uart@1234'],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = output.read_bytes()
            size = struct.unpack_from('<I', data, 0x48)[0]
            dts = li_debug_console.dtc_convert('dtb2dts', data[unit * 2048:unit * 2048 + size]).decode()
            self.assertNotIn('console = "disabled";', dts)
            self.assertIn('uart@1234', dts)

    def test_rejects_bad_containers_and_missing_property(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / 'not-nisi'
            bad.write_bytes(b'not a container')
            cases = [(bad, [])]
            source, original, _blob, unit, count = make_container(tmp)
            truncated = root / 'truncated'
            data = bytearray(original)
            struct.pack_into('<III', data, 0x40, len(original) // 2048, count, len(original))
            truncated.write_bytes(bytes(data))
            cases.append((truncated, []))
            no_prop_dtb = make_dtb('/dts-v1/;\n/ {\n    serial@f000000 {\n        compatible = "test,uart";\n    };\n};\n')
            no_prop = root / 'no-prop'
            data = bytearray(original)
            size_pos = unit * 2048
            count_units = count
            data[size_pos:size_pos + count_units * 2048] = no_prop_dtb + bytes(count_units * 2048 - len(no_prop_dtb))
            struct.pack_into('<I', data, 0x48, len(no_prop_dtb))
            no_prop.write_bytes(bytes(data))
            cases.append((no_prop, []))
            cases.append((source, ['--node', 'serial@999999']))
            for index, (path, extra) in enumerate(cases):
                with self.subTest(case=index):
                    output = root / ('out%d.li' % index)
                    proc = subprocess.run([sys.executable, '-B', str(ROOT / 'tools' / 'li_debug_console.py'),
                                           str(path), str(output), *extra], capture_output=True, text=True)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertFalse(output.exists())
                    self.assertFalse(Path(str(output) + '.json').exists())


if __name__ == '__main__':
    unittest.main()
