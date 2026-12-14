"""Read-only settings and log formatting. Importing this file has no side effects."""

import os
import re


DEFAULT_AFF = 'KRVBMUP64RVB'


def file_settings(path):
    """Keep the existing .env rules: ignore blanks and take the first set value."""
    try:
        with open(path, encoding='utf-8') as stream:
            for line in stream:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                name, value = line.split('=', 1)
                value = value.strip().strip('"').strip("'")
                if value:
                    yield name.strip(), value
    except FileNotFoundError:
        return


def aff_snapshot(path):
    if 'AFF_CODE' in os.environ:
        code, source = os.environ['AFF_CODE'], 'environment'
    else:
        try:
            code = next((v for k, v in file_settings(path) if k == 'AFF_CODE'), None)
        except (OSError, UnicodeError):
            return {'code': None, 'source': 'unavailable'}
        source = 'file' if code is not None else 'default'
        if code is None:
            code = DEFAULT_AFF
    if not re.fullmatch(r'[A-Za-z0-9_-]{0,32}', code) or code.lower().startswith('sk-'):
        code = None
    return {'code': code, 'source': source}


def key_label(value):
    if value is None or (type(value) is str and not value):
        return 'key=MISSING'
    if (type(value) is not str or len(value) < 16 or not value.isascii()
            or not all(c.isalnum() or c in '-_' for c in value)):
        return 'key_status=INVALID key=••••'
    return f'key_status=ISSUED key=••••…{value[-4:]}'


def error_label(error):
    if isinstance(error, TimeoutError):
        return 'registration timeout'
    return 'registration failed'


def log_line(line):
    """Only display known fields: old errors may continue on unmarked lines."""
    header = re.match(r'count=[0-9]+(?: conc=[0-9]+)?\b', line)
    if header:
        return header[0]
    if re.fullmatch(r'done [0-9]+/[0-9]+', line):
        return line
    event = re.match(r'\[[0-9]+\] (OK|FAIL|retry)\b', line)
    if not event:
        return '…' if line else ''
    if event[1] == 'retry':
        return event[0]
    if event[1] == 'FAIL':
        reason = 'registration timeout' if line.endswith(' :: registration timeout') else 'registration failed'
        return f'{event[0]} :: {reason}'

    fields = [event[0]]
    for field in line[event.end():].split():
        if field in ('key_status=ISSUED', 'key_status=INVALID'):
            fields.append(field)
        elif field.startswith('key='):
            safe = re.fullmatch(r'key=(?:••••(?:…[A-Za-z0-9_-]{4})?|MISSING(?:\([0-9]{3}\))?)', field)
            fields.append(field if safe else 'key=••••')
        elif re.fullmatch(r'(?:grp|bal|checkin)=(?:None|-?[0-9]+(?:\.[0-9]+)?)', field):
            fields.append(field)
    return ' '.join(fields)
