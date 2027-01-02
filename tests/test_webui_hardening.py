"""WebUI request boundary, session token, stale, capture-counter and dry-run contracts."""
import base64
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import signal
import socket
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener, urlopen
import zipfile

from zf_qemu import gui_server, runtime, sd_export
from zf_qemu.media import create_card
from test_gui_extras import make_captures_card


@contextmanager
def idle_guard_stub():
    yield


def fake_config(directory):
    return types.SimpleNamespace(state_dir=Path(directory), media_dir=Path(directory),
                                 qemu_img=Path('/bin/true'), idle_guard=idle_guard_stub)


class FakeSession:
    def __init__(self):
        self.paused = False
        self.received = []

    def snapshot(self):
        return {'status': {'running': not self.paused,
                           'status': 'paused' if self.paused else 'running'},
                'paused': self.paused, 'stale': False}

    def logs(self):
        return 'demo-log'

    def frame(self, view):
        if view not in ('lcd', 'evf'):
            raise ValueError('unsupported frame view')
        return b'PNGDATA'

    def card_list(self, target):
        if target not in ('sd', 'microsd'):
            raise ValueError('target must be sd or microsd')
        return {'target': target, 'image': '/tmp/card.raw', 'files': []}

    def card_download(self, target, relative):
        raise ValueError('unknown card file')

    def card_archive(self, target='sd'):
        raise RuntimeError('stop the QEMU session before reading or exporting the virtual card')

    def upload(self, target, filename, payload):
        return {'target': target, 'name': filename, 'bytes': len(payload)}

    def upload_test_input(self, filename, payload):
        return {'name': filename, 'bytes': len(payload), 'width': 0, 'height': 0}

    def reset_test_input(self, restart=True):
        return {'name': 'reset', 'bytes': 0, 'width': 0, 'height': 0, 'restarted': False}

    def pause(self):
        self.paused = True
        return {'accepted': True, 'paused': True}

    def resume(self):
        self.paused = False
        return {'accepted': True, 'paused': False}

    def restart(self):
        return {'accepted': True, 'restarted': True, 'pending': True}

    def start(self):
        return {'run': '/tmp/run', 'status': 'running'}

    def stop(self):
        return {'status': 'stopped'}

    def press(self, key, repeat=1, interval=.26):
        self.received.append(('key', key))
        if key not in {'menu', 'shutter'}:
            raise ValueError('unsupported key')
        return {'accepted': repeat, 'key': key}

    def control(self, body):
        self.received.append(('control', body.get('kind')))
        if body.get('kind') == 'bogus':
            raise ValueError('unsupported control')
        return {'accepted': True, 'kind': body.get('kind')}


class HandlerBase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeSession()
        self.token = 'test-token'
        for name, value in (('S', self.fake), ('SESSION_TOKEN', self.token)):
            patcher = patch.object(gui_server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), gui_server.Handler)
        self.port = self.server.server_address[1]
        self.base = 'http://127.0.0.1:%d' % self.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # Ignore any http_proxy in the WSL environment: tests must always hit loopback.
        self.opener = build_opener(ProxyHandler({}))

    def request(self, path, data=None, headers=None, method=None):
        request = Request(self.base + path, data=data, headers=headers or {}, method=method)
        try:
            with self.opener.open(request) as response:
                return response.status, response.headers, response.read()
        except HTTPError as exc:
            body = exc.read()
            headers_out = exc.headers
            exc.close()
            return exc.code, headers_out, body

    def get(self, path, headers=None):
        return self.request(path, headers=headers)

    def post(self, path, body=b'', headers=None):
        return self.request(path, data=body, headers=headers, method='POST')

    def post_token(self, path, body=b'', headers=None):
        merged = {'X-Zf-Token': self.token}
        merged.update(headers or {})
        return self.post(path, body, merged)


