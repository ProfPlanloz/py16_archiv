"""Bounded, regular-file-only ZIP/TAR interchange. Never use extractall()."""

from __future__ import annotations

import bz2
import zlib
import hashlib
import io
import lzma
import posixpath
import stat
import tarfile
import zipfile

from . import archive
from .compression import MAX_FILE, MAX_TOTAL, normalize_mode

FORMATS = ('p16archiv', 'zip', 'tar', 'tar.gz', 'tar.bz2', 'tar.xz')
MAX_MEMBERS = 100_000
# Allow headers, padding and compression overhead in addition to file data.
MAX_CONTAINER = MAX_TOTAL + 128 * 1024 * 1024
FILE_TYPES = [
    ('Supported archives', '*.p16archiv *.zip *.tar *.tar.gz *.tgz *.tar.bz2 *.tbz2 *.tar.xz *.txz'),
    ('P16 archives', '*.p16archiv'),
    ('ZIP', '*.zip'),
    ('TAR', '*.tar'),
    ('TAR gzip', '*.tar.gz'),
    ('TAR bzip2', '*.tar.bz2'),
    ('TAR xz', '*.tar.xz'),
    ('All files', '*'),
]


def format_for(path, *, strict=False):
    name = str(path).lower()
    for suffix, fmt in (
        ('.tar.gz', 'tar.gz'),
        ('.tgz', 'tar.gz'),
        ('.tar.bz2', 'tar.bz2'),
        ('.tbz2', 'tar.bz2'),
        ('.tar.xz', 'tar.xz'),
        ('.txz', 'tar.xz'),
        ('.tar', 'tar'),
        ('.zip', 'zip'),
        ('.p16archiv', 'p16archiv'),
    ):
        if name.endswith(suffix):
            return fmt
    if name.endswith(('.7z', '.rar', '.p16xarc7d')) or strict:
        raise ValueError('Unsupported archive extension; use P16, ZIP or TAR (decrypt encrypted archives first)')
    return 'p16archiv'  # historical API permits extensionless native files


def _name(raw, directory=False):
    # Standard tar tools often prefix paths with ./; never strip absolute paths or .. .
    while raw.startswith('./'):
        raw = raw[2:]
    if directory and raw in ('', '.'):
        return None
    if directory and raw.endswith('/'):
        raw = raw[:-1]
    folder, name = posixpath.split(raw)
    folder = folder + '/' if folder else ''
    if folder + name != raw:
        raise ValueError('Unsafe archive path: ' + repr(raw))
    archive.validate_member(folder, name)
    return raw


class _Reader:
    def __init__(self):
        self.records = []
        self.dirs = set()
        self.names = set()
        self.total = 0
        self.count = 0

    def member(self, raw, size, directory=False):
        self.count += 1
        if self.count > MAX_MEMBERS:
            raise ValueError('Too many archive entries')
        name = _name(raw, directory)
        if directory:
            if size or (name is not None and name in self.dirs):
                raise ValueError('Invalid or duplicate directory: ' + repr(raw))
            if name is not None:
                self.dirs.add(name)
            return None
        if name in self.names:
            raise ValueError('Duplicate archive member: ' + name)
        self.names.add(name)
        if size < 0 or size > MAX_FILE or self.total + size > MAX_TOTAL:
            raise ValueError('Uncompressed size limit exceeded')
        self.total += size
        return name

    def add(self, name, size, handle, codec, packed):
        data = handle.read(size + 1)
        if len(data) != size:
            raise ValueError('Member size mismatch: ' + name)
        folder, filename = posixpath.split(name)
        self.records.append(
            archive.FileRecord(
                folder + '/' if folder else '', filename, data, hashlib.sha256(data).hexdigest(), codec, packed
            )
        )

    def finish(self):
        archive._check_collisions(self.names)
        # Check directory spelling and file/directory conflicts in linear path passes.
        spellings = {}
        files = {p.casefold() for p in self.names}
        for path in self.names | self.dirs:
            parts = path.split('/')
            for i in range(1, len(parts) + 1):
                prefix = '/'.join(parts[:i])
                key = prefix.casefold()
                if spellings.setdefault(key, prefix) != prefix:
                    raise ValueError('Conflicting path capitalization: ' + path)
                if key in files and (i < len(parts) or path in self.dirs):
                    raise ValueError('File/directory collision: ' + path)
        if not self.records:
            raise ValueError('Archive contains no regular files; empty directories are not stored')
        digest = hashlib.sha256()
        for rec in self.records:
            digest.update(rec.contents)
        info = archive.ArchiveInfo(
            len(self.records),
            self.total,
            digest.hexdigest(),
            None if any(r.packed_size is None for r in self.records) else sum(r.packed_size for r in self.records),
            0,
        )
        return self.records, info


