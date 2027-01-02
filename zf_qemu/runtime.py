"""Shared CLI/WebUI configuration, immutable-input checks, and VM launch."""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import uuid

from .media import create_card

PACKAGE = Path(__file__).resolve().parent
EXPECTED = json.loads((PACKAGE / 'inputs.json').read_text())
LOCAL_IMAGES = frozenset({'snor_user', 'nand'})
REQUIRED = ('eg', 'loader', 'snor_user', 'li', 'mcu', 'nand')
PLUGIN_OPTIONS = frozenset({'out', 'cpu', 'calls', 'mcalls', 'lo', 'hi', 'pclo', 'pchi',
                            'limit', 'per_site', 'app_log', 'access',
                            'funcs', 'after', 'afterx0', 'cap'})
PROFILE = (
    'lens=on',
    'zf-ramdump-zeros=on', 'zf-multi-io-counter=on',
    'zf-sensorif-aux=on', 'zf-sensorif-output-config=on', 'zf-sensorif-group=on',
    'zf-sensorif-primary=on', 'zf-sensorif-source-period-ns=33333333',
    'zf-isp1a3-config=on', 'zf-isp199-config=on', 'zf-sensorif-source-stop=on',
    'zf-stream154c-empty=on', 'zf-isp192-config=on', 'zf-isp-small-config=on',
    'zf-statistics=on', 'zf-still=on',
)


