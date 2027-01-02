#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise a running local Zf WebUI and save real QEMU output screenshots.

The script uses only the loopback WebUI endpoints and the per-session token
that the browser page uses.  It never starts or stops QEMU; it pauses and
resumes the already-running session and optionally checks a MENU round trip.
Every run needs a new output directory so earlier evidence is preserved.
Patterned after WonderLantern/z7-qemu tools/verify_ui.py (GPL-2.0-or-later).
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import time
import zlib
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_URL = 'http://127.0.0.1:8766'
DEFAULT_OUTPUT = ROOT / '.local' / 'ui-verification'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
TOKEN_PATTERN = re.compile(r"const token='([0-9a-fA-F]{16,128})'")
LOOPBACK_HOSTS = {'127.0.0.1', 'localhost'}


def normalize_local_url(url):
    parsed = urlparse(url)
    if parsed.scheme != 'http' or parsed.hostname not in LOOPBACK_HOSTS:
        raise ValueError('verification is limited to a local http:// UI')
    try:
        port = parsed.port
    except ValueError:
        raise ValueError('invalid local UI port') from None
    if parsed.username or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
        raise ValueError('use only the local UI origin, without a path, query, fragment or credentials')
    if port is None:
        raise ValueError('include the local WebUI port, for example http://127.0.0.1:8766')
    return 'http://' + parsed.hostname + ':' + str(port)


def extract_token(html):
    match = TOKEN_PATTERN.search(html)
    if match is None:
        raise RuntimeError('WebUI session token not found in the served page')
    return match.group(1)


def png_size(data):
    if len(data) < 24 or data[:8] != PNG_SIGNATURE or data[12:16] != b'IHDR':
        raise ValueError('frame is not a PNG image')
    width, height = struct.unpack('>II', data[16:24])
    if width == 0 or height == 0:
        raise ValueError('PNG declares an empty image')
    return width, height


def png_is_blank(data):
    """Return True when a PNG's visible pixels are all black.

    QEMU panel snapshots are RGB8 with filter type 0 per scanline. Other
    encodings fall back to Pillow when available; otherwise report False
    (not proven blank) so the verifier never hangs on an unknown format.
    """
    width, height = png_size(data)
    position = 8
    header = None
    idat = []
    while position + 8 <= len(data):
        length = struct.unpack('>I', data[position:position + 4])[0]
        kind = data[position + 4:position + 8]
        payload = data[position + 8:position + 8 + length]
        if kind == b'IHDR' and len(payload) == 13:
            header = payload
        elif kind == b'IDAT':
            idat.append(payload)
        elif kind == b'IEND':
            break
        position += 12 + length
    if header is not None:
        bit_depth, color_type, interlace = header[8], header[9], header[12]
        if bit_depth == 8 and color_type == 2 and interlace == 0:
            try:
                raw = zlib.decompress(b''.join(idat))
            except zlib.error:
                raw = None
            stride = width * 3
            if raw is not None and len(raw) == height * (stride + 1):
                if all(raw[y * (stride + 1)] == 0 for y in range(height)):
                    for y in range(height):
                        start = y * (stride + 1) + 1
                        if any(raw[start:start + stride]):
                            return False
                    return True
    try:
        from io import BytesIO
        from PIL import Image
        image = Image.open(BytesIO(data)).convert('RGB')
        return image.getbbox() is None
    except Exception:
        return False


def _request(url, timeout=15, data=None, headers=None):
    request = Request(url, data=data, headers=headers or {}, method='POST' if data is not None else 'GET')
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), response.headers
    except HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def _get(base, path, timeout=15):
    status, body, headers = _request(base + path, timeout=timeout)
    if status != 200:
        raise RuntimeError(f'GET {path} returned HTTP {status}: {body[:200]!r}')
    return body, headers


def _post(base, path, payload, token, timeout=20):
    raw = json.dumps(payload).encode('utf-8')
    status, body, _headers = _request(base + path, timeout=timeout, data=raw,
                                      headers={'Content-Type': 'application/json',
                                               'X-Zf-Token': token})
    if status != 200:
        detail = body.decode('utf-8', 'replace')[:200]
        raise RuntimeError(f'POST {path} returned HTTP {status}: {detail}')
    try:
        return json.loads(body)
    except ValueError:
        raise RuntimeError(f'POST {path} did not return JSON') from None


