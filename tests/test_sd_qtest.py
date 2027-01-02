"""Offline QEMU qtest checks for the Zf SDHCI/PIO storage path (no firmware required).

Synthetic boot ROM image and loader band are generated in a temporary directory:
the loader only needs the model's boot-header bytes, and the boot image only the
GIC redistributor CPU table entries the Zf machine checks. All card writes go to
a newly created sparse temporary file.
"""
import contextlib
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
QEMU = Path(os.environ.get('ZF_QTEST_QEMU', str(ROOT / '.cache' / 'build' / 'qemu-system-aarch64')))
BASE = 0x17820000
LOADER_SIZE = 0x160000
BOOT_HEADER = bytes([
    0x51, 0xa1, 0x00, 0x04, 0x00, 0x00, 0x20, 0x08,
    0x00, 0x00, 0x20, 0x08, 0x00, 0x00, 0x00, 0x00,
    0x90, 0x4a, 0x00, 0x00, 0x00, 0x10, 0x00, 0x00,
    0x00, 0x00, 0x16, 0x40, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x16, 0x40, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x16, 0x40, 0x00, 0x00, 0x00, 0x00,
    0x55, 0xaa, 0x55, 0xaa, 0x55, 0x55, 0xaa, 0xaa,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
])


def make_fixtures(directory):
    bios = bytearray(0x4200)
    struct.pack_into('<II', bios, 0, 0x14000000, 0xd503201f)
    for i in range(8):
        struct.pack_into('<Q', bios, 0x4000 + i * 8, 0x0D080000 + i * 0x20000 + 0x14)
    (directory / 'bootstrap.bin').write_bytes(bios)
    loader = bytearray(LOADER_SIZE)
    loader[:len(BOOT_HEADER)] = BOOT_HEADER
    (directory / 'loader.bin').write_bytes(loader)


@contextlib.contextmanager
def machine(directory, qemu, option='', drive=False):
    args = [qemu, '-machine', 'nikon-zf,image-in-dram=off,loader=' + str(directory / 'loader.bin') + option,
            '-smp', '4', '-bios', str(directory / 'bootstrap.bin'),
            '-accel', 'qtest', '-display', 'none', '-serial', 'null', '-monitor', 'none',
            '-qtest', 'stdio', '-qtest-log', os.devnull]
    if drive:
        args += ['-drive', f"if=none,id=probe-sd,format=raw,file={directory / 'card.raw'}"]
    with (directory / 'qemu.log').open('w+') as log:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=log, bufsize=0)
        try:
            yield proc
        except Exception:
            log.flush()
            log.seek(0)
            print(log.read()[-4000:], file=sys.stderr)
            raise
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def exchange(proc, command):
    proc.stdin.write((command + '\n').encode())
    line = bytearray()
    while not line.endswith(b'\n'):
        assert select.select([proc.stdout], [], [], 3)[0], f'qtest timeout: {command}'
        char = proc.stdout.read(1)
        assert char, f'QEMU closed qtest: {command}'
        line += char
    answer = line.decode().strip().split()
    assert answer[0] == 'OK', (command, answer)
    return int(answer[1], 0) if len(answer) > 1 else 0


def read(proc, offset, size='l'):
    return exchange(proc, f'read{size} {BASE + offset:#x}')


def write(proc, offset, value, size='l'):
    exchange(proc, f'write{size} {BASE + offset:#x} {value:#x}')


def wait_status(proc, bit):
    for _ in range(30):
        status = read(proc, 0x30)
        assert not status & 0xffff8000, f'SDHCI error {status:#x}'
        if status & bit:
            return
        exchange(proc, 'clock_step 10000000')
    raise AssertionError(f'missing SDHCI status {bit:#x}')


def command(proc, number, arg=0, flags=0x1a, transfer=0):
    write(proc, 0x30, 0xffffffff)
    write(proc, 0x08, arg)
    write(proc, 0x0c, ((number << 8) | flags) << 16 | transfer)
    wait_status(proc, 1)
    return read(proc, 0x10)


