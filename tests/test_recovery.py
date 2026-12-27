import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from py16archiv import archive, packing, recovery, streaming


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = [b'A' * 100000 + os.urandom(120000), b'', os.urandom(70001)]
        self.entries = []
        for i, data in enumerate(self.data):
            p = self.root / f'source{i}'
            p.write_bytes(data)
            self.entries.append((p, f'folder/file{i}.bin'))

    def make(self, mode='auto'):
        p = self.root / (mode + '.p16archiv')
        packing.pack_file(self.entries, p, compression=mode)
        return p

    def test_modes(self):
        for mode in ('store', 'zlib', 'lzma', 'bzip2', 'auto'):
            with self.subTest(mode=mode):
                p = self.make(mode)
                records = list(archive.parse_archive(p.read_text()))
                self.assertEqual([r.contents for r in records], self.data)
                self.assertEqual(streaming.verify_file(p).data_hash, hashlib.sha256(b''.join(self.data)).hexdigest())
                legacy = archive.build_archive(self.entries, compression=mode)
                self.assertEqual(
                    [r.compression for r in records], [r.compression for r in archive.parse_archive(legacy)]
                )

    def test_cancel_no_clobber(self):
        p = self.root / 'output.p16archiv'
        p.write_bytes(b'old')
        flag = [False]

        def progress(n):
            flag[0] = True

        with self.assertRaises(streaming.Cancelled):
            packing.pack_file(self.entries, p, overwrite=True, progress_cb=progress, cancel=lambda: flag[0])
        self.assertEqual(p.read_bytes(), b'old')
        with self.assertRaises(FileExistsError):
            packing.pack_file(self.entries, p)
        self.assertEqual(p.read_bytes(), b'old')

    def test_missing_header_and_tail(self):
        p = self.make()
        raw = p.read_bytes()
        p.write_bytes(raw[raw.index(b'###### 1/') :].replace(archive.END_DATA.encode(), b''))
        with self.assertRaises(ValueError):
            streaming.verify_file(p)
        out = self.root / 'repaired.p16archiv'
        before = p.read_bytes()
        report = recovery.recover_file(p, out)
        self.assertEqual(report['recovered_count'], 3)
        self.assertFalse(report['global_integrity_verified'])
        self.assertEqual([r.contents for r in archive.parse_archive(out.read_text())], self.data)
        self.assertEqual(p.read_bytes(), before)

    def test_broken_middle(self):
        p = self.make('store')
        raw = p.read_bytes()
        start = raw.index(b'###### 2/')
        end = raw.index(b'###### 3/')
        p.write_bytes(raw[:start] + raw[start:end].replace(b'contents = ""', b'contents = "QQ=="') + raw[end:])
        report = recovery.recover_file(p, self.root / 'out.p16archiv')
        self.assertEqual(report['recovered_count'], 2)
        self.assertEqual(report['rejected_count'], 1)
        self.assertEqual(
            [r.contents for r in archive.parse_archive((self.root / 'out.p16archiv').read_text())],
            [self.data[0], self.data[2]],
        )

    def test_missing_file_end_resync(self):
        p = self.make('zlib')
        raw = p.read_bytes()
        p.write_bytes(raw.replace((archive.END_FILE + '\n').encode(), b'', 1))
        report = recovery.recover_file(p)
        self.assertEqual([r['status'] for r in report['members']], ['rejected', 'recovered', 'recovered'])

    def test_unsafe_duplicate(self):
        p = self.make('store')
        raw = p.read_bytes()
        p.write_bytes(
            raw.replace(b'name = "file0.bin"', b'name = "../escape"').replace(
                b'name = "file2.bin"', b'name = "file1.bin"'
            )
        )
        r = recovery.recover_file(p)
        self.assertEqual(r['recovered_count'], 1)
        self.assertEqual(r['rejected_count'], 2)

    def test_no_output_and_cancellation(self):
        p = self.root / 'bad.p16archiv'
        p.write_bytes(b'junk')
        out = self.root / 'out.p16archiv'
        self.assertIsNone(recovery.recover_file(p, out)['output'])
        self.assertFalse(out.exists())
        p = self.make()
        flag = [False]
        with self.assertRaises(streaming.Cancelled):
            recovery.recover_file(p, out, progress_cb=lambda x: flag.__setitem__(0, True), cancel=lambda: flag[0])
        self.assertFalse(out.exists())
        with self.assertRaises(ValueError):
            recovery.recover_file(p, p)

    def test_cli(self):
        p = self.make()
        p.write_bytes(p.read_bytes().replace(archive.END_DATA.encode(), b''))
        out = self.root / 'new.p16archiv'
        result = subprocess.run(
            [sys.executable, '-m', 'py16archiv', 'repair', str(p), '-o', str(out), '--json'],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['recovered_count'], 3)
        self.assertEqual(streaming.verify_file(out).file_count, 3)

    def test_corrupt_codec(self):
        p = self.make('bzip2')
        raw = p.read_bytes()
        start = raw.index(b'payload = "') + len(b'payload = "')
        p.write_bytes(raw[:start] + b'AAAA' + raw[start + 4 :])
        report = recovery.recover_file(p)
        self.assertEqual(report['recovered_count'], 2)

    def test_metrics_and_path_alias(self):
        p = self.root / 'metrics.p16archiv'
        values = []
        packing.pack_file(self.entries, p, compression='store', metrics_cb=values.append)
        self.assertEqual(values[-1]['bytes'], sum(map(len, self.data)))
        self.assertEqual(values[-1]['read_eta_seconds'], 0)
        with self.assertRaises(ValueError):
            packing.pack_file(self.entries, self.entries[0][0], overwrite=True)