def _state(base):
    body, _headers = _get(base, '/api/state')
    try:
        return json.loads(body)
    except ValueError:
        raise RuntimeError('/api/state did not return JSON') from None


def state_label(payload):
    status = payload.get('status')
    if isinstance(status, dict):
        return status.get('status'), status.get('running')
    return status, status == 'running'


def _lcd_hash(base):
    body, _headers = _get(base, '/api/frame?view=lcd')
    return hashlib.sha256(body).hexdigest(), body


def _wait(predicate, timeout, poll, what):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(poll)
    raise TimeoutError('timed out waiting for ' + what)


def _panel_state(state):
    raw = (state.get('state') or {}).get('zf-panel-state')
    if not isinstance(raw, str):
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def _frame(base, view, path):
    body, headers = _get(base, '/api/frame?view=' + view)
    if headers.get('Content-Disposition'):
        raise RuntimeError(f'default {view} frame unexpectedly asks for attachment download')
    width, height = png_size(body)
    downloaded, headers2 = _get(base, '/api/frame?view=' + view + '&download=1')
    width2, height2 = png_size(downloaded)
    disposition = headers2.get('Content-Disposition') or ''
    if 'attachment' not in disposition.lower():
        raise RuntimeError(f'download {view} frame lacks Content-Disposition attachment')
    if (width, height) != (width2, height2):
        raise RuntimeError(f'{view} inline and download frames have different dimensions')
    Path(path).write_bytes(body)
    return {'width': width, 'height': height, 'bytes': len(body),
            'sha256': hashlib.sha256(body).hexdigest()}


