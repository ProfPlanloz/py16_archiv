"""GUI-independent working copy for the Archive Explorer."""

from dataclasses import dataclass, replace
import hashlib
import json
import os
import posixpath
from pathlib import Path

from . import archive, formats
from .fileio import atomic_output, require_distinct

PREVIEW_LIMIT = 64 * 1024
HEX_LIMIT = 512


@dataclass(frozen=True)
class Metadata:
    author: str
    note: str
    links: tuple
    creation_date: str


def _header_value(value):
    # Legacy archives sometimes wrote literal quotes/backslashes. Read those
    # as-is when the value is not a valid JSON string.
    try:
        return json.loads('"' + value + '"')
    except ValueError:
        return value


def _member(path):
    directory, name = posixpath.split(path)
    directory = directory + '/' if directory else ''
    if directory + name != path:
        raise ValueError('Unsafe archive member: ' + path)
    archive.validate_member(directory, name)
    return directory, name


def preview(record):
    """Never execute or render active file content. Limit displayed data."""
    data = record.contents
    sample = data[:PREVIEW_LIMIT]
    try:
        # Avoid treating a cut-off UTF-8 character at the preview boundary as binary.
        import codecs

        text = codecs.getincrementaldecoder('utf-8-sig')().decode(sample, final=len(data) <= PREVIEW_LIMIT)
        if any(ord(c) < 32 and c not in '\n\r\t' for c in text):
            raise ValueError('Binary data')
        return ('Text (UTF-8)', text + ('\n\n[Preview truncated at 64 KiB]' if len(data) > PREVIEW_LIMIT else ''))
    except (UnicodeError, ValueError):
        lines = []
        for i in range(0, min(len(data), HEX_LIMIT), 16):
            part = data[i : i + 16]
            lines.append(
                f'{i:08X}  {part.hex(" ").upper():47}  ' + ''.join(chr(b) if 32 <= b < 127 else '.' for b in part)
            )
        return (
            'Binary (hex)',
            '\n'.join(lines) + ('\n\n[Preview truncated at 512 bytes]' if len(data) > HEX_LIMIT else ''),
        )


class ArchiveDocument:
    """A fully verified snapshot. Edits do not touch the source archive."""

    def __init__(self, content, *, source=None, fingerprint=None):
        records, self.info = archive._read_records(content)
        header = archive._HEADER.match(
            content.replace('\r\n', '\n'), len(archive.FORMAT_V2) if self.info.format_version == 2 else 0
        )
        author, date, links, _, _, note = header.groups()
        self.metadata = Metadata(
            _header_value(author), _header_value(note), tuple(json.loads(links)), _header_value(date)
        )
        self._records = {r.path: r for r in records}
        self.source = os.path.abspath(source) if source else None
        self.fingerprint = fingerprint
        self.dirty = False
        self.source_format = "p16archiv"

    @classmethod
    def open(cls, path):
        fmt = formats.format_for(path)
        with open(path, 'rb') as handle:
            data = handle.read() if fmt == 'p16archiv' else handle.read(formats.MAX_CONTAINER + 1)
        fingerprint = hashlib.sha256(data).digest()
        if fmt == 'p16archiv':
            return cls(data.decode('utf-8'), source=path, fingerprint=fingerprint)
        records, info = formats.read_external(data, fmt)
        return cls._external(records, info, path, fingerprint, fmt)

    @classmethod
    def _external(cls, records, info, path, fingerprint, fmt):
        doc = cls.__new__(cls)
        doc.info = info
        doc.metadata = Metadata('', '', (), '')
        doc._records = {r.path: r for r in records}
        doc.source = os.path.abspath(path)
        doc.fingerprint = fingerprint
        doc.dirty = False
        doc.source_format = fmt
        return doc

    @property
    def records(self):
        return tuple(self._records.values())

    def get(self, name):
        return self._records[name]

    def matching(self, query=''):
        query = query.casefold().strip()
        return tuple(r for r in self.records if query in r.path.casefold())

    def rename(self, old, new):
        self.get(old)  # KeyError for unknown members
        directory, name = _member(new)
        if old == new:
            return
        archive._check_collisions([new if p == old else p for p in self._records])
        self._records = {
            new if p == old else p: replace(r, file_dir=directory, file_name=name) if p == old else r
            for p, r in self._records.items()
        }
        self.dirty = True

    def remove(self, names):
        names = set(names)
        if not names.issubset(self._records):
            raise KeyError('Unknown member')
        if names:
            self._records = {p: r for p, r in self._records.items() if p not in names}
            self.dirty = True

    def add(self, entries):
        """Add a batch of (disk path, archive path) pairs, all or none."""
        entries = list(entries)
        archive._check_collisions([*self._records, *(p for _, p in entries)])
        staged = {}
        for source, path in entries:
            directory, name = _member(path)
            if not os.path.isfile(source) or os.path.islink(source):
                raise ValueError('Not a regular source file: ' + str(source))
            data = Path(source).read_bytes()
            staged[path] = archive.FileRecord(directory, name, data, hashlib.sha256(data).hexdigest(), 'store', None)
        if staged:
            self._records.update(staged)
            self.dirty = True

    def edit_metadata(self, author, note, links):
        links = tuple(links)
        if not isinstance(author, str) or not isinstance(note, str) or not all(isinstance(s, str) for s in links):
            raise ValueError('Invalid metadata')
        meta = replace(self.metadata, author=author, note=note, links=tuple(links))
        if meta != self.metadata:
            self.metadata = meta
            self.dirty = True

    def serialize(self, compression='auto'):
        meta = self.metadata
        return archive._build_members(
            ((r.path, r.contents) for r in self.records),
            len(self._records),
            meta.author,
            meta.note,
            list(meta.links),
            meta.creation_date,
            compression=compression,
        )

    def extract(self, names, dest):
        names = set(names)
        if not names or not names.issubset(self._records):
            raise ValueError('Select at least one valid file')
        return archive.extract_records((r for r in self.records if r.path in names), dest)

    def verify(self):
        """Verify the on-disk source again; pending edits are not saved."""
        if not self.source:
            raise ValueError('No source archive')
        if self.source_format == 'p16archiv':
            return archive.verify_archive(Path(self.source).read_text(encoding='utf-8'))
        return ArchiveDocument.open(self.source).info

    def save(self, path, compression='auto', *, overwrite=False):
        """Validate output before publishing; return a clean snapshot.

        ZIP/TAR exports retain regular file paths and bytes only, not metadata.
        The output suffix selects the format.
        """
        path = os.path.abspath(path)
        same = self.source and os.path.normcase(path) == os.path.normcase(self.source)
        if self.source and not same and os.path.exists(self.source):
            require_distinct(self.source, path)
        fmt = formats.format_for(path)
        if fmt == 'p16archiv':
            content = self.serialize(compression)
            data = content.encode('utf-8')
            result = ArchiveDocument(content, source=path, fingerprint=hashlib.sha256(data).digest())
        else:
            data, records, info = formats.write_external(self.records, fmt, compression)
            result = self._external(records, info, path, hashlib.sha256(data).digest(), fmt)
        if same:
            if not overwrite:
                raise FileExistsError('Explicit confirmation required to replace the source archive')
            if hashlib.sha256(Path(path).read_bytes()).digest() != self.fingerprint:
                raise ValueError('Source archive changed on disk; use Save As to a new file')
        with atomic_output(path, overwrite=overwrite) as out:
            out.write(data)
        return result
