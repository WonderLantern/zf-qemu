"""Prototype tests for G3 read-only HMP whitelist endpoint (tmp only)."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from zf_qemu import gui_server


class FakeConfig:
    def __init__(self, directory):
        self.state_dir = Path(directory)
        self.media_dir = Path(directory)


def make_session(directory):
    with patch.object(gui_server, 'CONFIG', FakeConfig(directory)):
        session = gui_server.Session()
    session.proc = Mock()
    session.proc.poll.return_value = None
    session.run = Path(directory)
    session.qmp = Mock(return_value='VM status: running\n')
    return session


class HmpWhitelistTests(unittest.TestCase):
    def test_fixed_commands_and_x_forms(self):
        for command in ('info status', 'info cpus', 'info registers', 'info qtree', 'info mtree'):
            self.assertEqual(gui_server.validate_hmp(command), command)
            self.assertEqual(gui_server.validate_hmp('  ' + '  '.join(command.split()) + ' '), command)
        self.assertEqual(gui_server.validate_hmp('x/4xb 0x40189a7c'), 'x/4xb 0x40189a7c')
        self.assertEqual(gui_server.validate_hmp('x /16xb 0x0000A04B7EF00'), 'x/16xb 0xa04b7ef00')
        self.assertEqual(gui_server.validate_hmp('x/4g 0x1000'), 'x/4g 0x1000')
        self.assertEqual(gui_server.validate_hmp('x/8 0x1000'), 'x/8 0x1000')
        self.assertEqual(gui_server.validate_hmp('info status', cpu=4), 'info status')

    def test_rejects_writes_and_out_of_policy_commands(self):
        bad = [
            'quit', 'q', 'system_reset', 'xp/4xb 0x0', 'xp /16xb 0x1000',
            'x/4xb 0x40189a7c; quit', 'x/4xb 0x40189a7c\ninfo status', 'x/65xb 0x40189a7c',
            'x/0b 0x0', 'x/4xb 0xzz', 'x/4xbq 0x40189a7c', 'x/4bx 0x40189a7c',
            'x/4xb 0x10000000000000000', 'x/4i 0x40189a7c', 'x/8i 0x40189a7c',
            'info registers -a', 'info qtree; quit', 'write 0 0 0', 'x/4xb',
            'x/4xb $pc', 'x/4xb $sp', 'x/4xb 0x0 + 4', '', None, 5,
        ]
        for command in bad:
            with self.subTest(command=command), self.assertRaises(ValueError):
                gui_server.validate_hmp(command)
        for cpu in (-1, 5, 1.5, True, '0', None):
            with self.assertRaises(ValueError):
                gui_server.validate_hmp('info status', cpu=cpu)


class HmpSessionTests(unittest.TestCase):
    def test_session_hmp_calls_qmp_and_logs_command_only(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            result = session.hmp(' info   status ')
            self.assertEqual(result, {'accepted': True, 'command': 'info status',
                                      'cpu': 0, 'output': 'VM status: running\n'})
            self.assertEqual(session.qmp.call_args_list[0].args,
                             ('human-monitor-command',
                              {'cpu-index': 0, 'command-line': 'info status'}))
            session.qmp.reset_mock()
            session.qmp.return_value = '0000: 0x1234\n'
            result = session.hmp('x /4xb 0x40189a7c', cpu=2)
            self.assertEqual(result['cpu'], 2)
            self.assertEqual(session.qmp.call_args_list[0].args,
                             ('human-monitor-command',
                              {'cpu-index': 2, 'command-line': 'x/4xb 0x40189a7c'}))
            logs = [json.loads(line) for line in
                    (Path(directory) / 'gui-inputs.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual([(x['kind'], x['command'], x['cpu']) for x in logs],
                             [('hmp', 'info status', 0), ('hmp', 'x/4xb 0x40189a7c', 2)])
            self.assertNotIn('output', logs[0])

    def test_session_hmp_requires_running_and_string_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            with self.assertRaises(ValueError):
                session.hmp('quit')
            self.assertEqual(session.qmp.call_count, 0)
            session.qmp.return_value = None
            with self.assertRaisesRegex(RuntimeError, 'unexpected HMP reply'):
                session.hmp('info status')
            session.proc.poll.return_value = 0
            with self.assertRaisesRegex(RuntimeError, 'QEMU is not running'):
                session.hmp('info status')


class HmpHttpTests(unittest.TestCase):
    def test_api_hmp_requires_token_and_forwards(self):
        received = []

        class Fake:
            def hmp(self, command, cpu=0):
                normalized = gui_server.validate_hmp(command, cpu)
                received.append((normalized, cpu))
                return {'accepted': True, 'command': normalized, 'cpu': cpu, 'output': 'OUT'}

        with patch.object(gui_server, 'S', Fake()), patch.object(gui_server, 'SESSION_TOKEN', 'test-token'):
            server = ThreadingHTTPServer(('127.0.0.1', 0), gui_server.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:%d' % server.server_address[1]
            try:
                body = json.dumps({'command': 'info status'}).encode()
                with self.assertRaises(HTTPError) as denied:
                    urlopen(Request(base + '/api/hmp', data=body, method='POST',
                                    headers={'Content-Type': 'application/json'}))
                self.assertEqual(denied.exception.code, 403)
                request = Request(base + '/api/hmp', data=json.dumps({'command': 'x /4xb 0x1000', 'cpu': 3}).encode(),
                                  method='POST',
                                  headers={'X-Zf-Token': 'test-token', 'Content-Type': 'application/json'})
                with urlopen(request) as response:
                    payload = json.loads(response.read())
                self.assertEqual(payload, {'accepted': True, 'command': 'x/4xb 0x1000', 'cpu': 3, 'output': 'OUT'})
                self.assertEqual(received[-1], ('x/4xb 0x1000', 3))
                bad = Request(base + '/api/hmp', data=json.dumps({'command': 'quit'}).encode(),
                              method='POST',
                              headers={'X-Zf-Token': 'test-token', 'Content-Type': 'application/json'})
                with self.assertRaises(HTTPError) as rejected:
                    urlopen(bad)
                self.assertEqual(rejected.exception.code, 400)
                self.assertIn('read-only whitelist', rejected.exception.read().decode())
            finally:
                server.shutdown()
                server.server_close()

    def test_demo_and_html(self):
        demo = gui_server.DemoSession()
        result = demo.hmp('info qtree')
        self.assertTrue(result['demo'])
        self.assertEqual(result['command'], 'info qtree')
        with self.assertRaises(ValueError):
            demo.hmp('system_reset')
        html = (ROOT / 'zf_qemu' / 'gui.html').read_text(encoding='utf-8')
        self.assertIn('id="hmp-panel"', html)
        self.assertIn('data-hmp="info status"', html)
        self.assertIn('data-hmp="info cpus"', html)
        self.assertIn('data-hmp="info registers"', html)
        self.assertIn('data-hmp="info qtree"', html)
        self.assertIn('data-hmp="info mtree"', html)
        self.assertNotIn('$pc', html)
        self.assertEqual(html.count("api('/api/hmp'"), 1)
        self.assertIn("api('/api/hmp',{command,cpu:0})", html)
        self.assertIn("id=\"hmp-output\"", html)
        source = (ROOT / 'zf_qemu' / 'gui_server.py').read_text(encoding='utf-8')
        self.assertIn('HMP_FIXED', source)
        self.assertIn('human-monitor-command', source)
        self.assertIn('read-only whitelist', source)


if __name__ == '__main__':
    unittest.main()
