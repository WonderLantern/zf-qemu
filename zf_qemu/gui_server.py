"""Loopback browser GUI for an interactive, indefinite Zf QEMU session."""
from __future__ import annotations
import argparse, base64, hashlib, json, os, re, secrets, shutil, socket, struct, subprocess, tempfile, threading, time, zipfile, zlib
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from .sd_upload import add_file as add_sd_file
from . import sd_export
from . import retro_dial_positions as retro
from . import lens
from .runtime import Configuration, terminate_process
from .qmp import query as qmp_query

ROOT = Path(__file__).resolve().parent
CONFIG = None
GUI_MEDIA = USER_SD = USER_MICROSD = TEST_INPUT = TEST_RAW = None
SESSION_TOKEN = ''
SESSION_ID = ''
STALE_AFTER = 5.0
JSON_LIMIT = 64 * 1024
BODY_DRAIN_LIMIT = 64 * 1024 * 1024
BODY_DRAIN_SECONDS = 1.0
# Zf active image raster established by native 6048x4032 captures.
SENSOR_WIDTH, SENSOR_HEIGHT = 6048, 4032

# The mode lever is a power-on position, not a live control.  Flipping it on a
# running body leaves the preview composer stalled: the firmware re-programs the
# display slot with ROIEN(+0x2640)=0 and never sets it again, so the movie i
# menu opens on screen 0xA7 and draws nothing.  A body that starts in the wanted
# mode renders it normally, hence the restart in _switch_mode().
MODE_LEVER = {'photo': 'idle', 'video': 'pos1', 'monochrome': 'pos2'}
# Safety cap (host seconds since the launch) for throwing the lever: normally it
# is thrown as soon as the display has armed its slot, see _apply_mode_lever().
MODE_LEVER_DELAY = float(os.environ.get('ZF_MODE_LEVER_DELAY', '120'))

# Zf keys and the single-value model properties a held key drives.  Fn and
# shutter/half-shutter use their own model properties/pins (handled below).
INPUT_KEYS = frozenset({'menu', 'up', 'down', 'left', 'right', 'ok', 'play', 'delete',
                        'ae-af-lock', 'i', 'zoom-in', 'zoom-out', 'disp', 'movie',
                        'display-mode', 'fn', 'half-shutter', 'shutter'})
INPUT_PROPERTIES = {
    'menu': ('mcu-menu', True, False),
    'up': ('mcu-navigation', 'up', 'none'),
    'down': ('mcu-navigation', 'down', 'none'),
    'left': ('mcu-navigation', 'left', 'none'),
    'right': ('mcu-navigation', 'right', 'none'),
    'ok': ('mcu-button', 'ok', 'none'),
    'play': ('mcu-button', 'play', 'none'),
    'delete': ('mcu-button', 'delete', 'none'),
    'ae-af-lock': ('mcu-button', 'ae-af-lock', 'none'),
    'i': ('mcu-button', 'i', 'none'),
    'zoom-in': ('mcu-button', 'zoom-in', 'none'),
    'zoom-out': ('mcu-button', 'zoom-out', 'none'),
    'disp': ('mcu-button', 'disp', 'none'),
    'movie': ('mcu-button', 'movie', 'none'),
    'display-mode': ('mcu-button', 'display-mode', 'none'),
}
PIN_KEYS = frozenset({'half-shutter', 'shutter'})
# Kept below the HTTP handler's 15 s socket timeout with margin.
MAX_HOLD_SECONDS = 10

# G3 read-only HMP allowlist.  Only fixed inspection commands and a bounded
# virtual-memory dump (count 1..64, $pc or a hex literal address) are accepted;
# arbitrary monitor commands (writes, resets, device changes) are rejected.
HMP_FIXED = frozenset({'info status', 'info cpus', 'info registers',
                       'info qtree', 'info mtree'})
HMP_MAX_COUNT = 64
HMP_CPU_MAX = 4
HMP_X_RE = re.compile(
    r'^x\s*/\s*([1-9][0-9]*)?([odux])?([bhwg])?\s+(0x[0-9a-fA-F]+)$')


def validate_hmp(command, cpu=0):
    if not isinstance(command, str):
        raise ValueError('HMP command must be a string')
    if isinstance(cpu, bool) or not isinstance(cpu, int) or not 0 <= cpu <= HMP_CPU_MAX:
        raise ValueError('HMP cpu must be an integer 0..4')
    normalized = ' '.join(command.strip().split())
    if normalized in HMP_FIXED:
        return normalized
    match = HMP_X_RE.match(normalized)
    if not match:
        raise ValueError('HMP command is not in the read-only whitelist')
    count_text, fmt, size, addr = match.groups()
    if not count_text and not fmt and not size:
        raise ValueError('HMP x needs a count or format')
    count = int(count_text or '1')
    if not 1 <= count <= HMP_MAX_COUNT:
        raise ValueError(f'HMP x count must be 1..{HMP_MAX_COUNT}')
    value = int(addr, 16)
    if value >= (1 << 64):
        raise ValueError('HMP x address out of range')
    addr = '0x%x' % value
    canonical = 'x/' + (count_text or '') + (fmt or '') + (size or '') + ' ' + addr
    return canonical

