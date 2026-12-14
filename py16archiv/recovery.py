"""Opt-in native archive salvage, separate from strict verification.

A recovered file has a complete block, a safe path, and matching per-file
SHA-256. These hashes are not proof of authenticity. Never execute content.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

from . import archive, streaming
from .compression import MAX_FILE, MAX_TOTAL
from .packing import pack_file
from .fileio import require_distinct

MARKER = re.compile(rb'###### ([0-9]{1,10})/([0-9]{1,10}) ######\r?\n')


def _scan(path, stage, *, cancel, progress_cb, status_cb):
    records = []
    entries = []
    spellings = {}
    files = set()
    folders = set()
    total = 0
    candidates = 0
    declared = set()
    length = max(1, os.path.getsize(path))
    with open(path, 'rb') as f:
        line_start = True
        while True:
            streaming.check_cancel(cancel)
            offset = f.tell()
            line = f.readline(streaming.CHUNK)
            if not line:
                break
            match = MARKER.fullmatch(line) if line_start else None
            line_start = line.endswith(b'\n')
            if not match:
                continue
            candidates += 1
            if candidates > streaming.MAX_MEMBERS:
                raise ValueError('Recovery candidate limit exceeded')
            idx, count = map(int, match.groups())
            declared.add(count)
            resume = f.tell()
            temp = Path(stage) / str(candidates)
            name = None
            try:
                fields = line.replace(b'\r\n', b'\n').decode('ascii') + ''.join(streaming._line(f) for _ in range(4))
                pos = f.tell()
                prefix = f.read(len(b'compression = '))
                f.seek(pos)
                v2 = prefix == b'compression = '
                if v2:
                    fields += ''.join(streaming._line(f) for _ in range(2))
                field = 'payload' if v2 else 'contents'
                block = (archive._BLOCK_V2 if v2 else archive._BLOCK).fullmatch(
                    fields + f'{field} = ""\n' + archive.END_FILE + '\n'
                )
                if not block:
                    raise ValueError('Malformed member metadata')
                _, _, identifier, sha, directory, filename = block.groups()[:6]
                if not 1 <= idx <= count or int(identifier) != idx:
                    raise ValueError('Invalid member sequence fields')
                name = archive.validate_member(directory, filename)
                codec, size = (block.group(7), int(block.group(8))) if v2 else ('store', None)
                budget = min(MAX_FILE, MAX_TOTAL - total)
                if size is not None and size > budget:
                    raise ValueError('Recovery size limit exceeded')
                digest = hashlib.sha256()
                actual = 0
                with temp.open('wb') as out:

                    def sink(data):
                        nonlocal actual
                        actual += len(data)
                        if actual > budget:
                            raise ValueError('Recovery size limit exceeded')
                        digest.update(data)
                        out.write(data)

                    decoder = streaming._Decoder(codec, size, sink, cancel)
                    streaming._payload(f, (field + ' = "').encode('ascii'), decoder.feed, cancel)
                    decoder.finish()
                if streaming._line(f) != archive.END_FILE + '\n':
                    raise ValueError('Missing member end marker')
                if digest.hexdigest() != sha.lower():
                    raise ValueError('File hash mismatch')
                parts = name.split('/')
                prefixes = ['/'.join(parts[:i]) for i in range(1, len(parts) + 1)]
                keys = [p.casefold() for p in prefixes]
                if (
                    keys[-1] in files
                    or keys[-1] in folders
                    or any(k in files for k in keys[:-1])
                    or any(k in spellings and spellings[k] != p for k, p in zip(keys, prefixes))
                ):
                    raise ValueError('Conflicting or duplicate path (first valid member retained)')
                spellings.update(zip(keys, prefixes))
                files.add(keys[-1])
                folders.update(keys[:-1])
                entries.append((str(temp), name))
                total += actual
                records.append(
                    {
                        'index': idx,
                        'offset': offset,
                        'path': name,
                        'status': 'recovered',
                        'size': actual,
                        'sha256': sha.lower(),
                    }
                )
                status_cb('Recovered: ' + name)
            except streaming.Cancelled:
                raise
            except (
                ValueError,
                UnicodeError,
                EOFError,
                OSError,
                OverflowError,
                streaming.zlib.error,
                streaming.lzma.LZMAError,
            ) as exc:
                if isinstance(exc, OSError) and exc.errno is not None:
                    raise
                temp.unlink(missing_ok=True)
                records.append({'index': idx, 'offset': offset, 'path': name, 'status': 'rejected', 'reason': str(exc)})
                # Restart at the next physical line, even if a corrupt block
                # consumed the following header during parsing.
                f.seek(resume)
                status_cb(f'Rejected candidate {idx}: {exc}')
            line_start = True
            progress_cb(min(99, f.tell() / length * 100))
    return entries, {
        'source': str(path),
        'recovered_count': len(entries),
        'rejected_count': candidates - len(entries),
        'recovered_bytes': total,
        'declared_counts': sorted(declared),
        'global_integrity_verified': False,
        'members': records,
        'note': 'Only complete blocks with matching individual hashes are recovered. Missing or unrecognizable blocks may not appear in this report.',
    }


def recover_file(
    path, output=None, *, compression='auto', progress_cb=archive._noop, status_cb=archive._noop, cancel=lambda: False
):
    """Inspect salvageable members, or create a separate strictly valid archive.

    Never replaces input or existing output. V1/V2 only, no encrypted input.
    Original header metadata is intentionally not trusted or copied.
    """
    if output is not None:
        require_distinct(path, output)
        if os.path.lexists(output):
            raise FileExistsError(str(output))
    with tempfile.TemporaryDirectory(prefix='p16recovery-') as stage:
        entries, report = _scan(
            path,
            stage,
            cancel=cancel,
            status_cb=status_cb,
            progress_cb=lambda p: progress_cb(p * (0.65 if output is not None else 1)),
        )
        if output is not None and entries:
            pack_file(
                entries,
                output,
                note='Recovered from damaged archive; original global integrity not established.',
                compression=compression,
                cancel=cancel,
                status_cb=status_cb,
                progress_cb=lambda p: progress_cb(65 + p * 0.35),
            )
            report['output'] = str(output)
        else:
            report['output'] = None
        streaming.check_cancel(cancel) if report['output'] is None else None
        progress_cb(100)
        return report
