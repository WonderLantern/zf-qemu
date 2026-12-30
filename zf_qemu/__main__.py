"""One portable entry point for CLI and browser sessions."""
import argparse
import json
from pathlib import Path
import signal
import subprocess
import threading
import time

from .runtime import Configuration, terminate_process
from .qmp import query as qmp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('verify', 'run', 'web'))
    parser.add_argument('--config', type=Path, help='local JSON configuration')
    parser.add_argument('--qemu', type=Path, help='override QEMU executable path')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--seconds', type=float, help='optional CLI duration; omitted means no time limit')
    parser.add_argument('--option', action='append', default=[], help='CLI machine KEY=VALUE override')
    parser.add_argument('--plugin', action='append', default=[], metavar='SPEC',
                        help='run: opt-in QEMU -plugin SPEC path[,key=value...] (see plugins/README.md)')
    parser.add_argument('--replay', type=Path, metavar='PLAN',
                        help='run: replay a JSON key/control plan after QMP ready (host-time)')
    parser.add_argument('--check-only', action='store_true', help='run: print the launch plan and exit without starting QEMU')
    parser.add_argument('--dry-run', action='store_true', help='web: serve an offline demo session without firmware or QEMU')
    args = parser.parse_args()
    if args.seconds is not None and args.seconds <= 0:
        parser.error('--seconds must be positive')
    if args.replay is not None and args.mode != 'run':
        parser.error('--replay is only valid in run mode')
    if args.mode == 'web' and args.dry_run:
        from . import gui_server as gui
        gui.serve(args.port, dry_run=True)
        return
    if args.config is None:
        parser.error('--config is required for this mode')
    try:
        config = Configuration.load(args.config, args.qemu)
        replay = None
        if args.mode == 'run' and args.replay is not None:
            from .replay import Replay
            replay = Replay.load(args.replay)
        identities = config.validate()
        if args.mode == 'verify':
            print(json.dumps({'matched': identities}, indent=2))
            return
        from . import gui_server as gui
        gui.configure(config)
        if args.mode == 'run' and args.check_only:
            run = config.state_dir / 'runs' / 'check-only'
            plan = config.plan(run, identities, gui.TEST_RAW, args.option, args.plugin)
            if replay is not None:
                plan['replay'] = {'plan': str(args.replay),
                                  'actions': len(replay.actions)}
            print(json.dumps(plan, indent=2, ensure_ascii=False))
            return
        if args.mode == 'web':
            gui.serve(args.port)
            return
        config.ensure_media()
        image = gui.TEST_INPUT
        if not image.exists():
            image.write_bytes(gui.make_test_chart_png())
        gui.image_to_nz9raw(image.read_bytes(), gui.TEST_RAW)
        run, process = config.launch(gui.TEST_RAW, args.option, args.plugin)
        print(f'Run directory: {run}', flush=True)
        print(f'Log: {run / "qemu.log"}', flush=True)
        def stop(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop)
        deadline = time.monotonic() + 120
        try:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f'QEMU exited ({process.returncode}); see {run / "qemu.log"}')
                try:
                    qmp(run, 'query-status')
                    break
                except (OSError, ValueError):
                    time.sleep(.2)
            else:
                raise TimeoutError('QMP was not ready within 120 seconds')
            # Virtual boot-position lever: preserve the tested external input sequence.
            qmp(run, 'qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'C5=1'})
            time.sleep(3)
            qmp(run, 'qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'C5=0'})
            print('QMP ready; running until stopped.' if args.seconds is None else 'QMP ready.', flush=True)
            replay_result = None
            replay_error = None
            replay_stop = threading.Event()
            replay_thread = None
            if replay is not None:
                from .replay import ReplayDriver
                driver = ReplayDriver(run)
                def ensure_running():
                    if process.poll() is not None:
                        raise RuntimeError(f'QEMU exited ({process.returncode}) during replay')
                def replay_worker():
                    nonlocal replay_result, replay_error
                    try:
                        replay_result = replay.run(driver.press, driver.control,
                                                   stop=replay_stop, check=ensure_running,
                                                   log_path=run / 'replay.jsonl')
                    except Exception as exc:
                        replay_error = exc
                replay_thread = threading.Thread(target=replay_worker, daemon=True)
                replay_thread.start()
            wait_deadline = None if args.seconds is None else time.monotonic() + args.seconds
            try:
                while True:
                    try:
                        code = process.wait(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if replay_error is not None:
                        raise replay_error
                    if wait_deadline is not None and time.monotonic() >= wait_deadline:
                        code = 0
                        break
            except KeyboardInterrupt:
                code = 0
            finally:
                replay_stop.set()
                if replay_thread is not None:
                    replay_thread.join(timeout=1.0)
            if replay is not None:
                stats = replay_result or {'completed': False, 'sent': 0, 'total': len(replay.actions)}
                print('Replay: %d/%d actions completed=%s' % (
                    stats['sent'], stats['total'], stats['completed']), flush=True)
        finally:
            if process.poll() is None:
                terminate_process(process, lambda: qmp(run, 'quit'))
        raise SystemExit(code)
    except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
