"""Atomic output helpers for desktop operations."""
import os
import tempfile
from contextlib import contextmanager


def require_distinct(source, target):
    if os.path.normcase(os.path.realpath(source)) == os.path.normcase(os.path.realpath(target)):
        raise ValueError('Input and output must be different files')
    if os.path.exists(target) and os.path.samefile(source, target):
        raise ValueError('Input and output must be different files')


@contextmanager
def atomic_output(path, *, overwrite=True):
    """Publish complete output only; leave an existing destination intact on error."""
    path = os.path.abspath(path)
    if os.path.islink(path):
        raise ValueError('Output is a symbolic link: ' + path)
    fd, temp = tempfile.mkstemp(prefix='.p16archiv-', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'wb') as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        if overwrite:
            os.replace(temp, path)
        else:
            # Atomic no-clobber publication; no unsafe fallback if unsupported.
            os.link(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def write_text(path, content):
    with atomic_output(path) as handle:
        handle.write(content.encode('utf-8'))
