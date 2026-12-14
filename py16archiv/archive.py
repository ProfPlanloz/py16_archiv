"""Core .p16archiv format: building, parsing and safe extraction.

This module is GUI-independent. Aside from the explicit file reads in
``build_archive`` and the explicit writes in ``extract_archive`` it is free of
side effects, so it can be driven headless or exercised in unit tests.
"""

from __future__ import annotations

import base64
import binascii
import stat
import datetime
import hashlib
import json
import os
import posixpath
import re
from dataclasses import dataclass, field
from .fileio import atomic_output
from .compression import normalize_mode, encode, decode, MAX_FILE, MAX_TOTAL
from typing import Callable, Iterator, List, Optional, Sequence, Set, Tuple

# --- Format constants --------------------------------------------------------
END_FILE = ">>>>>>END FILE<<<<<<"
END_DATA = ">>>>>>END DATA<<<<<<"
FORMAT_V2 = "# P16ARCHIV v2\n"

_HEADER = re.compile(
    r'###### head ######\n'
    r'author = "([^\r\n]*)"\n'
    r'creation date = "([^\r\n]*)"\n'
    r'links = (.*)\n'
    r'directory numbers = ([0-9]+)\n'
    r'data hash = "([0-9a-fA-F]{64})"\n'
    r'note = "([^\r\n]*)"\n'
)
_BLOCK = re.compile(
    r'###### ([0-9]+)/([0-9]+) ######\n'
    r'id = ([0-9]+)\n'
    r'hash = "([0-9a-fA-F]{64})"\n'
    r'directory = "([^"\r\n]*)"\n'
    r'name = "([^"\r\n]*)"\n'
    r'contents = "([A-Za-z0-9+/=]*)"\n' + re.escape(END_FILE) + r'\n'
)

# V2 uses a distinct payload field so older parsers do not mistake compressed
# bytes for original file contents.
_BLOCK_V2 = re.compile(
    _BLOCK.pattern.replace(
        r'contents = "([A-Za-z0-9+/=]*)"',
        r'compression = "(store|zlib|lzma|bzip2)"\nsize = ([0-9]+)\npayload = "([A-Za-z0-9+/=]*)"',
    )
)

# An entry is a (source_path_on_disk, archive_member_name) pair.
Entry = Tuple[str, str]

# Progress/status callbacks. Progress receives a 0..100 float.
ProgressCB = Callable[[float], None]
StatusCB = Callable[[str], None]


def _noop(*_args, **_kwargs) -> None:
    """Default callback that does nothing."""


# --- Path safety -------------------------------------------------------------
def norm_arcname(arcname: str) -> str:
    """Normalise an archive member name.

    Forces POSIX separators and strips leading separators, drive letters and
    any ``..`` segments. This is the first line of defence against zip-slip,
    applied while packing so that stored names are already clean.
    """
    arcname = arcname.replace("\\", "/")
    arcname = re.sub(r"^[A-Za-z]:", "", arcname)  # C:/... -> /...
    parts = [p for p in arcname.split("/") if p not in ("", ".", "..")]
    return "/".join(parts)


