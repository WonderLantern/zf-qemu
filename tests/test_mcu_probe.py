"""Offline protocol tests for the T9 mcu_probe prototype (fake RSP server)."""
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools' / 'mcu_probe.py'


def checksum(body):
    return ('%02x' % (sum(body) & 0xff)).encode()


def packet(body):
    raw = body.encode()
    return b'$' + raw + b'#' + checksum(raw)


def regs_g_bytes():
    # r0..r12 (13 words), sp, lr (odd Thumb return), pc (even breakpoint address), xpsr
    values = [0x11111111, 0x22222222, 0x33333333, 0x44444444] + [0x55555555] * 9
    values += [0x20001000, 0x08000123, 0x08000200]
    return struct.pack('<17I', *values, 0x01000000).hex()


class FakeM4RspServer(threading.Thread):
    def __init__(self, path, hits=2, attach_reply='T05thread:p02.05;'):
        super().__init__(daemon=True)
        self.path = Path(path)
        self.hits = hits
        self.attach_reply = attach_reply
        self.commands = []
        self.interrupts = 0
        self.mem = bytes.fromhex(''.join(
            struct.pack('<I', word).hex() for word in
            [0x08000123, 0x08000456, 0xdeadbeef, 0x08000789]))
        self.mem_base = 0x20001000
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        self.sock.listen(1)
        self.sock.settimeout(0.2)
        self.ready = threading.Event()
        self.stop_event = threading.Event()
        self.error = None

    def send_packet(self, conn, body):
        conn.sendall(packet(body))

    def run(self):
        self.ready.set()
        conn = None
        while not self.stop_event.is_set():
            try:
                conn, _ = self.sock.accept()
                break
            except socket.timeout:
                continue
        if conn is None:
            return
        conn.settimeout(0.2)
        buf = bytearray()
        continued = 0
        step_pending = False
        try:
            while not self.stop_event.is_set():
                try:
                    data = conn.recv(65536)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf.extend(data)
                while buf:
                    if buf[0] == 0x03:
                        del buf[0]
                        self.interrupts += 1
                        self.send_packet(conn, 'T02thread:p02.05;')
                        continue
                    if buf[0] in (ord('+'), ord('-')):
                        del buf[0]
                        continue
                    if buf[0] != ord('$'):
                        raise RuntimeError('unexpected byte %r' % buf[0])
                    end = buf.find(b'#')
                    if end < 0 or len(buf) < end + 3:
                        break
                    body = bytes(buf[1:end]).decode('latin1')
                    del buf[:end + 3]
                    conn.sendall(b'+')
                    self.commands.append(body)
                    response = self.handle(body, continued, step_pending)
                    if body == 'vCont;c':
                        continued = response[1]
                        response = response[0]
                    if body.startswith('vCont;s'):
                        step_pending = True
                        response = None
                    elif step_pending and body.startswith('Z1,'):
                        step_pending = False
                    if response is not None:
                        self.send_packet(conn, response)
                    if body.startswith('vCont;s'):
                        self.send_packet(conn, 'T05thread:p02.05;')
        except Exception as exc:
            self.error = repr(exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def handle(self, body, continued, step_pending):
        if body.startswith('qSupported'):
            return 'PacketSize=4000'
        if body == 'vAttach;2':
            return self.attach_reply
        if body.startswith('Hg') or body.startswith('Hc'):
            return 'OK'
        if body.startswith('Z1,') or body.startswith('z1,'):
            return 'OK'
        if body == 'g':
            return regs_g_bytes()
        if body.startswith('m'):
            addr_s, len_s = body[1:].split(',')
            addr, length = int(addr_s, 16), int(len_s, 16)
            start = addr - self.mem_base
            chunk = self.mem[max(0, start):max(0, start) + length]
            if start < 0 or not chunk:
                return 'E14'
            return chunk.hex()
        if body == 'vCont;c':
            if continued < self.hits:
                return ('T05thread:p02.05;', continued + 1)
            return (None, continued)
        if body.startswith('vCont;s'):
            return None
        if body.startswith('D;'):
            return 'OK'
        if body == '?':
            return 'T05thread:p01.01;'
        return ''

    def close(self):
        self.stop_event.set()
        try:
            self.sock.close()
        except Exception:
            pass
        self.join(timeout=2)


class McuProbeTests(unittest.TestCase):
    def run_tool(self, run, *args, timeout=20):
        return subprocess.run([sys.executable, '-B', str(TOOL), '--run', str(run), *args],
                              capture_output=True, text=True, timeout=timeout)

    def test_two_hits_stack_walk_memory_and_detach(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / 'run'
            run.mkdir()
            server = FakeM4RspServer(run / 'gdb.sock', hits=2)
            server.start()
            server.ready.wait(2)
            try:
                result = self.run_tool(
                    run, '--bp', '0x08000200', '--seconds', '3', '--max', '2',
                    '--stack', '16', '--code-lo', '0x08000000', '--code-hi', '0x08060000',
                    '--mem', '0x20001000:4')
            finally:
                server.close()
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            hits = [row for row in rows if row['kind'] == 'hit']
            self.assertEqual(len(hits), 2)
            self.assertEqual(hits[0]['pc'], '0x08000200')
            self.assertEqual(hits[0]['r0'], '0x11111111')
            self.assertEqual(hits[0]['lr'], '0x08000123')
            self.assertEqual(hits[0]['sp'], '0x20001000')
            self.assertEqual([w['target'] for w in hits[0]['stack_code_words']],
                             ['0x08000122', '0x08000788'])
            self.assertEqual(hits[0]['mem'][0]['addr'], '0x20001000')
            self.assertEqual(hits[0]['mem'][0]['hex'], '23010008')
            self.assertEqual(rows[0]['kind'], 'attach')
            self.assertEqual(rows[0]['tid'], 'p02.05')
            self.assertEqual(server.error, None)
            self.assertIn('vAttach;2', server.commands)
            self.assertIn('Z1,8000200,2', server.commands)
            self.assertIn('g', server.commands)
            self.assertIn('z1,8000200,2', server.commands)
            self.assertIn('vCont;s:p02.05', server.commands)
            self.assertIn('D;2', server.commands)
            self.assertIn('D;1', server.commands)
            self.assertGreaterEqual(server.interrupts, 1)
            self.assertLess(server.commands.index('vAttach;2'),
                            server.commands.index('Hgp02.05'))

    def test_light_mode_omits_wide_regs_and_stack(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / 'run'
            run.mkdir()
            server = FakeM4RspServer(run / 'gdb.sock', hits=1)
            server.start()
            server.ready.wait(2)
            try:
                result = self.run_tool(run, '--bp', '0x08000200', '--seconds', '2', '--max', '1',
                                       '--light')
            finally:
                server.close()
            self.assertEqual(result.returncode, 0, result.stderr)
            hit = next(json.loads(x) for x in result.stdout.splitlines() if '"kind": "hit"' in x)
            self.assertEqual(hit['pc'], '0x08000200')
            self.assertNotIn('r4', hit)
            self.assertNotIn('stack_code_words', hit)
            self.assertNotIn('mem', hit)

    def test_timeout_returns_1_and_detaches(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / 'run'
            run.mkdir()
            server = FakeM4RspServer(run / 'gdb.sock', hits=0)
            server.start()
            server.ready.wait(2)
            try:
                result = self.run_tool(run, '--bp', '0x08000200', '--seconds', '0.35', '--max', '1')
            finally:
                server.close()
            self.assertEqual(result.returncode, 1, result.stderr)
            rows = [json.loads(x) for x in result.stdout.splitlines()]
            self.assertTrue(any(r['kind'] == 'timeout' for r in rows))
            self.assertIn('D;2', server.commands)

    def test_attach_error_returns_2_without_detach_loop(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / 'run'
            run.mkdir()
            server = FakeM4RspServer(run / 'gdb.sock', attach_reply='E01')
            server.start()
            server.ready.wait(2)
            try:
                result = self.run_tool(run, '--bp', '0x08000200')
            finally:
                server.close()
            self.assertEqual(result.returncode, 2, result.stderr)
            rows = [json.loads(x) for x in result.stdout.splitlines()]
            self.assertEqual(rows[-1]['kind'], 'error')
            self.assertNotIn('D;2', server.commands)

    def test_missing_socket_and_invalid_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / 'run'
            run.mkdir()
            result = self.run_tool(run, '--bp', '0x08000200', '--attach-timeout', '0.1')
            self.assertEqual(result.returncode, 2)
            self.assertIn('gdb.sock missing', result.stdout)
            bad = self.run_tool(run, '--bp', '0x08000200', '--code-lo', '0x08000000')
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('--code-lo and --code-hi', bad.stderr)
            bad2 = self.run_tool(run, '--bp', 'notanumber')
            self.assertNotEqual(bad2.returncode, 0)

    def test_safety_gate_reuses_gdb_probe_and_has_no_hardcoded_addresses(self):
        source = TOOL.read_text(encoding='utf-8')
        self.assertIn('from gdb_probe import Rsp, read_mem', source)
        for forbidden in ('subprocess', 'Popen', 'urllib', 'requests', 'idasql',
                          'qemu-system', 'nikon-z63', 'nikon-zf', 'os.system'):
            self.assertNotIn(forbidden, source, forbidden)
        long_hex = re.findall(r'0[xX][0-9a-fA-F]{5,}', source)
        self.assertEqual(long_hex, [], long_hex)
        self.assertIn("vAttach;2", source)
        self.assertIn("Z1,%x,2", source)
        self.assertIn("--code-lo", source)
        self.assertIn("--code-hi", source)


if __name__ == '__main__':
    unittest.main()