def image_to_nz9raw(payload, target=None):
    """Convert every picture to a fixed 24.4 MP RGGB sensor-input frame."""
    target = Path(target or TEST_RAW)
    from array import array
    from io import BytesIO
    import sys
    from PIL import Image, ImageOps
    image = ImageOps.exif_transpose(Image.open(BytesIO(payload))).convert('RGB')
    # Fit without stretching or cropping; source resolution never changes
    # sensor geometry. Small inputs are upscaled, large inputs downsampled.
    image = ImageOps.contain(image, (SENSOR_WIDTH, SENSOR_HEIGHT), Image.Resampling.LANCZOS)
    canvas = Image.new('RGB', (SENSOR_WIDTH, SENSOR_HEIGHT), 'black')
    canvas.paste(image, ((SENSOR_WIDTH - image.width) // 2,
                        (SENSOR_HEIGHT - image.height) // 2))
    black, white = 512, 16383
    levels = [black + round((white - black) * value / 255) for value in range(256)]
    rgb = canvas.tobytes()
    temporary = target.with_name(target.name + '.tmp')
    with temporary.open('wb') as output:
        output.write(b'NZ9RAW1\0' + struct.pack('<6I', SENSOR_WIDTH, SENSOR_HEIGHT,
                                               14, 0, black, white))
        # One native CFA sample per sensor coordinate: RG on even rows,
        # GB on odd rows. Row writes bound temporary conversion memory.
        for y in range(SENSOR_HEIGHT):
            row = rgb[y * SENSOR_WIDTH * 3:(y + 1) * SENSOR_WIDTH * 3]
            even, odd = (0, 1) if not y & 1 else (1, 2)
            samples = array('H', [0]) * SENSOR_WIDTH
            samples[0::2] = array('H', map(levels.__getitem__, row[even::6]))
            samples[1::2] = array('H', map(levels.__getitem__, row[3 + odd::6]))
            if sys.byteorder != 'little':
                samples.byteswap()
            output.write(samples.tobytes())
    temporary.replace(target)
    return target

def make_test_chart_png(width=1024, height=682):
    """Create the default color-bar/checkerboard diagnostic image."""
    try:
        from PIL import Image, ImageDraw
        image = Image.new('RGB', (width, height), 'black')
        draw = ImageDraw.Draw(image)
        colors = [(255, 255, 255), (255, 255, 0), (0, 255, 255),
                  (0, 255, 0), (255, 0, 255), (255, 0, 0),
                  (0, 0, 255), (0, 0, 0)]
        bar_h = height * 2 // 3
        bar_w = max(1, width // len(colors))
        for index, color in enumerate(colors):
            draw.rectangle((index * bar_w, 0, (index + 1) * bar_w, bar_h), fill=color)
        cell = max(8, min(width, height) // 18)
        for y in range(bar_h, height, cell):
            for x in range(0, width, cell):
                if ((x // cell) + (y // cell)) % 2 == 0:
                    draw.rectangle((x, y, min(width - 1, x + cell - 1), min(height - 1, y + cell - 1)), fill='white')
        from io import BytesIO
        stream = BytesIO(); image.save(stream, format='PNG', optimize=True)
        return stream.getvalue()
    except Exception:
        return b''

_FALLBACK_JPEG_B64 = (
    '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx'
    '8lJCIfIiEmKzcvJik0KSEiMEExNDk7Pj4+JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7'
    'KCIoOzs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Oz'
    'v/wAARCAAQABADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL'
    '/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0f'
    'AkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1'
    'dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1N'
    'XW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQF'
    'BgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRob'
    'HBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVm'
    'Z2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExc'
    'bHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDvPF3b/P8A'
    'drwfxd2/z/dr3jxd2/z/AHa8H8Xdv8/3aMm+3/2//wC7IZZ/zMv+4P6H/9k='
)

def make_test_chart_jpeg(width=1024, height=682):
    """Create the synthetic DCIM JPEG served by the offline demo session."""
    try:
        from io import BytesIO
        from PIL import Image
        image = Image.open(BytesIO(make_test_chart_png(width, height))).convert('RGB')
        stream = BytesIO()
        image.save(stream, format='JPEG', quality=88)
        data = stream.getvalue()
        if data:
            return data
    except Exception:
        pass
    return base64.b64decode(_FALLBACK_JPEG_B64)

class Session:
    def __init__(self):
        self.lock = threading.RLock()
        self.proc = None
        self.run = None
        self.capture_thread = None
        self.stop_capture = threading.Event()
        self.stop_requested = threading.Event()
        self.properties = set()
        self.last_state_read = 0.0
        self.cache = {'status': 'not-started', 'lcd': None, 'evf': None, 'toplcd': None,
                      'updated': 0, 'frame_version': 0}
        self.lifecycle = "not-started"
        self.start_error = None
        self.log_path = None
        self.fn_held = False
        self.fn_locked = False
        self.held_keys = set()
        self.held_counts = {}
        self.pin_low = {'G1': False, 'G13': False}
        self.paused = False
        self.mode = 'photo'
        self.lens_path = CONFIG.state_dir / 'lens-settings.json'
        try:
            self.lens_settings = lens.validate(json.loads(self.lens_path.read_text()))
        except (OSError, ValueError, TypeError, AttributeError):
            self.lens_settings = dict(lens.DEFAULT)

    def _ensure_media(self):
        CONFIG.ensure_media()
        if not TEST_INPUT.exists() or TEST_INPUT.stat().st_size == 0:
            TEST_INPUT.write_bytes(make_test_chart_png(1024, 682))
        # Rebuild from the retained PNG so old low-resolution fixtures are
        # upgraded on the next start without requiring another upload.
        image_to_nz9raw(TEST_INPUT.read_bytes(), TEST_RAW)

    def test_input(self):
        self._ensure_media()
        return TEST_INPUT.read_bytes()

    def upload_test_input(self, filename, payload):
        if not payload:
            raise ValueError('测试图片为空')
        if len(payload) > 25 * 1024 * 1024:
            raise ValueError('测试图片不能超过 25 MB')
        # Decode and re-encode through Pillow when available so the browser
        # always receives a safe PNG regardless of the local source format.
        try:
            from io import BytesIO
            from PIL import Image, ImageOps
            image = ImageOps.exif_transpose(Image.open(BytesIO(payload))).convert('RGB')
            image.save(TEST_INPUT, format='PNG', optimize=True)
            image_to_nz9raw(TEST_INPUT.read_bytes(), TEST_RAW)
        except Exception as exc:
            raise ValueError(f'无法读取图片：{exc}') from exc
        restarted = False
        with self.lock:
            running = bool(self.proc and self.proc.poll() is None)
        if running:
            # The sensor source is opened by QEMU at startup.  Restart the
            # session after replacing the raw fixture so the new image is
            # consumed immediately instead of leaving the old stream active.
            self.stop()
            self.start()
            restarted = True
        width, height = struct.unpack('<2I', TEST_RAW.read_bytes()[8:16])
        return {'name': filename, 'bytes': TEST_INPUT.stat().st_size,
                'width': width, 'height': height,
                'model_rgb_width': width // 2, 'model_rgb_height': height // 2,
                'bayer_width': width, 'bayer_height': height,
                'path': str(TEST_INPUT), 'restarted': restarted}

    def reset_test_input(self, restart=True):
        CONFIG.ensure_media()
        TEST_INPUT.write_bytes(make_test_chart_png(1024, 682))
        image_to_nz9raw(TEST_INPUT.read_bytes(), TEST_RAW)
        restarted = False
        with self.lock:
            running = bool(self.proc and self.proc.poll() is None)
        if restart and running:
            # The sensor source is opened once at QEMU start, so a running
            # session keeps the previous stream until it is restarted.
            self.stop()
            self.start()
            restarted = True
        width, height = struct.unpack('<2I', TEST_RAW.read_bytes()[8:16])
        return {'name': '默认彩色条 + 黑白棋盘格', 'bytes': TEST_INPUT.stat().st_size,
                'width': width, 'height': height,
                'model_rgb_width': width // 2, 'model_rgb_height': height // 2,
                'path': str(TEST_INPUT), 'restarted': restarted}

    def qmp(self, name, args=None):
        return qmp_query(self.run, name, args)

    def start(self):
        self.lifecycle = "starting"
        self.start_error = None
        with self.lock:
            if self.stop_requested.is_set():
                self.lifecycle = 'stopped'
                return {'run': str(self.run) if self.run else None, 'status': 'stopped',
                        'cancelled': True}
            if self.proc and self.proc.poll() is None:
                try:
                    status = self.qmp('query-status')
                    if status.get('running'):
                        self.lifecycle = 'running'
                        return {'run': str(self.run), 'status': 'running'}
                    if status.get('status') == 'paused':
                        self.qmp('cont')
                        self.paused = False
                        self.lifecycle = 'running'
                        return {'run': str(self.run), 'status': 'running', 'resumed': True}
                except Exception:
                    pass
                self.proc.poll()
            self._ensure_media()
            # The firmware releases CPU3 and boots the LI Linux image by
            # itself (staging kernel/DTB/initrd first); the old model-side
            # li-cpu3 stand-in raced with that staging and is now ignored
            # by the runtime, so no li-cpu3 option is passed any more.
            self.run, self.proc = CONFIG.launch(TEST_RAW)
            self.held_keys.clear()
            self.held_counts.clear()
            self.pin_low = {'G1': False, 'G13': False}
            self.fn_held = False
            self.fn_locked = False
            self.paused = False
            launched = time.monotonic()
            self.log_path = self.run / 'qemu.log'
            deadline = time.monotonic() + 90
            last_error = None
            lever_started = False

            def cancel_start():
                if not self.stop_requested.is_set():
                    return None
                if self.proc and self.proc.poll() is None:
                    terminate_process(self.proc)
                self.lifecycle = 'stopped'
                return {'run': str(self.run), 'status': 'stopped', 'cancelled': True}

            try:
                while time.monotonic() < deadline:
                    cancelled = cancel_start()
                    if cancelled:
                        return cancelled
                    if self.proc.poll() is not None:
                        detail = self._startup_log()
                        raise RuntimeError(f'WSL/QEMU exited with code {self.proc.returncode}: {detail or "no startup output"}')
                    try:
                        status = self.qmp('query-status')
                        if status.get('running'):
                            cancelled = cancel_start()
                            if cancelled:
                                return cancelled
                            self.qmp('qom-set', {'path': '/machine', 'property': 'zf-lens-settings',
                                                 'value': lens.qom_value(self.lens_settings)})
                            if self.mode != 'photo' and not lever_started:
                                # Throw the lever as soon as the display slot is
                                # armed (see _apply_mode_lever).  That window is
                                # the only one that works: before the slot is armed
                                # the movie pipeline never starts (13 s per frame),
                                # and once the live-view plane is streaming the body
                                # parks the OSD layer -- it writes ROIEN
                                # (+0x2640) = 0 and never re-arms it, which is the
                                # "movie mode has no i menu" symptom (see
                                # _switch_mode).
                                lever_started = True
                                threading.Thread(target=self._apply_mode_lever,
                                                 args=(launched + MODE_LEVER_DELAY,),
                                                 daemon=True).start()
                            for level in ('1', '0'):
                                self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'C5=' + level})
                                if level == '1' and self.stop_requested.wait(3):
                                    cancelled = cancel_start()
                                    return cancelled
                            cancelled = cancel_start()
                            if cancelled:
                                return cancelled
                            self.properties = {x['name'] for x in (self.qmp('qom-list', {'path': '/machine'}) or [])}
                            self.stop_capture.clear()
                            self.last_state_read = 0
                            self.capture_thread = threading.Thread(target=self._capture_loop, daemon=True)
                            self.capture_thread.start()
                            self.lifecycle = 'running'
                            return {'run': str(self.run), 'status': 'running', 'qmp': 'ready'}
                    except Exception as exc:
                        last_error = exc
                    if self.stop_requested.wait(.2):
                        cancelled = cancel_start()
                        return cancelled
                cancelled = cancel_start()
                if cancelled:
                    return cancelled
                terminate_process(self.proc)
                detail = self._startup_log()
                raise TimeoutError(f'QMP did not become ready: {last_error!r}; {detail or "no startup output"}')
            except BaseException:
                if self.proc and self.proc.poll() is None:
                    terminate_process(self.proc)
                    self.lifecycle = 'failed'
                raise

    def upload(self, target, filename, payload):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                raise RuntimeError('请先停止 QEMU 会话，再写入模拟卡')
            self._ensure_media()
            image = {'sd': USER_SD, 'microsd': USER_MICROSD}.get(target)
            if image is None:
                raise ValueError('目标卡必须是 SD 或 microSD')
            with CONFIG.idle_guard():
                result = add_sd_file(image, filename, payload)
            result.update({'target': target, 'image': str(image)})
            return result

    def _startup_log(self):
        if not self.log_path:
            return ''
        try:
            return tail(self.log_path, 5000).strip()
        except OSError:
            return ''

    def snapshot(self):
        # Publish transitions without waiting for the QMP/startup lock. Cache
        # dictionaries are replaced atomically by the capture worker.
        snapshot = {'run': str(self.run) if self.run else None, 'session': SESSION_ID, **self.cache,
                    'mode': self.mode, 'paused': self.paused,
                    'lens_settings': dict(self.lens_settings)}
        if self.lifecycle in {'starting', 'stopping', 'failed'}:
            snapshot['status'] = self.lifecycle
            if self.start_error:
                snapshot['error'] = self.start_error
        elif self.proc and self.proc.poll() is None and self.paused:
            snapshot['status'] = {'running': False, 'status': 'paused'}
        elif not self.proc or self.proc.poll() is not None:
            snapshot['status'] = 'stopped' if self.run else 'not-started'
        elif self.lifecycle == 'running' and self.cache.get('status') in (None, '', 'not-started', 'stopped'):
            # The capture worker updates the cache after its first screenshot;
            # report running immediately once start() has returned success.
            snapshot['status'] = {'running': True, 'status': 'running'}
        if snapshot['status'] in ('starting', 'stopping', 'stopped', 'not-started', 'failed'):
            snapshot.update(state={'mcu-mode-lever': MODE_LEVER[self.mode]},
                            lcd=None, evf=None, native_lcd=None,
                            native_evf=None, toplcd=None)
        running = bool(self.proc and self.proc.poll() is None)
        updated = float(self.cache.get('updated') or 0)
        snapshot['stale'] = bool(running and updated and time.time() - updated > STALE_AFTER
                                 and snapshot['status'] not in
                                 ('starting', 'stopping', 'stopped', 'not-started', 'failed'))
        return snapshot

    def logs(self):
        chunks = []
        if self.log_path:
            try: chunks.append(tail(self.log_path, 12000))
            except OSError: pass
        if self.run:
            try: chunks.append(tail(self.run / 'gui-inputs.jsonl', 6000))
            except OSError: pass
        return '\n'.join(x for x in chunks if x).strip() or '尚无运行日志'

    def log_chunk(self, source, offset, limit):
        if source not in ('qemu', 'inputs', 'serial'):
            raise ValueError('日志源必须是 qemu、inputs 或 serial')
        if offset < -1 or limit < 1 or limit > 262144:
            raise ValueError('日志偏移/长度无效')
        run_dir = None
        if self.run:
            try:
                run_dir = Path(self.run)
            except TypeError:
                run_dir = None
        paths = {'qemu': self.log_path or ((run_dir / 'qemu.log') if run_dir else None),
                 'inputs': (run_dir / 'gui-inputs.jsonl') if run_dir else None,
                 'serial': (run_dir / 'serial.log') if run_dir else None}
        path = paths[source]
        if not path:
            return {'source': source, 'offset': 0, 'next': 0, 'size': 0,
                    'reset': False, 'exists': False, 'data': '', 'eof': True}
        try:
            size = path.stat().st_size
        except OSError:
            return {'source': source, 'offset': 0, 'next': 0, 'size': 0,
                    'reset': False, 'exists': False, 'data': '', 'eof': True}
        reset = False
        if offset == -1:
            start = max(0, size - limit)
            reset = True
        elif offset > size:
            start = 0
            reset = True
        else:
            start = offset
        try:
            with path.open('rb') as stream:
                if 0 < start < size:
                    stream.seek(start)
                    probe = stream.read(min(4, size - start))
                    skip = 0
                    while skip < len(probe) and (probe[skip] & 0xC0) == 0x80:
                        skip += 1
                    start += skip
                stream.seek(start)
                raw = stream.read(min(limit, max(0, size - start)))
                while raw:
                    try:
                        text = raw.decode('utf-8')
                        break
                    except UnicodeDecodeError as exc:
                        if exc.reason == 'unexpected end of data' and start + len(raw) < size:
                            lead = raw[exc.start]
                            expected = (2 if lead & 0xE0 == 0xC0 else
                                        3 if lead & 0xF0 == 0xE0 else
                                        4 if lead & 0xF8 == 0xF0 else 1)
                            need = expected - (len(raw) - exc.start)
                            if need > 0:
                                more = stream.read(min(need, size - (start + len(raw))))
                                if more:
                                    raw += more
                                    continue
                        text = raw.decode('utf-8', errors='replace')
                        break
                else:
                    text = ''
        except OSError:
            return {'source': source, 'offset': start, 'next': start, 'size': size,
                    'reset': reset, 'exists': True, 'data': '', 'eof': start >= size}
        next_offset = start + len(raw)
        return {'source': source, 'offset': start, 'next': next_offset,
                'size': size, 'reset': reset, 'exists': True,
                'data': text, 'eof': next_offset >= size}


    def run_details(self):
        running = bool(self.proc and self.proc.poll() is None)
        details = {'demo': False, 'run': str(self.run) if self.run else None,
                   'running': running, 'pid': self.proc.pid if running else None,
                   'manifest': None, 'files': []}
        if not self.run:
            return details
        try:
            run_dir = Path(self.run)
        except TypeError:
            return details
        details['run'] = str(run_dir)
        manifest_path = run_dir / 'manifest.json'
        try:
            if manifest_path.is_file() and manifest_path.stat().st_size <= 262144:
                manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                if isinstance(manifest, dict):
                    details['manifest'] = manifest
        except (OSError, ValueError, TypeError):
            pass
        try:
            files = []
            for entry in sorted(run_dir.iterdir(), key=lambda item: item.name)[:200]:
                try:
                    stat = entry.stat()
                except OSError:
                    continue
                files.append({'name': entry.name, 'bytes': stat.st_size,
                              'mtime': stat.st_mtime, 'dir': entry.is_dir()})
            details['files'] = files
        except OSError:
            pass
        return details

    def stop(self):
        self.stop_requested.set()
        self.lifecycle = "stopping"
        with self.lock:
            try:
                self.stop_capture.set()
                if self.proc and self.proc.poll() is None:
                    terminate_process(self.proc, lambda: self.qmp('quit'))
                self.cache = {'status': 'stopped', 'state': {}, 'lcd': None, 'evf': None,
                              'native_lcd': None, 'native_evf': None, 'test_input': False,
                              'toplcd': None, 'updated': time.time(), 'frame_version': 0}
                self.lifecycle = "stopped"
                self.start_error = None
                self.fn_held = False
                self.fn_locked = False
                self.held_keys.clear()
                self.held_counts.clear()
                self.pin_low = {'G1': False, 'G13': False}
                self.paused = False
            finally:
                self.stop_requested.clear()
        if self.capture_thread and self.capture_thread is not threading.current_thread():
            self.capture_thread.join(5)

    def _require_running(self):
        if not self.proc or self.proc.poll() is not None:
            raise RuntimeError('QEMU is not running')

    def pause(self):
        with self.lock:
            self._require_running()
            self.qmp('stop')
            self.paused = True
            return {'accepted': True, 'paused': True}

    def resume(self):
        with self.lock:
            self._require_running()
            self.qmp('cont')
            self.paused = False
            return {'accepted': True, 'paused': False}

    def restart(self):
        if self.lifecycle in {'starting', 'stopping'}:
            raise RuntimeError('QEMU session is already changing state')
        self.lifecycle = 'starting'
        self.start_error = None
        threading.Thread(target=self._restart_worker, daemon=True).start()
        return {'accepted': True, 'restarted': True, 'pending': True}

    def frame(self, view='lcd'):
        if view not in {'lcd', 'evf'}:
            raise ValueError('unsupported frame view')
        with self.lock:
            encoded = self.cache.get(view)
        if not encoded:
            raise RuntimeError('no frame available')
        return base64.b64decode(encoded)

    def _card_context(self, target):
        if target not in {'sd', 'microsd'}:
            raise ValueError('target must be sd or microsd')
        if self.proc and self.proc.poll() is None:
            raise RuntimeError('stop the QEMU session before reading or exporting the virtual card')
        if self.run and (self.run / (target + '-working.qcow2')).is_file():
            return self.run / (target + '-working.qcow2')
        path = CONFIG.media_dir / (target + '.raw')
        if not path.is_file():
            raise RuntimeError('virtual card image does not exist yet; start a session once')
        return path

    def card_list(self, target='sd'):
        image = self._card_context(target)
        with self.lock:
            with CONFIG.idle_guard():
                return {'target': target, 'image': str(image),
                        'files': sd_export.list_captures(image, CONFIG.qemu_img)}

    def card_download(self, target, relative):
        image = self._card_context(target)
        with self.lock:
            with CONFIG.idle_guard():
                return sd_export.read_capture(image, relative, CONFIG.qemu_img)

    def card_archive(self, target='sd'):
        image = self._card_context(target)
        with self.lock:
            with CONFIG.idle_guard():
                scratch = tempfile.mkdtemp(prefix='zf-card-export-')
                try:
                    root = Path(scratch) / 'card'
                    root.mkdir()
                    manifest = sd_export.export(image, root, CONFIG.qemu_img)
                    (root / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
                    audit = {'files': [{'path': row['path'], 'size': row['size'], 'sha256': row['sha256'],
                                        'kind': row.get('kind'), 'paired': row.get('paired', False)}
                                       for row in manifest.get('files', [])],
                             'counts': {key: value for key, value in manifest.items() if key.endswith('_count')},
                             'total_bytes': manifest.get('total_bytes', 0)}
                    (root / 'audit.json').write_text(json.dumps(audit, indent=2) + '\n', encoding='utf-8')
                    archive = Path(scratch) / 'zf-card.zip'
                    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
                        for item in sorted(root.rglob('*')):
                            if item.is_file():
                                bundle.write(item, item.relative_to(root).as_posix())
                except Exception:
                    shutil.rmtree(scratch, ignore_errors=True)
                    raise
                return archive, scratch, manifest

    def _slot_armed(self):
        """True once the display has produced its first OSD frame.

        That log line is the body's own progress marker for "the display slot is
        programmed and has been composited once"; the movie pipeline only starts
        after it, and the lever has to land between the two.
        """
        try:
            with self.log_path.open('r', errors='replace') as stream:
                for line in stream:
                    if 'Z63_SCANOUT: first frame' in line:
                        return True
        except OSError:
            pass
        return False

    def _apply_mode_lever(self, deadline):
        """Throw the lever as soon as the display slot is armed.

        Neither host seconds nor a live-view frame count work: both land either
        side of the window depending on host load.  Before the slot is armed the
        movie pipeline never starts; once the live-view plane is streaming the
        body parks the OSD layer (ROIEN +0x2640 stays 0) and the movie i menu
        never appears.  `deadline` is only a safety cap.
        """
        while time.monotonic() < deadline:
            if self.stop_requested.is_set() or not (self.proc and self.proc.poll() is None):
                return
            if self._slot_armed():
                # A few slot composites have to happen first: throwing the
                # lever on the very same log line as "first frame" parks the
                # OSD layer as well (measured: lever at +1 line -> no HUD).
                time.sleep(.5)
                break
            time.sleep(.05)
        with self.lock:
            if self.stop_requested.is_set() or not (self.proc and self.proc.poll() is None):
                return
            try:
                self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-mode-lever',
                                     'value': MODE_LEVER[self.mode]})
            except Exception as exc:
                self.start_error = f'mode lever: {exc!r}'

    def _switch_mode(self, mode):
        """Restart the session so the body boots in `mode` (see MODE_LEVER)."""
        self.mode = mode
        self.lifecycle = 'starting'
        threading.Thread(target=self._restart_worker, daemon=True).start()
        return {'accepted': True, 'kind': 'lever', 'mode': mode,
                'restarted': True, 'pending': True}

    def _restart_worker(self):
        try:
            self.stop()
            self.start()
        except Exception as exc:
            self.start_error = repr(exc)
            self.lifecycle = 'failed'

    def _set_button(self, value):
        self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-button', 'value': value})

    def set_fn(self, phase):
        """Keep Fn active across other pointer actions; lock is a UI-level hold."""
        if not self.proc or self.proc.poll() is not None:
            raise RuntimeError('QEMU is not running')
        with self.lock:
            if phase == 'down':
                self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': True})
                self.fn_held = True
            elif phase == 'up':
                self.fn_locked = False
                self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': False})
                self.fn_held = False
            elif phase == 'lock':
                self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': True})
                self.fn_held = True
                self.fn_locked = True
            elif phase == 'unlock':
                self.fn_locked = False
                self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': False})
                self.fn_held = False
            else:
                raise ValueError('invalid Fn phase')
            with (self.run / 'gui-inputs.jsonl').open('a', encoding='utf-8') as log:
                log.write(json.dumps({'time': time.time(), 'key': 'fn', 'phase': phase}) + '\n')
            return {'accepted': True, 'key': 'fn', 'phase': phase, 'held': self.fn_held, 'locked': self.fn_locked}

    def _log_key_phase(self, key, phase, **extra):
        with (self.run / 'gui-inputs.jsonl').open('a', encoding='utf-8') as log:
            record = {'time': time.time(), 'key': key, 'phase': phase}
            record.update(extra)
            log.write(json.dumps(record) + '\n')

    def _pin_write(self, pin, low):
        self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-pins',
                             'value': f'{pin}={0 if low else 1}'})
        self.pin_low[pin] = low

    def _release_key_locked(self, key, log=True, reason=None):
        if key not in self.held_keys:
            return False
        self.held_keys.discard(key)
        self.held_counts.pop(key, None)
        if key == 'fn':
            if not self.fn_locked:
                self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': False})
                self.fn_held = False
        elif key == 'shutter':
            if self.pin_low['G13']:
                self._pin_write('G13', False)
            if self.pin_low['G1'] and 'half-shutter' not in self.held_keys:
                self._pin_write('G1', False)
        elif key == 'half-shutter':
            if self.pin_low['G1'] and 'shutter' not in self.held_keys:
                self._pin_write('G1', False)
        else:
            prop, _down, up = INPUT_PROPERTIES[key]
            self.qmp('qom-set', {'path': '/machine', 'property': prop, 'value': up})
        if log:
            extra = {'reason': reason} if reason else {}
            self._log_key_phase(key, 'up', **extra)
        return True

    def _key_up_locked(self, key, log=True, reason=None):
        if key not in self.held_keys:
            return False
        count = self.held_counts.get(key, 1)
        if count > 1 and reason is None:
            self.held_counts[key] = count - 1
            if log:
                self._log_key_phase(key, 'up', holders=count - 1)
            return False
        return self._release_key_locked(key, log=log, reason=reason)

    def _key_down_locked(self, key, log=True):
        if key in self.held_keys:
            self.held_counts[key] = self.held_counts.get(key, 1) + 1
            if log:
                self._log_key_phase(key, 'down', holders=self.held_counts[key])
            return False
        if key == 'fn':
            self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': True})
            self.fn_held = True
        elif key == 'half-shutter':
            if not self.pin_low['G1']:
                self._pin_write('G1', True)
        elif key == 'shutter':
            if not self.pin_low['G1']:
                self._pin_write('G1', True)
                time.sleep(.08)
            if not self.pin_low['G13']:
                self._pin_write('G13', True)
        else:
            prop, down, _up = INPUT_PROPERTIES[key]
            for other in list(self.held_keys):
                if other in INPUT_PROPERTIES and INPUT_PROPERTIES[other][0] == prop:
                    self._release_key_locked(other, log=True, reason='replaced_by:' + key)
            self.qmp('qom-set', {'path': '/machine', 'property': prop, 'value': down})
        self.held_keys.add(key)
        self.held_counts[key] = 1
        if log:
            self._log_key_phase(key, 'down')
        return True

    def _release_all_locked(self):
        order = sorted(self.held_keys, key=lambda k: (k != 'shutter', k != 'half-shutter', k))
        for key in order:
            self._release_key_locked(key)

    def set_key_phase(self, key, phase):
        if key not in INPUT_KEYS:
            raise ValueError('unsupported key')
        if phase not in {'down', 'up'}:
            raise ValueError('input phase must be down or up')
        if not self.proc or self.proc.poll() is not None:
            raise RuntimeError('QEMU is not running')
        with self.lock:
            if phase == 'down':
                self._key_down_locked(key)
            else:
                self._key_up_locked(key)
            return {'accepted': 1, 'key': key, 'phase': phase, 'held': sorted(self.held_keys)}

    def hmp(self, command, cpu=0):
        command = validate_hmp(command, cpu)
        self._require_running()
        output = self.qmp('human-monitor-command',
                          {'cpu-index': cpu, 'command-line': command})
        if not isinstance(output, str):
            raise RuntimeError('unexpected HMP reply')
        if self.run:
            with (self.run / 'gui-inputs.jsonl').open('a', encoding='utf-8') as log:
                log.write(json.dumps({'time': time.time(), 'kind': 'hmp',
                                      'command': command, 'cpu': cpu}) + '\n')
        return {'accepted': True, 'command': command, 'cpu': cpu, 'output': output}

    Z9LAB_PROPERTIES = ('primary-d980-single-frame-state', 'engine15e2-jpeg-state',
                        'engine152c-request-state', 'primary-d980-state')

    def _read_z9lab(self):
        """Read-only capture counters exposed by the /machine/z9lab child."""
        result = {}
        try:
            names = {item['name'] for item in (self.qmp('qom-list', {'path': '/machine/z9lab'}) or [])}
        except Exception as exc:
            return {'error': str(exc)[:200]}
        for prop in self.Z9LAB_PROPERTIES:
            if prop not in names:
                continue
            try:
                value = self.qmp('qom-get', {'path': '/machine/z9lab', 'property': prop})
            except Exception as exc:
                result[prop] = {'error': str(exc)[:200]}
                continue
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            result[prop] = value
        return result

    def _read_state(self):
        names = {x['name'] for x in (self.qmp('qom-list', {'path': '/machine'}) or [])}
        result = {}
        for prop in ('zf-panel-state', 'zf-toplcd-state', 'mcu-navigation', 'mcu-button', 'mcu-fn', 'mcu-menu',
                     'mcu-mode-adc', 'mcu-mode-lever', 'mcu-rotary', 'eye-near', 'touch',
                     'zf-eye-state', 'zf-aperture-display', 'zf-access-led-state',
                     'zf-charge-lamp-state', 'zf-charge-led-state', 'zf-lens-state', 'zf-retro-dial-profile',
                     'zf-sd-capability', 'zf-microsd-capability'):
            if prop in names:
                try: result[prop] = self.qmp('qom-get', {'path': '/machine', 'property': prop})
                except Exception as exc: result[prop] = {'error': repr(exc)}
        if isinstance(result.get('zf-retro-dial-profile'), str):
            try: result['zf-retro-dial-profile-parsed'] = json.loads(result['zf-retro-dial-profile'])
            except (TypeError, ValueError): pass
        result['retro-dial-codes'] = self._retro_codes()
        result['z9lab'] = self._read_z9lab()
        if 'mcu-dial' in names:
            result['mcu-dial'] = '可用（写入式输入）'
        result['status'] = self.qmp('query-status')
        panel_value = result.get('zf-panel-state', '{}')
        panel = json.loads(panel_value) if isinstance(panel_value, str) else (panel_value or {})
        result['lcd_summary'] = panel.get('lcd', {})
        result['evf_summary'] = panel.get('evf', {})
        top_value = result.get('zf-toplcd-state')
        if isinstance(top_value, str):
            try:
                result['zf-toplcd-state-parsed'] = json.loads(top_value)
            except (TypeError, ValueError):
                result['zf-toplcd-state-parsed'] = {'text': top_value}
        elif isinstance(top_value, dict):
            result['zf-toplcd-state-parsed'] = top_value
        top = result.get('zf-toplcd-state-parsed')
        if isinstance(top, dict):
            text = top.get('text')
            if isinstance(text, str) and text.strip() and text.strip() != '--':
                result['zf-toplcd-text'] = text.strip()
            else:
                digits = top.get('digits')
                if isinstance(digits, (list, tuple)) and len(digits) >= 2:
                    glyphs = {0x3f: '0', 0x06: '1', 0x5b: '2', 0x4f: '3', 0x66: '4',
                              0x6d: '5', 0x7d: '6', 0x07: '7', 0x7f: '8', 0x6f: '9'}
                    left = glyphs.get(int(digits[0]))
                    right = glyphs.get(int(digits[1]))
                    if left is not None and right is not None:
                        result['zf-toplcd-text'] = left + ('.' if top.get('decimal') else '') + right
        return result, names

    def control(self, body):
        if body.get('kind') == 'lens':
            settings = lens.validate(body)
            with self.lock:
                if self.proc and self.proc.poll() is None:
                    value = lens.qom_value(settings)
                    self.qmp('qom-set', {'path': '/machine', 'property': 'zf-lens-settings', 'value': value})
                    actual = self.qmp('qom-get', {'path': '/machine', 'property': 'zf-lens-settings'})
                    if actual != value:
                        raise RuntimeError('镜头输入读回不一致')
                self.lens_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.lens_path.with_suffix('.tmp')
                temporary.write_text(json.dumps(settings) + '\n')
                temporary.replace(self.lens_path)
                self.lens_settings = settings
                self.last_state_read = 0
                return {'accepted': True, 'kind': 'lens', 'settings': settings}
        if not self.proc or self.proc.poll() is not None:
            raise RuntimeError('QEMU is not running')
        kind = body.get('kind')
        if kind == 'lever':
            wanted = body.get('value')
            if wanted not in MODE_LEVER:
                raise ValueError('unsupported mode lever')
            if wanted != self.mode:
                return self._switch_mode(wanted)
            if not self.proc or self.proc.poll() is not None:
                return {'accepted': True, 'kind': 'lever', 'mode': wanted, 'pending': True}
        with self.lock:
            if kind == 'fn':
                phase = body.get('phase')
                if phase not in {'down', 'up', 'lock', 'unlock'}:
                    raise ValueError('unsupported Fn phase')
                return self.set_fn(phase)
            if kind == 'eye':
                prop, value = 'eye-near', bool(body.get('value'))
            elif kind == 'mode':
                prop, value = 'mcu-mode-adc', {'M': '0', 'A': '950', 'S': '1837', 'P': '2739', 'AUTO': '3600'}.get(str(body.get('value')).upper())
                if value is None: raise ValueError('unsupported exposure mode')
            elif kind == 'lever':
                prop, value = 'mcu-mode-lever', {'photo': 'idle', 'video': 'pos1', 'monochrome': 'pos2'}.get(body.get('value'))
                if value is None: raise ValueError('unsupported mode lever')
            elif kind == 'dial':
                axis = body.get('axis')
                delta = int(body.get('delta', 0))
                if axis not in {'main', 'sub'} or not 1 <= abs(delta) <= 127: raise ValueError('invalid dial detent')
                prop, value = 'mcu-dial', f'dial-{axis}={delta:+d}'
            elif kind == 'retro':
                row = int(body.get('row'))
                if row not in {0, 2, 5}: raise ValueError('invalid rotary row')
                info = None
                if body.get('position') is not None:
                    info = retro.describe(row, body.get('position'))
                    if info['mask'] is None: raise ValueError(info['warning'])
                    value = f'row{row}={info["mask"]}'
                else:
                    mask = body.get('mask')
                    if mask == 'open': value = f'row{row}=open'
                    else:
                        mask = int(mask)
                        if mask < 0 or mask > (127 if row == 2 else 63): raise ValueError('invalid rotary mask')
                        value = f'row{row}={mask}'
                prop = 'mcu-rotary'
            elif kind == 'touch':
                value = body.get('value', '')
                if not isinstance(value, str): raise ValueError('touch value must be a string')
                value = value.strip()
                if value.lower() == 'up': value = ''
                if value:
                    points = value.split('+')
                    if len(points) not in (1, 2): raise ValueError('touch takes x:y or x:y+x:y')
                    for point in points:
                        pair = point.split(':')
                        if len(pair) != 2: raise ValueError('touch point must be x:y')
                        try: x, y = int(pair[0]), int(pair[1])
                        except ValueError: raise ValueError('touch coordinates must be integers')
                        if not (0 <= x <= 1024 and 0 <= y <= 682): raise ValueError('touch outside 1024x682 panel')
                prop = 'touch'
            else:
                raise ValueError('unsupported control')
            if prop not in self.properties:
                self.properties = {x['name'] for x in (self.qmp('qom-list', {'path': '/machine'}) or [])}
            if prop not in self.properties: raise RuntimeError(f'model does not provide {prop}')
            self.qmp('qom-set', {'path': '/machine', 'property': prop, 'value': value})
            if kind in {'mode', 'eye', 'lever'}:
                actual = self.qmp('qom-get', {'path': '/machine', 'property': prop})
                matches = (bool(actual) == bool(value)) if kind == 'eye' else (str(actual) == str(value))
                if not matches:
                    raise RuntimeError(f'exposure mode write did not stick: requested {value}, read {actual}')
            elif kind == 'touch':
                actual = self.qmp('qom-get', {'path': '/machine', 'property': prop})
                if str(actual) != value:
                    raise RuntimeError(f'touch write did not stick: requested {value!r}, read {actual!r}')
            with (self.run / 'gui-inputs.jsonl').open('a', encoding='utf-8') as log:
                log.write(json.dumps({'time': time.time(), 'kind': kind, 'property': prop, 'value': value}) + '\n')
            response = {'accepted': True, 'kind': kind, 'property': prop, 'value': value}
            if kind in {'mode', 'eye', 'lever', 'touch'}: response['readback'] = actual
            if kind == 'retro':
                response['readback'] = self.qmp('qom-get', {'path': '/machine', 'property': 'mcu-rotary'})
                response['codes'] = self._retro_codes()
                if info is not None:
                    response['position'] = info
            return response

    def _retro_codes(self):
        """Read the three position codes the EX put into the 124 B report.

        The codes are what the original firmware derived from the contact mask
        at offsets 0x59 row0, 0x5a row2, 0x5b row5.
        """
        try:
            reply = self.qmp('human-monitor-command',
                             {'cpu-index': 4, 'command-line': 'x /3bx 0x20011379'})
        except Exception as exc:
            return {'error': repr(exc)}
        if not isinstance(reply, str):
            return {'error': 'unexpected monitor reply'}
        values = []
        for word in reply.replace(chr(13), ' ').replace(chr(10), ' ').split():
            if word.startswith('0x'):
                try:
                    values.append(int(word, 16))
                except ValueError:
                    pass
        if len(values) < 3:
            return {'error': 'short monitor reply', 'reply': reply}
        return {'row0': values[0], 'row2': values[1], 'row5': values[2]}

    def _capture_loop(self):
        # 0 disables capture entirely (see ZF_GUI_CAPTURE_INTERVAL).  Live files
        # (scanout-live=, WebUI only) run at their own faster cadence; the QMP
        # snapshot fallback keeps the original 0.333 s period.
        interval = float(os.environ.get('ZF_GUI_CAPTURE_INTERVAL', '0.333'))
        live_interval = float(os.environ.get('ZF_GUI_LIVE_CAPTURE_INTERVAL', '0.1'))
        live_sig = {}
        while not self.stop_capture.is_set() and self.proc and self.proc.poll() is None:
            began = time.monotonic()
            loop_interval = interval
            try:
                with self.lock:
                    now = time.monotonic()
                    if now - self.last_state_read >= 1.0 or not self.cache.get('state'):
                        state, names = self._read_state()
                        self.last_state_read = now
                    else:
                        state = self.cache.get('state', {})
                        names = self.properties
                    lcd = evf = b''
                    live_notes = {}
                    live_used = {'lcd': False, 'evf': False}
                    if interval > 0 and self.run:
                        for view in ('lcd', 'evf'):
                            path = self.run / ('live.' + view)
                            if not path.is_file():
                                continue
                            try:
                                with path.open('rb') as stream:
                                    header = stream.read(LIVE_HEADER)
                            except OSError:
                                continue
                            meta = _parse_live_header(header)
                            if meta is None:
                                continue
                            live_used[view] = True
                            signature = (meta['seq'], meta['width'], meta['height'], meta['note'])
                            if meta['seq'] & 1:
                                # A writer is mid-update: keep the previous frame.
                                png = live_sig.get(view + '_png', b'')
                                live_notes[view] = live_sig.get(view + '_note', '')
                            elif live_sig.get(view) == signature:
                                png = live_sig.get(view + '_png', b'')
                                live_notes[view] = meta['note']
                            else:
                                png, full = live_read(path)
                                if full.get('unstable') or full.get('error'):
                                    png = live_sig.get(view + '_png', b'')
                                    live_notes[view] = live_sig.get(view + '_note', '')
                                else:
                                    live_sig[view] = signature
                                    live_sig[view + '_png'] = png
                                    live_sig[view + '_note'] = meta['note']
                                    live_notes[view] = meta['note']
                            if view == 'lcd':
                                lcd = png
                            else:
                                evf = png
                    if interval > 0 and 'zf-panel-snapshot' in names and not all(live_used.values()):
                        prefix = self.run / 'gui-frame'
                        lcd_path = prefix.with_name(prefix.name + '.lcd.ppm')
                        evf_path = prefix.with_name(prefix.name + '.evf.ppm')
                        for path in (lcd_path, evf_path, prefix.with_name(prefix.name + '.json')):
                            try: path.unlink()
                            except FileNotFoundError: pass
                        self.qmp('qom-set', {'path': '/machine', 'property': 'zf-panel-snapshot', 'value': str(prefix)})
                        if not live_used['lcd']:
                            lcd = ppm_png(lcd_path) if lcd_path.exists() else b''
                        if not live_used['evf']:
                            evf = ppm_png(evf_path) if evf_path.exists() else b''
                    if interval > 0 and not live_used['lcd'] and not lcd:
                        ppm = self.run / 'gui-screen.ppm'
                        self.qmp('screendump', {'filename': str(ppm)})
                        lcd = ppm_png(ppm) if ppm.exists() else b''
                    fresh_lcd, fresh_evf = b64(lcd), b64(evf)
                    with self.lock:
                        changed = (fresh_lcd != self.cache.get('lcd') or
                                   fresh_evf != self.cache.get('evf'))
                        version = int(self.cache.get('frame_version', 0)) + (1 if changed else 0)
                        self.cache = {'status': state.get('status', {}), 'state': state,
                                      'lcd': fresh_lcd, 'evf': fresh_evf,
                                      'native_lcd': fresh_lcd, 'native_evf': fresh_evf,
                                      'live_notes': live_notes,
                                      'test_input': False,
                                      'toplcd': state.get('zf-toplcd-text') or state.get('zf-toplcd-state'),
                                      'updated': time.time(), 'frame_version': version}
                    if interval > 0 and all(live_used.values()):
                        if live_interval > 0:
                            loop_interval = min(interval, live_interval)
            except Exception as exc:
                with self.lock:
                    self.cache = {'status': 'capture-error', 'error': repr(exc), 'updated': time.time(),
                                  'frame_version': int(self.cache.get('frame_version', 0))}
            time.sleep(max(0, loop_interval - (time.monotonic() - began)) if loop_interval > 0 else 1.0)

    def press(self, key, repeat=1, interval=.26, phase=None, seconds=None):
        if key not in INPUT_KEYS: raise ValueError('unsupported key')
        if phase is not None:
            if seconds is not None:
                raise ValueError('phase and seconds cannot be combined')
            if int(repeat) != 1:
                raise ValueError('phase does not combine with repeat')
            return self.set_key_phase(key, phase)
        if seconds is not None:
            message = f'seconds must be a number above 0 and at most {MAX_HOLD_SECONDS}'
            if isinstance(seconds, bool):
                raise ValueError(message)
            try:
                hold = float(seconds)
            except (TypeError, ValueError):
                raise ValueError(message) from None
            if not (0 < hold <= MAX_HOLD_SECONDS):
                raise ValueError(message)
            if int(repeat) != 1:
                raise ValueError('seconds does not combine with repeat')
            self.set_key_phase(key, 'down')
            try:
                time.sleep(hold)
            finally:
                self.set_key_phase(key, 'up')
            return {'accepted': 1, 'key': key, 'seconds': hold}
        if not self.proc or self.proc.poll() is not None: raise RuntimeError('QEMU is not running')
        with self.lock:
            if getattr(self, 'held_keys', None):
                self._release_all_locked()
            for index in range(max(1, min(int(repeat), 200))):
                if key == 'fn':
                    # Legacy /api/input callers still get a momentary Fn,
                    # but never through the ordinary mcu-button property.
                    self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': True})
                    time.sleep(.07)
                    self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-fn', 'value': False})
                    with (self.run / 'gui-inputs.jsonl').open('a', encoding='utf-8') as log:
                        log.write(json.dumps({'time': time.time(), 'key': key, 'repeat_index': index + 1}) + '\n')
                    if index + 1 < repeat: time.sleep(max(.03, min(float(interval), 2)))
                    continue
                if key in {'half-shutter', 'shutter'}:
                    self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G1=0'})
                    if key == 'shutter':
                        time.sleep(.08); self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G13=0'})
                    time.sleep(.08)
                    self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G13=1' if key == 'shutter' else 'G1=1'})
                    if key == 'shutter': self.qmp('qom-set', {'path': '/machine', 'property': 'mcu-pins', 'value': 'G1=1'})
                else:
                    prop = 'mcu-menu' if key == 'menu' else ('mcu-navigation' if key in {'up', 'down', 'left', 'right'} else 'mcu-button')
                    self.qmp('qom-set', {'path': '/machine', 'property': prop, 'value': True if key == 'menu' else key})
                    time.sleep(.07)
                    self.qmp('qom-set', {'path': '/machine', 'property': prop, 'value': False if key == 'menu' else 'none'})
                with (self.run / 'gui-inputs.jsonl').open('a', encoding='utf-8') as log:
                    log.write(json.dumps({'time': time.time(), 'key': key, 'repeat_index': index + 1}) + '\n')
                if index + 1 < repeat: time.sleep(max(.03, min(float(interval), 2)))
            if key in PIN_KEYS and hasattr(self, 'pin_low'):
                self.pin_low['G1'] = False
                self.pin_low['G13'] = False
        return {'accepted': repeat, 'key': key}

def b64(data): return base64.b64encode(data).decode() if data else None


def tail(path, size):
    with path.open('rb') as source:
        source.seek(0, 2)
        source.seek(max(0, source.tell() - size))
        return source.read(size).decode('utf-8', errors='replace')

def png_chunk(kind, payload):
    return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)

