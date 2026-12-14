"""Collect regular source files for packing (shared by the CLI and batch jobs)."""

import os
import posixpath
import stat
from pathlib import Path

from . import archive
from .launcher import is_cache


def collect(inputs, *, exclude_cache=False):
    """Use each input directory's contents as archive-relative paths."""
    entries = []

    def add(source, name):
        if exclude_cache and is_cache(name):
            return
        if source.is_symlink() or not stat.S_ISREG(source.stat().st_mode):
            raise ValueError(f'Not a regular source file: {source}')
        directory, filename = posixpath.split(name)
        archive.validate_member(directory + '/' if directory else '', filename)
        entries.append((str(source), name))

    def walk_error(exc):
        raise exc

    for raw in inputs:
        source = Path(raw)
        if source.is_symlink():
            raise ValueError(f'Symbolic link input: {source}')
        if source.is_dir():
            for root, dirs, files in os.walk(source, onerror=walk_error):
                dirs.sort()
                if exclude_cache:
                    dirs[:] = [d for d in dirs if d != '__pycache__']
                for name in dirs:
                    if (Path(root) / name).is_symlink():
                        raise ValueError(f'Symbolic link directory: {Path(root) / name}')
                for name in sorted(files):
                    path = Path(root) / name
                    add(path, path.relative_to(source).as_posix())
        else:
            add(source, source.name)
    if not entries:
        raise ValueError('No files selected (empty directories are not stored)')
    archive._check_collisions([name for _, name in entries])
    return entries
