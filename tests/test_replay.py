"""Replay plan validation, host-time scheduling and QMP driver tests."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from types import SimpleNamespace

from zf_qemu import __main__ as cli
from zf_qemu import replay

ROOT = Path(__file__).resolve().parents[1]


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def action(after, kind, value):
    return {'after': after, 'kind': kind, 'value': value}


class ReplayValidationTests(unittest.TestCase):
    def test_valid_plan_is_normalized(self):
        plan = replay.Replay([
            action(0, 'key', 'menu'),
            action(0.5, 'control', {'kind': 'mode', 'value': 'm'}),
            action(0.5, 'control', {'kind': 'eye', 'value': True}),
            action(1, 'control', {'kind': 'dial', 'axis': 'main', 'delta': -2}),
            action(1, 'control', {'kind': 'retro', 'row': 0, 'mask': 'open'}),
            action(1, 'control', {'kind': 'retro', 'row': 2, 'mask': 5}),
            action(1, 'control', {'kind': 'retro', 'row': 0, 'position': 0}),
            action(2, 'control', {'kind': 'touch', 'value': '010:020'}),
            action(2, 'control', {'kind': 'touch', 'value': 'up'}),
        ])
        self.assertEqual(len(plan.actions), 9)
        self.assertEqual(plan.actions[0], {'after': 0.0, 'kind': 'key', 'value': 'menu'})
        self.assertEqual(plan.actions[1]['value'],
                         {'kind': 'mode', 'property': 'mcu-mode-adc', 'value': '0'})
        self.assertEqual(plan.actions[2]['value'], {'kind': 'eye', 'property': 'eye-near', 'value': True})
        self.assertEqual(plan.actions[3]['value'],
                         {'kind': 'dial', 'property': 'mcu-dial', 'value': 'dial-main=-2'})
        self.assertEqual(plan.actions[4]['value'], {'kind': 'retro', 'property': 'mcu-rotary', 'value': 'row0=open'})
        self.assertEqual(plan.actions[5]['value'], {'kind': 'retro', 'property': 'mcu-rotary', 'value': 'row2=5'})
        self.assertEqual(plan.actions[6]['value'], {'kind': 'retro', 'property': 'mcu-rotary', 'value': 'row0=53'})
        self.assertEqual(plan.actions[7]['value'], {'kind': 'touch', 'property': 'touch', 'value': '10:20'})
        self.assertEqual(plan.actions[8]['value'], {'kind': 'touch', 'property': 'touch', 'value': ''})

    def test_invalid_plans_are_rejected(self):
        bad = [
            [],
            'not a list',
            [action(0, 'key', 'menu'), action(-1, 'key', 'menu')],
            [action(3010, 'key', 'menu')],
            [action(1, 'key', 'menu'), action(0.5, 'key', 'menu')],
            [action(True, 'key', 'menu')],
            [action(float('nan'), 'key', 'menu')],
            [action(float('inf'), 'key', 'menu')],
            [action('1', 'key', 'menu')],
            [{'after': 0, 'kind': 'key'}],
            [{'after': 0, 'kind': 'key', 'value': 'menu', 'extra': 1}],
            [action(0, 'unknown', 'menu')],
            [action(0, 'key', 'not-a-key')],
            [action(0, 'key', 3)],
            [action(0, 'control', 'mode')],
            [action(0, 'control', {'kind': 'unknown'})],
            [action(0, 'control', {'kind': 'mode'})],
            [action(0, 'control', {'kind': 'mode', 'value': 0})],
            [action(0, 'control', {'kind': 'mode', 'value': 'Q'})],
            [action(0, 'control', {'kind': 'eye', 'value': 1})],
            [action(0, 'control', {'kind': 'dial', 'axis': 'other', 'delta': 1})],
            [action(0, 'control', {'kind': 'dial', 'axis': 'main', 'delta': 0})],
            [action(0, 'control', {'kind': 'dial', 'axis': 'main', 'delta': 128})],
            [action(0, 'control', {'kind': 'dial', 'axis': 'main', 'delta': True})],
            [action(0, 'control', {'kind': 'dial', 'axis': 'main', 'delta': 1.5})],
            [action(0, 'control', {'kind': 'retro', 'row': 1, 'mask': 0})],
            [action(0, 'control', {'kind': 'retro', 'row': 0, 'mask': 'closed'})],
            [action(0, 'control', {'kind': 'retro', 'row': 0, 'mask': 64})],
            [action(0, 'control', {'kind': 'retro', 'row': 2, 'mask': 128})],
            [action(0, 'control', {'kind': 'retro', 'row': 0, 'mask': 1, 'position': 1})],
            [action(0, 'control', {'kind': 'retro', 'row': 0})],
            [action(0, 'control', {'kind': 'retro', 'row': 0, 'position': 20})],
            [action(0, 'control', {'kind': 'retro', 'row': 2, 'position': 30})],
            [action(0, 'control', {'kind': 'touch', 'value': 5})],
            [action(0, 'control', {'kind': 'touch', 'value': '1:2:3'})],
            [action(0, 'control', {'kind': 'touch', 'value': 'a:2'})],
            [action(0, 'control', {'kind': 'touch', 'value': '1025:2'})],
            [action(0, 'control', {'kind': 'touch', 'value': '1:683'})],
            [action(0, 'control', {'kind': 'touch', 'value': '1:2+3:4+5:6'})],
            [action(0, 'control', {'kind': 'touch', 'value': '1:2', 'extra': 1})],
            [action(0, 'key', 'menu')] * (replay.MAX_ACTIONS + 1),
        ]
        for case in bad:
            with self.subTest(case=case):
                with self.assertRaises(ValueError):
                    replay.Replay(case)

    def test_load_reads_json_and_reports_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.json'
            path.write_text(json.dumps([action(0, 'key', 'menu')]), encoding='utf-8')
            self.assertEqual(replay.Replay.load(path).actions[0]['value'], 'menu')
            path.write_text('{not json', encoding='utf-8')
            with self.assertRaises(ValueError):
                replay.Replay.load(path)
            with self.assertRaises(ValueError):
                replay.Replay.load(Path(directory) / 'missing.json')


class ReplayRunnerTests(unittest.TestCase):
    def test_actions_run_in_order_at_host_times_and_log(self):
        clock = FakeClock()
        calls = []
        plan = replay.Replay([
            action(0, 'key', 'menu'),
            action(0.5, 'control', {'kind': 'mode', 'value': 'M'}),
            action(1.2, 'key', 'shutter'),
        ])
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / 'nested' / 'replay.jsonl'
            status = plan.run(
                lambda key: calls.append((clock.now, 'key', key)) or {'accepted': True},
                lambda control: calls.append((clock.now, 'control', control)) or {'accepted': True},
                clock=clock.clock, sleep=clock.sleep, log_path=log_path,
            )
            self.assertEqual(status, {'completed': True, 'sent': 3, 'total': 3})
            self.assertEqual([c[1:] for c in calls],
                             [('key', 'menu'), ('control', {'kind': 'mode', 'property': 'mcu-mode-adc', 'value': '0'}),
                              ('key', 'shutter')])
            self.assertAlmostEqual(calls[0][0], 0.0)
            self.assertAlmostEqual(calls[1][0], 0.5)
            self.assertAlmostEqual(calls[2][0], 1.2)
            lines = log_path.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(lines), 3)
            entries = [json.loads(line) for line in lines]
            self.assertEqual(entries[1]['kind'], 'control')
            self.assertEqual(entries[1]['result'], {'accepted': True})

    def test_stop_event_cancels_remaining_actions(self):
        clock = FakeClock()
        stop = threading.Event()
        calls = []

        def press(key):
            calls.append(key)
            stop.set()
            return {'accepted': True}

        plan = replay.Replay([action(0, 'key', 'menu'), action(1, 'key', 'ok')])
        status = plan.run(press, lambda _: None, stop=stop, clock=clock.clock, sleep=clock.sleep)
        self.assertEqual(status, {'completed': False, 'sent': 1, 'total': 2})
        self.assertEqual(calls, ['menu'])

    def test_pre_set_stop_sends_nothing(self):
        clock = FakeClock()
        stop = threading.Event()
        stop.set()
        plan = replay.Replay([action(0, 'key', 'menu')])
        status = plan.run(lambda _: self.fail('must not press'), lambda _: self.fail('must not control'),
                          stop=stop, clock=clock.clock, sleep=clock.sleep)
        self.assertEqual(status, {'completed': False, 'sent': 0, 'total': 1})

    def test_check_failure_aborts_and_propagates(self):
        clock = FakeClock()
        plan = replay.Replay([action(1, 'key', 'menu')])
        with self.assertRaisesRegex(RuntimeError, 'gone'):
            plan.run(lambda _: None, lambda _: None,
                     check=lambda: (_ for _ in ()).throw(RuntimeError('gone')),
                     clock=clock.clock, sleep=clock.sleep)

    def test_callback_failure_propagates(self):
        clock = FakeClock()
        plan = replay.Replay([action(0, 'key', 'menu')])
        with self.assertRaisesRegex(ValueError, 'boom'):
            plan.run(lambda _: (_ for _ in ()).throw(ValueError('boom')), lambda _: None,
                     clock=clock.clock, sleep=clock.sleep)


class ReplayDriverTests(unittest.TestCase):
    def make_driver(self):
        calls, sleeps, stored = [], [], {}

        def qmp(name, args=None):
            calls.append((name, args))
            if name == 'qom-set':
                stored[args['property']] = args['value']
                return {}
            if name == 'qom-get':
                return stored.get(args['property'])
            return {}

        driver = replay.ReplayDriver(Path('/tmp/zf-replay-run'), qmp_call=qmp, sleep=sleeps.append)
        return driver, calls, sleeps

    def test_menu_navigation_button_and_fn_sequences(self):
        driver, calls, sleeps = self.make_driver()
        self.assertEqual(driver.press('menu'), {'accepted': True, 'key': 'menu'})
        self.assertEqual([c[1] for c in calls], [
            {'path': '/machine', 'property': 'mcu-menu', 'value': True},
            {'path': '/machine', 'property': 'mcu-menu', 'value': False}])
        self.assertEqual(sleeps, [.07])
        calls.clear(); sleeps.clear()
        driver.press('up')
        self.assertEqual([c[1]['property'] for c in calls], ['mcu-navigation', 'mcu-navigation'])
        self.assertEqual([c[1]['value'] for c in calls], ['up', 'none'])
        calls.clear(); sleeps.clear()
        driver.press('i')
        self.assertEqual([c[1]['property'] for c in calls], ['mcu-button', 'mcu-button'])
        self.assertEqual([c[1]['value'] for c in calls], ['i', 'none'])
        calls.clear(); sleeps.clear()
        driver.press('fn')
        self.assertEqual([c[1] for c in calls], [
            {'path': '/machine', 'property': 'mcu-fn', 'value': True},
            {'path': '/machine', 'property': 'mcu-fn', 'value': False}])
        self.assertEqual(sleeps, [.07])

    def test_shutter_and_half_shutter_pin_sequences(self):
        driver, calls, sleeps = self.make_driver()
        driver.press('half-shutter')
        self.assertEqual([c[1]['value'] for c in calls], ['G1=0', 'G1=1'])
        self.assertEqual([c[1]['property'] for c in calls], ['mcu-pins', 'mcu-pins'])
        self.assertEqual(sleeps, [.08])
        calls.clear(); sleeps.clear()
        driver.press('shutter')
        self.assertEqual([c[1]['value'] for c in calls], ['G1=0', 'G13=0', 'G13=1', 'G1=1'])
        self.assertEqual([c[1]['property'] for c in calls], ['mcu-pins'] * 4)
        self.assertEqual(sleeps, [.08, .08])
        with self.assertRaises(ValueError):
            driver.press('bogus')

    def test_driver_controls_and_full_plan(self):
        driver, calls, sleeps = self.make_driver()
        clock = FakeClock()
        plan = replay.Replay([
            action(0, 'key', 'up'),
            action(0, 'control', {'kind': 'mode', 'value': 'A'}),
            action(0, 'control', {'kind': 'eye', 'value': False}),
            action(0, 'control', {'kind': 'dial', 'axis': 'sub', 'delta': 3}),
            action(0, 'control', {'kind': 'retro', 'row': 5, 'mask': 'open'}),
            action(0, 'control', {'kind': 'touch', 'value': '12:34'}),
        ])
        status = plan.run(driver.press, driver.control, clock=clock.clock, sleep=clock.sleep)
        self.assertEqual(status, {'completed': True, 'sent': 6, 'total': 6})
        set_calls = [c for c in calls if c[0] == 'qom-set']
        properties = [c[1]['property'] for c in set_calls]
        values = [c[1]['value'] for c in set_calls]
        self.assertIn(('mcu-mode-adc', '950'), list(zip(properties, values)))
        self.assertIn(('eye-near', False), list(zip(properties, values)))
        self.assertIn(('mcu-dial', 'dial-sub=+3'), list(zip(properties, values)))
        self.assertIn(('mcu-rotary', 'row5=open'), list(zip(properties, values)))
        self.assertIn(('touch', '12:34'), list(zip(properties, values)))
        self.assertTrue(all(c[0] in {'qom-set', 'qom-get'} for c in calls))
        readbacks = [c[1]['property'] for c in calls if c[0] == 'qom-get']
        self.assertEqual(readbacks, ['mcu-mode-adc', 'eye-near', 'touch'])

    def test_control_readback_mismatch_raises(self):
        driver = replay.ReplayDriver(
            Path('/tmp/zf-replay-run'),
            qmp_call=lambda name, args=None: 'wrong' if name == 'qom-get' else {},
            sleep=lambda _: None)
        plan = replay.Replay([action(0, 'control', {'kind': 'mode', 'value': 'M'})])
        clock = FakeClock()
        with self.assertRaisesRegex(RuntimeError, 'did not stick'):
            plan.run(driver.press, driver.control, clock=clock.clock, sleep=clock.sleep)

    def test_default_transport_calls_qmp_query(self):
        with patch.object(replay, 'qmp_query', return_value=None) as query:
            driver = replay.ReplayDriver(Path('/tmp/zf-replay-run'), sleep=lambda _: None)
            driver.press('ok')
        query.assert_any_call(Path('/tmp/zf-replay-run'), 'qom-set',
                              {'path': '/machine', 'property': 'mcu-button', 'value': 'ok'})


class CliReplayWiringTests(unittest.TestCase):
    def test_main_declares_replay_flag_and_summary(self):
        text = (ROOT / 'zf_qemu' / '__main__.py').read_text(encoding='utf-8')
        self.assertIn("'--replay'", text)
        self.assertIn('Replay.load(args.replay)', text)
        self.assertIn('ReplayDriver(run)', text)
        self.assertIn("run / 'replay.jsonl'", text)
        self.assertIn("plan['replay']", text)

    def test_cli_help_lists_replay(self):
        result = subprocess.run([sys.executable, '-B', '-m', 'zf_qemu', 'run', '--help'],
                                cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--replay', result.stdout)
        self.assertIn('PLAN', result.stdout)

    def test_docs_mention_replay(self):
        for name in ('README.md', 'docs/usage.zh-CN.md'):
            text = (ROOT / name).read_text(encoding='utf-8')
            self.assertIn('--replay', text, name)

    def test_check_only_includes_replay_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            plan_path = Path(directory) / 'plan.json'
            plan_path.write_text(json.dumps([
                action(0, 'key', 'menu'),
                action(1, 'control', {'kind': 'mode', 'value': 'M'}),
            ]), encoding='utf-8')
            config = Mock()
            config.state_dir = Path(directory)
            config.validate.return_value = {'synthetic': {}}
            config.plan.return_value = {'command': ['qemu'], 'manifest': {}}
            argv = ['zf_qemu', 'run', '--config', str(Path(directory) / 'config.json'),
                    '--check-only', '--replay', str(plan_path)]
            output = io.StringIO()
            with patch.object(cli, 'Configuration') as loader, \
                    patch('zf_qemu.gui_server.configure'):
                loader.load.return_value = config
                with patch.object(sys, 'argv', argv), redirect_stdout(output):
                    cli.main()
            payload = json.loads(output.getvalue())
            self.assertEqual(payload['replay'], {'plan': str(plan_path), 'actions': 2})

    def test_invalid_replay_exits_before_validation_and_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            plan_path = Path(directory) / 'bad.json'
            plan_path.write_text('[]', encoding='utf-8')
            config = Mock()
            config.state_dir = Path(directory)
            argv = ['zf_qemu', 'run', '--config', str(Path(directory) / 'config.json'),
                    '--replay', str(plan_path)]
            with patch.object(cli, 'Configuration') as loader, \
                    redirect_stderr(io.StringIO()) as errors:
                loader.load.return_value = config
                with patch.object(sys, 'argv', argv):
                    with self.assertRaises(SystemExit) as raised:
                        cli.main()
            self.assertEqual(raised.exception.code, 1)
            self.assertIn('Replay requires a nonempty action list', errors.getvalue())
            config.validate.assert_not_called()


class CliReplayRunModeTests(unittest.TestCase):
    def test_run_mode_replays_and_records_actions(self):
        from zf_qemu import gui_server
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan_path = root / 'plan.json'
            plan_path.write_text(json.dumps([action(0, 'key', 'menu')]), encoding='utf-8')
            run_dir = root / 'run'
            run_dir.mkdir()
            qmp_calls = []
            menu_done = threading.Event()

            def fake_qmp(run, name, args=None):
                qmp_calls.append((name, args))
                if name == 'qom-set' and args.get('property') == 'mcu-menu' and args.get('value') is False:
                    menu_done.set()
                return {}

            class FakeProcess:
                def __init__(self):
                    self.exited = False

                def poll(self):
                    return 0 if self.exited else None

                def wait(self, timeout=None):
                    if menu_done.wait(timeout if timeout is not None else 5):
                        self.exited = True
                        return 0
                    raise subprocess.TimeoutExpired('qemu', timeout)

            config = Mock()
            config.state_dir = root
            config.validate.return_value = {'synthetic': {}}
            config.ensure_media.return_value = None
            config.launch.return_value = (run_dir, FakeProcess())
            test_png = root / 'test-input.png'
            test_png.write_bytes(b'png')
            argv = ['zf_qemu', 'run', '--config', str(root / 'config.json'),
                    '--replay', str(plan_path)]
            output = io.StringIO()
            with patch.object(cli, 'Configuration') as loader, \
                    patch.object(cli, 'qmp', fake_qmp), \
                    patch.object(cli.signal, 'signal'), \
                    patch('zf_qemu.replay.qmp_query', fake_qmp), \
                    patch.object(gui_server, 'configure'), \
                    patch.object(gui_server, 'image_to_nz9raw'), \
                    patch.object(gui_server, 'TEST_INPUT', test_png), \
                    patch.object(gui_server, 'TEST_RAW', root / 'test.raw'), \
                    patch('time.sleep'):
                loader.load.return_value = config
                with patch.object(sys, 'argv', argv), redirect_stdout(output):
                    with self.assertRaises(SystemExit) as raised:
                        cli.main()
            self.assertEqual(raised.exception.code, 0)
            self.assertIn('Replay: 1/1 actions completed=True', output.getvalue())
            record = (run_dir / 'replay.jsonl').read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(record), 1)
            self.assertEqual(json.loads(record[0])['value'], 'menu')
            self.assertTrue(any(name == 'qom-set' and args['value'] == 'C5=1'
                                for name, args in qmp_calls))


class SessionParityTests(unittest.TestCase):
    def test_key_sequences_match_web_session(self):
        from zf_qemu import gui_server
        for key in sorted(replay.KEYS):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                web_calls, replay_calls = [], []
                session = SimpleNamespace(
                    proc=Mock(poll=Mock(return_value=None)), lock=nullcontext(),
                    qmp=lambda name, args=None: web_calls.append((name, args)),
                    run=Path(directory))
                with patch.object(gui_server.time, 'sleep'):
                    gui_server.Session.press(session, key)
                driver = replay.ReplayDriver(
                    Path(directory),
                    qmp_call=lambda name, args=None: replay_calls.append((name, args)),
                    sleep=lambda _: None)
                driver.press(key)
                self.assertEqual(web_calls, replay_calls)

    def test_control_properties_match_web_session(self):
        from zf_qemu import gui_server
        bodies = [
            {'kind': 'mode', 'value': 'A'},
            {'kind': 'eye', 'value': True},
            {'kind': 'dial', 'axis': 'main', 'delta': 2},
            {'kind': 'retro', 'row': 0, 'mask': 'open'},
            {'kind': 'touch', 'value': '10:20'},
        ]
        for body in bodies:
            with self.subTest(body=body), tempfile.TemporaryDirectory() as directory:
                plan = replay.Replay([action(0, 'control', body)])
                web_sets, replay_sets = [], []
                stored = {}

                def web_qmp(name, args=None):
                    if name == 'qom-set':
                        stored[args['property']] = args['value']
                        web_sets.append((args['property'], args['value']))
                        return {}
                    if name == 'qom-get':
                        return stored.get(args['property'], '')
                    if name == 'human-monitor-command':
                        return '0x01 0x02 0x03'
                    return {}

                session = SimpleNamespace(
                    proc=Mock(poll=Mock(return_value=None)), lock=nullcontext(),
                    qmp=web_qmp, run=Path(directory),
                    properties={'mcu-mode-adc', 'eye-near', 'mcu-dial', 'mcu-rotary', 'touch'},
                    _retro_codes=lambda: {'row0': 1, 'row2': 2, 'row5': 3})
                gui_server.Session.control(session, body)
                driver_stored = {}

                def replay_qmp(name, args=None):
                    if name == 'qom-set':
                        driver_stored[args['property']] = args['value']
                        replay_sets.append((args['property'], args['value']))
                        return {}
                    if name == 'qom-get':
                        return driver_stored.get(args['property'])
                    return {}

                driver = replay.ReplayDriver(
                    Path(directory), qmp_call=replay_qmp, sleep=lambda _: None)
                driver.control(plan.actions[0]['value'])
                self.assertEqual(web_sets, replay_sets)


if __name__ == '__main__':
    unittest.main()