class RequestBoundaryTests(HandlerBase):
    def test_host_must_be_loopback_on_bound_port(self):
        for host in ('evil.example', '127.0.0.1:1', '127.0.0.1:abc', 'localhost'):
            with self.subTest(host=host):
                status, headers, body = self.get('/api/state', headers={'Host': host})
                self.assertEqual(status, 403)
                self.assertIn('error', json.loads(body))
                self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
        status, _headers, _body = self.get('/api/state', headers={'Host': 'localhost:%d' % self.port})
        self.assertEqual(status, 200)

    def test_origin_must_match_local_host(self):
        status, _headers, body = self.post_token('/api/vm/pause',
                                                 headers={'Origin': 'http://evil.example'})
        self.assertEqual(status, 403)
        self.assertFalse(self.fake.paused)
        status, _headers, _body = self.post_token(
            '/api/vm/pause', headers={'Origin': 'http://127.0.0.1:%d' % self.port})
        self.assertEqual(status, 200)
        self.assertTrue(self.fake.paused)

    def test_post_requires_session_token(self):
        status, _headers, body = self.post('/api/vm/pause')
        self.assertEqual(status, 403)
        self.assertIn('会话', json.loads(body)['error'])
        status, _headers, _body = self.post('/api/vm/pause', headers={'X-Zf-Token': 'wrong'})
        self.assertEqual(status, 403)
        self.assertFalse(self.fake.paused)
        status, _headers, body = self.post('/api/control', b'x' * (100 * 1024),
                                           {'Content-Type': 'application/json'})
        self.assertEqual(status, 403)
        self.assertIn('error', json.loads(body))
        status, _headers, _body = self.post_token('/api/vm/pause')
        self.assertEqual(status, 200)
        self.assertTrue(self.fake.paused)

    def test_short_sender_with_large_declared_body_still_gets_reply(self):
        request = ('POST /api/control HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n'
                   'Content-Type: application/json\r\nX-Zf-Token: %s\r\n'
                   'Content-Length: 2097152\r\nConnection: close\r\n\r\n{'
                   % (self.port, self.token)).encode()
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as client:
            client.sendall(request)
            chunks = []
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        response = b''.join(chunks)
        self.assertIn(b' 400 ', response.split(b'\r\n', 1)[0])
        self.assertIn(b'error', response)

    def test_json_body_is_validated(self):
        cases = (
            ('text/plain', b'{}'),
            ('application/json', b'not json'),
            ('application/json', b'[]'),
            ('application/json', b'{"x":"' + b'a' * (64 * 1024) + b'"}'),
            ('application/json', b'{"x":"' + b'a' * (2 * 1024 * 1024) + b'"}'),
            ('application/json', b'{"x":"' + b'a' * (9 * 1024 * 1024) + b'"}'),
        )
        for content_type, body in cases:
            with self.subTest(content_type=content_type, size=len(body)):
                status, _headers, payload = self.post_token(
                    '/api/control', body,
                    {'Content-Type': content_type})
                self.assertEqual(status, 400)
                self.assertIn('error', json.loads(payload))
        status, _headers, _body = self.post_token(
            '/api/input', json.dumps({'key': 'menu'}).encode(),
            {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        self.assertEqual(self.fake.received, [('key', 'menu')])

    def test_error_status_mapping_and_nosniff(self):
        status, headers, body = self.get('/api/missing')
        self.assertEqual(status, 404)
        self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertIn('error', json.loads(body))
        status, _headers, _body = self.post_token(
            '/api/control', json.dumps({'kind': 'bogus'}).encode(),
            {'Content-Type': 'application/json'})
        self.assertEqual(status, 400)
        self.fake.pause = Mock(side_effect=RuntimeError('A VM is already using this state_dir'))
        status, _headers, body = self.post_token('/api/vm/pause')
        self.assertEqual(status, 409)
        self.assertIn('already using', json.loads(body)['error'])
        self.fake.logs = Mock(side_effect=Exception('boom'))
        status, _headers, body = self.get('/api/log')
        self.assertEqual(status, 500)
        self.assertEqual(json.loads(body), {'error': 'boom'})

    def test_multipart_endpoints_require_multipart(self):
        status, _headers, _body = self.post_token(
            '/api/sd-upload', b'x' * (100 * 1024), {'Content-Type': 'application/json'})
        self.assertEqual(status, 400)

    def test_root_page_injects_token_and_log_download(self):
        status, headers, body = self.get('/')
        self.assertEqual(status, 200)
        text = body.decode('utf-8')
        self.assertIn("const token='test-token'", text)
        self.assertNotIn('__ZF_TOKEN__', text)
        self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        status, headers, _body = self.get('/api/log?download=1')
        self.assertEqual(status, 200)
        self.assertIn('attachment', headers.get('Content-Disposition', ''))
        status, headers, _body = self.get('/api/log')
        self.assertNotIn('Content-Disposition', headers)

    def test_gui_html_carries_token_headers_and_stale_marker(self):
        html = (Path(gui_server.__file__).with_name('gui.html')).read_text(encoding='utf-8')
        self.assertIn('__ZF_TOKEN__', html)
        self.assertGreaterEqual(html.count("'x-zf-token'"), 4)
        self.assertIn('p.stale', html)
        self.assertIn('visibilitychange', html)
        self.assertIn('id="log-pause"', html)
        self.assertIn('const cleanLog=text=>', html)
        self.assertIn('logPaused', html)
        self.assertIn('末尾片段', html)

    def test_gui_html_serializes_inputs_and_releases_on_hide(self):
        html = (Path(gui_server.__file__).with_name('gui.html')).read_text(encoding='utf-8')
        self.assertIn('let inputQueue=Promise.resolve();', html)
        self.assertIn('const enqueueInput=task=>', html)
        self.assertEqual(html.count("api('/api/input'"), 1)
        self.assertIn("api('/api/input',phase?{key,phase}:{key})", html)
        self.assertIn('const buttonHolds=new Set();', html)
        self.assertIn("b.onpointerup=release;b.onpointercancel=release;b.onlostpointercapture=release", html)
        self.assertIn("enqueueInput(()=>api('/api/control',{kind:'touch',value}))", html)
        self.assertIn("enqueueInput(()=>api('/api/control',{kind:'fn',phase}))", html)
        self.assertIn('const releaseInputs=()=>{for(const release of [...buttonHolds])release();', html)
        self.assertIn("for(const key of keyboardDown.values())sendKey(key,'up');keyboardDown.clear();", html)
        self.assertIn("addEventListener('blur',releaseInputs)", html)
        self.assertNotIn('touchQueue', html)

    def test_gui_html_maps_camera_keyboard_shortcuts(self):
        html = (Path(gui_server.__file__).with_name('gui.html')).read_text(encoding='utf-8')
        match = re.search(r"const shortcutKeys=\{([^}]*)\};", html)
        self.assertIsNotNone(match)
        pairs = re.findall(r"(?:'([^']*)'|(\w+)):'([a-z-]+)'", match.group(1))
        mapping = {(quoted or word): value for quoted, word, value in pairs}
        expected = {'ArrowUp': 'up', 'ArrowDown': 'down', 'ArrowLeft': 'left',
                    'ArrowRight': 'right', 'Enter': 'ok', 'Escape': 'left',
                    'Backspace': 'delete', 'Delete': 'delete',
                    'm': 'menu', 'p': 'play', 'i': 'i', 'h': 'half-shutter',
                    ' ': 'shutter', 'd': 'disp', 'a': 'ae-af-lock', 'r': 'movie',
                    '+': 'zoom-in', '=': 'zoom-in', '-': 'zoom-out', 'F1': 'fn'}
        self.assertEqual(mapping, expected)
        buttons = set(re.findall(r'data-key="([^"]+)"', html))
        self.assertLessEqual(set(mapping.values()), buttons)
        self.assertLessEqual(set(mapping.values()), gui_server.DemoSession.KEYS)
        self.assertIn("const shortcutKey=e=>shortcutKeys[e.key.length===1?e.key.toLowerCase():e.key];", html)
        self.assertIn('const keyboardDown=new Map();', html)
        self.assertIn("document.addEventListener('keydown',e=>{const key=shortcutKey(e);", html)
        self.assertIn("if(keyboardDown.has(e.code))return;e.preventDefault();keyboardDown.set(e.code,key);sendKey(key,'down')", html)
        self.assertIn("document.addEventListener('keyup',e=>{const key=keyboardDown.get(e.code);if(!key)return;keyboardDown.delete(e.code);sendKey(key,'up')});", html)
        self.assertIn('e.isComposing||e.ctrlKey||e.altKey||e.metaKey', html)
        self.assertIn("['INPUT','TEXTAREA','SELECT'].includes(tag)", html)
        self.assertIn('isContentEditable', html)
        self.assertIn("sessionStatus(lastPayload)!=='运行中'", html)
        self.assertIn('键盘（运行中，按住/松开）', html)
        self.assertEqual(html.count("api('/api/input'"), 1)

    def test_gui_html_dcim_preview_marks_inline_requests(self):
        html = (Path(gui_server.__file__).with_name('gui.html')).read_text(encoding='utf-8')
        self.assertIn('id="sd-preview"', html)
        self.assertIn('const showSdPreview=(url,kind,name)=>', html)
        self.assertIn("base+'&inline=1'", html)
        self.assertIn("kind==='image'", html)
        self.assertIn("[.](mp4|mov)$", html)
        self.assertIn("const video=document.createElement('video')", html)
        self.assertIn('video.controls=true', html)
        self.assertIn("p.textContent='预览'", html)
        self.assertIn('sdKindLabel', html)
        self.assertIn("meta.className='sd-meta'", html)
        self.assertIn('RAW+JPEG 配对', html)
        self.assertIn('.sd-meta{', html)
        server_source = (Path(gui_server.__file__).parent / 'gui_server.py').read_text(encoding='utf-8')
        self.assertIn("inline = (query.get('inline') or ['0'])[0].lower() in ('1', 'true', 'yes')", server_source)
    def test_gui_html_allows_stopping_during_startup(self):
        html = (Path(gui_server.__file__).with_name('gui.html')).read_text(encoding='utf-8')
        self.assertIn("starting=label==='启动中'", html)
        self.assertIn("$('stop').disabled=(!!pendingLifecycle&&!starting)||", html)
        self.assertIn("if(pendingLifecycle&&!(action==='stop'&&pendingLifecycle==='启动中'))return;", html)



class SessionHardeningTests(unittest.TestCase):
    def test_stale_flag_tracks_cache_age_and_process_state(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                session = gui_server.Session()
            session.proc = Mock()
            session.proc.poll.return_value = None
            session.cache = {'status': {'running': True, 'status': 'running'},
                             'updated': time.time() - 10}
            self.assertTrue(session.snapshot()['stale'])
            session.cache['updated'] = time.time()
            self.assertFalse(session.snapshot()['stale'])
            session.cache['updated'] = time.time() - 10
            session.proc.poll.return_value = 1
            self.assertFalse(session.snapshot()['stale'])

    def test_snapshot_exposes_session_and_frame_version(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)), \
                    patch.object(gui_server, 'SESSION_ID', 'test-session'):
                session = gui_server.Session()
                session.proc = Mock()
                session.proc.poll.return_value = None
                session.cache['frame_version'] = 7
                snapshot = session.snapshot()
                self.assertEqual(snapshot['session'], 'test-session')
                self.assertEqual(snapshot['frame_version'], 7)
                with patch.object(gui_server, 'terminate_process'):
                    session.stop()
                self.assertEqual(session.snapshot()['frame_version'], 0)
                self.assertEqual(session.snapshot()['session'], 'test-session')

    def test_snapshot_reports_running_before_the_first_captured_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                session = gui_server.Session()
            session.proc = Mock()
            session.proc.poll.return_value = None
            session.run = Path(directory) / 'run'
            session.lifecycle = 'running'
            self.assertEqual(session.cache['status'], 'not-started')
            self.assertEqual(session.snapshot()['status'],
                             {'running': True, 'status': 'running'})
            # A real capture error must not be hidden by the startup fallback.
            session.cache['status'] = 'capture-error'
            session.cache['error'] = 'boom'
            snapshot = session.snapshot()
            self.assertEqual(snapshot['status'], 'capture-error')
            self.assertEqual(snapshot['error'], 'boom')
            # A paused session is still reported paused.
            session.cache['status'] = {'running': True, 'status': 'running'}
            session.paused = True
            self.assertEqual(session.snapshot()['status'],
                             {'running': False, 'status': 'paused'})

    def test_card_operations_take_the_idle_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            config = runtime.Configuration({}, Path('/bin/true'), Path('/bin/true'), Path(directory), {})
            media = Path(directory) / 'media'
            media.mkdir()
            create_card(media / 'sd.raw')
            with patch.object(gui_server, 'CONFIG', config):
                session = gui_server.Session()
                session.proc = Mock()
                session.proc.poll.return_value = 0
                self.assertEqual(session.card_list('sd')['files'], [])
                with config.idle_guard():
                    for call in (lambda: session.card_list('sd'),
                                 lambda: session.card_download('sd', 'DCIM/NOPE.JPG'),
                                 lambda: session.card_archive('sd')):
                        with self.assertRaisesRegex(RuntimeError, 'already using'):
                            call()

    def test_read_state_includes_z9lab_counters(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                session = gui_server.Session()

            def qmp(name, args=None):
                args = args or {}
                if name == 'qom-list':
                    if args.get('path') == '/machine':
                        return [{'name': 'zf-panel-state'}]
                    if args.get('path') == '/machine/z9lab':
                        return [{'name': prop} for prop in session.Z9LAB_PROPERTIES]
                if name == 'qom-get':
                    prop = args.get('property')
                    if args.get('path') == '/machine' and prop == 'zf-panel-state':
                        return json.dumps({'lcd': {'frames': 1}, 'evf': {'frames': 2}})
                    if args.get('path') == '/machine/z9lab':
                        if prop == 'engine15e2-jpeg-state':
                            return json.dumps({'jobs': 3, 'acks': 3})
                        return json.dumps({'prop': prop})
                if name == 'query-status':
                    return {'running': True, 'status': 'running'}
                if name == 'human-monitor-command':
                    return '0x20011379: 0x01 0x02 0x03'
                raise RuntimeError('unexpected ' + str(name))

            session.qmp = qmp
            state, names = session._read_state()
            self.assertIn('zf-panel-state', names)
            self.assertEqual(state['lcd_summary'], {'frames': 1})
            self.assertEqual(state['z9lab']['engine15e2-jpeg-state'], {'jobs': 3, 'acks': 3})
            self.assertEqual(state['z9lab']['primary-d980-single-frame-state'],
                             {'prop': 'primary-d980-single-frame-state'})

    def test_read_z9lab_tolerates_missing_child(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(gui_server, 'CONFIG', fake_config(directory)):
                session = gui_server.Session()
            session.qmp = Mock(side_effect=RuntimeError('no child'))
            self.assertIn('error', session._read_z9lab())

    def test_stop_during_startup_cancels_and_reaps_qemu(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / 'run'
            run.mkdir()
            proc = Mock()
            proc.poll.return_value = None
            launch = Mock(return_value=(run, proc))
            config = types.SimpleNamespace(launch=launch, ensure_media=lambda: None,
                                           state_dir=root, media_dir=root,
                                           qemu_img=Path('/bin/true'),
                                           idle_guard=idle_guard_stub)
            results = {}

            def reap(*_args):
                proc.poll.return_value = 0

            with patch.object(gui_server, 'CONFIG', config), \
                    patch.object(gui_server, 'terminate_process', side_effect=reap) as terminate:
                session = gui_server.Session()
                session._ensure_media = lambda: None
                session.qmp = Mock(side_effect=RuntimeError('not ready'))
                worker = threading.Thread(
                    target=lambda: results.setdefault('start', session.start()), daemon=True)
                worker.start()
                deadline = time.monotonic() + 3
                while session.proc is None and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertIs(session.proc, proc)
                time.sleep(.05)
                began = time.monotonic()
                session.stop()
                worker.join(2)
                elapsed = time.monotonic() - began
            self.assertFalse(worker.is_alive())
            self.assertTrue(results['start']['cancelled'])
            self.assertEqual(results['start']['status'], 'stopped')
            self.assertEqual(session.lifecycle, 'stopped')
            self.assertLess(elapsed, 1.5)
            self.assertEqual(terminate.call_count, 1)
            self.assertFalse(session.stop_requested.is_set())
            session.proc = None
            launch.side_effect = RuntimeError('launch failed')
            with patch.object(gui_server, 'CONFIG', config), \
                    patch.object(gui_server, 'terminate_process'):
                with self.assertRaisesRegex(RuntimeError, 'launch failed'):
                    session.start()

    def test_serve_restores_signal_handlers_after_shutdown(self):
        previous = {sig: signal.getsignal(sig)
                    for sig in (signal.SIGTERM, getattr(signal, 'SIGBREAK', None))
                    if sig is not None}
        fake_server = Mock()
        fake_server.serve_forever.side_effect = KeyboardInterrupt
        with patch.object(gui_server, 'ThreadingHTTPServer', return_value=fake_server) as server_cls, \
                patch.object(gui_server, 'configure_demo'), \
                patch.object(gui_server, 'S', gui_server.DemoSession()):
            gui_server.serve(8766, dry_run=True)
        for sig, handler in previous.items():
            self.assertEqual(signal.getsignal(sig), handler)
        server_cls.assert_called_once_with(('127.0.0.1', 8766), gui_server.Handler)
        fake_server.server_close.assert_called_once()

    def test_plan_is_side_effect_free(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = {key: root / key for key in runtime.REQUIRED}
            config = runtime.Configuration(inputs, Path('/bin/true'), Path('/bin/true'), root, {})
            run = root / 'runs' / 'check-only'
            with patch('zf_qemu.runtime.subprocess.run') as call:
                plan = config.plan(run, {'synthetic': {}}, root / 'sensor.nz9raw', ['li-cpu3=on'])
            self.assertEqual(call.call_count, 0)
            self.assertFalse(run.exists())
            command = plan['command']
            machine = command[command.index('-machine') + 1]
            self.assertIn('li-image=' + str(inputs['li']), machine)
            self.assertNotIn('cpu3-entry=', machine)
            self.assertEqual(plan['manifest']['camera_operations'], 0)

    def test_sd_export_classifies_and_pairs_captures(self):
        with tempfile.TemporaryDirectory() as directory:
            card = Path(directory) / 'sd.raw'
            make_captures_card(card, [('DSC_0001.JPG', b'j'), ('DSC_0001.NEF', b'n'),
                                       ('DSC_0002.JPG', b'j2')])
            output = Path(directory) / 'export'
            output.mkdir()
            report = sd_export.export(card, output)
            kinds = {row['path']: (row['kind'], row['paired']) for row in report['files']}
            self.assertEqual(kinds['DCIM/DSC_0001.JPG'], ('jpg', True))
            self.assertEqual(kinds['DCIM/DSC_0001.NEF'], ('nef', True))
            self.assertEqual(kinds['DCIM/DSC_0002.JPG'], ('jpg', False))
            self.assertEqual(report['paired_count'], 2)
            self.assertEqual(report['total_bytes'], 4)
            self.assertEqual(report['jpg_count'], 2)
            self.assertEqual(report['nef_count'], 1)


class DemoSessionTests(unittest.TestCase):
    def test_dry_run_demo_session_serves_synthetic_state(self):
        saved = (gui_server.S, gui_server.SESSION_TOKEN, gui_server.CONFIG)
        try:
            gui_server.configure_demo()
            demo = gui_server.S
            snapshot = demo.snapshot()
            self.assertTrue(snapshot['demo'])
            self.assertEqual(base64.b64decode(snapshot['lcd'])[:8], b'\x89PNG\r\n\x1a\n')
            self.assertEqual(demo.frame('lcd')[:8], b'\x89PNG\r\n\x1a\n')
            self.assertIn('dry-run', demo.logs())
            listing = demo.card_list('sd')
            self.assertTrue(listing['synthetic'])
            self.assertEqual(len(listing['files']), 1)
            capture = listing['files'][0]
            self.assertEqual(capture['path'], 'DCIM/DSC_0001.JPG')
            self.assertEqual(capture['kind'], 'jpg')
            self.assertFalse(capture['paired'])
            name, data = demo.card_download('sd', capture['path'])
            self.assertEqual(name, 'DSC_0001.JPG')
            self.assertEqual(len(data), capture['size'])
            self.assertEqual(data[:3], b'\xff\xd8\xff')
            self.assertEqual(data[-2:], b'\xff\xd9')
            with self.assertRaises(ValueError):
                demo.card_download('sd', 'DCIM/NOPE.JPG')
            with self.assertRaises(ValueError):
                demo.card_download('sd', 'DCIM/../secret')
            archive, scratch, manifest = demo.card_archive('sd')
            try:
                self.assertTrue(manifest['dry_run'])
                self.assertTrue(manifest['synthetic'])
                self.assertEqual(manifest['jpg_count'], 1)
                self.assertEqual(manifest['total_bytes'], len(data))
                self.assertEqual(manifest['files'][0]['sha256'], hashlib.sha256(data).hexdigest())
                with zipfile.ZipFile(archive) as bundle:
                    self.assertEqual(bundle.namelist(),
                                     ['DCIM/DSC_0001.JPG', 'audit.json', 'manifest.json'])
                    self.assertEqual(bundle.read('DCIM/DSC_0001.JPG'), data)
                    self.assertTrue(json.loads(bundle.read('manifest.json'))['dry_run'])
                    audit = json.loads(bundle.read('audit.json'))
                    self.assertEqual(audit['counts']['jpg_count'], 1)
                    self.assertTrue(audit['synthetic'])
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
            self.assertEqual(demo.press('menu')['accepted'], 1)
            with self.assertRaises(ValueError):
                demo.press('nope')
            settings = demo.control({'kind': 'lens', 'focal_length_mm': 50, 'aperture_x100': 100})
            self.assertEqual(settings['settings']['focal_length_mm'], 50)
            settings = demo.control({'kind': 'lens', 'focal_length_mm': 85, 'aperture_x100': 280})
            self.assertEqual(settings['settings']['focal_length_mm'], 85)
            self.assertEqual(demo.snapshot()['lens_settings']['aperture_x100'], 280)
            demo.control({'kind': 'mode', 'value': 'P'})
            demo.control({'kind': 'eye', 'value': True})
            lever = demo.control({'kind': 'lever', 'value': 'video'})
            state = demo.snapshot()
            self.assertEqual(state['mode'], 'video')
            self.assertEqual(state['state']['mcu-mode-adc'], '2739')
            self.assertTrue(state['state']['eye-near'])
            self.assertEqual(state['state']['mcu-mode-lever'], 'pos1')
            self.assertEqual(lever['value'], 'video')
            locked = demo.control({'kind': 'fn', 'phase': 'lock'})
            self.assertTrue(locked['held'] and locked['locked'])
            released = demo.control({'kind': 'fn', 'phase': 'unlock'})
            self.assertFalse(released['held'] or released['locked'])
            with self.assertRaises(ValueError):
                demo.control({'kind': 'mode', 'value': 'X'})
            with self.assertRaises(ValueError):
                demo.control({'kind': 'lever', 'value': 'other'})
            with self.assertRaises(ValueError):
                demo.control({'kind': 'fn', 'phase': 'bogus'})
            with self.assertRaises(ValueError):
                demo.control({'kind': 'dial', 'axis': 'main', 'delta': 0})
            self.assertTrue(demo.pause()['paused'])
            self.assertTrue(demo.snapshot()['status']['status'] == 'paused')
        finally:
            gui_server.S, gui_server.SESSION_TOKEN, gui_server.CONFIG = saved

    def test_dry_run_demo_serves_synthetic_capture_over_http(self):
        saved = (gui_server.S, gui_server.SESSION_TOKEN, gui_server.CONFIG)
        server = None
        try:
            gui_server.configure_demo()
            server = ThreadingHTTPServer(('127.0.0.1', 0), gui_server.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:%d' % server.server_address[1]
            with urlopen(base + '/api/sd/list?target=sd') as response:
                payload = json.loads(response.read())
            self.assertTrue(payload['synthetic'])
            self.assertEqual(payload['files'][0]['path'], 'DCIM/DSC_0001.JPG')
            self.assertEqual(payload['files'][0]['kind'], 'jpg')
            self.assertFalse(payload['files'][0]['paired'])
            with urlopen(base + '/api/sd/file/DCIM/DSC_0001.JPG?target=sd&inline=1') as response:
                self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
                self.assertNotIn('Content-Disposition', response.headers)
                data = response.read()
            self.assertEqual(len(data), payload['files'][0]['size'])
            with urlopen(base + '/api/sd/export?target=sd') as response:
                self.assertEqual(response.headers['Content-Type'], 'application/zip')
                archive = io.BytesIO(response.read())
            with zipfile.ZipFile(archive) as bundle:
                self.assertEqual(bundle.namelist(),
                                 ['DCIM/DSC_0001.JPG', 'audit.json', 'manifest.json'])
        finally:
            if server is not None:
                server.shutdown()
                server.server_close()
            gui_server.S, gui_server.SESSION_TOKEN, gui_server.CONFIG = saved


if __name__ == '__main__':
    unittest.main()
