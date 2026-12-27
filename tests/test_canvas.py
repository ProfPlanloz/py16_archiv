import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import sys

from py16archiv import build_archive, build_sfx_script
from py16archiv.canvas import load_p16canvas, PIXELS
from py16archiv.design import normalize_design
from test_design import DesignEngine


class CanvasEngine(DesignEngine):
    def __init__(self):
        super().__init__()
        self.sheet = bytearray(256 * 256)
        self.frame = bytearray(PIXELS)
        self.uploads = 0
        self.sprites = 0

    def cls(self, color):
        self.frame[:] = bytes([color]) * PIXELS
        super().cls(color)

    def sset(self, x, y, color):
        self.sheet[y * 256 + x] = color
        self.uploads += 1

    def spr(self, index, x, y, w, h):
        self.sprites += 1
        sx, sy = (index % 32) * 8, (index // 32) * 8
        for j in range(h * 8):
            for i in range(w * 8):
                c = self.sheet[(sy + j) * 256 + sx + i]
                if c:
                    self.frame[(y + j) * 256 + x + i] = c


class TestCanvas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'image.p16canvas'
        self.pixels = bytes((x * 3 + y * 7) % 256 for y in range(224) for x in range(256))

    def write(self, rows):
        self.path.write_text('# P16CANVAS 256x224 v2\n' + '\n'.join(rows) + '\n')

    def test_v2_and_v1(self):
        self.write([self.pixels[i : i + 256].hex().upper() for i in range(0, PIXELS, 256)])
        self.assertEqual(load_p16canvas(self.path), self.pixels)
        self.write(['0123456789ABCDEF' * 16] * 224)
        self.assertEqual(load_p16canvas(self.path), bytes(range(16)) * 16 * 224)

    def test_bad_rows(self):
        for rows in [
            ['00' * 256] * 223,
            ['00' * 256] * 225,
            ['00' * 256] * 223 + ['0' * 256],
            ['GG' * 256] * 224,
            ['0' * 511] * 224,
        ]:
            with self.subTest(length=len(rows)), self.assertRaises(ValueError):
                self.write(rows)
                load_p16canvas(self.path)
        for design in [{'canvas': b'bad'}, {'canvas_transparent': 1}, {'show_header': 'false'}]:
            with self.assertRaises(ValueError):
                normalize_design(design)

    def test_embedded_render_and_no_install_change(self):
        self.path.write_bytes(b'original asset')
        archive = build_archive([(str(self.path), 'image.p16canvas')])
        engine = CanvasEngine()
        with patch.dict(sys.modules, {'py16': engine}):
            env = {'__name__': 'cart', '__file__': str(self.root / 'sfx.p16')}
            exec(build_sfx_script(archive, design={'canvas': self.pixels, 'background': 12, 'show_header': False}), env)
            env['FRAME_BUDGET'] = float('inf')  # one frame, however slow the machine is
            default = {'__name__': 'cart'}
            exec(build_sfx_script(archive), default)
        self.assertEqual(env['INSTALL_NAME'], default['INSTALL_NAME'])
        self.assertEqual(env['B64_DATA'], default['B64_DATA'])
        self.assertEqual(env['DESIGN']['canvas'], self.pixels)
        env['init']()
        env['draw']()
        self.assertEqual(engine.frame, bytes(c or 12 for c in self.pixels))
        self.assertEqual(engine.uploads, PIXELS)
        self.assertEqual(engine.sprites, 16)
        self.assertFalse(any(c[0] == 'text' and 'P16ARCHIV' in c[1] for c in engine.calls))
        env['draw']()
        self.assertEqual(engine.uploads, PIXELS)
        env['DESIGN']['canvas_transparent'] = False
        env['draw']()
        self.assertEqual(engine.frame, self.pixels)
        engine.key = True
        env['update']()
        engine.key = False
        env['update']()
        env['update']()
        self.assertEqual(env['state'], 4)
        self.assertEqual((Path(env['dest_dir']) / 'image.p16canvas').read_bytes(), b'original asset')
        env['init']()
        env['draw']()
        self.assertEqual(engine.uploads, PIXELS * 2)
