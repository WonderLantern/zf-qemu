#!/usr/bin/env python3
import json
import pathlib
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
TOOL_DIR = HERE if (HERE / 'mmio_scan.py').is_file() else HERE.parent / 'tools'
TOOL = TOOL_DIR / 'mmio_scan.py'
sys.path.insert(0, str(TOOL_DIR))
import mmio_scan  # noqa: E402

IMAGE_BASE = 0x40160000
BAND = (0x08000000, 0x20000000)
NOP = 0xD503201F
ADD_X1 = 0x91000421


def movz(rd, imm16, hw=0):
    return 0xD2800000 | ((hw & 3) << 21) | ((imm16 & 0xFFFF) << 5) | rd


def movk(rd, imm16, hw=0):
    return 0xF2800000 | ((hw & 3) << 21) | ((imm16 & 0xFFFF) << 5) | rd


def adrp(rd, target_page, pc):
    imm = ((target_page & ~0xFFF) - (pc & ~0xFFF)) >> 12
    return 0x90000000 | ((imm & 3) << 29) | (((imm >> 2) & 0x7FFFF) << 5) | rd


def ldr_lit(rd, delta_bytes, wide=True):
    imm = (delta_bytes // 4) & 0x7FFFF
    opcode = 0x58000000 if wide else 0x18000000
    return opcode | (imm << 5) | rd


def write_words(words, size=0x100):
    buf = bytearray(size)
    for off, word in words.items():
        struct.pack_into('<I', buf, off, word)
    return bytes(buf)


class MmioScanTests(unittest.TestCase):
    def test_movz_movk_sites_and_pending_filter(self):
        image = bytearray(write_words({
            0x00: movz(0, 0x1782, 1),
            0x04: movk(0, 0, 0),
            0x08: ADD_X1,
            0x0C: movz(1, 0x1AA, 1),
            0x10: movk(1, 0xA, 2),
            0x14: ADD_X1,
            0x20: movz(2, 0x1782, 1),
            0x24: ADD_X1,
        }, 0x100))
        struct.pack_into('<Q', image, 0x80, 0x17820002)
        struct.pack_into('<I', image, 0x90, ldr_lit(3, 0x80 - 0x90, wide=True))
        struct.pack_into('<I', image, 0x94, ADD_X1)
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'img.bin'
            path.write_bytes(image)
            pages = mmio_scan.sites(path, IMAGE_BASE, BAND)
        self.assertEqual(set(pages), {0x17820000})
        self.assertEqual(pages[0x17820000], {IMAGE_BASE, IMAGE_BASE + 0x20})
        self.assertNotIn(0x1AA00000, pages)

    def test_adrp_and_literal_loads(self):
        buf = bytearray(0x200)
        struct.pack_into('<I', buf, 0x00, adrp(4, 0x15480000, IMAGE_BASE))
        struct.pack_into('<I', buf, 0x04, ADD_X1)
        struct.pack_into('<Q', buf, 0x180, 0x17830000)
        struct.pack_into('<I', buf, 0x40, ldr_lit(5, 0x180 - 0x40, wide=True))
        struct.pack_into('<I', buf, 0x44, ADD_X1)
        struct.pack_into('<I', buf, 0x1A0, 0x17800000)
        struct.pack_into('<I', buf, 0x80, ldr_lit(6, 0x1A0 - 0x80, wide=False))
        struct.pack_into('<I', buf, 0x84, ADD_X1)
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'img.bin'
            path.write_bytes(bytes(buf))
            pages = mmio_scan.sites(path, IMAGE_BASE, BAND)
        self.assertEqual(pages[0x15480000], {IMAGE_BASE})
        self.assertEqual(pages[0x17830000], {IMAGE_BASE + 0x40})
        self.assertEqual(pages[0x17800000], {IMAGE_BASE + 0x80})

    def test_text_range_limits_scan(self):
        image = write_words({0x00: movz(0, 0x1782, 1), 0x04: ADD_X1,
                             0x08: movz(1, 0x1783, 1), 0x0C: ADD_X1}, 0x20)
        board = '#define Z63_A_BASE 0x17820000\n#define Z63_B_BASE 0x17830000\n'
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            path = root / 'img.bin'
            board_path = root / 'board.c'
            path.write_bytes(image)
            board_path.write_text(board, encoding='utf-8')

            def cli_pages(text):
                out = root / ('out-' + text.replace(':', '_') + '.json')
                subprocess.run([
                    sys.executable, '-B', str(TOOL), str(path),
                    '--board', str(board_path), '--text', text, '--json', str(out),
                ], check=True, capture_output=True, text=True)
                return [row['page'] for row in json.loads(out.read_text(encoding='utf-8'))['pages']]

            self.assertEqual(cli_pages('8:8'), ['0x17830000'])
            self.assertEqual(cli_pages('0:8'), ['0x17820000'])
            self.assertEqual(mmio_scan.sites(path, IMAGE_BASE, BAND, (8, 16)),
                             {0x17830000: {IMAGE_BASE + 8}})

    def test_board_regions_and_covered(self):
        board = '''
#define Z63_MAIN_BASE 0x14000000
#define Z63_EXPR_BASE (0x10000000 + 2 MiB)
#define Z63_ALIAS_BASE (Z63_MAIN_BASE + 0x1000)
#define Z63_LOW 0x00100000
static const uint32_t z63_extra_bases[] = { 0x17820000, 0x17830000, 0x00100000 };
'''
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'board.c'
            path.write_text(board, encoding='utf-8')
            regions = mmio_scan.board_regions(path, BAND)
        names = dict(regions)
        self.assertEqual(names['Z63_MAIN_BASE'], 0x14000000)
        self.assertEqual(names['Z63_EXPR_BASE'], 0x10200000)
        self.assertEqual(names['Z63_ALIAS_BASE'], 0x14001000)
        self.assertEqual([v for n, v in regions if n == 'z63_extra_bases[]'],
                         [0x17820000, 0x17830000])
        self.assertNotIn(0x00100000, names.values())
        bases = [b for _, b in regions]
        self.assertEqual(mmio_scan.covered(0x14000000, regions, bases, 0x100000), 'Z63_MAIN_BASE')
        self.assertEqual(mmio_scan.covered(0x14001000, regions, bases, 0x100000), 'Z63_ALIAS_BASE')
        self.assertEqual(mmio_scan.covered(0x14002000, regions, bases, 0x100000), 'Z63_ALIAS_BASE+')
        self.assertEqual(mmio_scan.covered(0x17820000, regions, bases, 0x100000), 'z63_extra_bases[]')
        self.assertIsNone(mmio_scan.covered(0x19000000, regions, bases, 0x100000))

    def test_board_directory_parses_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / 'nikon-a.h').write_text('#define Z63_A_BASE 0x15480000\n', encoding='utf-8')
            (root / 'nikon-b.h').write_text('#define ZF_B_BASE (Z63_A_BASE + 0x16000)\n', encoding='utf-8')
            (root / 'other.h').write_text('#define OTHER_BASE 0x17000000\n', encoding='utf-8')
            regions = mmio_scan.board_regions(root, BAND)
        names = dict(regions)
        self.assertEqual(names['Z63_A_BASE'], 0x15480000)
        self.assertEqual(names['ZF_B_BASE'], 0x15496000)
        self.assertNotIn('OTHER_BASE', names)

    def test_cli_json_and_pointer_only(self):
        image = write_words({0x00: movz(0, 0x1782, 1), 0x04: ADD_X1}, 0x100)
        data = bytearray(0x40)
        struct.pack_into('<Q', data, 8, 0x17830000)
        struct.pack_into('<Q', data, 16, 0x17820000)
        struct.pack_into('<Q', data, 24, 0x100000000)
        board = '''
#define Z63_MAIN_BASE 0x14000000
#define Z63_SD_BASE 0x17820000
#define Z63_SDIO_BASE 0x17830000
'''
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            image_path = root / 'img.bin'
            data_path = root / 'data.bin'
            board_path = root / 'board.c'
            json_path = root / 'out.json'
            image_path.write_bytes(image)
            data_path.write_bytes(bytes(data))
            board_path.write_text(board, encoding='utf-8')
            proc = subprocess.run([
                sys.executable, '-B', str(TOOL), str(image_path),
                '--board', str(board_path), '--data', str(data_path),
                '--data-base', '0xa02800000', '--json', str(json_path),
            ], capture_output=True, text=True, check=True)
            payload = json.loads(json_path.read_text(encoding='utf-8'))
        self.assertIn('MMIO pages referenced     : 1', proc.stdout)
        self.assertEqual(payload['image_base'], '0x40160000')
        self.assertEqual(payload['pages'][0]['page'], '0x17820000')
        self.assertEqual(payload['pages'][0]['sites'], 1)
        self.assertEqual(payload['pages'][0]['region'], 'Z63_SD_BASE')
        ptr_pages = [row['page'] for row in payload['pointer_only']]
        self.assertEqual(ptr_pages, ['0x17830000'])
        self.assertEqual(payload['pointer_only'][0]['held_at'], ['0xa02800008'])
        self.assertEqual(payload['pointer_only'][0]['region'], 'Z63_SDIO_BASE')

    def test_cli_default_board_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            arm = root / 'qemu' / 'hw' / 'arm'
            arm.mkdir(parents=True)
            (arm / 'nikon-z63.c').write_text('#define Z63_A_BASE 0x14000000\n', encoding='utf-8')
            (arm / 'nikon-zf-extra.h').write_text('#define ZF_B_BASE 0x17820000\n', encoding='utf-8')
            (arm / 'other.h').write_text('#define OTHER_BASE 0x17830000\n', encoding='utf-8')
            image = write_words({0x00: movz(0, 0x1782, 1), 0x04: ADD_X1}, 0x20)
            img = root / 'img.bin'
            out = root / 'out.json'
            img.write_bytes(image)
            subprocess.run([
                sys.executable, '-B', str(TOOL), str(img), '--json', str(out),
            ], cwd=root, check=True, capture_output=True, text=True)
            pages = json.loads(out.read_text(encoding='utf-8'))['pages']
        self.assertEqual(pages[0]['page'], '0x17820000')
        self.assertEqual(pages[0]['region'], 'ZF_B_BASE')

    def test_cli_rejects_invalid_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            image = root / 'img.bin'
            board = root / 'board.c'
            image.write_bytes(bytes(16))
            board.write_text('#define X_BASE 0x14000000\n', encoding='utf-8')
            for extra in (['--band', '0x20000000:0x08000000'], ['--top', '0']):
                proc = subprocess.run([
                    sys.executable, '-B', str(TOOL), str(image),
                    '--board', str(board), *extra,
                ], capture_output=True, text=True)
                self.assertNotEqual(proc.returncode, 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
