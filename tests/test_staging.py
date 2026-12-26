"""Packing and extraction stage on the destination volume and publish by renaming."""

import errno
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from py16archiv import archive, fileio, packing, streaming


class TestStaging(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / 'src'
        self.src.mkdir()
        self.files = {'noise.bin': os.urandom(200_000), 'text.txt': b'hello world\n' * 20_000, 'empty': b''}
        self.entries = []
        for name, data in self.files.items():
            (self.src / name).write_bytes(data)
            self.entries.append((str(self.src / name), name))
        self.out = self.root / 'out'
        self.out.mkdir()

    def hidden(self, folder):
        return sorted(p.name for p in Path(folder).iterdir() if p.name.startswith('.'))

    def test_pack_writes_only_beside_output(self):
        for mode in ('store', 'zlib', 'auto'):
            with self.subTest(mode=mode):
                target = self.out / f'{mode}.p16archiv'
                with patch.object(tempfile, 'gettempdir', side_effect=AssertionError('system temp used')):
                    info = packing.pack_file(self.entries, target, compression=mode)
                self.assertEqual(info.file_count, 3)
                with open(target, encoding='utf-8') as handle:
                    records = {r.path: r.contents for r in archive.parse_archive(handle.read())}
                self.assertEqual(records, self.files)
                self.assertEqual(self.hidden(self.out), [])

    def test_auto_detects_change_between_reads(self):
        real = packing._read_source
        calls = []

        def changing(source, size, *args, **kwargs):
            digest = real(source, size, *args, **kwargs)
            calls.append(source)
            if source.endswith('noise.bin') and len(calls) == 1:
                Path(source).write_bytes(os.urandom(size))  # same size, other bytes
            return digest

        target = self.out / 'changed.p16archiv'
        with patch.object(packing, '_read_source', side_effect=changing):
            with self.assertRaisesRegex(ValueError, 'Source changed'):
                packing.pack_file(self.entries, target, compression='auto')
        self.assertFalse(target.exists())
        self.assertEqual(self.hidden(self.out), [])

    def test_cancel_leaves_nothing(self):
        target = self.out / 'cancel.p16archiv'
        seen = []
        with self.assertRaises(streaming.Cancelled):
            packing.pack_file(
                self.entries, target, compression='auto', progress_cb=seen.append, cancel=lambda: len(seen) > 2
            )
        self.assertFalse(target.exists())
        self.assertEqual(self.hidden(self.out), [])

    def test_extract_stages_on_destination_volume(self):
        archive_path = self.out / 'game.p16archiv'
        packing.pack_file(self.entries, archive_path, compression='zlib')
        dest = self.out / 'new' / 'deeper'
        self.assertEqual(streaming._staging_parent(dest), str(self.out))
        with patch.object(tempfile, 'gettempdir', side_effect=AssertionError('system temp used')):
            result = streaming.extract_file(archive_path, dest)
        self.assertEqual(result.extracted, 3)
        for name, data in self.files.items():
            self.assertEqual((dest / name).read_bytes(), data)
        self.assertEqual(self.hidden(self.out), [])
        self.assertEqual(self.hidden(dest), [])

    def test_cross_volume_target_falls_back_to_copy(self):
        archive_path = self.out / 'game.p16archiv'
        packing.pack_file(self.entries, archive_path, compression='store')
        real = fileio.publish
        moved = []

        def cross_device(temp, target, **kwargs):
            if '.p16archiv-stage-' in str(temp):  # moving out of staging fails
                moved.append(target)
                raise OSError(errno.EXDEV, 'Invalid cross-device link')
            return real(temp, target, **kwargs)

        with patch.object(fileio, 'publish', side_effect=cross_device):
            result = streaming.extract_file(archive_path, self.out / 'x')
        self.assertEqual(len(moved), 3)
        self.assertEqual(result.extracted, 3)
        self.assertEqual(
            hashlib.sha256((self.out / 'x' / 'noise.bin').read_bytes()).digest(),
            hashlib.sha256(self.files['noise.bin']).digest(),
        )
        self.assertEqual(self.hidden(self.out), [])

    def test_destination_below_a_file_is_rejected(self):
        archive_path = self.out / 'game.p16archiv'
        packing.pack_file(self.entries, archive_path, compression='store')
        blocker = self.out / 'file'
        blocker.write_text('x')
        with self.assertRaises(ValueError):
            streaming.extract_file(archive_path, blocker / 'sub')
        if hasattr(os, 'symlink'):
            link = self.out / 'link'
            link.symlink_to(self.out / 'elsewhere', target_is_directory=True)
            (self.out / 'elsewhere').mkdir()
            with self.assertRaisesRegex(ValueError, 'symbolic link'):
                streaming.extract_file(archive_path, link)
            self.assertEqual(list((self.out / 'elsewhere').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
