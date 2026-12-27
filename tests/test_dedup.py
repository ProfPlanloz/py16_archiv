"""Collision-free member naming: same results as before, without quadratic cost."""

import posixpath
import random
import tempfile
import time
import unittest
from pathlib import Path

from py16archiv import archive, packing
from py16archiv.launcher import discover_entries


def reference_deduplicate(arcname, used):
    """The 3.3.0 algorithm, kept verbatim as the behavioural reference."""
    folded = {n.casefold() for n in used}
    if arcname.casefold() not in folded:
        return arcname
    parent = posixpath.dirname(arcname)
    stem, dot, ext = posixpath.basename(arcname).partition(".")
    counter = 1
    while True:
        counter += 1
        candidate_name = f"{stem}_{counter}{dot}{ext}"
        candidate = posixpath.join(parent, candidate_name) if parent else candidate_name
        if candidate.casefold() not in folded:
            return candidate


class TestUniqueNames(unittest.TestCase):
    def test_matches_previous_algorithm(self):
        rng = random.Random(16)
        pool = [
            'a.txt',
            'A.TXT',
            'a_2.txt',
            'a_3.txt',
            'b',
            'B',
            'b_2',
            'dir/x.tar.gz',
            'DIR/X.tar.gz',
            'dir/x_2.tar.gz',
            '.hidden',
            '.hidden_2',
            'readme',
            'readme_2.',
            'readme.',
        ]
        for seed in range(30):
            rng.seed(seed)
            names = [rng.choice(pool) for _ in range(300)]
            used, expected = set(), []
            for name in names:
                unique = reference_deduplicate(name, used)
                used.add(unique)
                expected.append(unique)
            registry, actual = archive._UniqueNames(), []
            for name in names:
                unique = registry.unique(name)
                registry.add(unique)
                actual.append(unique)
            self.assertEqual(actual, expected, f'seed {seed}')
            self.assertEqual(
                [archive._deduplicate(n, set(expected[:i])) for i, n in enumerate(names)][:50], expected[:50]
            )

    def test_unclaimed_result_is_offered_again(self):
        registry = archive._UniqueNames(['a.txt'])
        self.assertEqual(registry.unique('a.txt'), 'a_2.txt')
        self.assertEqual(registry.unique('A.txt'), 'A_2.txt')
        registry.add('a_2.txt')
        self.assertEqual(registry.unique('a.txt'), 'a_3.txt')

    def test_large_selection_is_fast(self):
        # 3.3.0 needed about 14 s for 16,000 names (quadratic); 60,000 would take minutes.
        names = [f'dir{i % 50}/file{i}.txt' for i in range(60_000)] + ['same.bin'] * 5_000
        started = time.perf_counter()
        registry = archive._UniqueNames()
        for name in names:
            registry.add(registry.unique(name))
        self.assertLess(time.perf_counter() - started, 5)
        self.assertIn('same_5000.bin', registry)

    def test_callers_keep_their_names(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            entries = []
            for i, name in enumerate(['main.py', 'MAIN.py', 'game.p16', 'game.p16', 'x/a.txt']):
                source = root / f'src{i}'
                source.write_text(
                    'import py16\ndef u(): pass\ndef d(): pass\npy16.run(u, d)\n' if name.endswith('.py') else 'data'
                )
                entries.append((str(source), name))
            self.assertEqual(
                discover_entries(entries),
                [('main.py', 'python'), ('MAIN_2.py', 'python'), ('game.p16', 'native'), ('game_2.p16', 'native')],
            )
            content = archive.build_archive(entries)
            self.assertEqual(
                [r.path for r in archive.parse_archive(content)],
                ['main.py', 'MAIN_2.py', 'game.p16', 'game_2.p16', 'x/a.txt'],
            )
            out = root / 'packed.p16archiv'
            packing.pack_file(entries, out, compression='store', deduplicate=True)
            with open(out, encoding='utf-8') as handle:
                packed = [r.path for r in archive.parse_archive(handle.read())]
            self.assertEqual(packed, ['main.py', 'MAIN_2.py', 'game.p16', 'game_2.p16', 'x/a.txt'])


if __name__ == '__main__':
    unittest.main()
