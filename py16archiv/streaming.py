"""Bounded-memory native P16 verification and staged extraction.

The legacy text format remains unchanged. Payloads are decoded incrementally;
no unverified bytes are published to the requested extraction directory.
"""

from __future__ import annotations

import base64
import bz2
import errno
import hashlib
import json
import lzma
import os
import stat
import tempfile
import zlib
from pathlib import Path
from contextlib import nullcontext
from dataclasses import dataclass

from . import archive
from .compression import MAX_FILE, MAX_TOTAL
from . import fileio
from .fileio import atomic_output, require_distinct

CHUNK = 64 * 1024
MAX_LINE = 1024 * 1024
MAX_MEMBERS = 100_000


class Cancelled(Exception):
    """Cooperative cancellation; published files are never rolled back."""


def check_cancel(cancel):
    if cancel():
        raise Cancelled('Operation cancelled')


def _line(f):
    data = f.readline(MAX_LINE + 1)
    if len(data) > MAX_LINE or not data.endswith(b'\n'):
        raise ValueError('Missing or oversized archive header line')
    return data.replace(b'\r\n', b'\n').decode('utf-8')


def _payload(f, prefix, consume, cancel):
    if f.read(len(prefix)) != prefix:
        raise ValueError('Invalid payload field')
    packed = 0
    padded = False
    while True:
        check_cancel(cancel)
        part = f.readline(CHUNK)
        if not part:
            raise ValueError('Incomplete payload')
        final = part.endswith(b'\n')
        if final:
            part = part.rstrip(b'\n')
            if part.endswith(b'\r'):
                part = part[:-1]
            if not part.endswith(b'"'):
                raise ValueError('Missing payload closing quote')
            part = part[:-1]
        else:
            # A closing quote can straddle the chunk boundary. CHUNK is
            # divisible by four; only a quote (and optional CR) can remain.
            if part.endswith(b'"') or part.endswith(b'"\r'):
                if f.readline(3) not in (b'\n', b'\r\n'):
                    raise ValueError('Invalid payload ending')
                part = part[:-2] if part.endswith(b'\r') else part[:-1]
                final = True
        if part:
            if padded:
                raise ValueError('Trailing Base64 after padding')
            data = base64.b64decode(part, validate=True)
            if b'=' in part:
                padded = True
            packed += len(data)
            consume(data)
        if final:
            return packed


class _Decoder:
    def __init__(self, codec, size, sink, cancel):
        self.codec, self.size, self.sink, self.cancel = codec, size, sink, cancel
        self.count = 0
        self.obj = {
            'zlib': lambda: zlib.decompressobj(),
            'bzip2': bz2.BZ2Decompressor,
            'lzma': lambda: lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128 * 1024**2),
        }.get(codec, lambda: None)()

    def emit(self, data):
        self.count += len(data)
        if self.size is not None and self.count > self.size:
            raise ValueError('Uncompressed size exceeded')
        self.sink(data)

    def feed(self, data):
        if self.obj is None:
            self.emit(data)
            return
        if self.obj.eof:
            raise ValueError('Trailing compressed data')
        while True:
            check_cancel(self.cancel)
            result = self.obj.decompress(data, CHUNK)
            self.emit(result)
            if self.obj.unused_data:
                raise ValueError('Trailing compressed data')
            if self.obj.eof:
                break
            if self.codec == 'zlib':
                data = self.obj.unconsumed_tail
                if not data and len(result) < CHUNK:
                    break
            else:
                if self.obj.needs_input:
                    break
                data = b''

    def finish(self):
        if self.obj is not None and not self.obj.eof:
            raise ValueError('Incomplete compressed stream')
        if self.size is not None and self.count != self.size:
            raise ValueError('Uncompressed size mismatch')


@dataclass(frozen=True)
class StagedMember:
    directory: str
    name: str
    size: int
    sha256: str
    temp: Path | None

    @property
    def path(self):
        return self.directory + self.name


