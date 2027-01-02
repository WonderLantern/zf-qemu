#!/usr/bin/env python3
import json, threading, time, types, unittest
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import ProxyHandler, build_opener
from unittest.mock import patch
import tempfile

from zf_qemu import gui_server

@contextmanager
def idle_guard_stub():
    yield

def fake_config(directory):
    return types.SimpleNamespace(state_dir=Path(directory), media_dir=Path(directory),
                                 qemu_img=Path('/bin/true'), idle_guard=idle_guard_stub)

class RunDetailsTests(unittest.TestCase):
    def test_session_run_details(self):
        with tempfile.TemporaryDirectory() as directory:
            config = fake_config(directory)
            with patch.object(gui_server, 'CONFIG', config):
                session = gui_server.Session()
                self.assertEqual(session.run_details()['run'], None)
                run = Path(directory) / 'sample-a'
                run.mkdir()
                (run / 'manifest.json').write_text(json.dumps({
                    'inputs': {'eg': {'bytes': 1}},
                    'command': ['qemu-system-aarch64', '-machine', 'nikon-zf'],
                    'profile': 'functional Zf', 'camera_operations': 0}), encoding='utf-8')
                (run / 'qemu.log').write_text('qemu log line\n', encoding='utf-8')
                (run / 'sub').mkdir()
                session.run = run
                session.proc = None
                details = session.run_details()
                self.assertFalse(details['demo'])
                self.assertEqual(details['run'], str(run))
                self.assertFalse(details['running'])
                self.assertIsNone(details['pid'])
                self.assertEqual(details['manifest']['command'][0], 'qemu-system-aarch64')
                self.assertEqual(details['manifest']['camera_operations'], 0)
                files = {item['name']: item for item in details['files']}
                self.assertEqual(set(files), {'manifest.json', 'qemu.log', 'sub'})
                self.assertEqual(files['qemu.log']['bytes'], len('qemu log line\n'))
                self.assertFalse(files['qemu.log']['dir'])
                self.assertTrue(files['sub']['dir'])
                self.assertGreater(files['qemu.log']['mtime'], 0)
                session.proc = types.SimpleNamespace(pid=4321, poll=lambda: None)
                details = session.run_details()
                self.assertTrue(details['running'])
                self.assertEqual(details['pid'], 4321)
                session.proc = types.SimpleNamespace(pid=4321, poll=lambda: 7)
                self.assertFalse(session.run_details()['running'])
                self.assertIsNone(session.run_details()['pid'])

    def test_session_run_details_bad_or_missing_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            config = fake_config(directory)
            with patch.object(gui_server, 'CONFIG', config):
                session = gui_server.Session()
                run = Path(directory) / 'sample-b'
                run.mkdir()
                (run / 'manifest.json').write_text('{bad json', encoding='utf-8')
                session.run = run
                details = session.run_details()
                self.assertIsNone(details['manifest'])
                self.assertEqual([f['name'] for f in details['files']], ['manifest.json'])
                (run / 'manifest.json').write_bytes(b'x' * (256 * 1024 + 1))
                details = session.run_details()
                self.assertIsNone(details['manifest'])

    def test_demo_run_details(self):
        with tempfile.TemporaryDirectory() as directory:
            config = fake_config(directory)
            with patch.object(gui_server, 'CONFIG', config):
                demo = gui_server.DemoSession()
                details = demo.run_details()
                self.assertTrue(details['demo'])
                self.assertIsNone(details['run'])
                self.assertIsNone(details['pid'])
                self.assertEqual(details['files'], [])
                self.assertTrue(details['running'])

class FakeRunSession:
    def __init__(self):
        self.payload = {'demo': False, 'run': '/tmp/run', 'running': True,
                        'pid': 123, 'manifest': {'command': ['qemu']}, 'files': []}
        self.fail = False
    def run_details(self):
        if self.fail:
            raise Exception('boom')
        return self.payload

class RunRouteTests(unittest.TestCase):
    def test_api_run_route(self):
        fake = FakeRunSession()
        with patch.object(gui_server, 'S', fake), patch.object(gui_server, 'SESSION_TOKEN', 'tok'):
            server = ThreadingHTTPServer(('127.0.0.1', 0), gui_server.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                opener = build_opener(ProxyHandler({}))
                url = 'http://127.0.0.1:%d/api/run' % server.server_address[1]
                with opener.open(url) as response:
                    body = json.loads(response.read())
                    self.assertEqual(response.status, 200)
                    self.assertEqual(body['run'], '/tmp/run')
                    self.assertEqual(body['pid'], 123)
                    self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
                    self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
                fake.fail = True
                try:
                    opener.open(url)
                    self.fail('expected HTTP error')
                except Exception as exc:
                    self.assertEqual(getattr(exc, 'code', None), 500)
                    error = json.loads(exc.read())
                    self.assertEqual(error, {'error': 'boom'})
            finally:
                server.shutdown()
                server.server_close()

    def test_gui_html_has_run_details_panel(self):
        html = Path(gui_server.__file__).with_name('gui.html').read_text(encoding='utf-8')
        self.assertIn('id="run-details"', html)
        self.assertIn('id="run-info"', html)
        self.assertIn("fetch('/api/run'", html)
        self.assertIn('refreshRun', html)

if __name__ == '__main__':
    unittest.main(verbosity=2)
