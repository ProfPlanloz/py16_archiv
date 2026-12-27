"""Archive Explorer working-copy, validation and safe publication tests."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from py16archiv import ArchiveDocument, build_archive
from py16archiv.explorer import preview, PREVIEW_LIMIT


class TestExplorer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.a = self.root / 'a'
        self.a.write_bytes(b'print("hello")\n' * 300)
        self.b = self.root / 'b'
        self.b.write_bytes(bytes(range(256)))
        self.c = self.root / 'c'
        self.c.write_bytes(b'')
        self.entries = [(str(self.a), 'src/main.py'), (str(self.b), 'assets/data.bin'), (str(self.c), 'empty')]
        self.path = self.root / 'test.p16archiv'
        self.path.write_text(
            build_archive(self.entries, 'A "name"', 'Line 1\nLine 2', ['https://example.test/a,b'], compression='auto'),
            encoding='utf-8',
        )
        self.original = self.path.read_bytes()
        self.doc = ArchiveDocument.open(self.path)

    def test_metadata_and_sizes(self):
        self.assertEqual(self.doc.metadata.author, 'A "name"')
        self.assertEqual(self.doc.metadata.note, 'Line 1\nLine 2')
        self.assertEqual(self.doc.metadata.links, ('https://example.test/a,b',))
        self.assertEqual(sum(r.packed_size for r in self.doc.records), self.doc.info.packed_bytes)
        self.assertLess(self.doc.get('src/main.py').packed_size, len(self.a.read_bytes()))
        self.assertEqual(self.doc.get('empty').packed_size, 0)
        self.assertEqual(self.doc.info.format_version, 2)
        self.assertEqual(self.doc.matching('SRC')[0].path, 'src/main.py')
        self.assertFalse(self.doc.dirty)

    def test_legacy_and_recompress_all_modes(self):
        content = build_archive(self.entries, compression='store')
        doc = ArchiveDocument(content)
        self.assertEqual(doc.info.format_version, 1)
        self.assertEqual(doc.records[0].packed_size, len(self.a.read_bytes()))
        for mode in ('store', 'zlib', 'lzma', 'bzip2', 'auto'):
            with self.subTest(mode=mode):
                out = self.root / (mode + '.p16archiv')
                saved = self.doc.save(out, mode)
                self.assertEqual(
                    [(r.path, r.contents) for r in saved.records], [(r.path, r.contents) for r in self.doc.records]
                )
                self.assertEqual(saved.metadata, self.doc.metadata)
                self.assertEqual(saved.info.data_hash, self.doc.info.data_hash)
                self.assertEqual(saved.info.format_version, 1 if mode == 'store' else 2)
                self.assertFalse(saved.dirty)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_edit_save_reopen(self):
        self.doc.rename('src/main.py', 'program/start.py')
        self.doc.remove(['empty'])
        self.doc.add([(str(self.c), 'new/empty')])
        self.doc.edit_metadata('New', 'Multiline\nnote', ['a,b', 'x'])
        self.assertTrue(self.doc.dirty)
        self.assertEqual(self.path.read_bytes(), self.original)
        out = self.root / 'edited.p16archiv'
        self.doc.save(out, 'zlib')
        new = ArchiveDocument.open(out)
        self.assertEqual([r.path for r in new.records], ['program/start.py', 'assets/data.bin', 'new/empty'])
        self.assertEqual(new.get('program/start.py').contents, self.a.read_bytes())
        self.assertEqual(new.metadata.creation_date, self.doc.metadata.creation_date)
        self.assertEqual(new.metadata.links, ('a,b', 'x'))
        self.assertEqual(new.metadata.note, 'Multiline\nnote')
        self.assertEqual(new.metadata.author, 'New')

    def test_reject_rename_paths_and_collisions(self):
        for name in (
            '../outside',
            '/absolute',
            'src//x',
            'src/',
            'assets',
            'ASSETS/data.bin',
            'Assets/new',
            'NUL',
            'a\\b',
        ):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.doc.rename('src/main.py', name)
        self.assertFalse(self.doc.dirty)
        self.assertEqual(self.doc.get('src/main.py').contents, self.a.read_bytes())

    def test_add_is_all_or_none(self):
        for batch in (
            [(str(self.c), 'new'), (str(self.root / 'missing'), 'new2')],
            [(str(self.c), 'new'), (str(self.a), 'SRC/main.py')],
            [(str(self.c), 'new'), (str(self.a), 'new')],
            [(str(self.c), 'new'), (str(self.a), '../x')],
        ):
            with self.assertRaises((ValueError, OSError)):
                self.doc.add(batch)
            self.assertEqual(len(self.doc.records), 3)
            self.assertFalse(self.doc.dirty)
        self.doc.add([(str(self.a), 'new')])
        self.assertIsNone(self.doc.get('new').packed_size)
        self.assertTrue(self.doc.dirty)

    def test_selective_extract_and_no_clobber(self):
        dest = self.root / 'out'
        self.doc.extract(['src/main.py'], dest)
        self.assertEqual((dest / 'src/main.py').read_bytes(), self.a.read_bytes())
        self.assertFalse((dest / 'assets').exists())
        self.assertEqual(self.doc.extract(['src/main.py'], dest).reused, 1)
        (dest / 'src/main.py').write_bytes(b'local edits')
        with self.assertRaises(FileExistsError):
            self.doc.extract(['assets/data.bin', 'src/main.py'], dest)
        self.assertFalse((dest / 'assets').exists())
        self.assertEqual((dest / 'src/main.py').read_bytes(), b'local edits')
        with self.assertRaises(ValueError):
            self.doc.extract(['missing'], dest)

    def test_save_confirmation_and_external_changes(self):
        self.doc.rename('empty', 'renamed')
        with self.assertRaises(FileExistsError):
            self.doc.save(self.path)
        self.path.write_bytes(self.original + b'\n')
        with self.assertRaises(ValueError):
            self.doc.save(self.path, overwrite=True)
        self.assertEqual(self.path.read_bytes(), self.original + b'\n')
        saved = self.doc.save(self.root / 'copy.p16archiv')
        self.assertIn('renamed', [r.path for r in saved.records])
        self.path.write_bytes(self.original)
        saved = self.doc.save(self.path, overwrite=True)
        self.assertIn('renamed', [r.path for r in saved.records])
        self.assertFalse(saved.dirty)

    def test_save_atomic_and_no_overwrite(self):
        self.doc.rename('empty', 'renamed')
        out = self.root / 'existing.p16archiv'
        out.write_bytes(b'keep')
        with self.assertRaises(FileExistsError):
            self.doc.save(out)
        self.assertEqual(out.read_bytes(), b'keep')
        with patch('py16archiv.fileio.os.replace', side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                self.doc.save(self.path, overwrite=True)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertTrue(self.doc.dirty)
        self.assertFalse(list(self.root.glob('.p16archiv-*.tmp')))

    def test_invalid_archive_and_empty_working_copy(self):
        with self.assertRaises(ValueError):
            ArchiveDocument(self.original.decode()[:-1])
        self.doc.remove([r.path for r in self.doc.records])
        out = self.root / 'empty.p16archiv'
        with self.assertRaises(ValueError):
            self.doc.save(out)
        self.assertFalse(out.exists())

    def test_preview_text_binary_and_limit(self):
        self.assertEqual(preview(self.doc.get('src/main.py'))[0], 'Text (UTF-8)')
        kind, text = preview(self.doc.get('assets/data.bin'))
        self.assertEqual(kind, 'Binary (hex)')
        self.assertIn('00 01 02', text)
        self.a.write_bytes(b'x' * (PREVIEW_LIMIT - 1) + 'ü'.encode() + b'x')
        self.doc.add([(str(self.a), 'long.txt')])
        kind, text = preview(self.doc.get('long.txt'))
        self.assertEqual(kind, 'Text (UTF-8)')
        self.assertIn('truncated', text)

    def test_verify_disk_source_not_pending_edits(self):
        self.doc.remove(['empty'])
        self.assertEqual(self.doc.verify().file_count, 3)
        self.path.write_text('broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.doc.verify()
        self.assertEqual(len(self.doc.records), 2)
