"""Prototype tests for G4 held-key/shortcut semantics (tmp only)."""
import json
from pathlib import Path
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))
from zf_qemu import gui_server


class FakeConfig:
    def __init__(self, directory):
        self.state_dir = Path(directory)
        self.media_dir = Path(directory)


def qargs(mock):
    return [call.args for call in mock.call_args_list]


def make_session(directory):
    with patch.object(gui_server, 'CONFIG', FakeConfig(directory)):
        session = gui_server.Session()
    session.proc = Mock()
    session.proc.poll.return_value = None
    session.run = Path(directory)
    session.qmp = Mock(return_value=None)
    return session


class PhaseInputTests(unittest.TestCase):
    def test_phase_menu_ok_combine_and_log(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            result = session.set_key_phase('menu', 'down')
            self.assertEqual(result, {'accepted': 1, 'key': 'menu', 'phase': 'down', 'held': ['menu']})
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-menu', 'value': True})])
            session.qmp.reset_mock()
            second = session.set_key_phase('ok', 'down')
            self.assertEqual(second['held'], ['menu', 'ok'])
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'ok'})])
            session.qmp.reset_mock()
            released = session.set_key_phase('menu', 'up')
            self.assertEqual(released['held'], ['ok'])
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-menu', 'value': False})])
            session.qmp.reset_mock()
            released = session.set_key_phase('ok', 'up')
            self.assertEqual(released['held'], [])
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'none'})])
            logs = [json.loads(line) for line in
                    (Path(directory) / 'gui-inputs.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual([(x['key'], x['phase']) for x in logs],
                             [('menu', 'down'), ('ok', 'down'), ('menu', 'up'), ('ok', 'up')])

    def test_two_holders_keep_key_until_both_release(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            session.set_key_phase('ok', 'down')
            session.qmp.reset_mock()
            again = session.set_key_phase('ok', 'down')
            self.assertEqual(again['held'], ['ok'])
            self.assertEqual(session.qmp.call_count, 0)
            self.assertEqual(session.held_counts['ok'], 2)
            first_up = session.set_key_phase('ok', 'up')
            self.assertEqual(first_up['held'], ['ok'])
            self.assertEqual(session.qmp.call_count, 0)
            self.assertEqual(session.held_counts['ok'], 1)
            second_up = session.set_key_phase('ok', 'up')
            self.assertEqual(second_up['held'], [])
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'none'})])
            logs = [json.loads(x) for x in
                    (Path(directory) / 'gui-inputs.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual([(x['phase'], x.get('holders')) for x in logs],
                             [('down', None), ('down', 2), ('up', 1), ('up', None)])
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            with patch.object(gui_server.time, 'sleep'):
                session.set_key_phase('half-shutter', 'down')
                session.set_key_phase('half-shutter', 'down')
                session.qmp.reset_mock()
                session.set_key_phase('half-shutter', 'up')
                self.assertEqual(session.qmp.call_count, 0)
                self.assertTrue(session.pin_low['G1'])
                session.set_key_phase('half-shutter', 'up')
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G1=1'})])
                self.assertFalse(session.pin_low['G1'])
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            session.set_key_phase('fn', 'down')
            session.set_key_phase('fn', 'down')
            session.qmp.reset_mock()
            session.set_key_phase('fn', 'up')
            self.assertEqual(session.qmp.call_count, 0)
            self.assertTrue(session.fn_held)
            session.set_key_phase('fn', 'up')
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': False})])
            self.assertFalse(session.fn_held)

    def test_single_value_property_rollover_and_stale_release(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            session.set_key_phase('i', 'down')
            session.qmp.reset_mock()
            result = session.set_key_phase('play', 'down')
            self.assertEqual(result['held'], ['play'])
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'none'}),
                ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'play'})])
            logs = [json.loads(x) for x in
                    (Path(directory) / 'gui-inputs.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual(logs[-2]['key'], 'i')
            self.assertEqual(logs[-2]['phase'], 'up')
            self.assertEqual(logs[-2]['reason'], 'replaced_by:play')
            session.qmp.reset_mock()
            session.set_key_phase('i', 'up')
            self.assertEqual(session.qmp.call_count, 0)
            self.assertEqual(session.held_keys, {'play'})
            session.set_key_phase('up', 'down')
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-navigation', 'value': 'up'})])
            session.qmp.reset_mock()
            session.set_key_phase('up', 'up')
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-navigation', 'value': 'none'})])

    def test_shutter_pins_combination_and_release_order(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            with patch.object(gui_server.time, 'sleep') as sleep:
                session.set_key_phase('half-shutter', 'down')
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G1=0'})])
                self.assertEqual(session.pin_low, {'G1': True, 'G13': False})
                session.qmp.reset_mock()
                session.set_key_phase('shutter', 'down')
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G13=0'})])
                self.assertEqual(sleep.call_count, 0)
                self.assertEqual(session.held_keys, {'half-shutter', 'shutter'})
                session.qmp.reset_mock()
                session.set_key_phase('half-shutter', 'up')
                self.assertEqual(session.qmp.call_count, 0)
                self.assertEqual(session.pin_low, {'G1': True, 'G13': True})
                session.set_key_phase('shutter', 'up')
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G13=1'}),
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G1=1'})])
                self.assertEqual(session.pin_low, {'G1': False, 'G13': False})
                session.qmp.reset_mock()
                sleep.reset_mock()
                session.set_key_phase('shutter', 'down')
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G1=0'}),
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G13=0'})])
                self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.08])
                session.qmp.reset_mock()
                session.set_key_phase('shutter', 'up')
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G13=1'}),
                    ('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G1=1'})])

    def test_fn_phase_and_lock_interaction(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            session.set_key_phase('fn', 'down')
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': True})])
            self.assertTrue(session.fn_held)
            session.qmp.reset_mock()
            session.set_key_phase('fn', 'up')
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': False})])
            self.assertFalse(session.fn_held)
            session.set_fn('lock')
            session.qmp.reset_mock()
            session.set_key_phase('fn', 'down')
            session.set_key_phase('fn', 'up')
            self.assertNotIn(('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': False}),
                             qargs(session.qmp))
            self.assertTrue(session.fn_locked)
            session.set_fn('unlock')
            self.assertFalse(session.fn_held)
            self.assertFalse(session.fn_locked)

    def test_seconds_parameter_validation_and_release_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            with patch.object(gui_server.time, 'sleep') as sleep:
                result = session.press('ok', seconds=0.5)
                self.assertEqual(result, {'accepted': 1, 'key': 'ok', 'seconds': 0.5})
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'ok'}),
                    ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'none'})])
                self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.5])
                self.assertEqual(session.held_keys, set())
            self.assertEqual(gui_server.MAX_HOLD_SECONDS, 10)
            self.assertLess(gui_server.MAX_HOLD_SECONDS, gui_server.Handler.timeout)
            for bad in (0, -1, 11, 'x', True):
                with self.assertRaises(ValueError):
                    session.press('ok', seconds=bad)
            with self.assertRaises(ValueError):
                session.press('ok', phase='down', seconds=1)
            with self.assertRaises(ValueError):
                session.press('menu', phase='down', repeat=2)
            with self.assertRaises(ValueError):
                session.press('menu', phase='side')
            session.qmp.reset_mock()
            with patch.object(gui_server.time, 'sleep', side_effect=RuntimeError('boom')):
                with self.assertRaises(RuntimeError):
                    session.press('ok', seconds=1)
            self.assertEqual(qargs(session.qmp), [
                ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'ok'}),
                ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'none'})])
            self.assertEqual(session.held_keys, set())

    def test_legacy_pulse_releases_existing_holds_and_stays_same(self):
        with tempfile.TemporaryDirectory() as directory:
            session = make_session(directory)
            with patch.object(gui_server.time, 'sleep'):
                session.set_key_phase('menu', 'down')
                session.qmp.reset_mock()
                result = session.press('ok')
                self.assertEqual(result, {'accepted': 1, 'key': 'ok'})
                self.assertEqual(qargs(session.qmp), [
                    ('qom-set', {'path': '/machine', 'property': 'mcu-menu', 'value': False}),
                    ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'ok'}),
                    ('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': 'none'})])
                self.assertEqual(session.held_keys, set())
                session.qmp.reset_mock()
                self.assertEqual(session.press('shutter'), {'accepted': 1, 'key': 'shutter'})
                self.assertEqual([call.args[1]['value'] for call in session.qmp.call_args_list],
                                 ['G1=0', 'G13=0', 'G13=1', 'G1=1'])
                self.assertEqual(session.pin_low, {'G1': False, 'G13': False})

    def test_replay_session_parity_with_simplenamespace(self):
        from contextlib import nullcontext
        session = types.SimpleNamespace(
            proc=Mock(poll=Mock(return_value=None)), lock=nullcontext(),
            qmp=Mock(return_value=None), run=Path(tempfile.gettempdir()))
        with patch.object(gui_server.time, 'sleep'):
            result = gui_server.Session.press(session, 'menu')
        self.assertEqual(result, {'accepted': 1, 'key': 'menu'})
        self.assertEqual(qargs(session.qmp), [
            ('qom-set', {'path': '/machine', 'property': 'mcu-menu', 'value': True}),
            ('qom-set', {'path': '/machine', 'property': 'mcu-menu', 'value': False})])


