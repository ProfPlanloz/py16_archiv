"""Compression format, backward compatibility, size limits and SFX integration."""

import base64
import random
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from py16archiv import build_archive, parse_archive, verify_archive, extract_archive, build_sfx_script
from py16archiv.compression import MODES, encode, decode, MAX_FILE
from test_sfx import Engine


class CompressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = {
            'data.txt': b'Hello world!\n' * 1000,
            'dir/empty': b'',
            'random.bin': random.Random(42).randbytes(4096),
        }
        self.entries = []
        for i, (name, data) in enumerate(self.files.items()):
            p = self.root / str(i)
            p.write_bytes(data)
            self.entries.append((str(p), name))

    def test_roundtrip_all_modes(self):
        baseline = verify_archive(build_archive(self.entries))
        for mode in MODES:
            with self.subTest(mode=mode):
                content = build_archive(self.entries, compression=mode)
                info = verify_archive(content)
                self.assertEqual(info.data_hash, baseline.data_hash)
                self.assertEqual(info.total_bytes, baseline.total_bytes)
                self.assertEqual(info.format_version, 1 if mode == 'store' else 2)
                out = self.root / mode
                extract_archive(content, str(out))
                self.assertEqual({name: (out / name).read_bytes() for name in self.files}, self.files)
                self.assertEqual({r.file_dir + r.file_name: r.contents for r in parse_archive(content)}, self.files)

    def test_store_legacy_and_auto(self):
        legacy = build_archive(self.entries)
        self.assertEqual(legacy, build_archive(self.entries, compression='STORE'))
        self.assertNotIn('# P16ARCHIV v2', legacy)
        auto = build_archive(self.entries, compression='auto')
        self.assertIn('compression = "store"\nsize = 4096', auto)
        self.assertLess(verify_archive(auto).packed_bytes, verify_archive(legacy).packed_bytes)
        for data in self.files.values():
            codec, packed = encode(data, 'auto')
            self.assertEqual(len(packed), min(len(encode(data, m)[1]) for m in MODES[:-1]))
            self.assertEqual(decode(packed, codec, len(data)), data)

    def test_bounded_decoders(self):
        data = b'x' * 5000
        for codec in ('zlib', 'bzip2', 'lzma'):
            packed = encode(data, codec)[1]
            for broken, size in (
                (packed[:-1], len(data)),
                (packed + b'junk', len(data)),
                (packed, 4),
                (packed, len(data) + 1),
                (packed, MAX_FILE + 1),
            ):
                with self.subTest(codec=codec, size=size), self.assertRaises(ValueError):
                    decode(broken, codec, size)
        with self.assertRaises(ValueError):
            build_archive(self.entries, compression='unknown')

    def test_archive_rejects_bad_compressed_members(self):
        content = build_archive(self.entries, compression='zlib')
        for bad in (
            content.replace('compression = "zlib"', 'compression = "unknown"', 1),
            content.replace('size = 13000', 'size = 1', 1),
            content.replace('size = 13000', f'size = {MAX_FILE + 1}', 1),
            re.sub(r'payload = "[^"]*"', 'payload = "AAAA"', content, count=1),
            content[:-1],
        ):
            with self.subTest(bad=bad[:25]):
                for fn in (verify_archive, parse_archive, build_sfx_script):
                    with self.assertRaises(ValueError):
                        fn(bad)
                out = self.root / 'bad'
                with self.assertRaises(ValueError):
                    extract_archive(bad, str(out))
                self.assertFalse(out.exists())

    def test_sfx_modes_and_identity(self):
        content = build_archive(self.entries, compression='lzma')
        engine = Engine()
        scripts = {m: build_sfx_script(content, compression=m) for m in ('store', 'zlib', 'auto')}
        self.assertLess(len(scripts['auto']), len(scripts['store']))
        names = set()
        with patch.dict(sys.modules, {'py16': engine}):
            for mode, script in scripts.items():
                env = {'__name__': 'cart', '__file__': str(self.root / 'test.p16')}
                exec(script, env)
                env['FRAME_BUDGET'] = float('inf')  # one frame, however slow the machine is
                names.add(env['INSTALL_NAME'])
                env['init']()
                engine.key = True
                env['update']()
                engine.key = False
                env['update']()
                env['update']()
                self.assertEqual(env['state'], 4, env['status_msg'])
                for name, data in self.files.items():
                    self.assertEqual((Path(env['dest_dir']) / name).read_bytes(), data)
        self.assertEqual(len(names), 1)

    def test_sfx_malformed_stream(self):
        content = build_archive(self.entries)
        script = build_sfx_script(content, compression='zlib')
        engine = Engine()
        with patch.dict(sys.modules, {'py16': engine}):
            for variant in ('trailing', 'truncated', 'size', 'codec'):
                env = {'__name__': 'cart', '__file__': str(self.root / 'test.p16')}
                exec(script, env)
                env['FRAME_BUDGET'] = float('inf')  # one frame, however slow the machine is
                packed = base64.b64decode(env['B64_DATA'])
                if variant in ('trailing', 'truncated'):
                    env['B64_DATA'] = base64.b64encode(packed + b'x' if variant == 'trailing' else packed[:-1]).decode()
                elif variant == 'size':
                    env['PAYLOAD_SIZE'] = 1
                else:
                    env['PAYLOAD_CODEC'] = 'bad'
                env['init']()
                engine.key = True
                env['update']()
                engine.key = False
                env['update']()
                env['update']()
                self.assertEqual(env['state'], 5)
                self.assertFalse(Path(env['dest_dir']).exists())
