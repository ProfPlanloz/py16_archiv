"""Starter adaptation keeps the original text, comments and line numbers."""

import json
from pathlib import Path
import sys
import tempfile
import traceback
import types
import unittest
from unittest.mock import patch

from py16archiv import build_archive, build_sfx_script
from py16archiv.launcher import adapt_starter

# Each source ends with a '# MARK' line that must keep its line number.
SOURCES = {
    'plain': 'import py16\n# comment\n\ndef u(): pass\ndef d(): pass\npy16.run(u, d)  # boot\n# MARK\n',
    'multiline_keywords': (
        'import py16\ndef u(): pass\ndef d(): pass\ndef i(): pass\n'
        'py16.run(\n    draw=d,   # draw first\n    update=u,\n    init=i,\n); after = 1\n# MARK\n'
    ),
    'guard_multiline': (
        'import py16\ndef u(): pass\ndef d(): pass\nif (__name__ ==\n        "__main__"):\n    py16.run(u, d)\n# MARK\n'
    ),
    'unicode_before_call': "import py16\ndef u(): pass\ndef d(): pass\näöü = 'ß→✓'; py16.run(u, d)\n# MARK\n",
    'alias_in_guard': (
        'from py16 import run as start\ndef u(): pass\ndef d(): pass\n'
        'if __name__ == "__main__":\n    start(update=u, draw=d)  # keep\n# MARK\n'
    ),
    'crlf': 'import py16\r\ndef u(): pass\r\ndef d(): pass\r\npy16.run(u,\r\n         d)\r\n# MARK\r\n',
    'parenthesised_target': 'import py16\ndef u(): pass\ndef d(): pass\n(py16\n .run)(u, d)\n# MARK\n',
}


def lines(text):
    return text.replace('\r\n', '\n').split('\n')


def fake_engine():
    engine = types.ModuleType('py16')

    def run(*args, **kwargs):
        raise AssertionError('a second engine loop was started')

    engine.run = run
    return engine


class TestStarterLayout(unittest.TestCase):
    def run_adapted(self, source):
        namespace = {'__name__': 'game'}

        def capture(update, draw, init=None):
            namespace['captured'] = (update, draw, init)

        namespace['_p16archiv_capture'] = capture
        with patch.dict(sys.modules, {'py16': fake_engine()}):
            exec(compile(source, 'main.py', 'exec'), namespace)
        return namespace

    def test_layouts_keep_every_line(self):
        for label, source in SOURCES.items():
            with self.subTest(label):
                adapted = adapt_starter(source, 'main.py')
                before, after = lines(source), lines(adapted)
                self.assertEqual(len(after), len(before), adapted)
                self.assertEqual(after.index('# MARK'), before.index('# MARK'))
                changed = [n for n, (a, b) in enumerate(zip(before, after)) if a != b]
                self.assertLessEqual(len(changed), 3, (changed, adapted))
                namespace = self.run_adapted(adapted)
                update, draw, init = namespace['captured']
                self.assertIs(update, namespace['u'])
                self.assertIs(draw, namespace['d'])
                self.assertIs(init, namespace['i'] if label == 'multiline_keywords' else None)

    def test_comments_and_trailing_code_survive(self):
        adapted = adapt_starter(SOURCES['multiline_keywords'], 'main.py')
        self.assertIn('    draw=d,   # draw first\n', adapted)
        self.assertEqual(self.run_adapted(adapted)['after'], 1)
        adapted = lines(adapt_starter(SOURCES['alias_in_guard'], 'main.py'))
        self.assertEqual(adapted[3], 'if True:')
        self.assertEqual(adapted[4], '    _p16archiv_capture(update=u, draw=d)  # keep')
        adapted = adapt_starter(SOURCES['unicode_before_call'], 'main.py')
        self.assertIn("äöü = 'ß→✓'; _p16archiv_capture(u, d)\n", adapted)
        self.assertIn('\r\n', adapt_starter(SOURCES['crlf'], 'main.py'))

    def test_validation_is_unchanged(self):
        bad = [
            'import py16\ndef boot(): py16.run(u, d)\n',
            'import py16\npy16.run(u, d)\npy16.run(u, d)\n',
            'import py16\npy16.run(u)\n',
            'import py16\npy16.run(*callbacks)\n',
            'import py16\npy16.run(u, d, speed=2)\n',
        ]
        bad += [f'import py16\n{name} = 1\npy16.run(u, d)\n' for name in ('_p16archiv_capture', '_p16archiv_callbacks')]
        for source in bad:
            with self.subTest(source=source), self.assertRaises(ValueError):
                adapt_starter(source, 'main.py')


class Engine(types.ModuleType):
    def __init__(self):
        super().__init__('py16')
        self.key, self.started = False, []

    def btnp(self, key):
        return self.key

    def run_cart(self, path):
        self.started.append(path)


class TestTracebackThroughCart(unittest.TestCase):
    def test_error_reports_original_line(self):
        starter = (
            'import py16\n# comment\n\n\ndef update():\n    pass\n\n\n'
            'def draw():\n    raise RuntimeError("boom")  # line 10\n\n\npy16.run(update, draw)\n'
        )
        engine = Engine()
        with tempfile.TemporaryDirectory() as d, patch.dict(sys.modules, {'py16': engine}):
            root = Path(d)
            (root / 'main.py').write_text(starter)
            content = build_archive([(str(root / 'main.py'), 'main.py')])
            cart = {'__name__': 'cart', '__file__': str(root / 'cart.p16')}
            exec(compile(build_sfx_script(content, 'main.py'), '<sfx>', 'exec'), cart)
            cart['FRAME_BUDGET'] = float('inf')  # one frame, however slow the machine is
            cart['init']()
            engine.key = True
            cart['update']()
            engine.key = False
            cart['update']()
            cart['update']()
            engine.key = True
            cart['update']()
            self.assertEqual(cart['state'], 4, cart['status_msg'])
            launcher = Path(engine.started[-1])
            game = {'__name__': 'cart', '__file__': str(launcher)}
            exec(compile(json.loads(launcher.read_text())['code'], str(launcher), 'exec'), game)
            game['init']()
            game['update']()
            try:
                game['draw']()
            except RuntimeError as exc:  # assertRaises would clear the frames
                frame = traceback.extract_tb(exc.__traceback__)[-1]
            else:
                self.fail('the game error was not raised')
        self.assertTrue(frame.filename.endswith('main.py'), frame.filename)
        self.assertEqual(frame.lineno, 10)
        self.assertIn('raise RuntimeError', starter.splitlines()[frame.lineno - 1])


if __name__ == '__main__':
    unittest.main()
