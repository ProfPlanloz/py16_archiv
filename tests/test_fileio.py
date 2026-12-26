"""No-clobber publication on file systems with and without hard links."""

import ctypes
import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from py16archiv import fileio, packing, streaming


def leftovers(folder):
    return sorted(p.name for p in Path(folder).rglob('.p16archiv-*'))


class TestNoClobber(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / 'out.bin'
        fileio._native = None
        self.addCleanup(setattr, fileio, '_native', None)

    def write(self, data, **kw):
        with fileio.atomic_output(self.target, overwrite=False, **kw) as out:
            out.write(data)

    def check_branch(self):
        self.write(b'first')
        self.assertEqual(self.target.read_bytes(), b'first')
        with self.assertRaises(FileExistsError):
            self.write(b'second')
        self.assertEqual(self.target.read_bytes(), b'first')
        self.assertEqual(leftovers(self.root), [])

    def test_default_platform_path(self):
        self.check_branch()

    def test_hard_link_fallback(self):
        with patch.object(fileio, '_rename_noreplace', return_value=False):
            self.check_branch()

    def test_placeholder_fallback_without_links_or_noreplace(self):
        with (
            patch.object(fileio, '_rename_noreplace', return_value=False),
            patch.object(fileio.os, 'link', side_effect=OSError(errno.EPERM, 'Operation not permitted')),
        ):
            self.check_branch()

    def test_unsupported_native_rename_falls_back(self):
        def unsupported(src, dst):
            ctypes.set_errno(errno.EINVAL)
            return -1

        fileio._native = unsupported
        with patch.object(fileio.os, 'link', side_effect=OSError(errno.ENOTSUP, 'Not supported')):
            self.check_branch()

    def test_real_errors_are_not_masked(self):
        with (
            patch.object(fileio, '_rename_noreplace', return_value=False),
            patch.object(fileio.os, 'link', side_effect=OSError(errno.EACCES, 'Permission denied')),
        ):
            with self.assertRaises(PermissionError):
                self.write(b'data')
        self.assertFalse(self.target.exists())
        self.assertEqual(leftovers(self.root), [])

    def test_failed_replace_removes_only_own_placeholder(self):
        with (
            patch.object(fileio, '_rename_noreplace', return_value=False),
            patch.object(fileio.os, 'link', side_effect=OSError(errno.EPERM, 'no links')),
            patch.object(fileio.os, 'replace', side_effect=OSError(errno.EIO, 'I/O error')),
        ):
            with self.assertRaises(OSError):
                self.write(b'data')
        self.assertFalse(self.target.exists())
        self.assertEqual(leftovers(self.root), [])

    def test_overwrite_still_replaces(self):
        self.target.write_bytes(b'old')
        with fileio.atomic_output(self.target, overwrite=True) as out:
            out.write(b'new')
        self.assertEqual(self.target.read_bytes(), b'new')


@unittest.skipIf(os.name == 'nt', 'POSIX permissions')
class TestPermissions(unittest.TestCase):
    def test_outputs_follow_umask_and_secrets_stay_private(self):
        try:
            import cryptography.hazmat.primitives.ciphers.aead  # noqa: F401
        except ImportError as exc:
            self.skipTest(f'cryptography not usable: {exc}')
        from py16archiv import security, signatures
        from py16archiv.settings import Settings
        from py16archiv.trust import TrustStore

        normal = 0o666 & ~fileio._UMASK
        mode = lambda p: os.stat(p).st_mode & 0o777
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'a.txt').write_text('hello')
            archive_path = root / 'a.p16archiv'
            packing.pack_file([(str(root / 'a.txt'), 'a.txt')], archive_path, compression='store')
            streaming.extract_file(archive_path, root / 'out')
            self.assertEqual(mode(archive_path), normal)
            self.assertEqual(mode(root / 'out' / 'a.txt'), normal)
            settings = Settings(root / 'settings.json')
            settings.save()
            self.assertEqual(mode(root / 'settings.json'), 0o600)
            try:
                security.encrypt_file(archive_path, root / 'a.p16enc', 'pw', kdf='scrypt')
                security.decrypt_file(root / 'a.p16enc', root / 'plain.p16archiv', 'pw')
                signatures.generate_keys(root / 'key.pem', root / 'key.pub', b'pw')
                fingerprint = __import__('py16archiv.trust', fromlist=['identify']).identify(root / 'key.pub')[0]
                TrustStore(root / 'trust.json').add(root / 'key.pub', 'me', fingerprint)
            except RuntimeError:
                self.skipTest('cryptography not installed')
            self.assertEqual(mode(root / 'a.p16enc'), normal)
            self.assertEqual(mode(root / 'plain.p16archiv'), 0o600)
            self.assertEqual(mode(root / 'key.pem'), 0o600)
            self.assertEqual(mode(root / 'key.pub'), normal)
            self.assertEqual(mode(root / 'trust.json'), 0o600)


@unittest.skipUnless(
    os.environ.get('P16ARCHIV_FATLIKE_DIR'), 'set P16ARCHIV_FATLIKE_DIR to a FAT/exFAT (or tests/fatlike_fs.py) folder'
)
class TestOnFatLikeVolume(unittest.TestCase):
    """Runs the real code paths on a volume without hard links."""

    def setUp(self):
        base = Path(os.environ['P16ARCHIV_FATLIKE_DIR'])
        self.volume = Path(tempfile.mkdtemp(prefix='p16test-', dir=base))
        local = tempfile.TemporaryDirectory()
        self.addCleanup(local.cleanup)
        self.src = Path(local.name)
        for i in range(5):
            (self.src / f'f{i}.txt').write_text(f'file {i}\n' * 100)
        fileio._native = None

    def test_pack_extract_and_no_clobber(self):
        entries = [(str(p), p.name) for p in sorted(self.src.iterdir())]
        archive_path = self.volume / 'game.p16archiv'
        info = packing.pack_file(entries, archive_path, compression='auto')
        self.assertEqual(info.file_count, 5)
        with self.assertRaises(FileExistsError):
            packing.pack_file(entries, archive_path, compression='store')
        result = streaming.extract_file(archive_path, self.volume / 'out')
        self.assertEqual(result.extracted, 5)
        self.assertEqual(streaming.extract_file(archive_path, self.volume / 'out').reused, 5)
        with self.assertRaises(FileExistsError):
            with fileio.atomic_output(self.volume / 'out' / 'f0.txt', overwrite=False) as out:
                out.write(b'never')
        self.assertEqual((self.volume / 'out' / 'f0.txt').read_text(), 'file 0\n' * 100)
        self.assertEqual(leftovers(self.volume), [])


if __name__ == '__main__':
    unittest.main()