def test_card(qemu, capacity):
    with tempfile.TemporaryDirectory(prefix='zf-sd-qtest-') as temp:
        directory = Path(temp)
        make_fixtures(directory)
        initial = bytes((i * 17 + 29) & 255 for i in range(512))
        written = bytes((i * 31 + 7) & 255 for i in range(512))
        multi_written = bytes((i * 13 + i // 512 + 43) & 255 for i in range(1024))
        card = directory / 'card.raw'
        with card.open('xb') as f:
            f.truncate(capacity)
            f.seek(512)
            f.write(initial)
        with machine(directory, qemu) as proc:
            assert not read(proc, 0x24) & (1 << 16)
        with machine(directory, qemu, ',zf-sd-drive=probe-sd', drive=True) as proc:
            exchange(proc, 'clock_step 1000000000')
            assert read(proc, 0x24) & (1 << 16)
            write(proc, 0x2f, 1, 'b')
            write(proc, 0x29, 0x0f, 'b')
            write(proc, 0x2c, 0x0107, 'w')
            write(proc, 0x34, 0xffffffff)
            command(proc, 0, flags=0)
            assert command(proc, 8, 0x1aa) & 0xfff == 0x1aa
            for _ in range(30):
                command(proc, 55)
                ocr = command(proc, 41, 0x40ff8000, flags=2)
                if ocr & (1 << 31):
                    break
                exchange(proc, 'clock_step 100000000')
            assert ocr & (1 << 31), 'card never powered up'
            command(proc, 2, flags=9)
            rca = command(proc, 3) & 0xffff0000
            assert rca
            command(proc, 7, rca, flags=0x1b)
            command(proc, 16, 512)
            high_capacity = bool(ocr & (1 << 30))
            assert high_capacity == (capacity > 2 * 1024 ** 3)
            write(proc, 0x04, 0x00010200)
            command(proc, 17, 1 if high_capacity else 512, flags=0x3a, transfer=0x10)
            wait_status(proc, 0x20)
            result = b''.join(struct.pack('<I', read(proc, 0x20)) for _ in range(128))
            wait_status(proc, 2)
            assert result == initial, 'CMD17 did not return the backing file sector'
            write(proc, 0x04, 0x00010200)
            command(proc, 24, 2 if high_capacity else 1024, flags=0x3a)
            wait_status(proc, 0x10)
            for value, in struct.iter_unpack('<I', written):
                write(proc, 0x20, value)
            wait_status(proc, 2)
            write(proc, 0x04, 0x00020200)
            # Zf advertises SDMA (caps 0x1148328a), so PIO multi-block must not set bit 0.
            command(proc, 18, 1 if high_capacity else 512, flags=0x3a, transfer=0x36)
            result = bytearray()
            for _ in range(2):
                wait_status(proc, 0x20)
                write(proc, 0x30, 0x20)
                result += b''.join(struct.pack('<I', read(proc, 0x20)) for _ in range(128))
            wait_status(proc, 2)
            assert result == initial + written, 'CMD18 multi-block read mismatch'
            assert (command(proc, 13, rca) >> 9) & 15 == 4, 'auto CMD12 left card busy'
            write(proc, 0x04, 0x00020200)
            command(proc, 25, 3 if high_capacity else 1536, flags=0x3a, transfer=0x26)
            for block in (multi_written[:512], multi_written[512:]):
                wait_status(proc, 0x10)
                write(proc, 0x30, 0x10)
                for value, in struct.iter_unpack('<I', block):
                    write(proc, 0x20, value)
            wait_status(proc, 2)
            assert (command(proc, 13, rca) >> 9) & 15 == 4, 'auto CMD12 left card busy'
        with card.open('rb') as f:
            f.seek(512)
            assert f.read(512) == initial
            assert f.read(512) == written
            assert f.read(1024) == multi_written
            assert f.read(512) == bytes(512)
        with machine(directory, qemu, ',zf-sd-drive=missing') as proc:
            assert proc.wait(timeout=5) != 0
        assert "no block backend named 'missing'" in (directory / 'qemu.log').read_text()


@unittest.skipUnless(QEMU.is_file() and os.access(QEMU, os.X_OK), 'local QEMU build is missing')
class SdQtestTests(unittest.TestCase):
    def test_standard_and_high_capacity_cards(self):
        for capacity in (64 * 1024 ** 2, 4 * 1024 ** 3):
            with self.subTest(capacity=capacity):
                test_card(str(QEMU), capacity)


if __name__ == '__main__':
    unittest.main(verbosity=2)
