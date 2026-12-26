"""Version source, tolerant settings, chunked reuse checks and CLI options."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import py16archiv
from py16archiv import archive, cli, design, sources
from py16archiv.settings import DEFAULTS, Settings

ROOT = Path(__file__).resolve().parents[1]


class TestVersionSource(unittest.TestCase):
    def test_single_version(self):
        from py16archiv._version import __version__

        self.assertEqual(py16archiv.__version__, __version__)
        self.assertEqual(design.DEFAULT_DESIGN['title'], 'P16ARCHIV SFX CART ' + __version__)
        text = (ROOT / 'pyproject.toml').read_text()
        self.assertIn('dynamic = ["version"]', text)
        self.assertIn('version = {attr = "py16archiv._version.__version__"}', text)
        self.assertNotIn('\nversion = "', text)


class TestPythonRequirement(unittest.TestCase):
    def test_minimum_version_and_stdlib_collision_check(self):
        self.assertIn('requires-python = ">=3.10"', (ROOT / 'pyproject.toml').read_text())
        from py16archiv import build_archive, build_sfx_script

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'main.py').write_text('import py16\nimport random\ndef u(): pass\ndef d(): pass\npy16.run(u, d)\n')
            (root / 'random.py').write_text('x = 1\n')  # would shadow the standard library
            content = build_archive([(str(root / 'main.py'), 'main.py'), (str(root / 'random.py'), 'random.py')])
            with self.assertRaisesRegex(ValueError, 'random'):
                build_sfx_script(content, 'main.py')


class TestSettingsCompatibility(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'settings.json'
        self.row = {'time': '2026-01-01T00:00:00+00:00', 'action': 'pack', 'source': 'a', 'output': 'b', 'status': 'ok'}

    def write(self, data):
        self.path.write_text(json.dumps(data))

    def test_missing_setting_gets_default_and_history_survives(self):
        older = dict(DEFAULTS, history=[self.row], archive_compression='LZMA')
        del older['remember_history']
        self.write(older)
        settings = Settings(self.path)
        self.assertIsNone(settings.error)
        self.assertTrue(settings.data['remember_history'])
        self.assertEqual(settings.data['history'], [self.row])
        self.assertEqual(settings.data['archive_compression'], 'LZMA')

    def test_unknown_setting_is_kept_on_save(self):
        self.write(dict(DEFAULTS, future_option={'x': 1}))
        settings = Settings(self.path)
        self.assertIsNone(settings.error)
        settings.data['exclude_cache'] = False
        settings.save()
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['future_option'], {'x': 1})
        self.assertFalse(saved['exclude_cache'])

    def test_other_schema_and_bad_values_still_rejected(self):
        for bad in (dict(DEFAULTS, version=2), dict(DEFAULTS, exclude_cache='yes'), [], {'recent': []}):
            with self.subTest(bad=bad):
                self.write(bad)
                settings = Settings(self.path)
                self.assertIsNotNone(settings.error)
                with self.assertRaises(ValueError):
                    settings.save()
                self.assertEqual(json.loads(self.path.read_text()), bad)


class TestChunkedReuse(unittest.TestCase):
    def test_existing_files_compared_without_full_read(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            data = bytes(range(256)) * 1000
            record = archive.FileRecord('', 'big.bin', data, None)
            (root / 'big.bin').write_bytes(data)
            self.assertEqual(archive.extract_records([record], root).reused, 1)
            changed = bytearray(data)
            changed[-1] ^= 1
            (root / 'big.bin').write_bytes(bytes(changed))
            with self.assertRaises(FileExistsError):
                archive.extract_records([record], root)
            (root / 'big.bin').write_bytes(data + b'!')
            with self.assertRaises(FileExistsError):
                archive.extract_records([record], root)
            reads = []
            real_open = open

            def tracking_open(*args, **kwargs):
                handle = real_open(*args, **kwargs)
                original = handle.read
                handle.read = lambda size=-1: (reads.append(size), original(size))[1]
                return handle

            (root / 'big.bin').write_bytes(data)
            with patch('builtins.open', tracking_open):
                archive.extract_records([record], root)
            self.assertTrue(reads)
            self.assertTrue(all(0 < size <= 64 * 1024 for size in reads), reads)


class TestCliOptions(unittest.TestCase):
    def test_rename_has_no_content_only_option(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            cli.main(['rename', 'a.p16archiv', 'x', 'y', '-o', 'b.p16archiv', '--content-only'])
        self.assertIn('--content-only', err.getvalue())

    def test_every_subcommand_has_a_handler(self):
        import argparse

        sub = next(a for a in cli.parser()._actions if isinstance(a, argparse._SubParsersAction))
        self.assertEqual(set(sub.choices) - {'gui'}, set(cli.HANDLERS))
        self.assertEqual(len(sub.choices), 35)

    def test_read_password(self):
        args = type('Args', (), {'password_stdin': True})()
        with patch('sys.stdin', io.StringIO('secret\r\n')):
            self.assertEqual(cli.read_password(args, 'P: '), 'secret')
        with patch('sys.stdin', io.StringIO('\n')), self.assertRaisesRegex(ValueError, 'Empty'):
            cli.read_password(args, 'P: ')
        args.password_stdin = False
        with patch('getpass.getpass', side_effect=['a', 'b']), self.assertRaisesRegex(ValueError, 'do not match'):
            cli.read_password(args, 'P: ', confirm=True)
        with patch('getpass.getpass', side_effect=['same', 'same']) as prompt:
            self.assertEqual(cli.read_password(args, 'P: ', confirm=True), 'same')
        self.assertEqual(prompt.call_count, 2)
        with patch('getpass.getpass', return_value='once') as prompt:
            self.assertEqual(cli.read_password(args, 'P: '), 'once')
        self.assertEqual(prompt.call_count, 1)

    def test_collect_is_shared(self):
        self.assertIs(cli.collect, sources.collect)
        import py16archiv.batch as batch

        self.assertIs(batch.collect, sources.collect)
        # Library code must not pull in the CLI (checked in a fresh interpreter).
        probe = 'import sys, py16archiv.batch; assert "py16archiv.cli" not in sys.modules'
        subprocess.run(
            [sys.executable, '-c', probe],
            check=True,
            cwd=ROOT,
            env={**os.environ, 'PYTHONPATH': os.pathsep.join(filter(None, [str(ROOT), os.environ.get('PYTHONPATH')]))},
        )


if __name__ == '__main__':
    unittest.main()
