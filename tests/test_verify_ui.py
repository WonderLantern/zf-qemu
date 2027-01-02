"""Offline checks for tools/verify_ui.py against a synthetic loopback WebUI."""
import http.server
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlparse
import zlib

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('verify_ui', ROOT / 'tools' / 'verify_ui.py')
verify_ui = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_ui)

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


def fake_png(width, height, tag, blank=False):
    row = bytearray(width * 3)
    if not blank and row:
        row[0] = 255
        for index, value in enumerate(tag[:min(len(tag), width * 3 - 1)], 1):
            row[index] = value
    raw = b''.join(b'\x00' + bytes(row) for _ in range(height))

    def chunk(kind, payload):
        return (struct.pack('>I', len(payload)) + kind + payload +
                struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff))

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return PNG_SIGNATURE + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b'')


class FakeSession:
    def __init__(self):
        self.lock = threading.Lock()
        self.token = 'a1b2c3d4' * 6
        self.paused = False
        self.menu = False
        self.version = 1

    def snapshot(self):
        with self.lock:
            if not self.paused:
                self.version += 1
            panel = {'lcd': {'width': 16, 'height': 16, 'frames': 30},
                     'evf': {'width': 16, 'height': 16, 'frames': 30}}
            return {'session': 'synthetic-session', 'paused': self.paused, 'stale': False,
                    'frame_version': self.version,
                    'status': {'status': 'paused' if self.paused else 'running',
                               'running': not self.paused},
                    'state': {'zf-panel-state': json.dumps(panel)}}

    def frame(self, view):
        with self.lock:
            tag = (view + ('-menu' if self.menu else '')).encode()
            return fake_png(16, 16, tag)


class SequenceFakeSession(FakeSession):
    """Changing LCD frames to exercise per-attempt MENU return capture."""

    def __init__(self):
        super().__init__()
        self.menu_presses = 0
        self.attempt1_fetches = 0
        self.attempt2_fetches = 0

    def on_menu(self):
        self.menu_presses += 1

    def frame(self, view):
        with self.lock:
            if view == 'evf':
                return fake_png(16, 16, b'evf')
            if self.menu_presses == 0:
                tag = b'lcd'
            elif self.menu_presses == 1:
                tag = b'lcd-menu'
            elif self.menu_presses == 2:
                self.attempt1_fetches += 1
                tag = b'lcd-extra-a' if self.attempt1_fetches <= 2 else b'lcd-extra-b'
            elif self.menu_presses == 3:
                self.attempt2_fetches += 1
                tag = b'lcd' if self.attempt2_fetches == 1 else b'lcd-after-match'
            else:
                tag = b'lcd-after-match'
            return fake_png(16, 16, tag)


class FakeHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, body, content_type, code=200, disposition=None):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        if disposition:
            self.send_header('Content-Disposition', disposition)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, code=200):
        self._send(json.dumps(value).encode(), 'application/json', code)

    def do_GET(self):
        parsed = urlparse(self.path)
        fake = self.server.fake
        if parsed.path == '/':
            html = ('<script>const token=\'' + fake.token + '\';</script>'
                    '<div id="lcd"></div><button id="sd-list-button"></button>/api/input')
            self._send(html.encode(), 'text/html; charset=utf-8')
        elif parsed.path == '/api/state':
            self._json(fake.snapshot())
        elif parsed.path == '/api/frame':
            query = parse_qs(parsed.query)
            view = (query.get('view') or ['lcd'])[0]
            if view not in {'lcd', 'evf'}:
                self._json({'error': 'unsupported frame view'}, 400)
                return
            disposition = None
            if (query.get('download') or ['0'])[0] == '1':
                disposition = 'attachment; filename="zf-' + view + '.png"'
            self._send(fake.frame(view), 'image/png', disposition=disposition)
        else:
            self._json({'error': 'not found'}, 404)

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        body = self.rfile.read(length)
        fake = self.server.fake
        if self.headers.get('X-Zf-Token') != fake.token:
            self._json({'error': 'bad token'}, 403)
            return
        path = urlparse(self.path).path
        if path == '/api/vm/pause':
            with fake.lock:
                fake.paused = True
            self._json({'accepted': True, 'paused': True})
        elif path == '/api/vm/resume':
            with fake.lock:
                fake.paused = False
                fake.version += 1
            self._json({'accepted': True, 'paused': False})
        elif path == '/api/input':
            data = json.loads(body)
            if data.get('key') != 'menu':
                self._json({'error': 'unsupported key'}, 400)
                return
            with fake.lock:
                fake.menu = not fake.menu
                if hasattr(fake, 'on_menu'):
                    fake.on_menu()
            self._json({'accepted': 1, 'key': 'menu'})
        else:
            self._json({'error': 'not found'}, 404)


