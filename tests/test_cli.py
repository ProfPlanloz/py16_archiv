"""CLI regression tests, including actual subprocess invocations."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from py16archiv import __version__, crypto, security
from py16archiv.cli import main
from py16archiv.explorer import ArchiveDocument

try:
    import tkinter  # noqa: F401 - availability check (module and Tk library)

    TK_AVAILABLE = True
except ImportError:
    TK_AVAILABLE = False


class TestCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / 'src'
        self.src.mkdir()
        (self.src / 'main.py').write_text('import py16\nfrom game import update, draw\npy16.run(update, draw)\n')
        (self.src / 'game.py').write_text('def update(): pass\ndef draw(): pass\n')
        (self.src / 'data').mkdir()
        (self.src / 'data' / 'a.bin').write_bytes(b'\x00\xff' * 200)
        self.arc = self.root / 'game.p16archiv'

    def call(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main([str(a) for a in args])
        self.assertEqual(status, code, err.getvalue())
        if code == 2:
            self.assertEqual(out.getvalue(), '')
            self.assertIn('Error:', err.getvalue())
        return out.getvalue()

    def pack(self, *args):
        return json.loads(self.call('pack', self.src, '-o', self.arc, '--json', *args))

    def test_subprocess_headless(self):
        result = subprocess.run([sys.executable, '-m', 'py16archiv', '--version'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'p16archiv ' + __version__)
        result = subprocess.run(
            [sys.executable, '-m', 'py16archiv', 'pack', str(self.src), '-o', str(self.arc), '--json'],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['file_count'], 3)
        subprocess.run(
            [
                sys.executable,
                '-c',
                'import sys; from py16archiv.cli import main; main(["list", sys.argv[1]]); assert "tkinter" not in sys.modules and "py16" not in sys.modules',
                str(self.arc),
            ],
            check=True,
            capture_output=True,
        )

    def test_all_modes_and_selective_extract(self):
        for mode in ('store', 'auto', 'zlib', 'lzma', 'bzip2'):
            info = self.pack('--method', mode, '--force', '--author', 'Me', '--link', 'https://example.com')
            self.assertEqual(info['format_version'], 1 if mode == 'store' else 2)
            self.assertTrue(json.loads(self.call('verify', self.arc, '--json'))['valid'])
            data = json.loads(self.call('list', self.arc, '--search', 'DATA/', '--json'))
            self.assertEqual(data['metadata']['author'], 'Me')
            self.assertEqual([x['path'] for x in data['members']], ['data/a.bin'])
            dest = self.root / mode
            result = json.loads(self.call('extract', self.arc, '-o', dest, '--member', 'data/a.bin', '--json'))
            self.assertEqual(result['extracted'], 1)
            self.assertEqual((dest / 'data/a.bin').read_bytes(), (self.src / 'data/a.bin').read_bytes())
            self.assertFalse((dest / 'main.py').exists())
            self.assertEqual(
                json.loads(self.call('extract', self.arc, '-o', dest, '--member', 'data/a.bin', '--json'))['reused'], 1
            )

    def test_no_clobber_and_alias(self):
        self.pack()
        before = self.arc.read_bytes()
        self.call('pack', self.src, '-o', self.arc, code=2)
        self.assertEqual(self.arc.read_bytes(), before)
        self.call('pack', self.src / 'main.py', '-o', self.src / 'main.py', '--force', code=2)
        alias = self.root / 'alias'
        alias.hardlink_to(self.arc) if hasattr(alias, 'hardlink_to') else __import__('os').link(self.arc, alias)
        self.call('recompress', self.arc, '-o', alias, '--force', code=2)
        self.call('pack', self.src, '-o', self.src / 'game.py', '--force', code=2)
        dest = self.root / 'dest'
        dest.mkdir()
        (dest / 'main.py').write_text('existing')
        self.call('extract', self.arc, '-o', dest, code=2)
        self.assertFalse((dest / 'data').exists())
        self.assertEqual((dest / 'main.py').read_text(), 'existing')

    def test_invalid_archive(self):
        self.pack()
        self.arc.write_bytes(self.arc.read_bytes()[:-12])
        for cmd in ('verify', 'list', 'info'):
            self.call(cmd, self.arc, '--json', code=2)
        self.call('extract', self.arc, '-o', self.root / 'dest', code=2)
        self.assertFalse((self.root / 'dest').exists())

    def test_edits_and_diff(self):
        self.pack()
        other = self.root / 'other.p16archiv'
        self.call('recompress', self.arc, '-o', other, '-m', 'store')
        self.assertTrue(json.loads(self.call('diff', self.arc, other, '--json'))['identical'])
        extra = self.root / 'manual.md'
        extra.write_text('Hello')
        self.call('add', other, extra, '--prefix', 'docs', '-o', other, '--force')
        self.call('rename', other, 'game.py', 'code/game.py', '-o', other, '--force')
        self.call('remove', other, 'main.py', '-o', other, '--force')
        self.call('metadata', other, '--author', 'New', '--link', 'https://example.com', '-o', other, '--force')
        diff = json.loads(self.call('diff', self.arc, other, '--json', code=1))
        self.assertEqual(diff['added'], ['code/game.py', 'docs/manual.md'])
        self.assertEqual(diff['removed'], ['game.py', 'main.py'])
        self.assertTrue(diff['metadata_changed'])
        self.assertEqual(ArchiveDocument.open(other).get('docs/manual.md').contents, b'Hello')
        self.assertEqual(ArchiveDocument.open(self.arc).info.file_count, 3)

    def test_sfx_and_detection(self):
        self.pack()
        target = self.root / 'sfx.py'
        for input_args in [(self.src,), (self.arc, '--from-archive')]:
            data = json.loads(self.call('detect', *input_args, '--json'))
            self.assertEqual(data['candidates'], [{'path': 'main.py', 'mode': 'python'}])
            data = json.loads(self.call('sfx', *input_args, '--detect', '-o', target, '--force', '--json'))
            self.assertEqual(data['autorun'], 'main.py')
            compile(target.read_text(), str(target), 'exec')
        self.call('sfx', self.arc, '--from-archive', '--autorun', 'missing.py', '-o', self.root / 'bad.py', code=2)
        self.assertFalse((self.root / 'bad.py').exists())
        canvas = self.root / 'image.p16canvas'
        canvas.write_text('# P16CANVAS 256x224 v2\n' + ('01' * 256 + '\n') * 224)
        self.call(
            'sfx',
            self.src,
            '--autorun',
            'main.py',
            '--canvas',
            canvas,
            '--preset',
            'DOOM',
            '--title',
            'TEST',
            '-o',
            target,
            '--force',
        )
        self.assertIn('TEST', target.read_text())

    def test_cache_and_collisions(self):
        cache = self.src / '__pycache__'
        cache.mkdir()
        (cache / 'game.pyc').write_bytes(b'cache')
        self.assertEqual(self.pack('--exclude-cache')['file_count'], 3)
        other = self.root / 'main.py'
        other.write_text('collision')
        self.call('pack', self.src, other, '-o', self.root / 'bad.p16archiv', code=2)
        link = self.src / 'linked'
        link.symlink_to(other)
        self.call('pack', self.src, '-o', self.root / 'bad.p16archiv', code=2)

    def test_crypto_dispatch(self):
        self.pack()
        out = self.root / 'encrypted.p16Xarc7d'
        with patch.object(crypto, 'CRYPTO_AVAILABLE', False):
            self.call('encrypt', self.arc, '-o', out, '--algorithm', 'hypercube7d', '--password-stdin', code=2)
        with (
            patch.object(crypto, 'CRYPTO_AVAILABLE', True),
            patch.object(crypto, 'encrypt_file') as enc,
            patch('sys.stdin', io.StringIO('secret\n')),
        ):
            self.call('encrypt', self.arc, '-o', out, '--algorithm', 'hypercube7d', '--password-stdin')
            enc.assert_called_once_with(str(self.arc), str(out), 'secret', overwrite=False)
        with (
            patch.object(crypto, 'CRYPTO_AVAILABLE', True),
            patch.object(crypto, 'decrypt_file') as dec,
            patch('sys.stdin', io.StringIO('secret\n')),
        ):
            out.write_bytes(b'fake')
            dst = self.root / 'decoded.p16archiv'
            self.call('decrypt', out, '-o', dst, '--password-stdin')
            dec.assert_called_once_with(str(out), str(dst), 'secret', overwrite=False)

    def test_encrypt_defaults_to_authenticated_envelope(self):
        self.pack()
        out = self.root / 'encrypted.p16enc'
        with (
            patch.object(security, 'encrypt_file') as modern,
            patch.object(crypto, 'encrypt_file') as legacy,
            patch('sys.stdin', io.StringIO('secret\n')),
        ):
            self.call('encrypt', self.arc, '-o', out, '--password-stdin')
        modern.assert_called_once_with(
            str(self.arc), str(out), 'secret', algorithm='aes-256-gcm', kdf='auto', overwrite=False
        )
        legacy.assert_not_called()
        # Explicit legacy use still works, with a note on stderr only.
        err = io.StringIO()
        with (
            patch.object(crypto, 'CRYPTO_AVAILABLE', True),
            patch.object(crypto, 'encrypt_file') as legacy,
            patch('sys.stdin', io.StringIO('secret\n')),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(
                main(
                    [
                        'encrypt',
                        str(self.arc),
                        '-o',
                        str(self.root / 'legacy.p16Xarc7d'),
                        '--algorithm',
                        'hypercube7d',
                        '--password-stdin',
                        '--json',
                    ]
                ),
                0,
            )
        legacy.assert_called_once()
        self.assertIn('legacy', err.getvalue())
        self.assertEqual(json.loads(stdout.getvalue())['output'], str(self.root / 'legacy.p16Xarc7d'))

    @unittest.skipUnless(TK_AVAILABLE, 'tkinter not available')
    def test_default_gui_dispatch(self):
        with patch('py16archiv.gui.launch') as launch:
            self.call()
            self.call('gui')
            self.assertEqual(launch.call_count, 2)