def verify(base_url, output, menu=False, timeout=120.0, frame_timeout=30.0,
           menu_timeout=20.0, settle=3.0, poll=0.25):
    base = normalize_local_url(base_url)
    output = Path(output).resolve()
    if output.exists():
        raise ValueError('use a new --output directory to preserve earlier verification: ' + str(output))
    output.mkdir(parents=True, exist_ok=False)
    report = {'url': base, 'started_at': datetime.now(timezone.utc).isoformat(),
              'checks': [], 'screenshots': {}, 'menu_exercised': bool(menu)}
    checks = report['checks']
    token = None
    paused_by_us = False

    def check(name, condition, detail=None):
        entry = {'name': name, 'passed': bool(condition)}
        if detail is not None:
            entry['detail'] = detail
        checks.append(entry)
        if not condition:
            raise AssertionError(name + (': ' + str(detail) if detail is not None else ''))

    try:
        html, _headers = _get(base, '/')
        token = extract_token(html.decode('utf-8', 'replace'))
        check('page_serves_session_token', bool(token))
        check('page_has_camera_controls', all(part in html for part in
              (b'id="lcd"', b'id="sd-list-button"', b'/api/input')))

        initial = _wait(lambda: (lambda s: s if state_label(s)[1] is True else None)(_state(base)),
                        timeout, poll, 'a running WebUI session')
        report['session'] = initial.get('session')
        report['initial'] = {'status': state_label(initial)[0],
                             'frame_version': initial.get('frame_version'),
                             'mode': initial.get('mode'), 'paused': initial.get('paused')}

        # A wrong per-session token must not reach the pause endpoint.
        status, _body, _headers = _request(
            base + '/api/vm/pause', timeout=15, data=b'{}',
            headers={'Content-Type': 'application/json', 'X-Zf-Token': '0' * len(token)})
        check('wrong_token_rejected', status == 403, 'HTTP ' + str(status))
        check('state_unchanged_by_rejected_token', state_label(_state(base))[1] is True)

        lcd_path = output / 'lcd.png'
        evf_path = output / 'evf.png'

        def lcd_ready():
            body, _headers = _get(base, '/api/frame?view=lcd')
            return body if not png_is_blank(body) else None

        _wait(lcd_ready, timeout, poll, 'a non-blank LCD frame')
        # Let the panel emit a few frames so saved screenshots show the
        # rendered camera UI rather than the first all-black boot frame.
        try:
            _wait(lambda: ((_panel_state(_state(base)).get('lcd') or {}).get('frames', 0) >= 10),
                  min(timeout, 15.0), poll, 'rendered LCD frames')
        except TimeoutError:
            pass
        lcd = _frame(base, 'lcd', lcd_path)
        report['screenshots']['lcd'] = 'lcd.png'
        check('lcd_frame_png', lcd['width'] > 0 and lcd['height'] > 0,
              f"{lcd['width']}x{lcd['height']} {lcd['bytes']} B")
        check('lcd_frame_nonblank', not png_is_blank(lcd_path.read_bytes()))
        evf = _frame(base, 'evf', evf_path)
        report['screenshots']['evf'] = 'evf.png'
        check('evf_frame_png', evf['width'] > 0 and evf['height'] > 0,
              f"{evf['width']}x{evf['height']} {evf['bytes']} B")
        report['evf_blank'] = png_is_blank(evf_path.read_bytes())
        state_now = _state(base)
        panel = _panel_state(state_now)
        for view, frame in (('lcd', lcd), ('evf', evf)):
            info = panel.get(view) if isinstance(panel.get(view), dict) else {}
            if info.get('width') and info.get('height'):
                check(view + '_dimensions_match_model',
                      (frame['width'], frame['height']) == (int(info['width']), int(info['height'])),
                      f"{frame['width']}x{frame['height']} vs state {info['width']}x{info['height']}")
        report['lcd'] = lcd
        report['evf'] = evf

        before_version = state_now.get('frame_version')
        before_hash = lcd['sha256']

        def advanced():
            current = _state(base)
            digest, _body = _lcd_hash(base)
            return current if (current.get('frame_version') != before_version or digest != before_hash) else None

        started = time.monotonic()
        progressed = _wait(advanced, frame_timeout, poll, 'LCD frame progress')
        report['frame_advance_seconds'] = round(time.monotonic() - started, 2)
        detail = f"frame_version {before_version} -> {progressed.get('frame_version')}"
        if progressed.get('frame_version') == before_version:
            detail += ' (frame pixels changed)'
        check('frames_advance', True, detail)

        if menu:
            current = _state(base)
            panel_now = _panel_state(current)
            lcd_panel = panel_now.get('lcd') if isinstance(panel_now.get('lcd'), dict) else {}
            frames = lcd_panel.get('frames')
            if isinstance(frames, int) and frames < 20:
                try:
                    _wait(lambda: ((_panel_state(_state(base)).get('lcd') or {}).get('frames', 0) >= 20),
                          min(timeout, 30.0), poll, 'panel frames before MENU')
                except TimeoutError:
                    pass
            if settle > 0:
                time.sleep(settle)

        paused = _post(base, '/api/vm/pause', {}, token)
        paused_by_us = paused.get('paused') is True
        check('pause_acknowledged', paused.get('paused') is True and paused.get('accepted') is True, paused)
        _wait(lambda: (lambda s: s if state_label(s)[0] == 'paused' and state_label(s)[1] is False else None)(_state(base)),
              timeout, poll, 'paused state')
        time.sleep(0.8)
        hash_a, _body = _lcd_hash(base)
        state_a = _state(base)
        time.sleep(1.5)
        hash_b, _body = _lcd_hash(base)
        state_b = _state(base)
        check('paused_frame_stable',
              hash_a == hash_b and state_a.get('frame_version') == state_b.get('frame_version'),
              f"frame_version {state_a.get('frame_version')} -> {state_b.get('frame_version')}")
        report['paused_hash'] = hash_b[:16]

        resumed = _post(base, '/api/vm/resume', {}, token)
        paused_by_us = not (resumed.get('paused') is False and resumed.get('accepted') is True)
        check('resume_acknowledged', resumed.get('paused') is False and resumed.get('accepted') is True, resumed)
        _wait(lambda: (lambda s: s if state_label(s)[0] == 'running' and state_label(s)[1] is True else None)(_state(base)),
              timeout, poll, 'running state after resume')
        paused_version = state_b.get('frame_version')
        paused_hash = hash_b

        def resumed_progress():
            current = _state(base)
            digest, _body = _lcd_hash(base)
            return current if (current.get('frame_version') != paused_version or digest != paused_hash) else None

        _wait(resumed_progress, frame_timeout, poll, 'frame progress after resume')
        check('resume_processing_continues', True)
        report['resumed_version'] = _state(base).get('frame_version')

        if menu:
            references = set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                references.add(_lcd_hash(base)[0])
                time.sleep(0.3)
            report['menu_reference_hashes'] = sorted(item[:16] for item in references)
            _post(base, '/api/input', {'key': 'menu'}, token)

            def menu_visible():
                digest, _body = _lcd_hash(base)
                return digest if digest not in references else None

            _wait(menu_visible, menu_timeout, poll, 'MENU frame')
            menu_body, _headers = _get(base, '/api/frame?view=lcd')
            (output / 'menu.png').write_bytes(menu_body)
            report['screenshots']['menu'] = 'menu.png'
            check('menu_changes_frame', True)
            attempts = 0
            attempt_records = []
            matched_body = None
            matched_digest = None
            for attempt in range(1, 5):
                attempts = attempt
                _post(base, '/api/input', {'key': 'menu'}, token)
                deadline = time.monotonic() + menu_timeout
                seen = []
                timed_out = True
                while time.monotonic() < deadline:
                    digest, body = _lcd_hash(base)
                    if not seen or seen[-1] != digest:
                        seen.append(digest)
                    if digest in references:
                        matched_body = body
                        matched_digest = digest
                        timed_out = False
                        break
                    time.sleep(poll)
                attempt_records.append({'attempt': attempt, 'hashes': seen,
                                        'last_hash': seen[-1] if seen else None,
                                        'timed_out': timed_out,
                                        'matched_hash': matched_digest if not timed_out else None})
                report['menu_return_attempts'] = attempt_records
                if not timed_out:
                    break
                if attempt == 4:
                    raise TimeoutError('timed out waiting for return to reference frame')
            (output / 'returned.png').write_bytes(matched_body)
            returned_digest = hashlib.sha256(matched_body).hexdigest()
            report['screenshots']['returned'] = 'returned.png'
            timeouts = sum(1 for item in attempt_records if item['timed_out'])
            detail = f'{attempts} extra MENU press(es)'
            if timeouts:
                detail += f' ({timeouts} timed out)'
            check('menu_returns_to_reference', True, detail)
            check('returned_frame_matches_reference',
                  returned_digest == matched_digest and returned_digest in references,
                  f'{returned_digest[:16]} matched {matched_digest[:16]}')
            final = _state(base)
            check('same_running_session',
                  state_label(final)[1] is True and final.get('session') == report['session'])
        final = _state(base)
        report['final'] = {'status': state_label(final)[0],
                           'frame_version': final.get('frame_version'),
                           'paused': final.get('paused')}
    except Exception as exc:
        report['error'] = str(exc)
    finally:
        if paused_by_us and token:
            try:
                _post(base, '/api/vm/resume', {}, token)
            except Exception:
                pass
    report['finished_at'] = datetime.now(timezone.utc).isoformat()
    report['passed'] = 'error' not in report and all(item['passed'] for item in checks)
    (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n',
                                         encoding='utf-8')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default=DEFAULT_URL, help='running local WebUI URL')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT,
                        help='new directory for screenshots and result.json')
    parser.add_argument('--menu', action='store_true', help='also exercise a MENU round trip')
    parser.add_argument('--timeout', type=float, default=120.0, help='seconds to wait for session state')
    parser.add_argument('--frame-timeout', type=float, default=30.0,
                        help='seconds to wait for frame progress or resume')
    parser.add_argument('--menu-timeout', type=float, default=20.0,
                        help='seconds to wait for each MENU transition')
    parser.add_argument('--settle', type=float, default=3.0,
                        help='seconds to wait after boot before the optional MENU check')
    args = parser.parse_args(argv)
    try:
        report = verify(args.url, args.output, menu=args.menu, timeout=args.timeout,
                        frame_timeout=args.frame_timeout, menu_timeout=args.menu_timeout,
                        settle=args.settle)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, str(exc) + '\n')
    summary = {'passed': report['passed'], 'output': str(args.output.resolve()),
               'checks': len(report['checks']),
               'failed': [item['name'] for item in report['checks'] if not item['passed']],
               'error': report.get('error')}
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
