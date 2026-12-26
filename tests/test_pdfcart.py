import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

READY = all(importlib.util.find_spec(m) for m in ('py16', 'pygame', 'reportlab', 'pypdf', 'PIL'))


@unittest.skipUnless(READY, 'py-16 with PDF support is not installed')
class PdfCartTests(unittest.TestCase):
    def test_cover_manual_and_screenshots(self):
        from PIL import Image
        from pypdf import PdfReader

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'game').mkdir()
            (root / 'game' / 'main.py').write_text('import py16\ndef u(): pass\ndef d(): pass\npy16.run(u, d)\n')
            small = Image.effect_noise((64, 56), 90).convert('RGB')
            small.resize((256, 224), 0).save(root / 'shot.png')
            (root / 'manual.txt').write_text('@manual\n@description\nHello\n@image 1 50%\n@end\n')
            # Own process: the engine opens an (invisible) display.
            result = subprocess.run(
                [sys.executable, '-m', 'py16archiv', 'pdf', str(root / 'game'), '-o', str(root / 'out.pdf'), '--json']
                + [
                    '--autorun',
                    'main.py',
                    '--title',
                    'TEST GAME',
                    '--author',
                    'Me',
                    '--manual',
                    str(root / 'manual.txt'),
                ]
                + ['--cover', str(root / 'shot.png'), '--shot', f"{root / 'shot.png'}=Caption", '--band', '#990000'],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['autorun'], 'main.py')
            reader = PdfReader(root / 'out.pdf')
            self.assertIn('TEST GAME', reader.pages[0].extract_text())
            self.assertIn('Caption', reader.pages[1].extract_text())
            cart = json.loads(reader.attachments['cart.p16'][0])
            self.assertIn('MANIFEST', cart['code'])
            self.assertEqual(cart['meta']['cover_style'], 'custom')