def ppm_png(path):
    data = path.read_bytes(); pos = 2; vals = []
    while len(vals) < 3:
        while data[pos] in b' \r\n\t': pos += 1
        end = pos
        while data[end] not in b' \r\n\t': end += 1
        vals.append(int(data[pos:end])); pos = end
    width, height, _ = vals; raw = data[pos + 1:pos + 1 + width * height * 3]
    scan = b''.join(b'\0' + raw[y * width * 3:(y + 1) * width * 3] for y in range(height))
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + png_chunk(b'IHDR', ihdr) + png_chunk(b'IDAT', zlib.compress(scan, 1)) + png_chunk(b'IEND', b'')

def blank_png(width, height):
    raw = (b'\0' + b'\0' * (width * 3)) * height
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + png_chunk(b'IHDR', ihdr) +
            png_chunk(b'IDAT', zlib.compress(raw, 6)) + png_chunk(b'IEND', b''))

LIVE_MAGIC = b'Z63LIVE1'
LIVE_HEADER = 4096
LIVE_READ_RETRIES = 4

def _parse_live_header(header):
    if len(header) < 256 or header[:8] != LIVE_MAGIC:
        return None
    _hb, capacity, seq, width, height, frames, host_ns, note = struct.unpack_from(
        '<IIQIIQq200s', header, 8)
    return {'seq': seq, 'width': width, 'height': height, 'frames': frames,
            'host_ns': host_ns, 'capacity': capacity,
            'note': note.split(b'\0', 1)[0].decode('utf-8', 'replace')}

