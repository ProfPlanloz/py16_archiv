"""Headless integration tests. No actual py16 or pygame is required."""

import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from py16archiv import build_archive, extract_archive, build_sfx_script
from py16archiv.launcher import discover_entries, adapt_starter


class Engine(types.ModuleType):
    def __init__(self):
        super().__init__('py16')
        self.key = False
        self.started = []
        self.WIDTH = 256
        self.HEIGHT = 224
        self.tiles = {}
        self.calls = []

    def btnp(self, key):
        return self.key

    def btn(self, *args, **kwargs):
        return False

    def run_cart(self, path):
        self.started.append(path)

    def run(self, *args, **kwargs):
        raise AssertionError('Nested py16.run() must never happen')

    def mset(self, x, y, tile, layer=0):
        self.tiles[x, y, layer] = tile

    def mget(self, x, y, layer=0):
        return self.tiles.get((x, y, layer), 0)

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        if name.startswith('WAVE_'):
            return 0
        return lambda *a, **k: self.calls.append(name) if name not in ('t', 'rnd', 'player_connected') else 0


class TestSFX(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / 'src'
        self.src.mkdir()
        self.engine = Engine()
        self.patcher = patch.dict(sys.modules, {'py16': self.engine})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def archive(self, files):
        entries = []
        for name, data in files.items():
            file = self.src / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data.encode() if isinstance(data, str) else data)
            entries.append((str(file), name))
        return build_archive(entries), entries

    def cart(self, source):
        env = {'__name__': 'cart', '__file__': str(self.root / 'test.p16')}
        exec(compile(source, '<sfx>', 'exec'), env)
        env['FRAME_BUDGET'] = float('inf')  # one frame, however slow the machine is
        env['init']()
        return env

    def extract(self, env):
        self.engine.key = True
        env['update']()
        self.engine.key = False
        env['update']()
        env['update']()
        self.assertIn(env['state'], (3, 4), env['status_msg'])
        return Path(env['dest_dir'])

    def launch(self, env):
        self.engine.key = True
        env['update']()
        self.engine.key = False
        self.assertEqual(env['state'], 4, env['status_msg'])
        return Path(self.engine.started[-1])

    def native(self, path):
        cart = json.loads(path.read_text())
        self.assertEqual(cart['version'], 3)
        self.assertEqual(len(base64.b64decode(cart['sheet'])), 65536)
        env = {'__name__': 'cart', '__file__': str(path)}
        exec(compile(cart['code'], str(path), 'exec'), env)
        env['init']()
        return env

    def test_extract_only_and_old_format(self):
        content, _ = self.archive({'data.bin': b'\x00\xff', 'pkg/__pycache__/x.pyc': b'cache'})
        desktop = self.root / 'desktop'
        self.assertEqual(extract_archive(content, str(desktop)).extracted, 2)
        env = self.cart(build_sfx_script(content))
        dest = self.extract(env)
        self.assertEqual(env['extracted_count'], 2)
        self.assertEqual((dest / 'data.bin').read_bytes(), b'\x00\xff')
        self.assertFalse(self.engine.started)

    def test_native_formats(self):
        for ext in ('.p16', '.pdf'):
            with self.subTest(ext=ext):
                content, _ = self.archive({'folder/game' + ext: b'cart content'})
                env = self.cart(build_sfx_script(content, 'folder/game' + ext))
                dest = self.extract(env)
                self.assertEqual(self.launch(env), dest / ('folder/game' + ext))
                self.assertFalse((dest / '_p16archiv_launcher.p16').exists())

    def test_modular_callbacks_and_assets(self):
        content, entries = self.archive(
            {
                'start.py': 'import py16\nfrom pkg.game import init, update, draw\npy16.run(update, draw, init)\n',
                'pkg/__init__.py': '',
                'pkg/game.py': 'from .util import value\nimport helper\ncount=0\ndef init():\n global count\n with open("asset.txt") as handle:\n  count=int(handle.read())+value+helper.n\ndef update():\n global count\n import lazy\n count+=lazy.n\ndef draw():\n assert count>0\n',
                'pkg/util.py': 'value=2',
                'helper.py': 'n=3',
                'lazy.py': 'n=4',
                'asset.txt': '5',
                'pkg/__pycache__/game.pyc': b'cache',
            }
        )
        self.assertEqual(discover_entries(entries), [('start.py', 'python')])
        env = self.cart(build_sfx_script(content, 'start.py'))
        dest = self.extract(env)
        self.assertFalse((dest / 'pkg/__pycache__').exists())
        cwd, path = os.getcwd(), list(sys.path)
        sentinel = types.ModuleType('helper')
        sentinel.n = 999
        with patch.dict(sys.modules, {'helper': sentinel}):
            launcher = self.native(self.launch(env))
            self.assertEqual(launcher['_cache']['pkg.game'].count, 10)
            launcher['update']()
            launcher['draw']()
            self.assertEqual(launcher['_cache']['pkg.game'].count, 14)
            self.assertIs(sys.modules['helper'], sentinel)
            self.assertNotIn('pkg', sys.modules)
            launcher['init']()
            self.assertEqual(launcher['_cache']['pkg.game'].count, 10)
        self.assertEqual(os.getcwd(), cwd)
        self.assertEqual(sys.path, path)

    def test_nested_package_and_guard(self):
        content, _ = self.archive(
            {
                'project/pkg/__init__.py': '',
                'project/pkg/main.py': 'from py16 import run as start\nfrom .game import step, render\nif __name__ == "__main__":\n start(draw=render, update=step)\n',
                'project/pkg/game.py': 'n=0\ndef step():\n global n\n n+=1\ndef render():\n pass\n',
            }
        )
        env = self.cart(build_sfx_script(content, 'project/pkg/main.py'))
        self.extract(env)
        launcher = self.native(self.launch(env))
        launcher['update']()
        self.assertEqual(launcher['_cache']['pkg.game'].n, 1)

    def test_two_games_same_module_names(self):
        def make(value):
            content, _ = self.archive(
                {
                    'main.py': 'import py16\nfrom helper import update, draw\npy16.run(update, draw)',
                    'helper.py': f'n={value}\ndef update():\n global n\n n+=1\ndef draw(): pass',
                }
            )
            env = self.cart(build_sfx_script(content, 'main.py'))
            self.extract(env)
            return self.native(self.launch(env))

        first = make(10)
        second = make(100)
        first['update']()
        second['update']()
        first['update']()
        self.assertEqual(first['_cache']['helper'].n, 12)
        self.assertEqual(second['_cache']['helper'].n, 101)
        self.assertNotIn('helper', sys.modules)

    def test_cache_opt_out(self):
        content, _ = self.archive(
            {'main.py': 'import py16\ndef u(): pass\ndef d(): pass\npy16.run(u,d)', '__pycache__/main.pyc': b'cache'}
        )
        env = self.cart(build_sfx_script(content, 'main.py', exclude_cache=False))
        self.assertTrue((self.extract(env) / '__pycache__/main.pyc').exists())

    def test_tampering_blocks_start(self):
        content, _ = self.archive({'game.p16': 'data'})
        env = self.cart(build_sfx_script(content, 'game.p16'))
        dest = self.extract(env)
        (dest / 'game.p16').write_text('tampered')
        self.engine.key = True
        env['update']()
        self.assertEqual(env['state'], 5)
        self.assertFalse(self.engine.started)
        env['init']()
        env['update']()
        env['update']()
        env['update']()
        self.assertEqual(env['state'], 5)
        self.assertEqual((dest / 'game.p16').read_text(), 'tampered')

    def test_interrupted_extraction_is_completed(self):
        files = {
            'big.bin': os.urandom(4096),
            'empty_now.txt': 'restore me',
            'sub/missing.txt': 'gone',
            'ok.txt': 'fine',
        }
        content, _ = self.archive(files)
        script = build_sfx_script(content)
        dest = self.extract(self.cart(script))
        # Simulate carts before 3.3.1 being stopped while writing in place,
        # plus a temporary file left behind by an interrupted atomic write.
        with open(dest / 'big.bin', 'r+b') as handle:
            handle.truncate(100)
        (dest / 'empty_now.txt').write_bytes(b'')
        (dest / 'sub' / 'missing.txt').unlink()
        (dest / '.ok.txt.p16part').write_bytes(b'partial')
        env = self.cart(script)
        self.extract(env)
        self.assertEqual(env['extracted_count'], 4)
        for name, data in files.items():
            self.assertEqual((dest / name).read_bytes(), data if isinstance(data, bytes) else data.encode())
        self.assertEqual(sorted(p.name for p in dest.rglob('*.p16part*')), [])

    def test_changed_files_are_never_replaced(self):
        content, _ = self.archive({'save.txt': 'level 1'})
        script = build_sfx_script(content)
        dest = self.extract(self.cart(script))
        # Same length, longer (expected bytes as prefix), different case.
        for changed in ('level 2', 'level 1 and more', 'LEVEL 1'):
            with self.subTest(changed=changed):
                (dest / 'save.txt').write_text(changed)
                env = self.cart(script)
                self.engine.key = True
                env['update']()
                self.engine.key = False
                env['update']()
                env['update']()
                self.assertEqual(env['state'], 5, env['status_msg'])
                self.assertEqual((dest / 'save.txt').read_text(), changed)

    def test_game_may_change_its_own_data(self):
        starter = 'import py16\ndef u(): pass\ndef d(): pass\npy16.run(u, d)\n'
        content, _ = self.archive({'main.py': starter, 'game.cache': 'as delivered', 'helper.py': 'x = 1'})
        script = build_sfx_script(content, 'main.py')
        env = self.cart(script)
        self.assertEqual(env['state'], 0)
        dest = self.extract(env)
        self.launch(env)
        for changed in ('rebuilt by the game, longer than before', 'short'):
            with self.subTest(changed=changed):
                (dest / 'game.cache').write_text(changed)
                env = self.cart(script)
                if env['state'] != 3:  # shorter file: runs through the extraction once more
                    self.extract(env)
                self.launch(env)
                self.assertEqual((dest / 'game.cache').read_text(), changed)
        # Program files are still protected, missing files are restored.
        (dest / 'game.cache').unlink()
        env = self.cart(script)
        self.assertEqual(env['state'], 0)
        self.extract(env)
        self.assertEqual((dest / 'game.cache').read_text(), 'as delivered')
        (dest / 'helper.py').write_text('x = 2')
        env = self.cart(script)
        self.assertEqual(env['state'], 0)
        self.engine.key = True
        env['update']()
        self.engine.key = False
        env['update']()
        env['update']()
        self.assertEqual(env['state'], 5)

    def test_complete_installation_is_not_extracted_again(self):
        content, _ = self.archive({'game.p16': 'cart data', 'a.bin': b'123'})
        script = build_sfx_script(content, 'game.p16')
        dest = self.extract(self.cart(script))
        env = self.cart(script)
        self.assertEqual((env['state'], env['status_msg']), (3, 'READY! PRESS Z TO START'))
        env['B64_DATA'] = 'broken'  # payload is not needed any more
        self.assertEqual(self.launch(env), dest / 'game.p16')

    def test_temporary_name_never_touches_members(self):
        files = {'.a.txt.p16part': 'member, not a leftover', 'a.txt': 'payload'}
        content, _ = self.archive(files)
        env = self.cart(build_sfx_script(content))
        dest = self.extract(env)
        for name, data in files.items():
            self.assertEqual((dest / name).read_text(), data)
        self.assertEqual(env['_temp_name']('a.txt', set(files)), '.a.txt.p16part1')

    def test_python_launcher_is_written_atomically(self):
        content, _ = self.archive({'main.py': 'import py16\ndef u(): pass\ndef d(): pass\npy16.run(u, d)\n'})
        script = build_sfx_script(content, 'main.py')
        env = self.cart(script)
        dest = self.extract(env)
        launcher = self.launch(env)
        expected = launcher.read_bytes()
        launcher.write_bytes(expected[:50])
        env = self.cart(script)
        self.extract(env)
        self.assertEqual(self.launch(env), launcher)
        self.assertEqual(launcher.read_bytes(), expected)
        self.assertFalse(list(dest.glob('.*.p16part*')))

    def test_moved_installation_still_starts(self):
        content, _ = self.archive(
            {
                'main.py': 'import py16\nfrom helper import update, draw\npy16.run(update, draw)\n',
                'helper.py': 'calls = []\ndef update(): calls.append("u")\ndef draw(): calls.append("d")\n',
            }
        )
        script = build_sfx_script(content, 'main.py')
        env = self.cart(script)
        dest = self.extract(env)
        self.launch(env)
        # Move the cart and its installation folder together.
        moved = self.root / 'moved'
        moved.mkdir()
        new_dest = moved / dest.name
        dest.rename(new_dest)
        env = {'__name__': 'cart', '__file__': str(moved / 'test.p16')}
        exec(compile(script, '<sfx>', 'exec'), env)
        env['FRAME_BUDGET'] = float('inf')  # one frame, however slow the machine is
        env['init']()
        self.assertEqual(Path(env['dest_dir']), new_dest)
        self.extract(env)
        launcher = self.launch(env)
        self.assertEqual(launcher, new_dest / '_p16archiv_launcher.p16')
        code = json.loads(launcher.read_text())['code']
        self.assertIn(repr(str(new_dest)), code)
        self.assertNotIn(repr(str(dest)), code)
        game = self.native(launcher)
        game['update']()
        game['draw']()
        self.assertFalse(list(new_dest.glob('.*.p16part*')))

    def test_foreign_file_at_launcher_name_is_kept(self):
        content, _ = self.archive({'main.py': 'import py16\ndef u(): pass\ndef d(): pass\npy16.run(u, d)\n'})
        env = self.cart(build_sfx_script(content, 'main.py'))
        dest = self.extract(env)
        (dest / '_p16archiv_launcher.py').write_text('not ours')
        self.engine.key = True
        env['update']()
        self.assertEqual(env['state'], 5, env['status_msg'])
        self.assertEqual((dest / '_p16archiv_launcher.py').read_text(), 'not ours')
        self.assertFalse(self.engine.started)

    def test_extraction_spreads_over_frames(self):
        files = {f'data/{i}.bin': os.urandom(300_000) for i in range(6)}
        content, _ = self.archive(files)
        env = self.cart(build_sfx_script(content, compression='store'))
        env['FRAME_BUDGET'] = 0  # one step per frame
        dest = Path(env['dest_dir'])
        self.engine.key = True
        env['update']()
        self.engine.key = False
        env['update']()
        frames, shown = 0, []
        while env['state'] == 2:
            env['update']()
            frames += 1
            shown.append(env['status_msg'])
            if frames == 3:  # still decoding: nothing may exist on disk yet
                self.assertFalse(dest.exists())
            self.assertLess(frames, 500)
        self.assertEqual(env['state'], 4, env['status_msg'])
        self.assertGreater(frames, 10)
        percents = [int(s.split()[-1].rstrip('%')) for s in shown if s.startswith('EXTRACTING')]
        self.assertEqual(percents, sorted(percents))
        self.assertGreater(len(set(percents)), 5)
        for name, data in files.items():
            self.assertEqual((dest / name).read_bytes(), data)

    def test_manifest_is_covered_by_the_digest(self):
        content, _ = self.archive({'a.txt': 'first', 'b.txt': 'second'})
        for change in ('size', 'name', 'swap'):
            with self.subTest(change):
                env = self.cart(build_sfx_script(content))
                manifest = [list(entry) for entry in env['MANIFEST']]
                if change == 'size':
                    manifest[0][1] += 1
                    manifest[1][1] -= 1
                elif change == 'name':
                    manifest[1][0] = 'c.txt'
                else:
                    manifest.reverse()
                env['MANIFEST'] = manifest
                self.engine.key = True
                env['update']()
                self.engine.key = False
                env['update']()
                env['update']()
                self.assertEqual(env['state'], 5, env['status_msg'])
                self.assertFalse(Path(env['dest_dir']).exists())

    def test_start_checks_installed_files_without_decoding(self):
        content, _ = self.archive({'game.p16': 'cart data'})
        env = self.cart(build_sfx_script(content, 'game.p16'))
        dest = self.extract(env)
        env['B64_DATA'] = 'broken'  # payload not needed to verify and start
        self.assertEqual(self.launch(env), dest / 'game.p16')

    def test_identity_uses_previous_payload_digest(self):
        import hashlib
        from py16archiv import sfx

        content, _ = self.archive({'x/a.bin': b'\x00\xff' * 99, 'b.txt': 'äöü', 'empty': b''})
        records = sfx._validated_records(content)
        legacy = json.dumps(
            [(n, base64.b64encode(d).decode('ascii'), h) for n, d, h in records],
            ensure_ascii=True,
            separators=(',', ':'),
        ).encode('utf-8')
        self.assertEqual(sfx._legacy_digest(records), hashlib.sha256(legacy).hexdigest())
        env = self.cart(build_sfx_script(content, compression='store'))
        raw = base64.b64decode(env['B64_DATA'])
        self.assertEqual(raw, b''.join(d for _, d, _ in records))  # Base64 only once

    def test_bad_archive_and_unsupported_starters(self):
        content, _ = self.archive({'foo.py': 'print("hello")'})
        for bad in (content[:-12], content.replace('directory numbers = 1', 'directory numbers = 2')):
            with self.assertRaises(ValueError):
                build_sfx_script(bad)
        for name in ('missing.py', 'foo.py', '../foo.py'):
            with self.assertRaises(ValueError):
                build_sfx_script(content, name)
        with self.assertRaises(ValueError):
            adapt_starter('import py16\ndef boot(): py16.run(u,d)')

    def test_install_dirs_are_separate(self):
        a, _ = self.archive({'a.txt': 'first'})
        b, _ = self.archive({'a.txt': 'second'})
        self.assertNotEqual(self.cart(build_sfx_script(a))['dest_dir'], self.cart(build_sfx_script(b))['dest_dir'])

    def test_payload_and_symlink(self):
        content, _ = self.archive({'file.txt': 'abc'})
        env = self.cart(build_sfx_script(content))
        env['B64_DATA'] = base64.b64encode(b'[]').decode()
        self.engine.key = True
        env['update']()
        env['update']()
        env['update']()
        self.assertEqual(env['state'], 5)
        if hasattr(os, 'symlink'):
            env = self.cart(build_sfx_script(content))
            dest = Path(env['dest_dir'])
            dest.mkdir()
            outside = self.root / 'outside'
            outside.write_text('original')
            (dest / 'file.txt').symlink_to(outside)
            env['update']()
            env['update']()
            env['update']()
            self.assertEqual(env['state'], 5)
            self.assertEqual(outside.read_text(), 'original')


if __name__ == '__main__':
    unittest.main()
