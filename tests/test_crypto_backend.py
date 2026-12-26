"""Hypercube7D backend discovery must never import generic modules from the working folder."""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PROBE = 'import py16archiv.crypto as c; print(c.CRYPTO_AVAILABLE); print(c.BACKEND_ERROR or "")'
FAKE_CIPHER = (
    'import pathlib\npathlib.Path(__file__).with_name("IMPORTED").write_text("yes")\nclass Hypercube7D:\n    pass\n'
)
FAKE_EXCEPTIONS = 'class DecryptionError(Exception):\n    pass\n'


@unittest.skipIf(importlib.util.find_spec('hypercube7d') is not None, 'real hypercube7d backend installed')
class TestBackendDiscovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / 'loose'
        self.folder.mkdir()
        (self.folder / 'cipher.py').write_text(FAKE_CIPHER)
        (self.folder / 'exceptions.py').write_text(FAKE_EXCEPTIONS)
        self.marker = self.folder / 'IMPORTED'

    def run_python(self, *args, backend_dir=None):
        env = {k: v for k, v in os.environ.items() if k != 'P16ARCHIV_HYPERCUBE7D_DIR'}
        env['PYTHONPATH'] = os.pathsep.join(filter(None, [str(ROOT), env.get('PYTHONPATH')]))
        if backend_dir is not None:
            env['P16ARCHIV_HYPERCUBE7D_DIR'] = backend_dir
        # The working folder is the one containing the loose files: this is the
        # situation in which the old fallback imported them.
        result = subprocess.run([sys.executable, *args], cwd=self.folder, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_loose_files_in_working_folder_are_ignored(self):
        self.assertEqual(self.run_python('-c', PROBE)[0], 'False')
        self.run_python('-m', 'py16archiv', '--version')
        self.assertFalse(self.marker.exists(), 'cipher.py from the working folder was executed')

    def test_explicit_absolute_folder_is_used(self):
        lines = self.run_python('-c', PROBE + '; print(c.Hypercube7D.__module__)', backend_dir=str(self.folder))
        self.assertEqual(lines[0], 'True')
        self.assertEqual(lines[-1], 'cipher')
        self.assertTrue(self.marker.exists())

    def test_relative_folder_is_rejected(self):
        lines = self.run_python('-c', PROBE, backend_dir='.')
        self.assertEqual(lines[0], 'False')
        self.assertIn('absolute', lines[1])
        self.assertFalse(self.marker.exists())

    def test_missing_backend_message_names_the_option(self):
        lines = self.run_python(
            '-c', 'import py16archiv.crypto as c\ntry:\n    c._require()\nexcept RuntimeError as e:\n    print(e)'
        )
        self.assertIn('P16ARCHIV_HYPERCUBE7D_DIR', lines[0])


if __name__ == '__main__':
    unittest.main()
