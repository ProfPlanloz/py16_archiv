"""AUTO skips the full codecs only for large, incompressible, non-repeating members."""

import os
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from py16archiv import archive, compression, packing
from py16archiv.compression import (
    AUTO_ANCHOR_SIZE,
    RepeatScanner,
    auto_should_store,
    looks_incompressible,
    sample_offsets,
)

MIB = 1024 * 1024


def text(size, seed=1):
    rng = random.Random(seed)
    words = [''.join(rng.choice('abcdefghij') for _ in range(rng.randint(2, 8))) for _ in range(300)]
    out = ' '.join(rng.choice(words) for _ in range(size // 4)).encode()
    return out[:size]


class TestPreCheck(unittest.TestCase):
    def test_samples_only_for_large_members(self):
        self.assertEqual(sample_offsets(MIB - 1), ())
        offsets = sample_offsets(3 * MIB)
        self.assertEqual(len(offsets), 4)
        self.assertEqual(offsets[0], 0)
        self.assertEqual(offsets[-1], 3 * MIB - compression.AUTO_SAMPLE_SIZE)

    def test_sample_ratio(self):
        self.assertTrue(looks_incompressible([os.urandom(65536)] * 4))
        self.assertFalse(looks_incompressible([os.urandom(65536)] * 3 + [text(65536)]))
        self.assertFalse(looks_incompressible([]))

    def test_repeat_scanner_across_block_boundaries(self):
        data = bytearray(os.urandom(300_000))
        anchor = bytes(data[1000 : 1000 + AUTO_ANCHOR_SIZE])
        for block in (7, 63, 64, 65, 4096):
            with self.subTest(block=block):
                scanner = RepeatScanner([(1000, anchor)])
                for i in range(0, len(data), block):
                    scanner.feed(bytes(data[i : i + block]))
                self.assertFalse(scanner.found, 'own position counted as repeat')
                copy = bytearray(data)
                copy[250_000 - 30 : 250_000 - 30 + AUTO_ANCHOR_SIZE] = anchor  # straddles block borders
                scanner = RepeatScanner([(1000, anchor)])
                for i in range(0, len(copy), block):
                    scanner.feed(bytes(copy[i : i + block]))
                self.assertTrue(scanner.found)

    def test_decisions(self):
        noise = os.urandom(2 * MIB)
        self.assertTrue(auto_should_store(noise))
        self.assertFalse(auto_should_store(noise[:MIB] + noise[:MIB]))  # repeated compressed data
        self.assertFalse(auto_should_store(text(2 * MIB)))
        self.assertFalse(auto_should_store(os.urandom(MIB - 1)))
        self.assertEqual(compression.encode(noise, 'auto'), ('store', noise))
        self.assertEqual(compression.encode(noise[:MIB] + noise[:MIB], 'auto')[0], 'lzma')


class TestPackFile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        noise = os.urandom(2 * MIB)
        self.files = {
            'noise.bin': noise,
            'dup.bin': noise[:MIB] + noise[:MIB],
            'text.txt': text(2 * MIB),
            'small.bin': os.urandom(200_000),
        }
        self.entries = []
        for name, data in self.files.items():
            (self.root / name).write_bytes(data)
            self.entries.append((str(self.root / name), name))

    def codecs(self, content):
        return {r.path: r.compression for r in archive.parse_archive(content)}

    def test_incompressible_member_skips_codecs(self):
        built = []
        real = packing._Candidate

        def tracking(codec, folder, limit):
            built.append(limit)
            return real(codec, folder, limit)

        target = self.root / 'out.p16archiv'
        with patch.object(packing, '_Candidate', side_effect=tracking):
            packing.pack_file(self.entries, target, compression='auto')
        sizes = {len(d) for n, d in self.files.items() if n != 'noise.bin'}
        self.assertEqual(set(built), sizes)  # candidates for every member except noise.bin
        self.assertEqual(len(built), 3 * 3)
        content = target.read_text(encoding='utf-8')
        packed = self.codecs(content)
        self.assertEqual(packed['noise.bin'], 'store')
        self.assertEqual(packed['dup.bin'], 'lzma')
        self.assertEqual({r.path: r.contents for r in archive.parse_archive(content)}, self.files)
        # In-memory AUTO (Explorer, build_archive) makes the same choices.
        self.assertEqual(self.codecs(archive.build_archive(self.entries, compression='auto')), packed)


if __name__ == '__main__':
    unittest.main()
