"""SFX design validation, runtime drawing and unchanged launcher behavior."""

import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import sys
import types

from py16archiv import build_archive, build_sfx_script
from py16archiv.design import DEFAULT_DESIGN, normalize_design, PRESETS


class DesignEngine(types.ModuleType):
    WIDTH, HEIGHT = 256, 224

    def __init__(self):
        super().__init__('py16')
        self.key = False
        self.calls = []
        self.started = []

    def cls(self, *args):
        self.calls.append(('cls', *args))

    def rectfill(self, *args):
        self.calls.append(('rectfill', *args))

    def text(self, *args):
        self.calls.append(('text', *args))

    def btnp(self, key):
        return self.key

    def run_cart(self, path):
        self.started.append(path)


class TestDesign(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(normalize_design(), DEFAULT_DESIGN)
        for p in PRESETS.values():
            normalize_design(p)
        for bad in (
            {'background': -1},
            {'text': 256},
            {'header': True},
            {'header': '8'},
            {'header': 4.5},
            {'title': ''},
            {'title': 'x' * 61},
            {'title': 'bad\nline'},
            {'foo': 1},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_design(bad)

    def test_runtime_draw_and_launch(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            src = root / 'game.p16'
            src.write_bytes(b'example native cart')
            content = build_archive([(str(src), 'game.p16')])
            engine = DesignEngine()
            design = dict(
                title='MY GAME',
                background=255,
                header=44,
                title_color=22,
                text=12,
                success=9,
                error=8,
                path=15,
                button=37,
                button_text=3,
            )

            def load(style=None):
                env = {'__name__': 'cart', '__file__': str(root / 'test.p16')}
                with patch.dict(sys.modules, {'py16': engine}):
                    exec(build_sfx_script(content, 'game.p16', design=style), env)
                env['FRAME_BUDGET'] = float('inf')  # one frame, however slow the machine is
                env['init']()
                return env

            env = load(design)
            default = load()
            self.assertEqual(env['INSTALL_NAME'], default['INSTALL_NAME'])
            self.assertEqual(env['B64_DATA'], default['B64_DATA'])
            self.assertEqual(env['PLAN'], default['PLAN'])
            env['draw']()
            self.assertIn(('cls', 255), engine.calls)
            self.assertIn(('rectfill', 0, 0, 256, 16, 44), engine.calls)
            self.assertIn(('text', 'MY GAME', 4, 6, 22), engine.calls)
            self.assertIn(('rectfill', 24, 176, 208, 24, 37), engine.calls)
            self.assertTrue(any(c[0] == 'text' and c[1] == 'Z / A - EXTRACT' and c[-1] == 3 for c in engine.calls))
            engine.key = True
            env['update']()
            engine.key = False
            env['update']()
            env['update']()
            self.assertEqual(env['state'], 3)
            self.assertEqual((Path(env['dest_dir']) / 'game.p16').read_bytes(), src.read_bytes())
            engine.calls.clear()
            env['draw']()
            self.assertIn(('text', 'DONE! PRESS Z TO START', 4, 30, 9), engine.calls)
            self.assertIn(('text', 'TARGET FOLDER:', 4, 82, 15), engine.calls)
            engine.key = True
            env['update']()
            self.assertEqual(engine.started, [str(Path(env['dest_dir']) / 'game.p16')])
            env['state'] = 5
            env['status_msg'] = 'ERROR'
            engine.calls.clear()
            env['draw']()
            self.assertIn(('text', 'ERROR', 4, 30, 8), engine.calls)

    def test_title_tokens_are_literal(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'data.txt'
            path.write_text('data')
            code = build_sfx_script(build_archive([(str(path), 'data.txt')]), design={'title': "__DATA__ ' \""})
            with patch.dict(sys.modules, {'py16': DesignEngine()}):
                env = {'__name__': 'cart'}
                exec(code, env)
            self.assertEqual(env['DESIGN']['title'], "__DATA__ ' \"")
