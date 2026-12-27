"""ZIP/TAR import/export, format conversion and hostile member regression tests."""

import contextlib
import io
import json
from pathlib import Path
import stat
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from py16archiv import ArchiveDocument, formats
from py16archiv.cli import main


class TestFormats(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'src'
        self.source.mkdir()
        (self.source / 'main.py').write_text(
            'import py16\ndef update(): pass\ndef draw(): pass\npy16.run(update, draw)\n'
        )
        (self.source / 'data').mkdir()
        (self.source / 'data' / 'café.bin').write_bytes(b'\x00\xff' * 100)
        self.expected = {'main.py': (self.source / 'main.py').read_bytes(), 'data/café.bin': b'\x00\xff' * 100}
        self.native = self.root / 'base.p16archiv'
        self.call('pack', self.source, '-o', self.native, '--author', 'Tester')

    def call(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main([str(a) for a in args])
        self.assertEqual(status, code, err.getvalue())
        return out.getvalue(), err.getvalue()

    def payload(self, path):
        return {r.path: r.contents for r in ArchiveDocument.open(path).records}

    def zip(self, entries, name='test.zip'):
        p = self.root / name
        with warnings.catch_warnings(), zipfile.ZipFile(p, 'w') as z:
            warnings.simplefilter('ignore', UserWarning)
            for k, v in entries:
                z.writestr(k, v)
        return p

    def tar(self, entries, name='test.tar'):
        p = self.root / name
        with tarfile.open(p, 'w') as t:
            for item, data in entries:
                t.addfile(item, io.BytesIO(data) if data is not None else None)
        return p

    def test_roundtrip_all_formats(self):
        for fmt in formats.FORMATS[1:]:
            with self.subTest(fmt=fmt):
                dest = self.root / ('output.' + fmt)
                out, err = self.call('convert', self.native, '-o', dest, '--json')
                self.assertIn('metadata', err)
                self.assertEqual(json.loads(out)['source_format'], fmt)
                self.assertEqual(self.payload(dest), self.expected)
                info = json.loads(self.call('verify', dest, '--json')[0])
                self.assertTrue(info['valid'])
                if fmt.startswith('tar.'):
                    self.assertIsNone(info['packed_bytes'])
                back = self.root / (fmt + '.p16archiv')
                self.call('convert', dest, '-o', back)
                self.assertEqual(self.payload(back), self.expected)
                self.assertEqual(ArchiveDocument.open(back).metadata.author, '')
                self.assertTrue(
                    json.loads(self.call('diff', self.native, back, '--content-only', '--json')[0])['identical']
                )

    def test_zip_methods(self):
        for mode, codec in [
            ('auto', 'deflate'),
            ('store', 'store'),
            ('zlib', 'deflate'),
            ('lzma', 'lzma'),
            ('bzip2', 'bzip2'),
        ]:
            dest = self.root / (mode + '.zip')
            self.call('pack', self.source, '-o', dest, '-m', mode)
            self.assertEqual(self.payload(dest), self.expected)
            self.assertTrue(all(r.compression == codec for r in ArchiveDocument.open(dest).records))

    def test_tar_aliases(self):
        for ext, fmt in [('tgz', 'tar.gz'), ('tbz2', 'tar.bz2'), ('txz', 'tar.xz')]:
            p = self.root / ('x.' + ext)
            self.call('convert', self.native, '-o', p)
            self.assertEqual(ArchiveDocument.open(p).source_format, fmt)

    def test_standard_directory_entries(self):
        p = self.zip([('folder/', b''), ('folder/a', b'a'), ('empty/', b'')])
        self.assertEqual(self.payload(p), {'folder/a': b'a'})
        folder = tarfile.TarInfo('./folder')
        folder.type = tarfile.DIRTYPE
        root = tarfile.TarInfo('.')
        root.type = tarfile.DIRTYPE
        item = tarfile.TarInfo('./folder/a')
        item.size = 1
        self.assertEqual(self.payload(self.tar([(root, None), (folder, None), (item, b'a')])), {'folder/a': b'a'})

    def test_zip_paths_and_collisions(self):
        for entries in [
            [('../escape', b'x')],
            [('/root', b'x')],
            [('C:/evil', b'x')],
            [('a\\b', b'x')],
            [('a', b'1'), ('a', b'2')],
            [('a', b'1'), ('A', b'2')],
            [('a', b'1'), ('a/b', b'2')],
            [('A/', b''), ('a/b', b'2')],
            [('a/', b''), ('a', b'2')],
        ]:
            with self.subTest(entries=entries):
                p = self.zip(entries)
                self.call('extract', p, '-o', self.root / 'bad', code=2)
                self.assertFalse((self.root / 'bad').exists())

    def test_links_and_special_files(self):
        for mode in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR):
            item = zipfile.ZipInfo('link')
            item.create_system = 3
            item.external_attr = (mode | 0o777) << 16
            with self.assertRaises(ValueError):
                ArchiveDocument.open(self.zip([(item, b'target')]))
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE):
            item = tarfile.TarInfo('link')
            item.type = kind
            item.linkname = 'target'
            with self.assertRaises(ValueError):
                ArchiveDocument.open(self.tar([(item, None)]))
        item = tarfile.TarInfo('../evil')
        item.size = 1
        with self.assertRaises(ValueError):
            ArchiveDocument.open(self.tar([(item, b'x')]))

    def test_corruption(self):
        p = self.zip([('file', b'unique payload')])
        p.write_bytes(p.read_bytes().replace(b'unique payload', b'broken payload'))
        self.call('verify', p, code=2)
        for ext in ('tar', 'tar.gz', 'tar.bz2', 'tar.xz'):
            p = self.root / ('bad.' + ext)
            self.call('convert', self.native, '-o', p)
            p.write_bytes(p.read_bytes()[: len(p.read_bytes()) // 2] if ext != 'tar' else p.read_bytes()[:1024])
            self.call('verify', p, code=2)

    def test_size_limits(self):
        p = self.zip([('file', b'12345')])
        with patch.object(formats, 'MAX_FILE', 4), self.assertRaises(ValueError):
            ArchiveDocument.open(p)
        p = self.zip([('a', b'123'), ('b', b'456')])
        with patch.object(formats, 'MAX_TOTAL', 5), self.assertRaises(ValueError):
            ArchiveDocument.open(p)
        with patch.object(formats, 'MAX_MEMBERS', 1), self.assertRaises(ValueError):
            ArchiveDocument.open(p)
        with patch.object(formats, 'MAX_CONTAINER', 5), self.assertRaises(ValueError):
            ArchiveDocument.open(p)

    def test_save_edit_conflict_and_no_clobber(self):
        p = self.root / 'output.zip'
        self.call('convert', self.native, '-o', p)
        doc = ArchiveDocument.open(p)
        doc.rename('main.py', 'start.py')
        old = p.read_bytes()
        self.call('convert', self.native, '-o', p, code=2)
        self.assertEqual(p.read_bytes(), old)
        doc = doc.save(p, overwrite=True)
        self.assertIn('start.py', self.payload(p))
        p.write_bytes(old)
        with self.assertRaises(ValueError):
            doc.save(p, overwrite=True)
        self.call('convert', p, '-o', p, '--force', code=2)
        self.assertEqual(p.read_bytes(), old)
        self.call('convert', p, '-o', self.root / 'unsupported.7z', code=2)

    def test_extract_and_sfx(self):
        p = self.root / 'output.tar.gz'
        self.call('convert', self.native, '-o', p)
        dest = self.root / 'dest'
        self.call('extract', p, '-o', dest, '--member', 'data/café.bin')
        self.assertEqual((dest / 'data' / 'café.bin').read_bytes(), self.expected['data/café.bin'])
        self.assertFalse((dest / 'main.py').exists())
        sfx = self.root / 'install.py'
        self.call('sfx', p, '--from-archive', '--detect', '-o', sfx)
        compile(sfx.read_text(), str(sfx), 'exec')

    def test_no_external_file_execution(self):
        p = self.zip([('danger.py', b'raise RuntimeError("never run")')])
        self.call('list', p)
        self.call('verify', p)
        self.assertEqual(self.payload(p), {'danger.py': b'raise RuntimeError("never run")'})