class DemoAndHttpTests(unittest.TestCase):
    def test_demo_session_phase_and_seconds(self):
        demo = gui_server.DemoSession()
        self.assertEqual(demo.press('menu', phase='down'),
                         {'accepted': 1, 'key': 'menu', 'phase': 'down', 'held': ['menu'], 'demo': True})
        self.assertEqual(demo.press('ok', phase='down')['held'], ['menu', 'ok'])
        self.assertEqual(demo.press('menu', phase='up')['held'], ['ok'])
        self.assertEqual(demo.press('ok', phase='up')['held'], [])
        demo.press('menu', phase='down')
        demo.press('menu', phase='down')
        self.assertEqual(demo.press('menu', phase='up')['held'], ['menu'])
        self.assertEqual(demo.press('menu', phase='up')['held'], [])
        self.assertEqual(demo.press('ok', seconds=1.5),
                         {'accepted': 1, 'key': 'ok', 'seconds': 1.5, 'demo': True})
        self.assertEqual(demo.press('menu', repeat=2),
                         {'accepted': 2, 'key': 'menu', 'demo': True})
        for bad in (0, -1, 11, 'x', True):
            with self.assertRaises(ValueError):
                demo.press('ok', seconds=bad)
        with self.assertRaises(ValueError):
            demo.press('nope', phase='down')
        with self.assertRaises(ValueError):
            demo.press('ok', phase='bogus')
        with self.assertRaises(ValueError):
            demo.press('ok', phase='down', seconds=1)
        with self.assertRaises(ValueError):
            demo.press('ok', phase='down', repeat=2)

    def test_http_api_input_forwards_phase_and_seconds_only_when_present(self):
        received = []

        class Fake:
            def press(self, key, repeat=1, interval=.26, **kwargs):
                received.append((key, repeat, interval, kwargs))
                return {'accepted': 1, 'key': key}

        with patch.object(gui_server, 'S', Fake()), patch.object(gui_server, 'SESSION_TOKEN', 'test-token'):
            server = ThreadingHTTPServer(('127.0.0.1', 0), gui_server.Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:%d' % server.server_address[1]
            try:
                for body, expected_kwargs in (
                        ({'key': 'menu'}, {}),
                        ({'key': 'menu', 'phase': 'down'}, {'phase': 'down'}),
                        ({'key': 'menu', 'phase': 'up'}, {'phase': 'up'}),
                        ({'key': 'ok', 'seconds': 0.25}, {'seconds': 0.25})):
                    request = Request(base + '/api/input', data=json.dumps(body).encode(), method='POST',
                                      headers={'X-Zf-Token': 'test-token', 'Content-Type': 'application/json'})
                    with urlopen(request) as response:
                        self.assertEqual(json.loads(response.read()), {'accepted': 1, 'key': body['key']})
                    self.assertEqual(received[-1][0], body['key'])
                    self.assertEqual(received[-1][3], expected_kwargs)
            finally:
                server.shutdown()
                server.server_close()

    def test_gui_html_hold_api_keyup_and_shortcuts(self):
        html = (ROOT / 'zf_qemu' / 'gui.html').read_text(encoding='utf-8')
        self.assertEqual(html.count("api('/api/input'"), 1)
        self.assertIn("api('/api/input',phase?{key,phase}:{key})", html)
        self.assertIn('const buttonHolds=new Set();', html)
        self.assertIn("b.onpointerdown=e=>{if(e.button!==0||heldKey!==null)return;", html)
        self.assertIn('b.onpointerup=release;b.onpointercancel=release;b.onlostpointercapture=release', html)
        self.assertIn("b.dataset.key==='shutter'&&e.shiftKey", html)
        self.assertNotIn('repeatTimer', html)
        self.assertNotIn('holdTimer', html)
        for snippet in ("' ':'shutter'", "h:'half-shutter'", "d:'disp'", "a:'ae-af-lock'",
                        "r:'movie'", "'+':'zoom-in'", "'=':'zoom-in'", "'-':'zoom-out'",
                        "F1:'fn'", "Backspace:'delete'", "Enter:'ok'", "Escape:'left'",
                        "ArrowUp:'up'", "p:'play'", "i:'i'", "m:'menu'"):
            self.assertIn(snippet, html)
        self.assertIn("const shortcutKey=e=>shortcutKeys[e.key.length===1?e.key.toLowerCase():e.key];", html)
        self.assertIn("const keyboardDown=new Map();", html)
        self.assertIn("addEventListener('keydown'", html)
        self.assertIn("addEventListener('keyup'", html)
        self.assertIn("keyboardDown.has(e.code)", html)
        self.assertIn("const key=keyboardDown.get(e.code);if(!key)return;keyboardDown.delete(e.code);sendKey(key,'up')", html)
        self.assertIn("const releaseInputs=()=>{for(const release of [...buttonHolds])release();for(const key of keyboardDown.values())sendKey(key,'up');keyboardDown.clear();", html)
        self.assertIn('键盘（运行中，按住/松开）', html)
        self.assertIn('空格=快门', html)


if __name__ == '__main__':
    unittest.main()