def validate_member(file_dir: str, file_name: str) -> str:
    """Validate a portable, relative member name without normalising it."""
    name = file_dir + file_name
    if (
        not file_name
        or '/' in file_name
        or (file_dir and not file_dir.endswith('/'))
        or any(c in name for c in '\\:<>"|?*')
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise ValueError(f"Unsafe archive member: {name!r}")
    for part in name.split('/'):
        if (
            part in ('', '.', '..')
            or part.endswith((' ', '.'))
            or re.fullmatch(r'(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', part.split('.')[0])
        ):
            raise ValueError(f"Unsafe archive member: {name!r}")
    return name


def safe_extract_path(dest_dir: str, file_dir: str, file_name: str) -> str:
    name = validate_member(file_dir, file_name)
    if os.path.islink(dest_dir):
        raise ValueError('Destination is a symbolic link')
    root = os.path.realpath(dest_dir)
    target = root
    for part in name.split('/'):
        target = os.path.join(target, part)
        if os.path.islink(target) or (
            hasattr(os.path, 'isjunction') and os.path.isjunction(target)
        ):  # novermin (guarded, 3.12+)
            raise ValueError('Symbolic link or junction blocked: ' + name)
    if os.path.commonpath([root, os.path.realpath(target)]) != root:
        raise ValueError('Unsafe path blocked: ' + name)
    return target


# --- Data structures ---------------------------------------------------------
@dataclass
class FileRecord:
    """A single file parsed out of an archive."""

    file_dir: str
    file_name: str
    contents: bytes
    stored_hash: Optional[str]
    compression: str = "store"
    packed_size: Optional[int] = None

    @property
    def path(self) -> str:
        return self.file_dir + self.file_name


@dataclass
class ExtractResult:
    """Outcome of an extraction run, including any warnings."""

    extracted: int = 0
    integrity_failures: List[str] = field(default_factory=list)
    blocked_paths: List[str] = field(default_factory=list)
    reused: int = 0

    @property
    def had_warnings(self) -> bool:
        return bool(self.integrity_failures or self.blocked_paths)


# --- Building ----------------------------------------------------------------
class _UniqueNames:
    """Case-insensitive name registry with amortised O(1) collision handling.

    ``unique`` returns exactly what the original ``_deduplicate`` returned for
    the same sequence of names (smallest free ``name_N.ext``, N >= 2), but keeps
    the case-folded set and the last counter per name instead of rebuilding
    them on every call, which made large selections quadratic.
    """

    def __init__(self, names=()):
        self._folded: Set[str] = set()
        self._counters = {}
        for name in names:
            self.add(name)

    def __contains__(self, name: str) -> bool:
        return name.casefold() in self._folded

    def add(self, name: str) -> None:
        self._folded.add(name.casefold())

    def unique(self, arcname: str) -> str:
        key = arcname.casefold()
        if key not in self._folded:
            return arcname
        parent = posixpath.dirname(arcname)
        stem, dot, ext = posixpath.basename(arcname).partition(".")
        # Names are never released, so every counter below the last free one
        # stays taken; resuming there yields the same result as starting at 2.
        counter = self._counters.get(key, 1)
        while True:
            counter += 1
            candidate_name = f"{stem}_{counter}{dot}{ext}"
            candidate = posixpath.join(parent, candidate_name) if parent else candidate_name
            if candidate.casefold() not in self._folded:
                self._counters[key] = counter - 1
                return candidate


def _deduplicate(arcname: str, used: Set[str]) -> str:
    """Return ``arcname`` or a collision-free variant (``name_2.ext``, ...).

    Compatibility helper for a single lookup. It scans ``used`` on every call;
    loops over many names should keep one :class:`_UniqueNames` instead.
    """
    return _UniqueNames(used).unique(arcname)


def build_archive(
    entries: Sequence[Entry],
    author: str = "",
    note: str = "",
    links: Optional[Sequence[str]] = None,
    *,
    compression: str = "store",
    progress_cb: ProgressCB = _noop,
    status_cb: StatusCB = _noop,
) -> str:
    """Build the textual content of a .p16archiv from on-disk files.

    ``entries`` is a sequence of ``(source_path, archive_name)`` pairs. The
    archive name is the relative path stored inside the archive, which keeps the
    directory structure intact and lets same-named files coexist.
    """

    def source_records():
        for filepath, arcname in entries:
            try:
                with open(filepath, "rb") as handle:
                    data = handle.read() if normalize_mode(compression) == "store" else handle.read(MAX_FILE + 1)
            except OSError as exc:
                raise RuntimeError(f"File {filepath} could not be read.\nError: {exc}") from exc
            yield norm_arcname(arcname), data

    return _build_members(
        source_records(),
        len(entries),
        author,
        note,
        [link.strip() for link in (links or []) if link.strip()],
        datetime.date.today().isoformat(),
        compression=compression,
        deduplicate=True,
        progress_cb=progress_cb,
        status_cb=status_cb,
    )


def _build_members(
    members,
    total,
    author,
    note,
    links,
    creation_date,
    *,
    compression="store",
    deduplicate=False,
    progress_cb=_noop,
    status_cb=_noop,
):
    """Serialize in-memory or lazily supplied members using the same writer."""
    if not total:
        raise ValueError("No files selected.")
    compression = normalize_mode(compression)
    raw_total = 0
    links_json = json.dumps(links)
    file_blocks = []
    combined = hashlib.sha256()
    used = set()
    registry = _UniqueNames()
    for index, (arcname, data) in enumerate(members, start=1):
        status_cb(f"Processing file ({index}/{total}): {posixpath.basename(arcname)}")
        file_hash = hashlib.sha256(data).hexdigest()
        combined.update(data)
        unique = registry.unique(arcname) if deduplicate else arcname
        if unique in used:
            raise ValueError('Duplicate archive member: ' + unique)
        used.add(unique)
        registry.add(unique)
        file_dir, file_name = posixpath.split(unique)
        if file_dir:
            file_dir += "/"
        # Do not silently normalize absolute or malformed paths for editing.
        if file_dir + file_name != unique:
            raise ValueError('Unsafe archive member: ' + unique)
        validate_member(file_dir, file_name)
        raw_total += len(data)
        if compression != 'store' and raw_total > MAX_TOTAL:
            raise ValueError('Compressed archive exceeds 512 MiB of original data')
        codec, packed = encode(data, compression)
        encoded = base64.b64encode(packed).decode("ascii")
        payload = (
            f'contents = "{encoded}"\n'
            if compression == 'store'
            else f'compression = "{codec}"\nsize = {len(data)}\npayload = "{encoded}"\n'
        )
        file_blocks.append(
            f"###### {index}/{total} ######\n"
            f"id = {index}\n"
            f'hash = "{file_hash}"\n'
            f'directory = "{file_dir}"\n'
            f'name = "{file_name}"\n' + payload + END_FILE
        )
        progress_cb((index / total) * 90)
    if len(file_blocks) != total:
        raise ValueError('Unexpected member count')

    status_cb("Creating archive header...")
    _check_collisions(used)
    data_hash = combined.hexdigest()

    header = (
        "###### head ######\n"
        f'author = {json.dumps(author, ensure_ascii=False)}\n'
        f'creation date = {json.dumps(creation_date, ensure_ascii=False)}\n'
        f"links = {links_json}\n"
        f"directory numbers = {total}\n"
        f'data hash = "{data_hash}"\n'
        f'note = {json.dumps(note, ensure_ascii=False)}\n'
    )
    body = "".join(block + "\n" for block in file_blocks)
    progress_cb(95)
    return (FORMAT_V2 if compression != "store" else "") + header + body + END_DATA


# --- Parsing / extraction ----------------------------------------------------
@dataclass(frozen=True)
class ArchiveInfo:
    file_count: int
    total_bytes: int
    data_hash: str
    packed_bytes: Optional[int] = 0
    format_version: int = 1


def _check_collisions(names):
    folded = set()
    spellings = {}
    for name in names:
        key = name.casefold()
        if key in folded:
            raise ValueError('Duplicate archive member: ' + name)
        folded.add(key)
        parts = name.split('/')
        for i in range(1, len(parts) + 1):
            prefix = '/'.join(parts[:i])
            old = spellings.setdefault(prefix.casefold(), prefix)
            if old != prefix:
                raise ValueError('Conflicting path capitalization: ' + name)
    for name in folded:
        parts = name.split('/')
        if any('/'.join(parts[:i]) in folded for i in range(1, len(parts))):
            raise ValueError('File/directory collision: ' + name)


def _read_records(content, *, progress_cb=_noop, status_cb=_noop, retain=True):
    """Single strict parser shared by desktop, verification and SFX builder."""
    content = content.replace('\r\n', '\n')
    v2 = content.startswith(FORMAT_V2)
    header = _HEADER.match(content, len(FORMAT_V2) if v2 else 0)
    if not header:
        raise ValueError('Invalid or incomplete archive header')
    _, _, links, count, digest, _ = header.groups()
    try:
        links = json.loads(links)
        if not isinstance(links, list) or not all(isinstance(v, str) for v in links):
            raise ValueError('Invalid links')
    except ValueError as exc:
        raise ValueError('Invalid header links') from exc
    total = int(count)
    if total < 1:
        raise ValueError('Archive must contain at least one file')
    offset = header.end()
    combined = hashlib.sha256()
    records, names = [], []
    size = packed_size = 0
    for i in range(1, total + 1):
        match = (_BLOCK_V2 if v2 else _BLOCK).match(content, offset)
        if not match:
            raise ValueError(f'Invalid or incomplete file block {i}/{total}')
        idx, n, identifier, sha, directory, filename = match.groups()[:6]
        if v2:
            codec, raw_size, encoded = match.groups()[6:]
            raw_size = int(raw_size)
            if raw_size > MAX_FILE or size + raw_size > MAX_TOTAL:
                raise ValueError('Uncompressed size limit exceeded')
        else:
            encoded = match.group(7)
        if (int(idx), int(n), int(identifier)) != (i, total, i):
            raise ValueError(f'Invalid file sequence at entry {i}')
        name = validate_member(directory, filename)
        status_cb('Verifying: ' + name)
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError('Invalid Base64: ' + name) from exc
        member_packed_size = len(data)
        packed_size += member_packed_size
        if v2:
            data = decode(data, codec, raw_size)
        if hashlib.sha256(data).hexdigest() != sha.lower():
            raise ValueError('File hash mismatch: ' + name)
        combined.update(data)
        size += len(data)
        if retain:
            records.append(
                FileRecord(directory, filename, data, sha.lower(), codec if v2 else "store", member_packed_size)
            )
        names.append(name)
        offset = match.end()
        progress_cb(i / total * 100)
    if content[offset:].rstrip('\n') != END_DATA:
        raise ValueError('Missing end marker or unexpected trailing data')
    _check_collisions(names)
    if combined.hexdigest() != digest.lower():
        raise ValueError('Global data hash mismatch')
    return records, ArchiveInfo(total, size, combined.hexdigest(), packed_size, 2 if v2 else 1)


def parse_archive(content: str) -> Iterator[FileRecord]:
    """Yield records only after the entire archive has passed validation."""
    records, _ = _read_records(content)
    return iter(records)


def verify_archive(content: str, *, progress_cb=_noop, status_cb=_noop) -> ArchiveInfo:
    """Check archive structure and hashes without writing any files."""
    return _read_records(content, progress_cb=progress_cb, status_cb=status_cb, retain=False)[1]


def extract_archive(content: str, dest_dir: str, *, progress_cb=_noop, status_cb=_noop) -> ExtractResult:
    """Validate all entries and destination conflicts before writing any file.

    Existing identical files are reused; conflicting files are never overwritten.
    Publication is atomic per file, not a transaction for the whole archive.
    """
    records, _ = _read_records(content, progress_cb=lambda p: progress_cb(p * 0.5), status_cb=status_cb)
    return extract_records(records, dest_dir, progress_cb=progress_cb, status_cb=status_cb)


def _same_content(path, data, chunk=64 * 1024):
    """Compare a file with ``data`` in chunks; never reads the whole file."""
    view = memoryview(data)
    with open(path, 'rb') as handle:
        for start in range(0, len(view), chunk):
            if handle.read(chunk) != view[start : start + chunk]:
                return False
        return not handle.read(1)


def extract_records(records, dest_dir, *, progress_cb=_noop, status_cb=_noop):
    """Extract an already validated selection, preserving the no-clobber policy."""
    records = list(records)
    _check_collisions([validate_member(r.file_dir, r.file_name) for r in records])
    result = ExtractResult()
    pending = []
    for record in records:
        path = safe_extract_path(dest_dir, record.file_dir, record.file_name)
        root = os.path.realpath(dest_dir)
        parent = os.path.dirname(path)
        while True:
            if os.path.lexists(parent) and not os.path.isdir(parent):
                raise ValueError('Not a directory: ' + parent)
            if parent == root:
                break
            parent = os.path.dirname(parent)
        if os.path.lexists(path):
            info = os.stat(path)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError('Not a regular file: ' + path)
            if info.st_size != len(record.contents) or not _same_content(path, record.contents):
                raise FileExistsError('Different file already exists: ' + path)
            result.reused += 1
        else:
            pending.append(record)
    for i, record in enumerate(pending, 1):
        status_cb('Extracting: ' + record.file_name)
        path = safe_extract_path(dest_dir, record.file_dir, record.file_name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with atomic_output(path, overwrite=False) as handle:
            handle.write(record.contents)
        result.extracted += 1
        progress_cb(50 + i / len(pending) * 50)
    progress_cb(100)
    return result
