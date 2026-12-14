"""Atomic output helpers for desktop operations.

Complete files are published under their final name in one step. With
``overwrite=False`` an existing destination is never replaced. No-clobber
publication prefers an atomic "rename unless the target exists" (Linux
``renameat2(RENAME_NOREPLACE)``, macOS ``renamex_np(RENAME_EXCL)``, Windows
``os.rename``), then a hard link, and only on file systems that support
neither (some FUSE/exFAT/NTFS drivers) an exclusively created placeholder that
is then replaced. That last step never replaces a pre-existing file, but for a
moment the new name exists as an empty file.

Outputs get the usual permissions for new files (0666 minus the umask), like
other archivers. ``private=True`` keeps them owner-only (0600) for private
keys, the trust store, settings and decrypted plaintext.
"""

import ctypes
import errno
import os
import sys
import tempfile
from contextlib import contextmanager

# errno values meaning "this file system or platform cannot do that", as
# opposed to a real failure such as a missing directory or permissions.
_RENAME_UNSUPPORTED = {errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}
# Linux vfat reports EPERM for link(); macOS msdos/exfat report ENOTSUP.
_LINK_UNSUPPORTED = {errno.EPERM, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP}
_native = None


def _current_umask():
    """Read the process umask once, at import (before any worker threads)."""
    if os.name == 'nt':
        return 0
    try:
        with open('/proc/self/status', encoding='ascii') as status:
            for line in status:
                if line.startswith('Umask:'):
                    return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


_UMASK = _current_umask()


def require_distinct(source, target):
    if os.path.normcase(os.path.realpath(source)) == os.path.normcase(os.path.realpath(target)):
        raise ValueError('Input and output must be different files')
    if os.path.exists(target) and os.path.samefile(source, target):
        raise ValueError('Input and output must be different files')


def _load_native():
    """Return a ctypes rename-without-replace function, or None if unavailable."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform.startswith('linux'):
            func = libc.renameat2
            func.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            func.restype = ctypes.c_int
            return lambda src, dst: func(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
        if sys.platform == 'darwin':
            func = libc.renamex_np
            func.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            func.restype = ctypes.c_int
            return lambda src, dst: func(src, dst, 0x4)  # RENAME_EXCL
    except (AttributeError, OSError):
        pass
    return None


def _rename_noreplace(src, dst):
    """Atomically rename unless ``dst`` exists. False if unsupported here."""
    global _native
    if os.name == 'nt':
        os.rename(src, dst)  # Windows raises FileExistsError instead of replacing
        return True
    if _native is None:
        _native = _load_native() or False
    if not _native:
        return False
    if _native(os.fsencode(src), os.fsencode(dst)) == 0:
        return True
    code = ctypes.get_errno()
    if code == errno.EEXIST:
        raise FileExistsError(code, os.strerror(code), dst)
    if code in _RENAME_UNSUPPORTED:
        return False
    raise OSError(code, os.strerror(code), dst)


def _publish_noclobber(temp, path):
    if _rename_noreplace(temp, path):
        return
    try:
        os.link(temp, path)  # atomic and never replaces; caller removes temp
        return
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _LINK_UNSUPPORTED:
            raise
    # Neither primitive exists on this file system: reserve the name
    # exclusively, then replace only that placeholder of our own.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
    os.close(fd)
    try:
        os.replace(temp, path)
    except BaseException:
        try:
            if os.path.isfile(path) and os.path.getsize(path) == 0:
                os.unlink(path)
        except OSError:
            pass
        raise


def _fsync_dir(folder):
    """Best effort: make the new directory entry durable (POSIX only)."""
    if os.name == 'nt':
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def publish(temp, path, *, overwrite=False):
    """Move a complete temporary file in the same directory to ``path``."""
    if overwrite:
        os.replace(temp, path)
    else:
        _publish_noclobber(temp, path)
    _fsync_dir(os.path.dirname(os.path.abspath(path)))


class AtomicFile:
    """Open temporary output; ``temp`` may be read back before publication."""

    def __init__(self, handle, temp):
        self.file, self.temp = handle, temp


@contextmanager
def atomic_file(path, *, overwrite=True, private=False):
    """Like :func:`atomic_output`, but yields an :class:`AtomicFile`."""
    path = os.path.abspath(path)
    if os.path.islink(path):
        raise ValueError('Output is a symbolic link: ' + path)
    fd, temp = tempfile.mkstemp(prefix='.p16archiv-', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w+b') as handle:
            yield AtomicFile(handle, temp)
            handle.flush()
            if not private and hasattr(os, 'fchmod'):
                os.fchmod(handle.fileno(), 0o666 & ~_UMASK)  # mkstemp creates 0600
            os.fsync(handle.fileno())
        publish(temp, path, overwrite=overwrite)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


@contextmanager
def atomic_output(path, *, overwrite=True, private=False):
    """Publish complete output only; leave an existing destination intact on error."""
    with atomic_file(path, overwrite=overwrite, private=private) as output:
        yield output.file


def write_text(path, content):
    with atomic_output(path) as handle:
        handle.write(content.encode('utf-8'))