def identity(path):
    path = Path(path).resolve()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return {'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}


def check_input(name, path):
    path = Path(path)
    if not path.is_file():
        raise ValueError(f'Missing {name} input: {path}')
    if name in LOCAL_IMAGES:
        # These are user-supplied state images, not fixed firmware releases.
        with path.open('rb') as stream:
            stream.read(1)
        return {'path': str(path.resolve()), 'validation': 'readable local image'}
    expected = EXPECTED[name]
    if path.stat().st_size != expected['bytes']:
        raise ValueError(f'{name}: expected {expected["bytes"]} bytes, got {path.stat().st_size}')
    actual = identity(path)
    if actual['sha256'] != expected['sha256']:
        raise ValueError(f'{name}: SHA256 mismatch; expected {expected["sha256"]}, got {actual["sha256"]}')
    return actual


def plugin_command(plugins):
    """Validate opt-in -plugin specs and return QEMU arguments plus manifest records."""
    args, records = [], []
    for spec in plugins:
        if not isinstance(spec, str) or not spec or any(char in spec for char in '\n\r'):
            raise ValueError('Plugin spec must be path[,key=value...] on one line')
        parts = spec.split(',')
        path = Path(parts[0]).expanduser()
        if ',' in str(path) or not path.is_file():
            raise ValueError(f'Plugin file not found: {path}')
        path = path.resolve()
        seen, options = set(), []
        for item in parts[1:]:
            if '=' not in item:
                raise ValueError('Plugin options must be KEY=VALUE')
            key, value = item.split('=', 1)
            if key not in PLUGIN_OPTIONS or not value or key in seen:
                raise ValueError(f'Unsupported or duplicate plugin option: {item}')
            if key == 'access' and value not in {'read', 'write', 'both'}:
                raise ValueError('Plugin access must be read, write or both')
            seen.add(key)
            options.append(item)
        args += ['-plugin', ','.join([str(path), *options])]
        record = identity(path)
        record['options'] = options
        records.append(record)
    return args, records


def _signal_owned_process(process, sig):
    """Signal the child's process group only when it leads that group."""
    try:
        if os.getpgid(process.pid) == process.pid:
            os.killpg(process.pid, sig)
        else:
            process.send_signal(sig)
    except ProcessLookupError:
        pass


def terminate_process(process, qmp_quit=None, grace=5.0, kill_wait=5.0):
    """Stop a Popen started with start_new_session=True and only its process group.

    The QEMU child is a session leader, so its process group id equals its pid.
    No other QEMU process is ever searched for or signalled.  A QMP quit is tried
    first; then SIGTERM, then SIGKILL, each followed by a bounded wait.
    """
    if qmp_quit is not None and process.poll() is None:
        try:
            qmp_quit()
        except Exception:
            pass
        try:
            process.wait(timeout=grace)
            return process.returncode
        except subprocess.TimeoutExpired:
            pass
    if process.poll() is None:
        _signal_owned_process(process, signal.SIGTERM)
        try:
            process.wait(timeout=grace)
            return process.returncode
        except subprocess.TimeoutExpired:
            pass
    if process.poll() is None:
        _signal_owned_process(process, signal.SIGKILL)
        try:
            process.wait(timeout=kill_wait)
        except subprocess.TimeoutExpired:
            pass
    return process.returncode


@dataclass
class Configuration:
    inputs: dict[str, Path]
    qemu: Path
    qemu_img: Path
    state_dir: Path
    media_sources: dict[str, Path]

    @classmethod
    def load(cls, path, qemu=None):
        path = Path(path).expanduser().resolve()
        data = json.loads(path.read_text(encoding='utf-8'))
        def resolve(value):
            result = Path(value).expanduser()
            return (result if result.is_absolute() else path.parent / result).resolve()
        missing = set(REQUIRED) - set(data.get('inputs', {}))
        unknown = set(data.get('inputs', {})) - (set(EXPECTED) | LOCAL_IMAGES)
        if missing or unknown:
            raise ValueError(f'Input names: missing={sorted(missing)}, unknown={sorted(unknown)}')
        binary = resolve(qemu or data['qemu'])
        state = data.get('state_dir')
        default_state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'zf-qemu'
        config = cls({name: resolve(value) for name, value in data['inputs'].items()},
                     binary, resolve(data['qemu_img']) if data.get('qemu_img') else binary.with_name('qemu-img'),
                     resolve(state) if state else default_state,
                     {name: resolve(value) for name, value in data.get('media', {}).items()})
        if set(config.media_sources) - {'sd', 'microsd'}:
            raise ValueError('media supports sd and microsd only')
        return config

    @property
    def media_dir(self):
        return self.state_dir / 'media'

    def validate(self):
        if os.name != 'posix':
            raise ValueError('Run the launcher with Linux Python (use WSL on Windows).')
        for executable in (self.qemu, self.qemu_img):
            if not executable.is_file() or not os.access(executable, os.X_OK):
                raise ValueError(f'Executable not found: {executable}; build QEMU first')
        return {name: check_input(name, path) for name, path in self.inputs.items()}

    def ensure_media(self):
        self.media_dir.mkdir(parents=True, exist_ok=True)
        for name in ('sd', 'microsd'):
            target = self.media_dir / (name + '.raw')
            if target.exists():
                continue
            if name in self.media_sources:
                temporary = target.with_suffix('.creating')
                subprocess.run([str(self.qemu_img), 'convert', '-f', 'raw', '-O', 'raw',
                                '-S', '4k', str(self.media_sources[name]), str(temporary)], check=True)
                temporary.replace(target)
            else:
                create_card(target)

    def new_run(self):
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
        run = self.state_dir / 'runs' / stamp
        if len(str(run / 'qmp.sock').encode()) >= 104:
            raise ValueError('state_dir is too long for Unix sockets; choose a shorter Linux path')
        run.mkdir(parents=True, exist_ok=False)
        return run

    @contextmanager
    def idle_guard(self):
        """One VM or media writer may own a state directory at a time."""
        import fcntl
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with (self.state_dir / 'session.lock').open('a+b') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError('A VM is already using this state_dir; stop it or choose a separate state_dir') from None
            yield lock

    def command(self, run, identities, sensor_input, options=(), plugins=()):
        """Build both frontends' command, always including the validated LI."""
        command, _manifest = self._build_command(run, identities, sensor_input, options,
                                                 materialize=True, plugins=plugins)
        return command

    def plan(self, run, identities, sensor_input, options=(), plugins=()):
        """Return the launch command and manifest without writing to the state dir."""
        command, manifest = self._build_command(run, identities, sensor_input, options,
                                               materialize=False, plugins=plugins)
        return {'command': command, 'manifest': manifest}

    def _build_command(self, run, identities, sensor_input, options, materialize, plugins=()):
        # `li-cpu3=on|off` is a private switch (never forwarded to QEMU).
        # It used to add cpu3-entry=0xa07800000, which made the model start
        # CPU3 as Linux at reset.  That stand-in races with the firmware's
        # own LI staging (kernel/raw DTB/initrd writes) and is no longer
        # used: the firmware releases CPU3 itself and boots Linux.  Keep
        # accepting the option (and ZF_LI_CPU3) for compatibility, ignore it.
        options = list(options)
        serial_socket = os.environ.get('ZF_SERIAL_SOCKET', '') == '1'
        for option in list(options):
            if option.startswith('li-cpu3='):
                options.remove(option)
            elif option.startswith('serial-socket='):
                value = option.split('=', 1)[1]
                if value not in {'on', 'off'}:
                    raise ValueError('serial-socket wants on or off')
                serial_socket = value == 'on'
                options.remove(option)
        for path in (*self.inputs.values(), run, sensor_input):
            if any(char in str(path) for char in ',\n\r'):
                raise ValueError('Input and state paths cannot contain commas or newlines')
        machine = ['nikon-zf', 'loader=' + str(self.inputs['loader']),
                   'snor-user=' + str(self.inputs['snor_user']), 'image-in-dram=off',
                   'li-image=' + str(self.inputs['li']), 'li-wait-ipc=off',
                   'mcu-image=' + str(self.inputs['mcu']), 'battery-standin=on']
        # A fresh per-run copy keeps the validated local NAND image immutable.
        if materialize:
            shutil.copyfile(self.inputs['nand'], run / 'nand-working.img')
        machine.append('nand=' + str(run / 'nand-working.img'))
        extra = {}
        for option in options:
            if '=' not in option or any(char in option for char in ',\n\r'):
                raise ValueError('Machine option must be KEY=VALUE without commas or newlines')
            key, value = option.split('=', 1)
            if key in {'loader', 'snor-user', 'li-image', 'mcu-image', 'nand'}:
                raise ValueError('Firmware paths must come from validated inputs')
            extra[key] = value
        profile = dict(option.split('=', 1) for option in PROFILE)
        profile['z9-capture-raw'] = str(sensor_input)
        if os.environ.get('ZF_GUI_SCANOUT_LIVE') == '1':
            # WebUI opt-in only: CLI runs keep their existing file footprint.
            profile.setdefault('scanout-live', str(run / 'live'))
        profile.update(extra)
        machine += [key + '=' + value for key, value in profile.items()]
        drives = []
        for name in ('sd', 'microsd'):
            overlay = run / (name + '-working.qcow2')
            if materialize:
                subprocess.run([str(self.qemu_img), 'create', '-q', '-f', 'qcow2', '-F', 'raw',
                                '-b', str(self.media_dir / (name + '.raw')), str(overlay)], check=True)
            machine.append(f'zf-{name}-drive=zf-{name}')
            drives += ['-drive', f'if=none,id=zf-{name},format=qcow2,file={overlay}']
        if serial_socket and len(str(run / 'uart.sock').encode()) >= 104:
            raise ValueError('state_dir is too long for the serial Unix socket; choose a shorter Linux path')
        plugin_args, plugin_records = plugin_command(plugins)
        if serial_socket:
            # Opt-in local Unix socket (filesystem permissions, no TCP bind)
            # plus the same serial.log the file backend produced. The socket
            # accepts one host client at a time; tools/guest_shell.py uses it.
            serial_args = ['-chardev',
                           f'socket,id=zfserial,path={run}/uart.sock,server=on,wait=off,logfile={run}/serial.log',
                           '-serial', 'chardev:zfserial']
        else:
            serial_args = ['-serial', 'file:' + str(run / 'serial.log')]
        command = [str(self.qemu), '-machine', ','.join(machine), '-cpu', 'cortex-a53',
                   '-smp', '4,maxcpus=5', '-bios', str(self.inputs['eg']),
                   *serial_args, '-monitor', 'none',
                   '-display', 'none', '-nic', 'none', '-no-reboot', '-no-shutdown',
                   '-qmp', f'unix:{run}/qmp.sock,server=on,wait=off',
                   '-gdb', f'unix:{run}/gdb.sock,server=on,wait=off', *drives, *plugin_args]
        manifest = {'inputs': identities, 'command': command,
                    'profile': 'functional Zf display/capture; synthetic battery, lens and sensor',
                    'camera_operations': 0}
        if serial_socket:
            manifest['serial_socket'] = 'uart.sock'
        if plugin_records:
            manifest['plugins'] = plugin_records
        if materialize:
            (run / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        return command, manifest

    def launch(self, sensor_input, options=(), plugins=()):
        identities = self.validate()
        with self.idle_guard() as lock:
            self.ensure_media()
            run = self.new_run()
            command = self.command(run, identities, sensor_input, options, plugins)
            with (run / 'qemu.log').open('ab') as output:
                process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT,
                                           pass_fds=(lock.fileno(),), start_new_session=True)
        return run, process
