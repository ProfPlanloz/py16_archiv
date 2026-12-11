"""Bounded local preferences, recent archive paths and batch history."""

import json
import os
from pathlib import Path
from datetime import datetime, timezone
from copy import deepcopy
from .fileio import atomic_output

DEFAULT_PATH = Path.home() / '.p16archiv' / 'settings.json'
DEFAULTS = {
    'version': 1,
    'archive_compression': 'AUTO',
    'sfx_compression': 'AUTO',
    'exclude_cache': True,
    'batch_stop_on_error': False,
    'remember_recent': True,
    'remember_history': True,
    'recent': [],
    'history': [],
}
LIMIT = 1024 * 1024


def migrate(data):
    """Accept settings written by other releases with the same schema version.

    Settings missing from an older file get their defaults, so adding a new
    setting no longer makes existing files (and their history) unreadable.
    Unknown keys from a newer release are kept unchanged and written back, so
    a downgrade does not lose them. Another schema version is still rejected.
    """
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
        raise ValueError('Invalid settings schema')
    merged = deepcopy(DEFAULTS)
    merged.update(data)
    return merged


def validate(data):
    if (
        not isinstance(data, dict)
        or not set(DEFAULTS) <= set(data)
        or type(data['version']) is not int
        or data['version'] != 1
    ):
        raise ValueError('Invalid settings schema')
    if data['archive_compression'] not in ('AUTO', 'STORE', 'ZLIB', 'LZMA', 'BZIP2') or data['sfx_compression'] not in (
        'AUTO',
        'STORE',
        'ZLIB',
    ):
        raise ValueError('Invalid compression settings')
    for k in ('exclude_cache', 'batch_stop_on_error', 'remember_recent', 'remember_history'):
        if type(data[k]) is not bool:
            raise ValueError('Invalid boolean setting: ' + k)
    if (
        not isinstance(data['recent'], list)
        or len(data['recent']) > 20
        or not all(isinstance(p, str) and len(p) <= 32768 for p in data['recent'])
    ):
        raise ValueError('Invalid recent archives')
    if not isinstance(data['history'], list) or len(data['history']) > 100:
        raise ValueError('Invalid history')
    for row in data['history']:
        if (
            not isinstance(row, dict)
            or set(row) != {'time', 'action', 'source', 'output', 'status'}
            or not all(isinstance(v, str) and len(v) <= 32768 for v in row.values())
            or row['status'] not in ('ok', 'failed', 'cancelled', 'skipped')
        ):
            raise ValueError('Invalid history entry')
    return data


class Settings:
    def __init__(self, path=None):
        self.path = Path(path or DEFAULT_PATH)
        self.data = deepcopy(DEFAULTS)
        self.error = None
        try:
            with self.path.open('rb') as f:
                content = f.read(LIMIT + 1)
            if len(content) > LIMIT:
                raise ValueError('Settings file too large')
            self.data = validate(migrate(json.loads(content)))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as exc:
            self.error = str(exc)

    def save(self):
        if self.error:
            raise ValueError('Settings could not be loaded; reset explicitly before saving: ' + self.error)
        validate(self.data)
        content = (json.dumps(self.data, ensure_ascii=True, indent=2) + '\n').encode('utf-8')
        if len(content) > LIMIT:
            raise ValueError('Settings file too large')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_output(self.path, overwrite=True, private=True) as f:
            f.write(content)

    def reset(self):
        old, error = self.data, self.error
        self.data = deepcopy(DEFAULTS)
        self.error = None
        try:
            self.save()
        except Exception:
            self.data, self.error = old, error
            raise

    def recent(self, path):
        if not self.data['remember_recent']:
            return
        path = os.path.abspath(path)
        self.data['recent'] = ([path] + [p for p in self.data['recent'] if p != path])[:20]

    def record(self, row):
        if not self.data['remember_history']:
            return
        # Only known non-secret fields. Never persist signing keys/passwords or error strings.
        entry = {
            'time': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            **{k: str(row[k])[:32768] for k in ('action', 'source', 'output', 'status')},
        }
        self.data['history'] = ([entry] + self.data['history'])[:100]
