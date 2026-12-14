"""Lossless per-member compression and bounded decompression."""

import bz2
import lzma
import zlib

MODES = ('store', 'zlib', 'lzma', 'bzip2', 'auto')
MAX_FILE = 256 * 1024**2
MAX_TOTAL = 512 * 1024**2


# AUTO pre-check: large members whose samples do not shrink with fast DEFLATE
# and that show no long-range repetition are stored without running the three
# full codecs (which then only cost time: LZMA alone takes about 0.2 s/MB on
# such data). Samples cannot see repetition far apart, which LZMA's 8 MiB
# dictionary exploits (e.g. the same compressed asset stored twice inside a
# ZIP), so 16 short anchors from across the file are searched for elsewhere in
# it; any repeat means all codecs are tried. Repeats missed by every anchor
# can still cost a little compression. Files below 1 MiB always try every codec.
AUTO_SAMPLE_MIN = 1024 * 1024
AUTO_SAMPLE_SIZE = 64 * 1024
AUTO_SAMPLE_RATIO = 0.995
AUTO_ANCHORS = 16
AUTO_ANCHOR_SIZE = 64


def sample_offsets(size):
    """Offsets of the four evenly spread AUTO samples; empty below 1 MiB."""
    if size < AUTO_SAMPLE_MIN:
        return ()
    last = size - AUTO_SAMPLE_SIZE
    return tuple(last * i // 3 for i in range(4))


def looks_incompressible(samples):
    """True if every sample shrinks by less than 0.5 % with zlib level 1."""
    samples = list(samples)
    return bool(samples) and all(len(zlib.compress(s, 1)) >= AUTO_SAMPLE_RATIO * len(s) for s in samples)


def anchor_offsets(size):
    """Offsets of the evenly spread anchors used to detect long-range repeats."""
    last = size - AUTO_ANCHOR_SIZE
    return tuple(last * i // (AUTO_ANCHORS - 1) for i in range(AUTO_ANCHORS))


class RepeatScanner:
    """Feed a file in order; ``found`` turns True once any anchor occurs at a
    position other than its own. Occurrences straddling blocks are seen once."""

    def __init__(self, anchors):
        self.anchors, self.found = list(anchors), False
        self._tail, self._consumed = b'', 0

    def feed(self, block):
        if self.found or not block:
            return self.found
        buffer = self._tail + block
        start = self._consumed - len(self._tail)
        for offset, anchor in self.anchors:
            position = buffer.find(anchor)
            while position != -1:
                if start + position != offset:
                    self.found = True
                    return True
                position = buffer.find(anchor, position + 1)
        self._tail = buffer[-(AUTO_ANCHOR_SIZE - 1) :]
        self._consumed += len(block)
        return False


def auto_should_store(data):
    """AUTO pre-check for an in-memory member (see the notes above)."""
    if not looks_incompressible(data[o : o + AUTO_SAMPLE_SIZE] for o in sample_offsets(len(data))):
        return False
    scanner = RepeatScanner((o, data[o : o + AUTO_ANCHOR_SIZE]) for o in anchor_offsets(len(data)))
    return not scanner.feed(data)


def normalize_mode(mode):
    if not isinstance(mode, str) or mode.lower() not in MODES:
        raise ValueError('Unknown compression mode: ' + str(mode))
    return mode.lower()


def encode(data, mode):
    mode = normalize_mode(mode)
    if mode == 'store':
        return mode, data
    if len(data) > MAX_FILE:
        raise ValueError('Compressed archive member exceeds 256 MiB')
    if mode == 'auto':
        if auto_should_store(data):
            return 'store', data
        # Automatic choice: compare all supported codecs with STORE.
        best = ('store', data)
        for codec in ('zlib', 'bzip2', 'lzma'):
            candidate = encode(data, codec)
            if len(candidate[1]) < len(best[1]):
                best = candidate
        return best
    return mode, {
        'zlib': lambda: zlib.compress(data, 6),
        'bzip2': lambda: bz2.compress(data, compresslevel=9),
        'lzma': lambda: lzma.compress(data, preset=6),
    }[mode]()


def decode(data, codec, size):
    if not 0 <= size <= MAX_FILE:
        raise ValueError('Invalid or excessive uncompressed member size')
    if codec == 'store':
        result = data
    else:
        try:
            if codec == 'zlib':
                obj = zlib.decompressobj()
                result = obj.decompress(data, size + 1)
                if obj.unconsumed_tail:
                    raise ValueError('Compressed member exceeds declared size')
            elif codec == 'bzip2':
                obj = bz2.BZ2Decompressor()
                result = obj.decompress(data, max_length=size + 1)
            elif codec == 'lzma':
                obj = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128 * 1024**2)
                result = obj.decompress(data, max_length=size + 1)
            else:
                raise ValueError('Unknown member codec: ' + codec)
            if not obj.eof or obj.unused_data:
                raise ValueError('Incomplete, oversized or trailing compressed stream')
        except (zlib.error, OSError, EOFError, lzma.LZMAError) as exc:
            raise ValueError('Invalid compressed stream') from exc
    if len(result) != size:
        raise ValueError('Uncompressed size mismatch')
    return result
