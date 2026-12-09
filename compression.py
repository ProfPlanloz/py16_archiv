"""Lossless per-member compression and bounded decompression."""
import bz2
import lzma
import zlib

MODES = ('store', 'zlib', 'lzma', 'bzip2', 'auto')
MAX_FILE = 256 * 1024**2
MAX_TOTAL = 512 * 1024**2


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
        # Automatic choice: compare all supported codecs with STORE.
        best = ('store', data)
        for codec in ('zlib', 'bzip2', 'lzma'):
            candidate = encode(data, codec)
            if len(candidate[1]) < len(best[1]):
                best = candidate
        return best
    return mode, {'zlib': lambda: zlib.compress(data, 6),
                  'bzip2': lambda: bz2.compress(data, compresslevel=9),
                  'lzma': lambda: lzma.compress(data, preset=6)}[mode]()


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
                obj = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=128*1024**2)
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
