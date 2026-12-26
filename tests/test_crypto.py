"""Header limits and output safety with a simulated cipher, not crypto validation."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from py16archiv import crypto


class FakeCipher:
    def __init__(self, key):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def encrypt_stream(self, nonce, src, dst, aad):
        dst.write(src.read())

    def decrypt_stream(self, nonce, src, dst, aad):
        dst.write(src.read())
        raise crypto.DecryptionError('simulated wrong password after writing plaintext')


class TestCrypto(unittest.TestCase):
    def test_kdf_limits(self):
        for kid, params in [(crypto.KDF_ARGON2ID, crypto.ARGON2_DEFAULTS), (crypto.KDF_SCRYPT, crypto.SCRYPT_DEFAULTS)]:
            header = crypto._pack_header(kid, params, b's' * 16, b'n' * 16)
            self.assertEqual(crypto._parse_header(io.BytesIO(header))[1], params)
        for kid, params in [
            (1, dict(time_cost=100, memory_cost=65536, parallelism=4)),
            (1, dict(time_cost=3, memory_cost=2**31, parallelism=4)),
            (2, dict(log2_n=255, r=8, p=1)),
            (2, dict(log2_n=20, r=32, p=8)),
            (2, dict(log2_n=15, r=8, p=0)),
        ]:
            with self.assertRaises(ValueError):
                crypto._parse_header(io.BytesIO(crypto._pack_header(kid, params, b's' * 16, b'n' * 16)))

    def test_bad_header_lengths(self):
        header = crypto._pack_header(2, crypto.SCRYPT_DEFAULTS, b's' * 16, b'n' * 16)
        for bad in (
            header[:-1],
            header[:6] + b'\x08' + header[7:],
            header[:16] + b'\x00' + header[17:],
            b'WRONG' + header[5:],
        ):
            with self.assertRaises(ValueError):
                crypto._parse_header(io.BytesIO(bad))

    def test_atomic_crypto_output(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(crypto, 'CRYPTO_AVAILABLE', True),
            patch.object(crypto, 'Hypercube7D', FakeCipher, create=True),
            patch.object(crypto, '_derive_key', return_value=b'k' * 32),
        ):
            root = Path(d)
            src = root / 'src'
            enc = root / 'enc'
            dest = root / 'dest'
            src.write_bytes(b'original')
            dest.write_bytes(b'preserve')
            crypto.encrypt_file(src, enc, 'pw')
            with self.assertRaises(crypto.DecryptionError):
                crypto.decrypt_file(enc, dest, 'bad')
            self.assertEqual(dest.read_bytes(), b'preserve')
            with self.assertRaises(crypto.DecryptionError):
                crypto.decrypt_file(enc, root / 'new', 'bad')
            self.assertFalse((root / 'new').exists())
            with self.assertRaises(ValueError):
                crypto.encrypt_file(src, src, 'pw')
            with self.assertRaises(ValueError):
                crypto.decrypt_file(enc, enc, 'pw')
            self.assertEqual(src.read_bytes(), b'original')
            self.assertFalse(list(root.glob('.p16archiv-*.tmp')))
