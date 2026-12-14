"""Native writer that streams straight into the output folder. Payload bytes
never accumulate in memory and the archive is never copied."""

from __future__ import annotations

import base64
import bz2
import datetime
import hashlib
import json
import lzma
import os
import posixpath
import stat
import tempfile
import time
import zlib
from contextlib import nullcontext
from pathlib import Path

from . import archive, streaming
from .compression import (
    normalize_mode,
    MAX_FILE,
    MAX_TOTAL,
    AUTO_SAMPLE_SIZE,
    AUTO_ANCHOR_SIZE,
    RepeatScanner,
    anchor_offsets,
    looks_incompressible,
    sample_offsets,
)
from .fileio import atomic_file, require_distinct

CHUNK = streaming.CHUNK


class _Base64Writer:
    """Stream Base64 to ``out``; padding appears only at the actual end."""

    def __init__(self, out):
        self.out, self.pending = out, b''

    def write(self, data):
        data = self.pending + data
        cut = len(data) - len(data) % 3
        if cut:
            self.out.write(base64.b64encode(data[:cut]))
        self.pending = data[cut:]

    def close(self):
        if self.pending:
            self.out.write(base64.b64encode(self.pending))
        self.pending = b''


def _compressor(codec):
    return {
        'zlib': lambda: zlib.compressobj(6),
        'bzip2': lambda: bz2.BZ2Compressor(9),
        'lzma': lambda: lzma.LZMACompressor(preset=6),
    }[codec]()


class _Candidate:
    """AUTO candidate written to staging; dropped once it cannot beat STORE."""

    def __init__(self, codec, folder, limit):
        self.codec, self.limit, self.size = codec, limit, 0
        self.path = Path(folder) / codec
        self.obj = _compressor(codec)
        self.handle = self.path.open('wb')

    def _emit(self, data):
        if self.handle is None or not data:
            return
        self.size += len(data)
        if self.size > self.limit:
            # Output never shrinks, so it can no longer be smaller than STORE.
            self.drop()
            return
        self.handle.write(data)

    def feed(self, chunk):
        if self.handle is not None:
            self._emit(self.obj.compress(chunk))

    def finish(self):
        if self.handle is not None:
            self._emit(self.obj.flush())
        if self.handle is not None:
            self.handle.close()
            self.handle = None
            return True
        return False

    def drop(self):
        if self.handle is not None:
            self.handle.close()
            self.handle = None
        self.path.unlink(missing_ok=True)


def _incompressible(source, size, cancel):
    """AUTO pre-check on disk, identical to compression.auto_should_store."""
    offsets = sample_offsets(size)
    if not offsets:
        return False
    with open(source, 'rb') as handle:

        def piece(offset, length):
            handle.seek(offset)
            data = handle.read(length)
            if len(data) != length:
                raise ValueError('Source changed: ' + str(source))
            return data

        if not looks_incompressible([piece(o, AUTO_SAMPLE_SIZE) for o in offsets]):
            return False
        scanner = RepeatScanner([(o, piece(o, AUTO_ANCHOR_SIZE)) for o in anchor_offsets(size)])
        handle.seek(0)
        while not scanner.found:
            streaming.check_cancel(cancel)
            block = handle.read(1024 * 1024)
            if not block:
                break
            scanner.feed(block)
    return not scanner.found


