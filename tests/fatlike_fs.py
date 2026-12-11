"""Test-only FUSE passthrough that behaves like FAT/exFAT drivers without
hard links and without RENAME_NOREPLACE (link -> EPERM, rename flags -> EINVAL).

Requires Linux, /dev/fuse and ``pip install mfusepy``. Usage:
    python3 tests/fatlike_fs.py /abs/backing_dir /abs/mountpoint &
    P16ARCHIV_FATLIKE_DIR=/abs/mountpoint python3 -m pytest tests/test_fileio.py
    fusermount3 -u /abs/mountpoint
A real FAT/exFAT USB stick can be used for P16ARCHIV_FATLIKE_DIR instead.
"""

import errno
import functools
import os
import sys

import mfusepy


def passthrough(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except OSError as exc:
            raise mfusepy.FuseOSError(exc.errno) from None

    return wrapper


class FatLike(mfusepy.Operations):
    use_ns = True

    def __init__(self, root):
        self.root = root

    def _p(self, path):
        return os.path.join(self.root, path.lstrip('/'))

    @passthrough
    def getattr(self, path, fh=None):
        st = os.lstat(self._p(path))
        keys = ('st_mode', 'st_nlink', 'st_size', 'st_uid', 'st_gid', 'st_atime_ns', 'st_mtime_ns', 'st_ctime_ns')
        out = {k: getattr(st, k) for k in keys}
        out['st_atime'], out['st_mtime'], out['st_ctime'] = (
            out.pop('st_atime_ns'),
            out.pop('st_mtime_ns'),
            out.pop('st_ctime_ns'),
        )
        return out

    @passthrough
    def readdir(self, path, fh):
        return ['.', '..', *os.listdir(self._p(path))]

    @passthrough
    def mkdir(self, path, mode):
        os.mkdir(self._p(path), mode)

    @passthrough
    def rmdir(self, path):
        os.rmdir(self._p(path))

    @passthrough
    def unlink(self, path):
        os.unlink(self._p(path))

    @passthrough
    def create(self, path, mode, fi=None):
        return os.open(self._p(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)

    @passthrough
    def open(self, path, flags):
        return os.open(self._p(path), flags & ~os.O_CREAT)

    @passthrough
    def read(self, path, size, offset, fh):
        return os.pread(fh, size, offset)

    @passthrough
    def write(self, path, data, offset, fh):
        return os.pwrite(fh, data, offset)

    @passthrough
    def truncate(self, path, length, fh=None):
        os.truncate(self._p(path), length)

    @passthrough
    def flush(self, path, fh):
        return 0

    @passthrough
    def fsync(self, path, datasync, fh):
        os.fsync(fh)

    @passthrough
    def release(self, path, fh):
        os.close(fh)

    @passthrough
    def chmod(self, path, mode):
        os.chmod(self._p(path), mode)

    @passthrough
    def utimens(self, path, times=None):
        os.utime(self._p(path), ns=times)

    @passthrough
    def statfs(self, path):
        st = os.statvfs(self._p(path))
        return {
            k: getattr(st, k)
            for k in (
                'f_bsize',
                'f_frsize',
                'f_blocks',
                'f_bfree',
                'f_bavail',
                'f_files',
                'f_ffree',
                'f_favail',
                'f_flag',
                'f_namemax',
            )
        }

    @passthrough
    def rename(self, old, new):
        os.rename(self._p(old), self._p(new))

    def link(self, target, source):
        raise mfusepy.FuseOSError(errno.EPERM)  # like Linux vfat


class FUSE(mfusepy.FUSE):
    def rename_fuse_3(self, old, new, flags):
        if flags:
            raise mfusepy.FuseOSError(errno.EINVAL)  # like libfuse2 drivers (exfat-fuse, ntfs-3g)
        return super().rename_fuse_3(old, new, flags)


if __name__ == '__main__':
    FUSE(FatLike(sys.argv[1]), sys.argv[2], foreground=True, nothreads=True)
