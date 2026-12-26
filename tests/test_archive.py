"""Strict parser, conflict policy and atomic output regression tests."""

import hashlib
import os
import re
import tempfile
import unittest
from pathlib import Path

from py16archiv import build_archive, parse_archive, verify_archive, extract_archive, build_sfx_script
from py16archiv.fileio import atomic_output, require_distinct


class TestArchive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.a = self.root / 'a'
        self.a.write_bytes(b'abc')
        self.b = self.root / 'b'
        self.b.write_bytes(b'')
        self.content = build_archive([(str(self.a), 'dir/a.bin'), (str(self.b), 'b.bin')])
        self.dest = self.root / 'out'

    def reject(self, content):
        for f in (verify_archive, parse_archive, build_sfx_script):
            with self.assertRaises(ValueError):
                f(content)
        with self.assertRaises(ValueError):
            extract_archive(content, str(self.dest))
        self.assertFalse(self.dest.exists())

    def test_roundtrip_metadata_and_empty_file(self):
        content = build_archive(
            [(str(self.a), 'dir/a.bin'), (str(self.b), 'b.bin')],
            'A "name"',
            'note\nname = "fake"\n>>>>>>END FILE<<<<<<',
            ['https://example.test'],
        )
        info = verify_archive(content.replace('\n', '\r\n') + '\r\n')
        self.assertEqual(
            (info.file_count, info.total_bytes, info.data_hash), (2, 3, hashlib.sha256(b'abc').hexdigest())
        )
        self.assertEqual(extract_archive(content, str(self.dest)).extracted, 2)
        self.assertEqual((self.dest / 'dir/a.bin').read_bytes(), b'abc')
        self.assertEqual((self.dest / 'b.bin').read_bytes(), b'')
        self.assertEqual([r.file_name for r in parse_archive(content)], ['a.bin', 'b.bin'])

    def test_truncation_count_id_and_trailing(self):
        for bad in (
            self.content[:-1],
            self.content.replace('directory numbers = 2', 'directory numbers = 3'),
            self.content.replace('id = 2', 'id = 1'),
            self.content + 'junk',
            'garbage',
            self.content.replace('###### 2/2', '###### 3/2'),
        ):
            with self.subTest(bad=bad[:30]):
                self.reject(bad)

    def test_hash_and_base64(self):
        for bad in (
            re.sub(r'data hash = "[0-9a-f]{64}"', 'data hash = "' + '0' * 64 + '"', self.content),
            re.sub(r'^hash = "[0-9a-f]{64}"\n', '', self.content, count=1, flags=re.M),
            self.content.replace('contents = "YWJj"', 'contents = "YWJk"'),
            self.content.replace('contents = "YWJj"', 'contents = "YWJ!"'),
            self.content.replace('contents = "YWJj"', 'contents = "A"'),
        ):
            self.reject(bad)

    def test_paths_and_collisions(self):
        for bad in (
            self.content.replace('directory = "dir/"', 'directory = "../"'),
            self.content.replace('directory = "dir/"', 'directory = "/tmp/"'),
            self.content.replace('name = "a.bin"', 'name = "CON"'),
            self.content.replace('name = "a.bin"', 'name = "a:stream"'),
            self.content.replace('directory = "dir/"', 'directory = ""').replace('name = "a.bin"', 'name = "B.BIN"'),
        ):
            self.reject(bad)
        with self.assertRaises(ValueError):
            build_archive([(str(self.a), 'dir'), (str(self.b), 'dir/b')])
        with self.assertRaises(ValueError):
            build_archive([(str(self.a), 'Dir/a'), (str(self.b), 'dir/b')])
        with self.assertRaises(ValueError):
            build_archive([(str(self.a), 'bad"name')])

    def test_dedup_case_insensitive(self):
        content = build_archive([(str(self.a), 'Name.txt'), (str(self.b), 'name.txt')])
        self.assertEqual([r.file_name for r in parse_archive(content)], ['Name.txt', 'name_2.txt'])

    def test_conflict_preflight_and_reuse(self):
        self.dest.mkdir()
        (self.dest / 'b.bin').write_bytes(b'not empty')
        with self.assertRaises(FileExistsError):
            extract_archive(self.content, str(self.dest))
        self.assertFalse((self.dest / 'dir').exists())
        self.assertEqual((self.dest / 'b.bin').read_bytes(), b'not empty')
        (self.dest / 'b.bin').write_bytes(b'')
        result = extract_archive(self.content, str(self.dest))
        self.assertEqual((result.extracted, result.reused), (1, 1))
        result = extract_archive(self.content, str(self.dest))
        self.assertEqual((result.extracted, result.reused), (0, 2))

    def test_symlink_and_nondirectory(self):
        self.dest.mkdir()
        (self.dest / 'dir').write_bytes(b'file')
        with self.assertRaises(ValueError):
            extract_archive(self.content, str(self.dest))
        (self.dest / 'dir').unlink()
        if not hasattr(os, 'symlink'):
            self.skipTest('No symbolic links')
        try:
            (self.dest / 'dir').symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest('Symbolic links unavailable')
        with self.assertRaises(ValueError):
            extract_archive(self.content, str(self.dest))
        self.assertFalse((self.root / 'a.bin').exists())
        self.assertFalse((self.dest / 'b.bin').exists())

    def test_atomic_output_preserves_existing(self):
        with self.assertRaises(OSError):
            with atomic_output(self.a) as f:
                f.write(b'partial')
                raise OSError('simulated disk failure')
        self.assertEqual(self.a.read_bytes(), b'abc')
        with self.assertRaises(FileExistsError):
            with atomic_output(self.a, overwrite=False) as f:
                f.write(b'new')
        self.assertEqual(self.a.read_bytes(), b'abc')
        self.assertFalse(list(self.root.glob('.p16archiv-*.tmp')))
        with atomic_output(self.a) as f:
            f.write(b'complete')
        self.assertEqual(self.a.read_bytes(), b'complete')

    def test_same_path(self):
        with self.assertRaises(ValueError):
            require_distinct(self.a, self.a)
        alias = self.root / 'alias'
        try:
            os.link(self.a, alias)
        except OSError:
            self.skipTest('Hard links unavailable')
        with self.assertRaises(ValueError):
            require_distinct(self.a, alias)