def _read_zip(data, reader):
    codecs = {
        zipfile.ZIP_STORED: 'store',
        zipfile.ZIP_DEFLATED: 'deflate',
        zipfile.ZIP_BZIP2: 'bzip2',
        zipfile.ZIP_LZMA: 'lzma',
    }
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for item in z.infolist():
            mode = stat.S_IFMT(item.external_attr >> 16) if item.create_system == 3 else 0
            directory = item.is_dir()
            if item.flag_bits & 1:
                raise ValueError('Encrypted ZIP members are not supported')
            if '\x00' in item.orig_filename or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
                raise ValueError('Non-regular ZIP member: ' + item.orig_filename)
            if item.compress_type not in codecs:
                raise ValueError('Unsupported ZIP compression method')
            name = reader.member(item.orig_filename, item.file_size, directory)
            with z.open(item) as f:
                if name is None:
                    if f.read(1):
                        raise ValueError('Unexpected directory payload')
                else:
                    reader.add(name, item.file_size, f, codecs[item.compress_type], item.compress_size)


def _read_tar(data, fmt, reader):
    if fmt != 'tar':
        # Decode a single complete stream, bound expanded size and XZ dictionary memory.
        if fmt == 'tar.gz':
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            result = decoder.decompress(data, MAX_CONTAINER + 1)
            trailing = decoder.unused_data
            if decoder.unconsumed_tail:
                raise ValueError('Expanded TAR container exceeds size limit')
            # gzip permits zero padding after the member.
            if trailing and any(trailing):
                raise ValueError('Unexpected trailing gzip data or concatenated members')
        else:
            decoder = (
                bz2.BZ2Decompressor()
                if fmt == 'tar.bz2'
                else lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128 * 1024**2)
            )
            result = decoder.decompress(data, max_length=MAX_CONTAINER + 1)
            trailing = decoder.unused_data
            # XZ permits zero padding in multiples of four bytes.
            if trailing and (fmt != 'tar.xz' or len(trailing) % 4 or any(trailing)):
                raise ValueError('Unexpected trailing compressed TAR data')
        if len(result) > MAX_CONTAINER or not decoder.eof:
            raise ValueError('Incomplete or oversized compressed TAR stream')
        data = result
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as t:
        for item in t:
            if not (item.isdir() or item.type in (tarfile.REGTYPE, tarfile.AREGTYPE)) or item.issparse():
                raise ValueError('Non-regular TAR member: ' + item.name)
            name = reader.member(item.name, item.size, item.isdir())
            if name is not None:
                with t.extractfile(item) as f:
                    reader.add(
                        name, item.size, f, 'store' if fmt == 'tar' else fmt[4:], item.size if fmt == 'tar' else None
                    )
        tail = data[t.offset :]
        if len(tail) < 1024 or len(tail) % 512 or any(tail):
            raise ValueError('Missing TAR end markers or unexpected trailing data')


def read_external(data, fmt):
    if len(data) > MAX_CONTAINER:
        raise ValueError('Archive container exceeds size limit')
    reader = _Reader()
    if fmt == 'zip':
        _read_zip(data, reader)
    elif fmt in FORMATS[2:]:
        _read_tar(data, fmt, reader)
    else:
        raise ValueError('Unsupported external archive format')
    return reader.finish()


def write_external(records, fmt, compression='auto'):
    """Export regular file bytes and paths; verify the result before publication."""
    compression = normalize_mode(compression)
    records = tuple(records)
    if not records or len(records) > MAX_MEMBERS:
        raise ValueError('Archive must contain 1–100000 regular files')
    archive._check_collisions([archive.validate_member(r.file_dir, r.file_name) for r in records])
    if any(len(r.contents) > MAX_FILE for r in records) or sum(len(r.contents) for r in records) > MAX_TOTAL:
        raise ValueError('Uncompressed size limit exceeded')
    stream = io.BytesIO()
    if fmt == 'zip':
        method = {
            'auto': zipfile.ZIP_DEFLATED,
            'store': zipfile.ZIP_STORED,
            'zlib': zipfile.ZIP_DEFLATED,
            'lzma': zipfile.ZIP_LZMA,
            'bzip2': zipfile.ZIP_BZIP2,
        }[compression.lower()]
        with zipfile.ZipFile(stream, 'w', compression=method) as z:
            for r in records:
                item = zipfile.ZipInfo(r.path)
                item.create_system = 3
                item.external_attr = (stat.S_IFREG | 0o644) << 16
                z.writestr(item, r.contents, compress_type=method)
    elif fmt in FORMATS[2:]:
        with tarfile.open(
            fileobj=stream,
            mode={'tar': 'w:', 'tar.gz': 'w:gz', 'tar.bz2': 'w:bz2', 'tar.xz': 'w:xz'}[fmt],
            format=tarfile.PAX_FORMAT,
        ) as t:
            for r in records:
                item = tarfile.TarInfo(r.path)
                item.size = len(r.contents)
                item.mode = 0o644
                t.addfile(item, io.BytesIO(r.contents))
    else:
        raise ValueError('Unsupported export format')
    data = stream.getvalue()
    result, info = read_external(data, fmt)
    if {r.path: r.stored_hash for r in result} != {r.path: hashlib.sha256(r.contents).hexdigest() for r in records}:
        raise ValueError('Export verification failed')
    return data, result, info
