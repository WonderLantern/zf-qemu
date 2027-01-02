#!/usr/bin/env python3
import json, tempfile, threading, types, unittest
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener
from unittest.mock import patch

from zf_qemu import gui_server

@contextmanager
def idle_guard_stub():
    yield

def fake_config(directory):
    return types.SimpleNamespace(state_dir=Path(directory), media_dir=Path(directory),
                                 qemu_img=Path('/bin/true'), idle_guard=idle_guard_stub)

class LogChunkTests(unittest.TestCase):
    def test_tail_incremental_and_utf8_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                session = gui_server.Session()
                run = Path(directory) / 'run'
                run.mkdir()
                text = 'Z63_SCANOUT: first frame\n中文字符串\nZF_PANELS: lcd\n'
                (run / 'qemu.log').write_text(text, encoding='utf-8')
                session.run = run
                session.log_path = None
                full = (run / 'qemu.log').read_bytes()
                tail = session.log_chunk('qemu', -1, 12)
                self.assertTrue(tail['reset'])
                self.assertTrue(tail['exists'])
                self.assertEqual(tail['size'], len(full))
                self.assertEqual(tail['next'], len(full))
                self.assertEqual(tail['data'].encode('utf-8'), full[-12:])
                self.assertTrue(tail['eof'])
                first = session.log_chunk('qemu', 0, 4)
                self.assertEqual(first['data'], 'Z63_')
                self.assertEqual(first['next'], 4)
                self.assertFalse(first['eof'])
                second = session.log_chunk('qemu', first['next'], 4)
                self.assertEqual(first['data'] + second['data'], 'Z63_SCAN')
                collected = b''
                offset = 0
                while True:
                    part = session.log_chunk('qemu', offset, 4)
                    self.assertNotIn('\ufffd', part['data'])
                    collected += part['data'].encode('utf-8')
                    offset = part['next']
                    if part['eof']:
                        break
                self.assertEqual(collected, full)
                after_end = session.log_chunk('qemu', len(full), 16)
                self.assertEqual(after_end['data'], '')
                self.assertTrue(after_end['eof'])
                shrunk = session.log_chunk('qemu', len(full) + 5, 16)
                self.assertTrue(shrunk['reset'])
                self.assertEqual(shrunk['data'], text[:16])

    def test_utf8_small_limits_and_tail_mid_char(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                session = gui_server.Session()
                run = Path(directory) / 'run'
                run.mkdir()
                session.run = run
                session.log_path = None
                for text, limit in (('中文', 1), ('中文', 2), ('A😀B', 1), ('A😀B', 2)):
                    (run / 'qemu.log').write_text(text, encoding='utf-8')
                    offset = 0
                    parts = []
                    steps = 0
                    while True:
                        chunk = session.log_chunk('qemu', offset, limit)
                        self.assertNotIn('\ufffd', chunk['data'])
                        if not chunk['eof']:
                            self.assertGreater(chunk['next'], offset)
                        parts.append(chunk['data'])
                        offset = chunk['next']
                        steps += 1
                        self.assertLess(steps, 100)
                        if chunk['eof']:
                            break
                    self.assertEqual(''.join(parts), text)
                (run / 'qemu.log').write_text('中文字符', encoding='utf-8')
                tail3 = session.log_chunk('qemu', -1, 4)
                self.assertTrue(tail3['reset'])
                self.assertNotIn('\ufffd', tail3['data'])
                self.assertEqual(tail3['data'], '符')
                self.assertEqual(tail3['next'], len('中文字符'.encode('utf-8')))
                (run / 'qemu.log').write_text('A😀B', encoding='utf-8')
                tail4 = session.log_chunk('qemu', -1, 2)
                self.assertTrue(tail4['reset'])
                self.assertNotIn('\ufffd', tail4['data'])
                self.assertEqual(tail4['data'], 'B')
                self.assertEqual(tail4['next'], len('A😀B'.encode('utf-8')))
                (run / 'qemu.log').write_text('😀', encoding='utf-8')
                tail_empty = session.log_chunk('qemu', -1, 1)
                self.assertNotIn('\ufffd', tail_empty['data'])
                self.assertEqual(tail_empty['data'], '')
                self.assertEqual(tail_empty['next'], 4)
                (run / 'qemu.log').write_bytes(b'ok\xe4\xb8')
                trunc = session.log_chunk('qemu', 2, 1)
                self.assertEqual(trunc['data'], '\ufffd')
                self.assertEqual(trunc['next'], 4)
                self.assertTrue(trunc['eof'])
                mid = session.log_chunk('qemu', 3, 1)
                self.assertEqual(mid['next'], 4)
                self.assertTrue(mid['eof'])

    def test_demo_utf8_small_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                demo = gui_server.DemoSession()
                target = demo.logs()
                for limit in (1, 2):
                    offset = 0
                    parts = []
                    steps = 0
                    while True:
                        chunk = demo.log_chunk('qemu', offset, limit)
                        self.assertNotIn('\ufffd', chunk['data'])
                        if not chunk['eof']:
                            self.assertGreater(chunk['next'], offset)
                        parts.append(chunk['data'])
                        offset = chunk['next']
                        steps += 1
                        self.assertLess(steps, 500)
                        if chunk['eof']:
                            break
                    self.assertEqual(''.join(parts), target)
                for limit in (1, 2, 3):
                    tail = demo.log_chunk('qemu', -1, limit)
                    self.assertNotIn('\ufffd', tail['data'])
                    self.assertEqual(tail['next'], len(target.encode('utf-8')))

    def test_sources_missing_and_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                session = gui_server.Session()
                run = Path(directory) / 'run'
                run.mkdir()
                session.run = run
                self.assertFalse(session.log_chunk('qemu', 0, 16)['exists'])
                self.assertFalse(session.log_chunk('serial', -1, 16)['exists'])
                (run / 'serial.log').write_text('serial-out\n', encoding='utf-8')
                chunk = session.log_chunk('serial', -1, 16)
                self.assertTrue(chunk['exists'])
                self.assertEqual(chunk['data'], 'serial-out\n')
                (run / 'gui-inputs.jsonl').write_text('{"input":1}\n', encoding='utf-8')
                self.assertEqual(session.log_chunk('inputs', 0, 32)['data'], '{"input":1}\n')
                other = Path(directory) / 'other.log'
                other.write_text('other-log\n', encoding='utf-8')
                session.log_path = other
                self.assertEqual(session.log_chunk('qemu', 0, 32)['data'], 'other-log\n')
                for args in (('bogus', 0, 16), ('qemu', -2, 16), ('qemu', 0, 0), ('qemu', 0, 300000)):
                    with self.assertRaises(ValueError):
                        session.log_chunk(*args)

    def test_demo_log_chunk(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                demo = gui_server.DemoSession()
                qemu = demo.log_chunk('qemu', -1, 4096)
                self.assertTrue(qemu['reset'])
                self.assertIn('web --dry-run', qemu['data'])
                self.assertEqual(qemu['data'], demo.logs())
                inputs = demo.log_chunk('inputs', 0, 4096)
                self.assertEqual(json.loads(inputs['data']), {'time': 0, 'demo': True, 'input': 'none'})
                serial = demo.log_chunk('serial', 0, 16)
                self.assertEqual(serial['data'], '')
                self.assertTrue(serial['eof'])

class FakeLogSession:
    def logs(self):
        return 'legacy text'
    def log_chunk(self, source, offset, limit):
        if source == 'bogus':
            raise ValueError('bad source')
        return {'source': source, 'offset': 0, 'next': 5, 'size': 5, 'reset': True,
                'exists': True, 'data': 'hello', 'eof': True}

class LogRouteTests(unittest.TestCase):
    def test_api_log_json_and_legacy(self):
        with patch.object(gui_server, 'S', FakeLogSession()), patch.object(gui_server, 'SESSION_TOKEN', 'tok'):
            server = ThreadingHTTPServer(('127.0.0.1', 0), gui_server.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                opener = build_opener(ProxyHandler({}))
                base = 'http://127.0.0.1:%d' % server.server_address[1]
                with opener.open(base + '/api/log?format=json&source=qemu&offset=-1&limit=16') as response:
                    body = json.loads(response.read())
                    self.assertEqual(body['data'], 'hello')
                    self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
                    self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
                with opener.open(base + '/api/log') as response:
                    self.assertEqual(response.read(), b'legacy text')
                    self.assertIn('text/plain', response.headers.get('Content-Type'))
                for path in ('/api/log?source=bogus', '/api/log?offset=abc'):
                    with self.assertRaises(HTTPError) as ctx:
                        opener.open(base + path)
                    self.assertEqual(ctx.exception.code, 400)
                    self.assertIn('error', json.loads(ctx.exception.read()))
            finally:
                server.shutdown()
                server.server_close()

    def test_gui_html_has_log_controls(self):
        html = Path(gui_server.__file__).with_name('gui.html').read_text(encoding='utf-8')
        for marker in ('id="log-source"', 'id="log-filter"', 'id="log-tags"', 'id="log-status"',
                       'const fetchLog=', '/api/log?format=json', '末尾片段', 'logPaused', 'const cleanLog='):
            self.assertIn(marker, html)

if __name__ == '__main__':
    unittest.main(verbosity=2)