def _read_source(source, size, cancel, consume, on_chunk=lambda n: None):
    """Read one regular source file once; reject changes during the read."""
    digest = hashlib.sha256()
    actual = 0
    with open(source, 'rb') as src:
        before = os.fstat(src.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size != size:
            raise ValueError('Source changed: ' + str(source))
        while True:
            streaming.check_cancel(cancel)
            data = src.read(CHUNK)
            if not data:
                break
            actual += len(data)
            if actual > size:
                raise ValueError('Source grew during packing: ' + str(source))
            digest.update(data)
            consume(data)
            on_chunk(len(data))
        after = os.fstat(src.fileno())
    if actual != size or (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('Source changed during packing: ' + str(source))
    return digest


def pack_file(
    entries,
    output,
    author='',
    note='',
    links=None,
    *,
    compression='auto',
    overwrite=False,
    deduplicate=False,
    progress_cb=archive._noop,
    status_cb=archive._noop,
    cancel=lambda: False,
    metrics_cb=archive._noop,
):
    """Write V1 STORE or V2 straight into a temporary file beside ``output``.

    Each source is read once while hashing (AUTO re-reads a member only when
    STORE wins, and checks it is unchanged). Fixed-length hash placeholders are
    filled in afterwards, the complete file is verified, then published by
    renaming it; nothing is copied. Cancellation never publishes an incomplete
    archive. V2 retains the existing decoded-size limits. Metrics describe the
    first source read only.
    """
    mode = normalize_mode(compression)
    entries = list(entries)
    if not 1 <= len(entries) <= streaming.MAX_MEMBERS:
        raise ValueError('Invalid or excessive member count')
    names = set()
    registry = archive._UniqueNames()
    prepared = []
    expected = 0
    for source, name in entries:
        streaming.check_cancel(cancel)
        require_distinct(source, output)
        if os.path.islink(source) or not stat.S_ISREG(os.stat(source).st_mode):
            raise ValueError('Not a regular source file: ' + str(source))
        if deduplicate:
            name = registry.unique(archive.norm_arcname(name))
        directory, filename = posixpath.split(name)
        directory = directory + '/' if directory else ''
        if directory + filename != name:
            raise ValueError('Invalid archive path: ' + name)
        archive.validate_member(directory, filename)
        if name in names:
            raise ValueError('Duplicate archive member: ' + name)
        names.add(name)
        registry.add(name)
        size = os.stat(source).st_size
        if mode != 'store' and size > MAX_FILE:
            raise ValueError('Uncompressed member limit exceeded')
        expected += size
        prepared.append((source, directory, filename, size))
    archive._check_collisions(names)
    if mode != 'store' and expected > MAX_TOTAL:
        raise ValueError('Uncompressed archive limit exceeded')
    if not overwrite and os.path.lexists(output):
        raise FileExistsError(str(output))
    links = [s.strip() for s in (links or []) if s.strip()]
    combined = hashlib.sha256()
    processed = 0
    started = time.monotonic()
    count = len(prepared)
    placeholder = b'0' * 64
    folder = os.path.dirname(os.path.abspath(output))

    def patch(out, position, digest):
        end = out.tell()
        out.seek(position)
        out.write(digest.hexdigest().encode('ascii'))
        out.seek(end)

    with (
        atomic_file(output, overwrite=overwrite) as target,
        tempfile.TemporaryDirectory(prefix='.p16pack-', dir=folder) if mode == 'auto' else nullcontext() as staging,
    ):
        out = target.file
        out.write(
            (
                ('' if mode == 'store' else archive.FORMAT_V2) + '###### head ######\n'
                f'author = {json.dumps(author, ensure_ascii=False)}\n'
                f'creation date = {json.dumps(datetime.date.today().isoformat())}\n'
                f'links = {json.dumps(links)}\ndirectory numbers = {count}\n'
                'data hash = "'
            ).encode('utf-8')
        )
        data_hash_at = out.tell()
        out.write(placeholder + f'"\nnote = {json.dumps(note, ensure_ascii=False)}\n'.encode('utf-8'))
        for i, (source, directory, name, size) in enumerate(prepared, 1):
            streaming.check_cancel(cancel)
            status_cb(f'Reading {i}/{count}: {directory}{name}')
            progress = {'actual': 0}

            def on_chunk(n, size=size, i=i):
                nonlocal processed
                processed += n
                progress['actual'] += n
                rate = processed / max(time.monotonic() - started, 1e-6)
                metrics_cb(
                    {
                        'bytes': processed,
                        'total_bytes': expected,
                        'bytes_per_second': rate,
                        'read_eta_seconds': max(0, expected - processed) / rate,
                    }
                )
                progress_cb(70 * ((i - 1) + 0.4 * progress['actual'] / max(1, size)) / count)

            out.write(f'###### {i}/{count} ######\nid = {i}\nhash = "'.encode('ascii'))
            hash_at = out.tell()
            out.write(placeholder + f'"\ndirectory = "{directory}"\nname = "{name}"\n'.encode('utf-8'))
            if mode != 'auto':
                # STORE or one fixed codec: hash, compress and encode in one pass.
                out.write(
                    b'contents = "'
                    if mode == 'store'
                    else f'compression = "{mode}"\nsize = {size}\npayload = "'.encode('ascii')
                )
                writer = _Base64Writer(out)
                obj = None if mode == 'store' else _compressor(mode)
                consume = writer.write if obj is None else (lambda chunk: writer.write(obj.compress(chunk)))
                digest = _read_source(
                    source, size, cancel, lambda chunk: (combined.update(chunk), consume(chunk)), on_chunk
                )
                if obj is not None:
                    writer.write(obj.flush())
                writer.close()
            elif _incompressible(source, size, cancel):
                # AUTO pre-check: large and incompressible, store in one pass.
                status_cb(f'Storing {i}/{count} (already compressed)')
                out.write(f'compression = "store"\nsize = {size}\npayload = "'.encode('ascii'))
                writer = _Base64Writer(out)
                digest = _read_source(
                    source, size, cancel, lambda chunk: (combined.update(chunk), writer.write(chunk)), on_chunk
                )
                writer.close()
            else:
                candidates = [_Candidate(codec, staging, size) for codec in ('zlib', 'bzip2', 'lzma')]
                try:
                    status_cb(f'Compressing {i}/{count}')

                    def feed(chunk):
                        combined.update(chunk)
                        for candidate in candidates:
                            candidate.feed(chunk)

                    digest = _read_source(source, size, cancel, feed, on_chunk)
                    chosen, best = 'store', size
                    for candidate in candidates:
                        if candidate.finish() and candidate.size < best:
                            chosen, best = candidate.codec, candidate.size
                    out.write(f'compression = "{chosen}"\nsize = {size}\npayload = "'.encode('ascii'))
                    writer = _Base64Writer(out)
                    if chosen == 'store':
                        again = _read_source(source, size, cancel, writer.write)
                        if again.digest() != digest.digest():
                            raise ValueError('Source changed during packing: ' + str(source))
                    else:
                        with next(c for c in candidates if c.codec == chosen).path.open('rb') as packed:
                            while True:
                                streaming.check_cancel(cancel)
                                block = packed.read(CHUNK)
                                if not block:
                                    break
                                writer.write(block)
                    writer.close()
                finally:
                    for candidate in candidates:
                        candidate.drop()
            out.write(('"\n' + archive.END_FILE + '\n').encode('ascii'))
            patch(out, hash_at, digest)
            progress_cb(70 * i / count)
        out.write(archive.END_DATA.encode('ascii'))
        patch(out, data_hash_at, combined)
        out.flush()
        status_cb('Verifying archive…')
        info = streaming.verify_file(target.temp, cancel=cancel, progress_cb=lambda p: progress_cb(70 + p * 0.25))
        streaming.check_cancel(cancel)
        status_cb('Publishing verified archive…')
    progress_cb(100)
    return info
