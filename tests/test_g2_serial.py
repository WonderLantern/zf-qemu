"""Prototype tests for G2 opt-in serial socket and guest_shell tool."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from zf_qemu import runtime

TOOL = ROOT / 'tools' / 'guest_shell.py'


class SerialSocketCommandTests(unittest.TestCase):
    def make_config(self, root):
        inputs = {key: root / key for key in runtime.REQUIRED}
        inputs['nand'].write_bytes(b'synthetic nand template')
        return runtime.Configuration(inputs, Path('/bin/true'), Path('/bin/true'), root / 'state', {})

    def test_default_serial_is_file_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            run = root / 'state' / 'runs' / 'one'
            plan = config.plan(run, {}, root / 'sensor', [])
            command = plan['command']
            serial = command[command.index('-serial') + 1]
            self.assertEqual(serial, 'file:' + str(run / 'serial.log'))
            self.assertNotIn('-chardev', command)
            self.assertNotIn('serial_socket', plan['manifest'])

    def test_opt_in_serial_socket_adds_unix_chardev_and_logfile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            run = root / 'state' / 'runs' / 'one'
            plan = config.plan(run, {}, root / 'sensor', ['serial-socket=on'])
            command = plan['command']
            chardev = command[command.index('-chardev') + 1]
            self.assertEqual(
                chardev,
                f'socket,id=zfserial,path={run}/uart.sock,server=on,wait=off,logfile={run}/serial.log')
            self.assertEqual(command[command.index('-serial') + 1], 'chardev:zfserial')
            machine = command[command.index('-machine') + 1]
            self.assertNotIn('serial-socket', machine)
            self.assertEqual(plan['manifest']['serial_socket'], 'uart.sock')

    def test_environment_enables_socket_and_option_off_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            run = root / 'state' / 'runs' / 'one'
            with patch.dict(os.environ, {'ZF_SERIAL_SOCKET': '1'}):
                plan = config.plan(run, {}, root / 'sensor', [])
                self.assertIn('-chardev', plan['command'])
                off = config.plan(run, {}, root / 'sensor', ['serial-socket=off'])
                self.assertNotIn('-chardev', off['command'])
                self.assertEqual(off['command'][off['command'].index('-serial') + 1],
                                 'file:' + str(run / 'serial.log'))

    def test_invalid_serial_socket_value_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            with self.assertRaisesRegex(ValueError, 'serial-socket wants on or off'):
                config.plan(root / 'run', {}, root / 'sensor', ['serial-socket=maybe'])

    def test_long_path_is_rejected_for_serial_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self.make_config(root)
            run = root / ('x' * 90)
            with self.assertRaisesRegex(ValueError, 'too long for the serial Unix socket'):
                config.plan(run, {}, root / 'sensor', ['serial-socket=on'])


class FakeSerialServer(threading.Thread):
    def __init__(self, path, prompt=b'# ', reply_delay=0.0):
        super().__init__(daemon=True)
        self.path = Path(path)
        self.prompt = prompt
        self.reply_delay = reply_delay
        self.received = []
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(self.path))
        self.sock.listen(1)
        self.sock.settimeout(0.2)

    def run(self):
        self.ready.set()
        conn = None
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
                break
            except socket.timeout:
                continue
        if conn is None:
            return
        conn.settimeout(0.2)
        buf = b''
        try:
            while not self.stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while b'\n' in buf:
                    line, buf = buf.split(b'\n', 1)
                    self.received.append(line)
                    if self.reply_delay:
                        time.sleep(self.reply_delay)
                    if line:
                        conn.sendall(b'echo:' + line + b'\r\n' + self.prompt)
                    else:
                        conn.sendall(b'\r\n' + self.prompt)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self.join(timeout=2)


class GuestShellToolTests(unittest.TestCase):
    def test_attaches_via_run_dir_and_runs_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory) / 'run'
            run.mkdir()
            server = FakeSerialServer(run / 'uart.sock')
            server.start()
            server.ready.wait(2)
            try:
                result = subprocess.run(
                    [sys.executable, '-B', str(TOOL), '--run', str(run), '--wait', '3',
                     '--timeout', '3', 'echo hello', 'uname -a'],
                    capture_output=True, text=True, timeout=20)
            finally:
                server.close()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('echo:echo hello', result.stdout)
            self.assertIn('echo:uname -a', result.stdout)
            self.assertEqual(server.received, [b'', b'echo hello', b'uname -a'])

    def test_missing_socket_reports_opt_in_hint(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, '-B', str(TOOL), '--socket', str(Path(directory) / 'missing.sock'),
                 '--connect-wait', '0.2', 'echo x'],
                capture_output=True, text=True, timeout=20)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('serial socket not found', result.stderr)
            self.assertIn('serial-socket=on', result.stderr)

    def test_prompt_wait_timeout_returns_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'uart.sock'
            server = FakeSerialServer(path, prompt=b'')  # never sends a prompt
            server.start()
            server.ready.wait(2)
            try:
                result = subprocess.run(
                    [sys.executable, '-B', str(TOOL), '--socket', str(path), '--wait', '0.4',
                     '--timeout', '0.4', 'echo x'],
                    capture_output=True, text=True, timeout=20)
            finally:
                server.close()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('timed out waiting for shell prompt', result.stderr)


if __name__ == '__main__':
    unittest.main()
