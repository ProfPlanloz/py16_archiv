"""Shared Studio tools, usable independently of the desktop interface."""

from dataclasses import asdict
import json
from . import formats, streaming
from .explorer import ArchiveDocument
from .fileio import atomic_output


def verify_path(path, **callbacks):
    if formats.format_for(path) == 'p16archiv':
        return streaming.verify_file(path, **callbacks)
    streaming.check_cancel(callbacks.get('cancel', lambda: False))
    info = ArchiveDocument.open(path).info
    streaming.check_cancel(callbacks.get('cancel', lambda: False))
    callbacks.get('progress_cb', lambda p: None)(100)
    return info


def batch_verify(
    paths, *, report=lambda row: None, progress_cb=lambda p: None, status_cb=lambda s: None, cancel=lambda: False
):
    paths = list(paths)
    if not paths:
        raise ValueError('Select at least one archive')
    rows = []
    for i, path in enumerate(paths):
        streaming.check_cancel(cancel)
        status_cb(f'Checking {i + 1}/{len(paths)}: {path}')
        try:
            info = verify_path(path, cancel=cancel, progress_cb=lambda p: progress_cb((i + p / 100) / len(paths) * 100))
            row = {'path': str(path), 'valid': True, **asdict(info)}
        except streaming.Cancelled:
            raise
        except Exception as exc:
            row = {'path': str(path), 'valid': False, 'error': str(exc)}
        rows.append(row)
        report(row)
        progress_cb((i + 1) / len(paths) * 100)
    return rows


def compare(old, new, *, content_only=False):
    old, new = ArchiveDocument.open(old), ArchiveDocument.open(new)
    a, b = {r.path: r.stored_hash for r in old.records}, {r.path: r.stored_hash for r in new.records}
    common = a.keys() & b.keys()
    result = {
        'added': sorted(b.keys() - a.keys()),
        'removed': sorted(a.keys() - b.keys()),
        'changed': sorted(p for p in common if a[p] != b[p]),
        'unchanged': sorted(p for p in common if a[p] == b[p]),
        'metadata_changed': old.metadata != new.metadata,
    }
    result['identical'] = not (
        result['added'] or result['removed'] or result['changed'] or (result['metadata_changed'] and not content_only)
    )
    if content_only:
        result['content_only'] = True
    return result


def save_report(path, data, *, overwrite=False):
    with atomic_output(path, overwrite=overwrite) as out:
        out.write((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


# Versioned build profiles deliberately omit passwords, executable commands,
# output paths and source file lists. Loading a profile never executes a cart.
PROFILE_KEYS = {'author', 'note', 'links', 'autorun', 'archive_compression', 'sfx_compression', 'exclude_cache'}


def validate_profile(data):
    if (
        not isinstance(data, dict)
        or set(data) != PROFILE_KEYS | {'version'}
        or type(data['version']) is not int
        or data['version'] != 1
    ):
        raise ValueError('Invalid or unsupported build profile')
    if not all(isinstance(data[k], str) for k in ('author', 'note', 'autorun')):
        raise ValueError('Invalid profile text')
    if not isinstance(data['links'], list) or not all(isinstance(s, str) for s in data['links']):
        raise ValueError('Invalid profile links')
    if (
        data['archive_compression'] not in ('AUTO', 'STORE', 'ZLIB', 'LZMA', 'BZIP2')
        or data['sfx_compression'] not in ('AUTO', 'STORE', 'ZLIB')
        or type(data['exclude_cache']) is not bool
    ):
        raise ValueError('Invalid profile compression or cache policy')
    return data


def load_profile(path):
    with open(path, 'rb') as f:
        content = f.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError('Profile too large')
    return validate_profile(json.loads(content))


def save_profile(path, data, *, overwrite=False):
    save_report(path, validate_profile(data), overwrite=overwrite)