def live_read(path):
    """Decode one stable Z63LIVE1 frame to RGB PNG; returns (png, meta).

    Follows the file's seqlock (odd seq while a write is in progress; seq must
    be unchanged after the pixels were read).  A torn read is retried; if all
    retries fail, meta['unstable'] is set so the caller keeps its previous
    frame (or falls back to the QMP snapshot).  An empty png with a note means
    the model reported that the output is inactive or refused.
    """
    last_error = None
    for _ in range(LIVE_READ_RETRIES):
        try:
            with path.open('rb') as stream:
                header = stream.read(LIVE_HEADER)
                meta = _parse_live_header(header)
                if meta is None:
                    return b'', {'error': 'not a Z63LIVE1 file'}
                seq = meta['seq']
                if seq & 1:
                    continue
                width, height = meta['width'], meta['height']
                if meta['note']:
                    if 0 < width <= 4096 and 0 < height <= 4096:
                        return blank_png(width, height), meta
                    return b'', meta
                if width <= 0 or height <= 0 or width > 4096 or height > 4096:
                    return b'', meta
                size = width * height * 4
                if size > meta['capacity'] or size > 64 * 1024 * 1024:
                    meta['error'] = 'frame exceeds capacity'
                    return b'', meta
                pixels = stream.read(size)
                if len(pixels) != size:
                    continue
                stream.seek(0)
                header2 = stream.read(LIVE_HEADER)
            meta2 = _parse_live_header(header2)
            if meta2 is None or meta2['seq'] != seq or (meta2['seq'] & 1):
                continue
        except OSError as exc:
            return b'', {'error': repr(exc)}
        # Z63LIVE1 rows hold little-endian u32 0x00RRGGBB: bytes B,G,R,0.
        rgb = bytearray(width * height * 3)
        rgb[0::3] = pixels[2::4]
        rgb[1::3] = pixels[1::4]
        rgb[2::3] = pixels[0::4]
        scan = b''.join(b'\0' + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))
        ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
        png = (b'\x89PNG\r\n\x1a\n' + png_chunk(b'IHDR', ihdr) +
               png_chunk(b'IDAT', zlib.compress(scan, 1)) + png_chunk(b'IEND', b''))
        return png, meta
    return b'', {'unstable': True, 'error': last_error}