class VerifyUiTests(unittest.TestCase):
    def test_local_url_token_and_png_helpers(self):
        self.assertEqual(verify_ui.normalize_local_url('http://127.0.0.1:8766/'),
                         'http://127.0.0.1:8766')
        self.assertEqual(verify_ui.normalize_local_url('http://localhost:8766'),
                         'http://localhost:8766')
        for url in ('http://192.168.1.5:8766', 'https://127.0.0.1:8766',
                    'http://127.0.0.1:8766/foo', 'http://user@127.0.0.1:8766',
                    'http://127.0.0.1:8766/?x=1', 'http://127.0.0.1'):
            with self.assertRaises(ValueError):
                verify_ui.normalize_local_url(url)
        self.assertEqual(verify_ui.extract_token("<script>const token='" + 'a1' * 24 + "';</script>"), 'a1' * 24)
        with self.assertRaises(RuntimeError):
            verify_ui.extract_token("<script>const token='placeholder';</script>")
        self.assertEqual(verify_ui.png_size(fake_png(16, 16, b'x')), (16, 16))
        self.assertTrue(verify_ui.png_is_blank(fake_png(16, 16, b'x', blank=True)))
        self.assertFalse(verify_ui.png_is_blank(fake_png(16, 16, b'x')))
        with self.assertRaises(ValueError):
            verify_ui.png_size(b'\xff\xd8\xff')
        with self.assertRaises(ValueError):
            verify_ui.png_size(fake_png(0, 2, b'x'))

    def test_verify_passes_against_synthetic_loopback_session(self):
        fake = FakeSession()
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeHandler)
        server.fake = fake
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'ui-check'
                report = verify_ui.verify('http://127.0.0.1:%d' % server.server_address[1], output,
                                          menu=True, timeout=3, frame_timeout=2,
                                          menu_timeout=2, settle=0, poll=0.02)
                self.assertTrue(report['passed'], report)
                names = {item['name'] for item in report['checks']}
                expected = {'page_serves_session_token', 'page_has_camera_controls',
                            'wrong_token_rejected', 'state_unchanged_by_rejected_token',
                            'lcd_frame_png', 'lcd_frame_nonblank', 'evf_frame_png', 'lcd_dimensions_match_model',
                            'evf_dimensions_match_model', 'frames_advance', 'pause_acknowledged',
                            'paused_frame_stable', 'resume_acknowledged',
                            'resume_processing_continues', 'menu_changes_frame',
                            'menu_returns_to_reference', 'same_running_session'}
                self.assertTrue(expected <= names, expected - names)
                for filename in ('lcd.png', 'evf.png', 'menu.png', 'returned.png', 'result.json'):
                    self.assertTrue((output / filename).is_file(), filename)
                saved = json.loads((output / 'result.json').read_text(encoding='utf-8'))
                self.assertTrue(saved['passed'])
                self.assertFalse(fake.paused)
                self.assertFalse(fake.menu)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_menu_return_records_attempts_and_saves_matched_frame(self):
        fake = SequenceFakeSession()
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeHandler)
        server.fake = fake
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'menu-sequence'
                report = verify_ui.verify('http://127.0.0.1:%d' % server.server_address[1], output,
                                          menu=True, timeout=3, frame_timeout=2,
                                          menu_timeout=0.35, settle=0, poll=0.05)
                self.assertTrue(report['passed'], report)
                attempts = report.get('menu_return_attempts')
                self.assertIsNotNone(attempts, 'menu_return_attempts missing')
                self.assertEqual([item['attempt'] for item in attempts], [1, 2])
                self.assertTrue(attempts[0]['timed_out'])
                self.assertIsNone(attempts[0]['matched_hash'])
                extra_a = hashlib.sha256(fake_png(16, 16, b'lcd-extra-a')).hexdigest()
                extra_b = hashlib.sha256(fake_png(16, 16, b'lcd-extra-b')).hexdigest()
                self.assertIn(extra_a, attempts[0]['hashes'])
                self.assertIn(extra_b, attempts[0]['hashes'])
                self.assertFalse(attempts[1]['timed_out'])
                returned = (output / 'returned.png').read_bytes()
                returned_sha = hashlib.sha256(returned).hexdigest()
                self.assertEqual(returned_sha, attempts[1]['matched_hash'])
                self.assertIn(returned_sha[:16], report['menu_reference_hashes'])
                checks = {item['name']: item for item in report['checks']}
                self.assertIn('returned_frame_matches_reference', checks)
                self.assertIn('timed out', checks['menu_returns_to_reference'].get('detail', ''))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_verify_rejects_existing_output_and_remote_url(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'existing'
            output.mkdir()
            with self.assertRaises(ValueError):
                verify_ui.verify('http://127.0.0.1:1', output, timeout=0.1, frame_timeout=0.1)
            with self.assertRaises(ValueError):
                verify_ui.verify('http://192.0.2.1:8766', Path(directory) / 'new', timeout=0.1)
            self.assertFalse((Path(directory) / 'new').exists())


if __name__ == '__main__':
    unittest.main()
