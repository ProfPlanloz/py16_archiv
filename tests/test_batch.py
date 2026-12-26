import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from py16archiv import batch, signatures, packing
from py16archiv.explorer import ArchiveDocument
from py16archiv.settings import Settings


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / 'project'
        self.src.mkdir()
        (self.src / 'main.py').write_bytes(b'hello' * 400)
        (self.src / '__pycache__').mkdir()
        (self.src / '__pycache__' / 'cache.pyc').write_bytes(b'cache')
        self.out = self.root / 'out'
        self.out.mkdir()
        self.native = self.root / 'source.p16archiv'
        packing.pack_file([(self.src / 'main.py', 'main.py')], self.native, compression='store')

    def job(self, action, source, output='', **kw):
        return batch.Job(action, str(source), str(output), **kw)

    def test_pack_cache_policy(self):
        jobs = batch.make_jobs('pack', [str(self.src)], self.out)
        r = batch.run_jobs(jobs)
        self.assertTrue(r['ok'], r)
        self.assertEqual([x.path for x in ArchiveDocument.open(jobs[0].output).records], ['main.py'])

    def test_convert_all_formats(self):
        for fmt in batch.formats.FORMATS:
            p = self.out / ('result.' + fmt)
            r = batch.run_jobs([self.job('convert', self.native, p)])
            self.assertTrue(r['ok'], r)
            self.assertEqual(ArchiveDocument.open(p).get('main.py').contents, b'hello' * 400)

    def test_extract_and_no_clobber(self):
        j = self.job('extract', self.native, self.out / 'files')
        self.assertTrue(batch.run_jobs([j])['ok'])
        self.assertEqual((self.out / 'files' / 'main.py').read_bytes(), b'hello' * 400)
        self.assertFalse(batch.run_jobs([j])['ok'])

    def test_preflight_collisions(self):
        for dest in (self.native, self.src / 'inside.p16archiv'):
            with self.assertRaises(ValueError):
                batch.preflight([self.job('pack', self.src, dest), self.job('verify', self.native)])
        with self.assertRaises(ValueError):
            batch.preflight([self.job('convert', self.native, self.out / 'x.zip')] * 2)
        with self.assertRaises(ValueError):
            batch.preflight(
                [
                    self.job('extract', self.native, self.out / 'x'),
                    self.job('convert', self.native, self.out / 'x' / 'a.zip'),
                ]
            )

    def test_continue_and_stop(self):
        bad = self.root / 'bad.p16archiv'
        bad.write_text('broken')
        jobs = [self.job('verify', bad), self.job('verify', self.native)]
        self.assertEqual([r['status'] for r in batch.run_jobs(jobs)['results']], ['failed', 'ok'])
        self.assertEqual(
            [r['status'] for r in batch.run_jobs(jobs, stop_on_error=True)['results']], ['failed', 'skipped']
        )

    def test_cancel_between_jobs(self):
        jobs = [self.job('verify', self.native)] * 2
        done = []
        result = batch.run_jobs(jobs, report=done.append, cancel=lambda: bool(done))
        self.assertTrue(result['cancelled'])
        self.assertEqual([r['status'] for r in done], ['ok', 'skipped'])

    def test_cancel_native_pack(self):
        path = self.out / 'cancel.p16archiv'
        flag = []
        result = batch.run_jobs([self.job('pack', self.src, path)], progress_cb=flag.append, cancel=lambda: bool(flag))
        self.assertTrue(result['cancelled'], result)
        self.assertFalse(path.exists())

    def test_plan_roundtrip_and_reject_fields(self):
        path = self.root / 'plan.p16batch'
        jobs = [self.job('verify', self.native)]
        batch.save_plan(path, jobs)
        self.assertEqual(batch.load_plan(path), jobs)
        data = json.loads(path.read_text())
        data['jobs'][0]['password'] = 'secret'
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            batch.load_plan(path)
        data['jobs'][0].pop('password')
        data['jobs'][0]['source'] = 'relative.zip'
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            batch.load_plan(path)

    def test_recompress(self):
        path = self.out / 'result.p16archiv'
        r = batch.run_jobs([self.job('recompress', self.native, path, method='zlib')])
        self.assertTrue(r['ok'], r)
        self.assertEqual(ArchiveDocument.open(path).info.data_hash, ArchiveDocument.open(self.native).info.data_hash)

    def test_signing(self):
        try:
            signatures._backend()
        except RuntimeError:
            self.skipTest('cryptography unavailable')
        private = self.root / 'private.pem'
        public = self.root / 'public.pem'
        signatures.generate_keys(private, public, b'pass')
        output = self.out / 'a.p16sig'
        job = self.job('sign', self.native, output)
        self.assertFalse(batch.run_jobs([job])['ok'])
        self.assertFalse(output.exists())
        result = batch.run_jobs([job], private_key=private, password=b'pass')
        self.assertTrue(result['ok'], result)
        self.assertTrue(signatures.verify(self.native, public, output)['valid'])
        self.assertNotIn('private.pem', json.dumps(result))

    def test_settings_roundtrip(self):
        path = self.root / 'settings.json'
        store = Settings(path)
        store.data['archive_compression'] = 'LZMA'
        store.recent(self.native)
        for _ in range(110):
            store.record({'action': 'pack', 'source': 'a', 'output': 'b', 'status': 'ok', 'password': 'secret'})
        store.save()
        s = Settings(path)
        self.assertIsNone(s.error)
        self.assertEqual(s.data['archive_compression'], 'LZMA')
        self.assertEqual(len(s.data['history']), 100)
        self.assertEqual(s.data['recent'], [str(self.native)])
        self.assertNotIn('secret', path.read_text())
        s.data['remember_recent'] = False
        s.recent('other')
        self.assertEqual(s.data['recent'], [str(self.native)])

    def test_corrupt_settings_preserved(self):
        path = self.root / 'settings.json'
        path.write_text('broken')
        s = Settings(path)
        self.assertIsNotNone(s.error)
        with self.assertRaises(ValueError):
            s.save()
        self.assertEqual(path.read_text(), 'broken')
        s.reset()
        self.assertIsNone(Settings(path).error)

    def test_cli_batch(self):
        args = [
            sys.executable,
            '-m',
            'py16archiv',
            'batch-convert',
            str(self.native),
            '-o',
            str(self.out),
            '--target-format',
            'zip',
            '--json',
        ]
        r = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)['ok'])
        r = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertFalse(json.loads(r.stdout)['ok'])
        plan = self.root / 'run.p16batch'
        batch.save_plan(plan, [self.job('verify', self.native)])
        r = subprocess.run(
            [sys.executable, '-m', 'py16archiv', 'batch-run', str(plan), '--json'], capture_output=True, text=True
        )
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == '__main__':
    unittest.main()