S = None
HTML = ''
class Handler(BaseHTTPRequestHandler):
    timeout = 15  # close idle or slow loopback connections

    def out(self, obj, code=200):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_error(self, code, message=None, explain=None):
        try:
            self.out({'error': message or ('HTTP %d' % code)}, code)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def multipart(self):
        content_type = self.headers.get('Content-Type', '')
        if not content_type.lower().startswith('multipart/form-data'):
            raise ValueError('上传请求需要 multipart/form-data')
        length = int(self.headers.get('Content-Length', '0'))
        if length <= 0 or length > 300 * 1024 * 1024:
            raise ValueError('上传请求大小不合法')
        body = self.read_body(length)
        message = BytesParser(policy=policy.default).parsebytes(
            b'Content-Type: ' + content_type.encode() + b'\r\n\r\n' + body)
        fields = {part.get_param('name', header='content-disposition'): part
                  for part in message.iter_parts() if part.get_content_disposition() == 'form-data'}
        file_part = fields.get('file')
        if file_part is None or not file_part.get_filename():
            raise ValueError('请选择要复制的文件')
        target_part = fields.get('target')
        target = target_part.get_content().strip() if target_part else 'sd'
        return target, file_part.get_filename(), file_part.get_payload(decode=True) or b''

    def json_body(self):
        header = self.headers.get('Content-Length')
        try:
            length = int(header or '0')
        except ValueError:
            raise ValueError('Content-Length 不合法') from None
        if length < 0:
            raise ValueError('Content-Length 不合法')
        if length > JSON_LIMIT:
            raise ValueError('JSON 请求体超过 64 KiB 上限')
        if length == 0:
            return {}
        raw = self.read_body(length)
        content_type = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        if content_type != 'application/json':
            raise ValueError('JSON 端点需要 Content-Type: application/json')
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise ValueError('JSON 请求体无法解析') from None
        if not isinstance(body, dict):
            raise ValueError('JSON 请求体必须是对象')
        return body

    def read_body(self, length):
        data = self.rfile.read(length)
        self._body_remaining = max(0, getattr(self, '_body_remaining', 0) - len(data))
        return data

    def drain_body(self):
        """Briefly discard unread request bytes so an early error reply is not lost to a TCP reset."""
        remaining = getattr(self, '_body_remaining', 0)
        if remaining <= 0:
            return
        limit = min(remaining, BODY_DRAIN_LIMIT)
        deadline = time.monotonic() + BODY_DRAIN_SECONDS
        original = self.connection.gettimeout()
        try:
            self.connection.settimeout(0.2)
            while limit > 0 and time.monotonic() < deadline:
                try:
                    chunk = self.rfile.read1(min(limit, 65536))
                except OSError:
                    break
                if not chunk:
                    break
                limit -= len(chunk)
                remaining -= len(chunk)
        finally:
            try:
                self.connection.settimeout(original)
            except OSError:
                pass
        self._body_remaining = max(0, remaining)
        if self._body_remaining:
            self.close_connection = True

    def local_port(self):
        try:
            return int(self.server.server_address[1])
        except (AttributeError, IndexError, TypeError, ValueError):
            return None

    def check_host(self):
        hosts = self.headers.get_all('Host') or []
        if len(hosts) != 1:
            return None
        host = hosts[0].strip()
        try:
            parsed = urlparse('http://' + host)
            port = parsed.port
        except ValueError:
            return None
        port = 80 if port is None else port
        bound = self.local_port()
        if (parsed.hostname not in ('127.0.0.1', 'localhost') or parsed.username
                or parsed.password or parsed.path not in ('', '/') or parsed.query):
            return None
        if bound is not None and port != bound:
            return None
        return host

    def check_origin(self, host):
        origins = self.headers.get_all('Origin') or []
        if not origins:
            return True
        return len(origins) == 1 and origins[0].strip().lower() == ('http://' + host).lower()

    def check_request(self):
        host = self.check_host()
        if host is None:
            self.out({'error': 'Host 不被允许'}, 403)
            return False
        if not self.check_origin(host):
            self.out({'error': 'Origin 不被允许'}, 403)
            return False
        return True

    def check_token(self):
        supplied = self.headers.get('X-Zf-Token', '')
        return bool(SESSION_TOKEN) and secrets.compare_digest(supplied, SESSION_TOKEN)

    def _send_bytes(self, content_type, data, filename=None):
        self.send_response(200)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        if filename:
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename))
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, content_type, path, filename=None):
        self.send_response(200)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(path.stat().st_size))
        if filename:
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename))
        self.end_headers()
        with path.open('rb') as stream:
            shutil.copyfileobj(stream, self.wfile)

    def do_GET(self):
        try:
            if not self.check_request():
                return
            self._do_get()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception as exc:
            self._fail(exc)

    def _do_get(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == '/':
            raw = (ROOT / 'gui.html').read_text(encoding='utf-8')
            raw = raw.replace('__RETRO_LABELS__', json.dumps(retro.LABELS, ensure_ascii=False))
            raw = raw.replace('__LENS_APERTURES__', json.dumps(lens.APERTURES))
            raw = raw.replace('__ZF_TOKEN__', SESSION_TOKEN)
            raw = raw.encode('utf-8')
            self.send_response(200)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == '/api/state':
            self.out(S.snapshot())
            return
        if path == '/api/run':
            self.out(S.run_details())
            return
        if path == '/api/log':
            if 'source' in query or 'offset' in query or query.get('format') == ['json']:
                source = (query.get('source') or ['qemu'])[0]
                try:
                    offset = int((query.get('offset') or ['-1'])[0], 0)
                    limit = int((query.get('limit') or ['32768'])[0], 0)
                except ValueError as exc:
                    raise ValueError('日志 offset/limit 必须为整数') from exc
                self.out(S.log_chunk(source, offset, limit))
                return
            raw = S.logs().encode()
            self.send_response(200)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            if (query.get('download') or ['0'])[0].lower() in ('1', 'true', 'yes'):
                filename = 'zf-log-' + time.strftime('%Y%m%d-%H%M%S') + '.txt'
                self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename))
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == '/api/frame':
            view = (query.get('view') or ['lcd'])[0]
            data = S.frame(view)
            download = (query.get('download') or ['0'])[0].lower() in ('1', 'true', 'yes')
            filename = ('zf-' + view + '-' + time.strftime('%Y%m%d-%H%M%S') + '.png') if download else None
            self._send_bytes('image/png', data, filename)
            return
        if path == '/api/sd/list':
            self.out(S.card_list((query.get('target') or ['sd'])[0]))
            return
        if path == '/api/sd/export':
            scratch = None
            try:
                target = (query.get('target') or ['sd'])[0]
                archive, scratch, _manifest = S.card_archive(target)
                self._send_file('application/zip', archive,
                                'zf-' + target + '-' + time.strftime('%Y%m%d-%H%M%S') + '.zip')
            finally:
                if scratch:
                    shutil.rmtree(scratch, ignore_errors=True)
            return
        if path.startswith('/api/sd/file/'):
            target = (query.get('target') or ['sd'])[0]
            relative = unquote(path[len('/api/sd/file/'):])
            name, data = S.card_download(target, relative)
            extension = name.lower().rsplit('.', 1)[-1] if '.' in name else ''
            content_type = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'mov': 'video/quicktime',
                            'mp4': 'video/mp4', 'hif': 'image/heif', 'heic': 'image/heif'}.get(
                                extension, 'application/octet-stream')
            inline = (query.get('inline') or ['0'])[0].lower() in ('1', 'true', 'yes')
            self._send_bytes(content_type, data, None if inline else name)
            return
        self.send_error(404)

    def do_POST(self):
        try:
            header = self.headers.get('Content-Length')
            try:
                self._body_remaining = max(0, int(header or '0'))
            except ValueError:
                self._body_remaining = 0
            if not self.check_request():
                return
            if not self.check_token():
                self.out({'error': '会话已更换，请刷新页面'}, 403)
                return
            self._do_post()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception as exc:
            self._fail(exc)
        finally:
            self.drain_body()

    def _do_post(self):
        path = urlparse(self.path).path
        if path == '/api/sd-upload':
            target, filename, payload = self.multipart()
            self.out(S.upload(target, filename, payload))
            return
        if path == '/api/test-input-reset':
            self.out(S.reset_test_input())
            return
        if path == '/api/test-input-upload':
            _target, filename, payload = self.multipart()
            self.out(S.upload_test_input(filename, payload))
            return
        if path == '/api/vm/pause':
            self.out(S.pause())
            return
        if path == '/api/vm/resume':
            self.out(S.resume())
            return
        if path == '/api/vm/restart':
            self.out(S.restart())
            return
        body = self.json_body()
        if path == '/api/start':
            try:
                result = S.start()
            except Exception as exc:
                S.start_error = repr(exc)
                S.lifecycle = 'failed'
                raise
            self.out(result)
            return
        if path == '/api/stop':
            S.stop()
            self.out({'status': 'stopped'})
            return
        if path == '/api/input':
            kwargs = {}
            if 'phase' in body:
                kwargs['phase'] = body.get('phase')
            if 'seconds' in body:
                kwargs['seconds'] = body.get('seconds')
            self.out(S.press(body.get('key'), body.get('repeat', 1), body.get('interval', .26), **kwargs))
            return
        if path == '/api/control':
            self.out(S.control(body))
            return
        if path == '/api/hmp':
            if not isinstance(body, dict):
                raise ValueError('JSON body must be an object')
            self.out(S.hmp(body.get('command'), body.get('cpu', 0)))
            return
        self.send_error(404)

    def _fail(self, exc):
        if isinstance(exc, (ValueError, KeyError)):
            code = 400
        elif isinstance(exc, FileNotFoundError):
            code = 404
        elif isinstance(exc, RuntimeError):
            code = 409
        elif isinstance(exc, (OSError, TimeoutError, ConnectionError)):
            code = 503
        else:
            code = 500
        try:
            self.out({'error': str(exc)[:300] or exc.__class__.__name__}, code)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def log_message(self, *_): pass


