import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from py16archiv import archive, streaming, studio, signatures
from py16archiv.cli import main
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.a = self.root / 'a'
        self.a.write_bytes(os.urandom(180000))
        self.b = self.root / 'b'
        self.b.write_bytes(b'abc' * 300000)
        self.empty = self.root / 'empty'
        self.empty.write_bytes(b'')
        self.entries = [(str(self.a), 'dir/a'), (str(self.b), 'b'), (str(self.empty), 'empty')]
        self.p = self.root / 'a.p16archiv'

    def build(self, mode='auto'):
        text = archive.build_archive(self.entries, compression=mode)
        self.p.write_text(text, encoding='utf-8')
        return text

    def test_stream_all_codecs(self):
        for mode in ('store', 'zlib', 'lzma', 'bzip2', 'auto'):
            with self.subTest(mode=mode):
                content = self.build(mode)
                self.assertEqual(streaming.verify_file(self.p), archive.verify_archive(content))
                dest = self.root / mode
                result = streaming.extract_file(self.p, dest)
                self.assertEqual(result.extracted, 3)
                for src, name in self.entries:
                    self.assertEqual((dest / name).read_bytes(), Path(src).read_bytes())
                self.assertEqual(streaming.extract_file(self.p, dest).reused, 3)

    def test_boundary_and_crlf(self):
        for n in (49149, 49150, 49151, 49152, 49153, 98304):
            self.a.write_bytes(b'a' * n)
            text = self.build('store')
            self.p.write_bytes(text.replace('\n', '\r\n').encode())
            self.assertEqual(streaming.verify_file(self.p), archive.verify_archive(text))

    def test_invalid_archive_never_publishes(self):
        text = self.build('zlib')
        for bad in (
            text[:-1],
            text + 'garbage',
            text.replace('directory = "dir/"', 'directory = "../"'),
            text.replace('payload = "', 'payload = "!', 1),
            text.replace('size = 180000', 'size = 1'),
            text.replace('name = "empty"', 'name = "b"'),
        ):
            self.p.write_text(bad)
            dest = self.root / 'out'
            with self.assertRaises((ValueError, OSError)):
                streaming.extract_file(self.p, dest)
            self.assertFalse(dest.exists())

    def test_cancel_during_scan(self):
        self.build('store')
        calls = []

        def cancel():
            calls.append(1)
            return len(calls) > 4

        with self.assertRaises(streaming.Cancelled):
            streaming.extract_file(self.p, self.root / 'out', cancel=cancel)
        self.assertFalse((self.root / 'out').exists())

    def test_selection_and_conflict(self):
        self.build()
        dest = self.root / 'out'
        dest.mkdir()
        (dest / 'b').write_bytes(b'different')
        with self.assertRaises(FileExistsError):
            streaming.extract_file(self.p, dest)
        self.assertFalse((dest / 'dir').exists())
        self.assertEqual(streaming.extract_file(self.p, dest, members=['dir/a']).extracted, 1)
        with self.assertRaises(ValueError):
            streaming.extract_file(self.p, dest, members=['missing'])
        self.assertEqual((dest / 'b').read_bytes(), b'different')

    def test_batch_continues_after_failure(self):
        self.build()
        bad = self.root / 'bad.p16archiv'
        bad.write_text('broken')
        rows = studio.batch_verify([self.p, bad, self.p])
        self.assertEqual([r['valid'] for r in rows], [True, False, True])
        output = self.root / 'report.json'
        studio.save_report(output, rows)
        self.assertEqual(json.loads(output.read_text()), rows)
        with self.assertRaises(FileExistsError):
            studio.save_report(output, [])

    def test_batch_cli_json(self):
        self.build()
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = main(['batch-verify', str(self.p), str(self.root / 'missing'), '--json'])
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(out.getvalue())['valid'])

    def test_diff_and_profiles(self):
        self.build()
        other = self.root / 'other.p16archiv'
        self.a.write_bytes(b'changed')
        other.write_text(archive.build_archive(self.entries[:-1], author='other'))
        diff = studio.compare(self.p, other)
        self.assertEqual(diff['changed'], ['dir/a'])
        self.assertEqual(diff['removed'], ['empty'])
        data = dict(
            version=1,
            author='Dennis',
            note='test',
            links=['https://example.com'],
            autorun='main.py',
            archive_compression='AUTO',
            sfx_compression='ZLIB',
            exclude_cache=True,
        )
        path = self.root / 'build.p16profile'
        studio.save_profile(path, data)
        self.assertEqual(studio.load_profile(path), data)
        with self.assertRaises(ValueError):
            studio.validate_profile(dict(data, password='never'))
        with self.assertRaises(ValueError):
            studio.validate_profile(dict(data, exclude_cache=1))

    def test_signatures(self):
        try:
            signatures._backend()
        except RuntimeError:
            self.skipTest('Optional backend unavailable')
        self.build()
        private = self.root / 'private.pem'
        public = self.root / 'public.pem'
        sig = self.root / 'file.p16sig'
        signatures.generate_keys(private, public, b'passphrase')
        self.assertIn(b'ENCRYPTED PRIVATE KEY', private.read_bytes())
        with self.assertRaises(ValueError):
            signatures.sign(self.p, private, sig, b'wrong')
        self.assertFalse(sig.exists())
        signatures.sign(self.p, private, sig, b'passphrase')
        self.assertTrue(signatures.verify(self.p, public, sig)['valid'])
        other_private = self.root / 'other-private'
        other_public = self.root / 'other-public'
        signatures.generate_keys(other_private, other_public, b'passphrase')
        with self.assertRaises(ValueError):
            signatures.verify(self.p, other_public, sig)
        data = json.loads(sig.read_text())
        data['signature'] = 'A' * 88
        sig.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            signatures.verify(self.p, public, sig)
        signatures.sign(self.p, private, sig, b'passphrase', overwrite=True)
        with self.p.open('ab') as f:
            f.write(b'\n')
        with self.assertRaises(ValueError):
            signatures.verify(self.p, public, sig)

    def test_streaming_cli_never_uses_document(self):
        self.build()
        with patch('py16archiv.cli.ArchiveDocument.open', side_effect=AssertionError('in-memory reader used')):
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(main(['verify', str(self.p)]), 0)
                self.assertEqual(main(['extract', str(self.p), '-o', str(self.root / 'out')]), 0)


if __name__ == '__main__':
    unittest.main()
