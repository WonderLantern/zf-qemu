"""Host-time input replay plans for the CLI run mode.

A plan is a JSON array of actions executed in order after the CLI session
reports QMP ready.  Each action has exactly after, kind and value:
  * {"after": 2, "kind": "key", "value": "menu"}
  * {"after": 3, "kind": "control", "value": {"kind": "mode", "value": "M"}}
Times are host monotonic seconds relative to the start of the replay, not
guest virtual time.  Supported key values match the WebUI keys; supported
control objects are mode, eye, dial, retro and touch (lever, lens and Fn
state toggles intentionally stay out of replay plans).
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

from . import retro_dial_positions as retro
from .qmp import query as qmp_query

KEYS = frozenset({'menu', 'up', 'down', 'left', 'right', 'ok', 'play', 'delete',
                  'ae-af-lock', 'i', 'zoom-in', 'zoom-out', 'disp', 'movie',
                  'display-mode', 'fn', 'half-shutter', 'shutter'})
MAX_ACTIONS = 1000
MAX_AFTER = 3000.0
MODE_VALUES = {'M': '0', 'A': '950', 'S': '1837', 'P': '2739', 'AUTO': '3600'}


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{label} must be a finite number')
    return float(value)


def _integer(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{label} must be an integer')
    return value


def _normalize_control(body, where):
    if not isinstance(body, dict):
        raise ValueError(f'{where}: control value must be an object')
    kind = body.get('kind')
    if kind == 'mode':
        if set(body) != {'kind', 'value'} or not isinstance(body['value'], str):
            raise ValueError(f'{where}: mode control requires kind and string value')
        value = MODE_VALUES.get(body['value'].upper())
        if value is None:
            raise ValueError(f'{where}: unsupported exposure mode')
        prop, value = 'mcu-mode-adc', value
    elif kind == 'eye':
        if set(body) != {'kind', 'value'} or not isinstance(body['value'], bool):
            raise ValueError(f'{where}: eye control requires kind and boolean value')
        prop, value = 'eye-near', body['value']
    elif kind == 'dial':
        if set(body) != {'kind', 'axis', 'delta'} or body['axis'] not in {'main', 'sub'}:
            raise ValueError(f'{where}: dial control requires kind, axis and delta')
        delta = _integer(body['delta'], f'{where}: dial delta')
        if not 1 <= abs(delta) <= 127:
            raise ValueError(f'{where}: dial delta must be between -127 and 127, excluding 0')
        prop, value = 'mcu-dial', f'dial-{body["axis"]}={delta:+d}'
    elif kind == 'retro':
        keys = set(body)
        if 'position' in body and 'mask' in body:
            raise ValueError(f'{where}: retro control takes position or mask, not both')
        if keys not in ({'kind', 'row', 'position'}, {'kind', 'row', 'mask'}):
            raise ValueError(f'{where}: retro control requires kind, row and position or mask')
        row = _integer(body['row'], f'{where}: retro row')
        if row not in retro.LABELS:
            raise ValueError(f'{where}: invalid rotary row')
        if 'position' in body:
            position = _integer(body['position'], f'{where}: retro position')
            info = retro.describe(row, position)
            if info['mask'] is None:
                raise ValueError(f'{where}: {info.get("warning", "unverified rotary position")}')
            value = f'row{row}={info["mask"]}'
        else:
            mask = body['mask']
            if mask == 'open':
                value = f'row{row}=open'
            else:
                mask = _integer(mask, f'{where}: retro mask')
                maximum = 127 if row == 2 else 63
                if not 0 <= mask <= maximum:
                    raise ValueError(f'{where}: retro mask outside 0..{maximum}')
                value = f'row{row}={mask}'
        prop = 'mcu-rotary'
    elif kind == 'touch':
        if set(body) != {'kind', 'value'} or not isinstance(body['value'], str):
            raise ValueError(f'{where}: touch control requires kind and string value')
        text = body['value'].strip()
        if text.lower() == 'up':
            text = ''
        if text:
            points = text.split('+')
            if len(points) not in (1, 2):
                raise ValueError(f'{where}: touch takes x:y or x:y+x:y')
            normalized = []
            for point in points:
                pair = point.split(':')
                if len(pair) != 2:
                    raise ValueError(f'{where}: touch point must be x:y')
                try:
                    x, y = int(pair[0]), int(pair[1])
                except ValueError:
                    raise ValueError(f'{where}: touch coordinates must be integers') from None
                if not (0 <= x <= 1024 and 0 <= y <= 682):
                    raise ValueError(f'{where}: touch outside 1024x682 panel')
                normalized.append(f'{x}:{y}')
            text = '+'.join(normalized)
        prop, value = 'touch', text
    else:
        raise ValueError(f'{where}: unsupported replay control kind {kind!r}')
    return {'kind': kind, 'property': prop, 'value': value}


class Replay:
    """Validated, normalized replay plan plus an ordered host-time runner."""

    def __init__(self, actions):
        if not isinstance(actions, list) or not actions:
            raise ValueError('Replay requires a nonempty action list')
        if len(actions) > MAX_ACTIONS:
            raise ValueError(f'Replay allows at most {MAX_ACTIONS} actions')
        normalized = []
        previous = -1.0
        for index, row in enumerate(actions):
            where = f'action {index + 1}'
            if not isinstance(row, dict) or set(row) != {'after', 'kind', 'value'}:
                raise ValueError(f'{where}: replay actions require exactly after, kind and value')
            after = _number(row['after'], f'{where}: after')
            if not 0 <= after <= MAX_AFTER or after < previous:
                raise ValueError(f'{where}: replay times must be ordered finite seconds in 0..{int(MAX_AFTER)}')
            previous = after
            kind, value = row['kind'], row['value']
            if kind == 'key':
                if not isinstance(value, str) or value not in KEYS:
                    raise ValueError(f'{where}: unknown replay key')
                normalized.append({'after': after, 'kind': 'key', 'value': value})
            elif kind == 'control':
                normalized.append({'after': after, 'kind': 'control',
                                   'value': _normalize_control(value, where)})
            else:
                raise ValueError(f'{where}: unknown replay kind')
        self.actions = normalized

    @classmethod
    def load(cls, path):
        try:
            raw = Path(path).read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            raise ValueError(f'cannot read replay plan: {exc}') from None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f'replay plan is not valid JSON: {exc.msg}') from None
        return cls(data)

    def run(self, press, control, *, stop=None, check=None,
            clock=time.monotonic, sleep=time.sleep, log_path=None):
        """Execute actions in order; return completed/sent/total status."""
        start = clock()
        sent = 0
        total = len(self.actions)
        log = None
        try:
            if log_path is not None:
                log_path = Path(log_path)
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log = log_path.open('a', encoding='utf-8')
            for row in self.actions:
                target = start + row['after']
                while True:
                    if stop is not None and stop.is_set():
                        return {'completed': False, 'sent': sent, 'total': total}
                    if check is not None:
                        check()
                    remaining = target - clock()
                    if remaining <= 0:
                        break
                    sleep(min(remaining, 0.25))
                if stop is not None and stop.is_set():
                    return {'completed': False, 'sent': sent, 'total': total}
                if row['kind'] == 'key':
                    result = press(row['value'])
                else:
                    result = control(row['value'])
                sent += 1
                if log is not None:
                    log.write(json.dumps({'time': time.time(), 'after': row['after'],
                                          'kind': row['kind'], 'value': row['value'],
                                          'result': result}, ensure_ascii=False) + '\n')
                    log.flush()
            return {'completed': True, 'sent': sent, 'total': total}
        finally:
            if log is not None:
                log.close()


class ReplayDriver:
    """Emit validated key/control actions as QMP writes to the Zf model."""

    def __init__(self, run, qmp_call=None, *, sleep=time.sleep):
        self.run = Path(run)
        self._qmp = qmp_call or (lambda name, args=None: qmp_query(self.run, name, args))
        self._sleep = sleep

    def _set(self, prop, value):
        return self._qmp('qom-set', {'path': '/machine', 'property': prop, 'value': value})

    def press(self, key):
        if key not in KEYS:
            raise ValueError('unsupported key')
        if key == 'fn':
            self._set('mcu-fn', True)
            self._sleep(.07)
            self._set('mcu-fn', False)
        elif key in {'half-shutter', 'shutter'}:
            self._set('mcu-pins', 'G1=0')
            if key == 'shutter':
                self._sleep(.08)
                self._set('mcu-pins', 'G13=0')
            self._sleep(.08)
            self._set('mcu-pins', 'G13=1' if key == 'shutter' else 'G1=1')
            if key == 'shutter':
                self._set('mcu-pins', 'G1=1')
        else:
            prop = 'mcu-menu' if key == 'menu' else (
                'mcu-navigation' if key in {'up', 'down', 'left', 'right'} else 'mcu-button')
            self._set(prop, True if key == 'menu' else key)
            self._sleep(.07)
            self._set(prop, False if key == 'menu' else 'none')
        return {'accepted': True, 'key': key}

    def control(self, action):
        kind, prop, value = action['kind'], action['property'], action['value']
        self._set(prop, value)
        response = {'accepted': True, 'kind': kind, 'property': prop, 'value': value}
        if kind in {'mode', 'eye', 'touch'}:
            actual = self._qmp('qom-get', {'path': '/machine', 'property': prop})
            matches = (bool(actual) == bool(value)) if kind == 'eye' else (str(actual) == str(value))
            if not matches:
                raise RuntimeError(f'{kind} write did not stick: requested {value!r}, read {actual!r}')
            response['readback'] = actual
        return response
