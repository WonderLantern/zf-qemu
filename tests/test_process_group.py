"""Process-group termination contracts using synthetic child processes only."""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

from zf_qemu import gui_server, runtime


@contextmanager
def idle_guard_stub():
    yield


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        state = (Path('/proc') / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != 'Z'


def wait_dead(pid, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


def spawn_with_child(source):
    return subprocess.Popen(
        [sys.executable, '-c', source],
        stdout=subprocess.PIPE, text=True, start_new_session=True,
    )


class ProcessGroupTests(unittest.TestCase):
    def test_terminate_process_stops_leader_child_and_spares_unrelated(self):
        leader = spawn_with_child(
            'import subprocess, time; p = subprocess.Popen(["sleep", "60"]); '
            'print(p.pid, flush=True); time.sleep(60)')
        unrelated = subprocess.Popen(['sleep', '60'], start_new_session=True)
        try:
            child_pid = int(leader.stdout.readline().strip())
            self.assertTrue(alive(child_pid))
            code = runtime.terminate_process(leader, grace=1.0)
            self.assertIsNotNone(code)
            self.assertFalse(alive(leader.pid))
            self.assertTrue(wait_dead(child_pid))
            self.assertIsNone(unrelated.poll())
        finally:
            for proc in (leader, unrelated):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            leader.stdout.close()

    def test_terminate_process_escalates_to_sigkill_for_stubborn_group(self):
        leader = spawn_with_child(
            'import signal, subprocess, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            'p = subprocess.Popen(["sleep", "60"]); print(p.pid, flush=True); time.sleep(60)')
        try:
            child_pid = int(leader.stdout.readline().strip())
            code = runtime.terminate_process(leader, grace=0.4, kill_wait=2.0)
            self.assertEqual(code, -signal.SIGKILL)
            self.assertTrue(wait_dead(child_pid))
        finally:
            if leader.poll() is None:
                leader.kill()
                leader.wait()
            leader.stdout.close()

    def test_qmp_quit_callback_is_tried_before_signals(self):
        leader = spawn_with_child('import time; time.sleep(60)')
        calls = []

        def quit_callback():
            calls.append('quit')
            leader.terminate()

        try:
            code = runtime.terminate_process(leader, quit_callback, grace=2.0)
            self.assertEqual(calls, ['quit'])
            self.assertEqual(code, -signal.SIGTERM)
            self.assertFalse(alive(leader.pid))
        finally:
            if leader.poll() is None:
                leader.kill()
                leader.wait()
            leader.stdout.close()

    def test_failing_qmp_callback_falls_back_to_group_termination(self):
        leader = spawn_with_child('import time; time.sleep(60)')

        def broken_callback():
            raise OSError('qmp socket unavailable')

        try:
            code = runtime.terminate_process(leader, broken_callback, grace=1.0)
            self.assertIsNotNone(code)
            self.assertFalse(alive(leader.pid))
        finally:
            if leader.poll() is None:
                leader.kill()
                leader.wait()
            leader.stdout.close()

    def test_non_leader_is_signalled_without_touching_its_group(self):
        leader = subprocess.Popen(['sleep', '60'])
        try:
            self.assertNotEqual(os.getpgid(leader.pid), leader.pid)
            code = runtime.terminate_process(leader, grace=1.0)
            self.assertEqual(code, -signal.SIGTERM)
            self.assertFalse(alive(leader.pid))
        finally:
            if leader.poll() is None:
                leader.kill()
                leader.wait()

    def test_launch_starts_qemu_in_its_own_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = runtime.Configuration({}, Path('/bin/true'), Path('/bin/true'), root, {})
            run = root / 'run'
            run.mkdir()
            fake = types.SimpleNamespace(pid=12345)
            with patch.object(config, 'validate', return_value={}), \
                    patch.object(config, 'ensure_media'), \
                    patch.object(config, 'new_run', return_value=run), \
                    patch.object(config, 'command', return_value=['/bin/true']), \
                    patch('zf_qemu.runtime.subprocess.Popen', return_value=fake) as popen:
                result_run, process = config.launch(root / 'sensor.nz9raw', [])
            self.assertEqual(result_run, run)
            self.assertIs(process, fake)
            self.assertTrue(popen.call_args.kwargs['start_new_session'])

    def test_session_stop_uses_shared_terminate_process(self):
        with tempfile.TemporaryDirectory() as directory:
            config = types.SimpleNamespace(state_dir=Path(directory), media_dir=Path(directory),
                                           qemu_img=Path('/bin/true'), idle_guard=idle_guard_stub)
            with patch.object(gui_server, 'CONFIG', config):
                session = gui_server.Session()
            session.proc = Mock()
            session.proc.poll.return_value = None
            session.qmp = Mock()
            with patch.object(gui_server, 'terminate_process') as terminate:
                session.stop()
            terminate.assert_called_once()
            self.assertIs(terminate.call_args.args[0], session.proc)
            self.assertTrue(callable(terminate.call_args.args[1]))
            self.assertEqual(session.lifecycle, 'stopped')


if __name__ == '__main__':
    unittest.main()