def scan(path, *, stage=None, members=None, progress_cb=archive._noop, status_cb=archive._noop, cancel=lambda: False):
    """Return verified info and lightweight member index; optionally stage files."""
    combined = hashlib.sha256()
    records, names = [], []
    total_bytes = packed_bytes = 0
    selection = None if members is None else set(members)
    with open(path, 'rb') as f:
        first = _line(f)
        v2 = first == archive.FORMAT_V2
        header = archive._HEADER.fullmatch(('' if v2 else first) + ''.join(_line(f) for _ in range(7 if v2 else 6)))
        if not header:
            raise ValueError('Invalid archive header')
        _, _, links, count, digest, _ = header.groups()
        links = json.loads(links)
        if not isinstance(links, list) or not all(isinstance(s, str) for s in links):
            raise ValueError('Invalid header links')
        total = int(count)
        if not 1 <= total <= MAX_MEMBERS:
            raise ValueError('Invalid or excessive member count')
        length = max(1, os.fstat(f.fileno()).st_size)
        for i in range(1, total + 1):
            check_cancel(cancel)
            fields = ''.join(_line(f) for _ in range(7 if v2 else 5))
            payload_field = 'payload' if v2 else 'contents'
            match = (archive._BLOCK_V2 if v2 else archive._BLOCK).fullmatch(
                fields + f'{payload_field} = ""\n' + archive.END_FILE + '\n'
            )
            if not match:
                raise ValueError(f'Invalid file block {i}/{total}')
            idx, n, identifier, sha, directory, name = match.groups()[:6]
            if (int(idx), int(n), int(identifier)) != (i, total, i):
                raise ValueError('Invalid file sequence')
            member = archive.validate_member(directory, name)
            names.append(member)
            codec, size = (match.group(7), int(match.group(8))) if v2 else ('store', None)
            if v2 and (size > MAX_FILE or total_bytes + size > MAX_TOTAL):
                raise ValueError('Uncompressed size limit exceeded')
            status_cb('Verifying: ' + member)
            digest_file = hashlib.sha256()
            temp = Path(stage) / str(i) if stage is not None and (selection is None or member in selection) else None
            with temp.open('wb') if temp else nullcontext(None) as out:

                def sink(data):
                    digest_file.update(data)
                    combined.update(data)
                    if out is not None:
                        out.write(data)
                    progress_cb(min(99, f.tell() / length * 100))

                decoder = _Decoder(codec, size, sink, cancel)
                packed_bytes += _payload(f, (payload_field + ' = "').encode('ascii'), decoder.feed, cancel)
                decoder.finish()
                if out is not None:
                    # Staged files are later published by renaming them.
                    out.flush()
                    os.fsync(out.fileno())
            if digest_file.hexdigest() != sha.lower():
                raise ValueError('File hash mismatch: ' + member)
            if _line(f) != archive.END_FILE + '\n':
                raise ValueError('Missing file end marker')
            total_bytes += decoder.count
            records.append(StagedMember(directory, name, decoder.count, sha.lower(), temp))
        tail = f.readline(MAX_LINE + 1)
        end = archive.END_DATA.encode('ascii')
        if tail not in (end, end + b'\n', end + b'\r\n'):
            raise ValueError('Missing archive end marker')
        carry = b''
        while True:
            check_cancel(cancel)
            tail = f.read(CHUNK)
            if not tail:
                if carry:
                    raise ValueError('Unexpected trailing data')
                break
            tail = carry + tail
            carry = b'\r' if tail.endswith(b'\r') else b''
            if carry:
                tail = tail[:-1]
            if tail.replace(b'\r\n', b'\n').strip(b'\n'):
                raise ValueError('Unexpected trailing data')
    archive._check_collisions(names)
    if combined.hexdigest() != digest.lower():
        raise ValueError('Global data hash mismatch')
    if selection is not None and (not selection or not selection.issubset(names)):
        raise ValueError('Unknown or empty member selection')
    progress_cb(100)
    return archive.ArchiveInfo(total, total_bytes, combined.hexdigest(), packed_bytes, 2 if v2 else 1), records


def verify_file(path, **kwargs):
    return scan(path, **kwargs)[0]


def hash_file(path, cancel=lambda: False):
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            check_cancel(cancel)
            chunk = f.read(CHUNK)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)


def _staging_parent(dest):
    """Nearest existing folder at or above ``dest``: same volume as the targets."""
    current = os.path.abspath(dest)
    if os.path.islink(current):
        raise ValueError('Destination is a symbolic link')
    while not os.path.isdir(current):
        if os.path.lexists(current):
            raise ValueError('Not a directory: ' + current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return current


def _publish_staged(temp, target, cancel):
    """Move a verified staged file into place; copy only across volumes."""
    try:
        fileio.publish(str(temp), target, overwrite=False)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        # A mount point inside the destination: fall back to a verified copy.
        with atomic_output(target, overwrite=False) as out, temp.open('rb') as source:
            while True:
                check_cancel(cancel)
                chunk = source.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)


def extract_file(path, dest, *, members=None, progress_cb=archive._noop, status_cb=archive._noop, cancel=lambda: False):
    """Verify into hidden staging on the destination volume, preflight, then
    publish per file by renaming. Nothing is created in ``dest`` unless the
    whole archive verified and the destination preflight passed."""
    result = archive.ExtractResult()
    with tempfile.TemporaryDirectory(prefix='.p16archiv-stage-', dir=_staging_parent(dest)) as stage:
        _, records = scan(
            path,
            stage=stage,
            members=members,
            cancel=cancel,
            progress_cb=lambda p: progress_cb(p * 0.65),
            status_cb=status_cb,
        )
        pending = []
        for r in records:
            if r.temp is None:
                continue
            check_cancel(cancel)
            target = archive.safe_extract_path(dest, r.directory, r.name)
            require_distinct(path, target)
            root = os.path.realpath(dest)
            parent = os.path.dirname(target)
            while True:
                if os.path.lexists(parent) and not os.path.isdir(parent):
                    raise ValueError('Not a directory: ' + parent)
                if parent == root:
                    break
                parent = os.path.dirname(parent)
            if os.path.lexists(target):
                if (
                    not stat.S_ISREG(os.stat(target).st_mode)
                    or os.path.getsize(target) != r.size
                    or hash_file(target, cancel) != r.sha256
                ):
                    raise FileExistsError('Different file already exists: ' + target)
                result.reused += 1
            else:
                pending.append(r)
        for i, r in enumerate(pending, 1):
            check_cancel(cancel)
            target = archive.safe_extract_path(dest, r.directory, r.name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            status_cb('Extracting: ' + r.path)
            _publish_staged(r.temp, target, cancel)
            result.extracted += 1
            progress_cb(65 + i / len(pending) * 35)
    progress_cb(100)
    return result