class DemoSession:
    """Offline stand-in for 'web --dry-run': no firmware, QEMU or real card files.

    The card endpoints expose one clearly synthetic JPEG capture so the DCIM
    listing, inline preview and ZIP export can be tried without a card image.
    """
    KEYS = INPUT_KEYS
    CAPTURE_PATH = 'DCIM/DSC_0001.JPG'
    MODE_LEVERS = {'photo': 'idle', 'video': 'pos1', 'monochrome': 'pos2'}
    EXPOSURE_MODES = {'M': '0', 'A': '950', 'S': '1837', 'P': '2739', 'AUTO': '3600'}

    def __init__(self):
        self.paused = False
        self.mode = 'photo'
        self.exposure_mode = '0'
        self.eye_near = False
        self.fn_held = False
        self.fn_locked = False
        self.held_keys = set()
        self.held_counts = {}
        self.lens_settings = dict(lens.DEFAULT)
        self.frame_png = make_test_chart_png(1024, 682)
        self.frame_version = 1
        self.capture_jpeg = make_test_chart_jpeg(1024, 682)
        self.capture_sha256 = hashlib.sha256(self.capture_jpeg).hexdigest()

    def snapshot(self):
        status = {'running': not self.paused, 'status': 'paused' if self.paused else 'running'}
        return {'run': None, 'status': status, 'demo': True, 'paused': self.paused,
                'session': SESSION_ID, 'frame_version': self.frame_version,
                'mode': self.mode, 'stale': False, 'updated': time.time(),
                'state': {'mcu-mode-lever': self.MODE_LEVERS[self.mode],
                          'mcu-mode-adc': self.exposure_mode,
                          'eye-near': self.eye_near, 'mcu-fn': self.fn_held},
                'lcd': b64(self.frame_png), 'evf': b64(self.frame_png),
                'native_lcd': None, 'native_evf': None, 'toplcd': None,
                'test_input': False, 'lens_settings': dict(self.lens_settings)}

    def logs(self):
        return ('web --dry-run：离线演示会话，未连接 QEMU，也没有读取任何固件或真实卡片文件；'
                'DCIM 列表与导出中只有一张合成 JPEG。')

    def log_chunk(self, source, offset, limit):
        if source not in ('qemu', 'inputs', 'serial'):
            raise ValueError('日志源必须是 qemu、inputs 或 serial')
        if offset < -1 or limit < 1 or limit > 262144:
            raise ValueError('日志偏移/长度无效')
        text = {'qemu': self.logs(),
                'inputs': '{"time":0,"demo":true,"input":"none"}\n',
                'serial': ''}[source].encode('utf-8')
        size = len(text)
        reset = False
        if offset == -1:
            start = max(0, size - limit)
            reset = True
        elif offset > size:
            start = 0
            reset = True
        else:
            start = offset
        if 0 < start < size:
            skip = 0
            while start + skip < size and skip < 4 and (text[start + skip] & 0xC0) == 0x80:
                skip += 1
            start += skip
        raw = text[start:start + limit]
        while raw:
            try:
                decoded = raw.decode('utf-8')
                break
            except UnicodeDecodeError as exc:
                if exc.reason == 'unexpected end of data' and start + len(raw) < size:
                    lead = raw[exc.start]
                    expected = (2 if lead & 0xE0 == 0xC0 else
                                3 if lead & 0xF0 == 0xE0 else
                                4 if lead & 0xF8 == 0xF0 else 1)
                    need = expected - (len(raw) - exc.start)
                    if need > 0:
                        more = text[start + len(raw):start + len(raw) + min(need, size - (start + len(raw)))]
                        if more:
                            raw += more
                            continue
                decoded = raw.decode('utf-8', errors='replace')
                break
        else:
            decoded = ''
        return {'source': source, 'offset': start, 'next': start + len(raw),
                'size': size, 'reset': reset, 'exists': True,
                'data': decoded, 'eof': start + len(raw) >= size}


    def run_details(self):
        return {'demo': True, 'run': None, 'running': not self.paused,
                'pid': None, 'manifest': None, 'files': [],
                'note': '离线演示会话：未启动 QEMU，无 run 目录'}

    def frame(self, view='lcd'):
        if view not in {'lcd', 'evf'}:
            raise ValueError('unsupported frame view')
        return self.frame_png

    def card_list(self, target='sd'):
        if target not in {'sd', 'microsd'}:
            raise ValueError('target must be sd or microsd')
        return {'target': target, 'image': '(dry-run)', 'synthetic': True,
                'files': [{'path': self.CAPTURE_PATH, 'size': len(self.capture_jpeg),
                           'kind': 'jpg', 'paired': False}]}

    def card_download(self, target, relative):
        if target not in {'sd', 'microsd'}:
            raise ValueError('target must be sd or microsd')
        checked = sd_export.check_relative(relative)
        if checked.casefold() != self.CAPTURE_PATH.casefold():
            raise ValueError('dry-run 没有真实卡片文件')
        return self.CAPTURE_PATH.rsplit('/', 1)[-1], self.capture_jpeg

    def card_archive(self, target='sd'):
        if target not in {'sd', 'microsd'}:
            raise ValueError('target must be sd or microsd')
        scratch = tempfile.mkdtemp(prefix='zf-card-dryrun-')
        root = Path(scratch) / 'card'
        root.mkdir()
        row = {'path': self.CAPTURE_PATH, 'size': len(self.capture_jpeg),
               'sha256': self.capture_sha256, 'kind': 'jpg', 'paired': False}
        counts = {'jpg_count': 1, 'nef_count': 0, 'mov_count': 0, 'mp4_count': 0,
                  'hif_count': 0, 'other_count': 0, 'paired_count': 0}
        manifest = {'files': [row], **counts, 'total_bytes': len(self.capture_jpeg),
                    'dry_run': True, 'synthetic': True}
        audit = {'files': [row], 'counts': dict(counts), 'total_bytes': len(self.capture_jpeg),
                 'synthetic': True}
        (root / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        (root / 'audit.json').write_text(json.dumps(audit, indent=2) + '\n', encoding='utf-8')
        capture = root.joinpath(*self.CAPTURE_PATH.split('/'))
        capture.parent.mkdir(parents=True, exist_ok=True)
        capture.write_bytes(self.capture_jpeg)
        archive = Path(scratch) / 'zf-card.zip'
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(capture, self.CAPTURE_PATH)
            bundle.write(root / 'audit.json', 'audit.json')
            bundle.write(root / 'manifest.json', 'manifest.json')
        return archive, scratch, manifest

    def upload(self, target, filename, payload):
        raise RuntimeError('dry-run 会话不写入虚拟卡')

    def upload_test_input(self, filename, payload):
        raise RuntimeError('dry-run 会话不写测试图')

    def reset_test_input(self, restart=True):
        return {'name': 'dry-run', 'bytes': 0, 'width': 0, 'height': 0,
                'path': '(dry-run)', 'restarted': False}

    def start(self):
        self.paused = False
        return {'run': '(dry-run)', 'status': 'running'}

    def stop(self):
        self.paused = False
        return {'status': 'stopped'}

    def pause(self):
        self.paused = True
        return {'accepted': True, 'paused': True}

    def resume(self):
        self.paused = False
        return {'accepted': True, 'paused': False}

    def restart(self):
        return {'accepted': True, 'restarted': True, 'pending': True}

    def hmp(self, command, cpu=0):
        command = validate_hmp(command, cpu)
        return {'accepted': True, 'command': command, 'cpu': cpu,
                'output': 'dry-run: read-only HMP is not connected to QEMU', 'demo': True}

    def press(self, key, repeat=1, interval=.26, phase=None, seconds=None):
        if key not in self.KEYS:
            raise ValueError('unsupported key')
        if phase is not None:
            if seconds is not None:
                raise ValueError('phase and seconds cannot be combined')
            if phase not in {'down', 'up'}:
                raise ValueError('input phase must be down or up')
            if int(repeat) != 1:
                raise ValueError('phase does not combine with repeat')
            if phase == 'down':
                self.held_counts[key] = self.held_counts.get(key, 0) + 1
                self.held_keys.add(key)
                if key == 'fn':
                    self.fn_held = True
            else:
                count = self.held_counts.get(key, 0)
                if count > 1:
                    self.held_counts[key] = count - 1
                elif count == 1:
                    self.held_counts.pop(key, None)
                    self.held_keys.discard(key)
                    if key == 'fn' and not self.fn_locked:
                        self.fn_held = False
            return {'accepted': 1, 'key': key, 'phase': phase,
                    'held': sorted(self.held_keys), 'demo': True}
        if seconds is not None:
            message = f'seconds must be a number above 0 and at most {MAX_HOLD_SECONDS}'
            if isinstance(seconds, bool):
                raise ValueError(message)
            try:
                hold = float(seconds)
            except (TypeError, ValueError):
                raise ValueError(message) from None
            if not (0 < hold <= MAX_HOLD_SECONDS):
                raise ValueError(message)
            if int(repeat) != 1:
                raise ValueError('seconds does not combine with repeat')
            return {'accepted': 1, 'key': key, 'seconds': hold, 'demo': True}
        return {'accepted': repeat, 'key': key, 'demo': True}

    def control(self, body):
        kind = body.get('kind')
        if kind == 'lens':
            self.lens_settings = lens.validate(body)
            return {'accepted': True, 'kind': 'lens', 'settings': dict(self.lens_settings)}
        if kind == 'fn':
            phase = body.get('phase')
            if phase == 'down':
                self.fn_held = True
            elif phase == 'up':
                self.fn_held = False
                self.fn_locked = False
            elif phase == 'lock':
                self.fn_held = True
                self.fn_locked = True
            elif phase == 'unlock':
                self.fn_held = False
                self.fn_locked = False
            else:
                raise ValueError('unsupported Fn phase')
            return {'accepted': True, 'key': 'fn', 'phase': phase,
                    'held': self.fn_held, 'locked': self.fn_locked}
        if kind == 'eye':
            self.eye_near = bool(body.get('value'))
            return {'accepted': True, 'kind': 'eye', 'near': self.eye_near, 'demo': True}
        if kind == 'mode':
            value = self.EXPOSURE_MODES.get(str(body.get('value')).upper())
            if value is None:
                raise ValueError('unsupported exposure mode')
            self.exposure_mode = value
            return {'accepted': True, 'kind': 'mode', 'value': value, 'demo': True}
        if kind == 'lever':
            wanted = body.get('value')
            if wanted not in self.MODE_LEVERS:
                raise ValueError('unsupported mode lever')
            self.mode = wanted
            return {'accepted': True, 'kind': 'lever', 'value': wanted, 'mode': wanted, 'demo': True}
        if kind == 'dial':
            axis = body.get('axis')
            delta = int(body.get('delta', 0))
            if axis not in {'main', 'sub'} or not 1 <= abs(delta) <= 127:
                raise ValueError('invalid dial detent')
            return {'accepted': True, 'kind': 'dial', 'axis': axis, 'delta': delta, 'demo': True}
        if kind == 'retro':
            row = int(body.get('row'))
            if row not in {0, 2, 5}:
                raise ValueError('invalid rotary row')
            return {'accepted': True, 'kind': 'retro', 'row': row, 'demo': True}
        if kind == 'touch':
            value = body.get('value', '')
            if not isinstance(value, str):
                raise ValueError('touch value must be a string')
            return {'accepted': True, 'kind': 'touch', 'value': value, 'demo': True}
        raise ValueError('unsupported control')


def configure(config):
    global CONFIG, GUI_MEDIA, USER_SD, USER_MICROSD, TEST_INPUT, TEST_RAW, S, SESSION_TOKEN, SESSION_ID
    CONFIG = config
    GUI_MEDIA = config.media_dir
    USER_SD, USER_MICROSD = GUI_MEDIA / 'sd.raw', GUI_MEDIA / 'microsd.raw'
    TEST_INPUT, TEST_RAW = GUI_MEDIA / 'test-input.png', GUI_MEDIA / 'test-input.nz9raw'
    SESSION_TOKEN = secrets.token_hex(24)
    SESSION_ID = secrets.token_hex(8)
    S = Session()


def configure_demo():
    global CONFIG, S, SESSION_TOKEN, SESSION_ID
    CONFIG = None
    SESSION_TOKEN = secrets.token_hex(24)
    SESSION_ID = secrets.token_hex(8)
    S = DemoSession()


def serve(port=8766, dry_run=False):
    import signal
    if not 1 <= port <= 65535:
        raise ValueError('Port must be between 1 and 65535')
    if dry_run:
        configure_demo()
    else:
        if S is None:
            raise RuntimeError('configure() must be called before serve()')
        os.environ['ZF_GUI_SCANOUT_LIVE'] = '1'
        S.reset_test_input(restart=False)
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    def stop(*_):
        raise KeyboardInterrupt
    previous_handlers = {}
    for sig_name in ('SIGTERM', 'SIGBREAK'):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            previous_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, stop)
    print(f'Zf QEMU GUI: http://127.0.0.1:{port}' + (' (dry-run)' if dry_run else ''), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            S.stop()
        finally:
            server.server_close()
            for sig, previous in previous_handlers.items():
                signal.signal(sig, previous)
