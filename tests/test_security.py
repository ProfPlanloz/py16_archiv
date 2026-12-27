import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from py16archiv import crypto, security, signatures, trust, cli

try:
    import cryptography  # noqa: F401 - availability check

    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False


@unittest.skipUnless(HAS_CRYPTO, 'optional cryptography backend not installed')
class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'input.bin'
        self.source.write_bytes(bytes(range(256)) * 300)
        self.enc = self.root / 'input.p16enc'
        self.out = self.root / 'output.bin'
        self.store_path = self.root / 'trusted.json'

    def encrypt(self, **kw):
        security.encrypt_file(self.source, self.enc, 'correct horse battery staple', **kw)

    def decrypt(self, **kw):
        security.decrypt_file(self.enc, self.out, 'correct horse battery staple', **kw)

    def keys(self, stem='author'):
        private, public = (self.root / (stem + x) for x in ('-private.pem', '-public.pem'))
        signatures.generate_keys(private, public, b'long test password')
        return private, public

    def call(self, *args, password='', code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            patch('sys.stdin', io.StringIO(password + '\n')),
        ):
            actual = cli.main([str(a) for a in args])
        self.assertEqual(actual, code, stderr.getvalue())
        return stdout.getvalue()

    def test_roundtrip_algorithms_scrypt(self):
        for algorithm in security.ALGORITHMS:
            with self.subTest(algorithm=algorithm):
                self.encrypt(algorithm=algorithm, kdf='scrypt', overwrite=True)
                info = security.inspect_file(self.enc)
                self.assertEqual(info['algorithm'], algorithm)
                self.assertEqual(info['kdf'], 'scrypt')
                self.assertFalse(info['authenticated'])
                self.decrypt(overwrite=True)
                self.assertEqual(self.source.read_bytes(), self.out.read_bytes())

    @unittest.skipUnless(crypto.ARGON2_AVAILABLE, 'optional Argon2 backend not installed')
    def test_argon2id_empty_and_randomized(self):
        self.source.write_bytes(b'')
        self.encrypt(kdf='argon2id')
        before = self.enc.read_bytes()
        self.encrypt(kdf='argon2id', overwrite=True)
        self.assertNotEqual(before, self.enc.read_bytes())
        self.decrypt()
        self.assertEqual(self.out.read_bytes(), b'')

    def test_authentication_and_atomic_preservation(self):
        self.encrypt(kdf='scrypt')
        original = self.enc.read_bytes()
        self.out.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError, 'Authentication failed'):
            security.decrypt_file(self.enc, self.out, 'wrong password', overwrite=True)
        for pos in (5, 16, 32, 44, len(original) - 1):
            mutated = bytearray(original)
            mutated[pos] ^= 3 if pos == 5 else 1
            self.enc.write_bytes(mutated)
            with self.assertRaises(ValueError):
                self.decrypt(overwrite=True)
            self.assertEqual(self.out.read_bytes(), b'keep')
        for data in (original[:-1], original + b'x', original[:20]):
            self.enc.write_bytes(data)
            with self.assertRaises(ValueError):
                self.decrypt(overwrite=True)
            self.assertEqual(self.out.read_bytes(), b'keep')
        self.assertFalse(list(self.root.glob('.p16archiv-*.tmp')))

    def test_limits_and_no_clobber(self):
        with self.assertRaises(ValueError):
            security.encrypt_file(self.source, self.source, 'pw')
        with self.assertRaises(ValueError):
            security.encrypt_file(self.source, self.enc, '')
        with patch.object(security, 'MAX_PLAINTEXT', 10):
            with self.assertRaises(ValueError):
                self.encrypt()
        self.encrypt()
        original = self.enc.read_bytes()
        with self.assertRaises(FileExistsError):
            self.encrypt()
        self.assertEqual(original, self.enc.read_bytes())
        mutated = bytearray(original)
        mutated[6] = crypto.KDF_SCRYPT
        mutated[7:16] = crypto._pack_params(crypto.KDF_SCRYPT, {'log2_n': 20, 'r': 32, 'p': 8})
        self.enc.write_bytes(mutated)
        with patch.object(crypto, '_derive_key') as derive:
            with self.assertRaises(ValueError):
                self.decrypt()
            derive.assert_not_called()

    def test_cli_encryption(self):
        pw = 'correct horse battery staple'
        self.call(
            'encrypt',
            self.source,
            '-o',
            self.enc,
            '--algorithm',
            'chacha20-poly1305',
            '--kdf',
            'scrypt',
            '--password-stdin',
            password=pw,
        )
        info = json.loads(self.call('crypto-info', self.enc, '--json'))
        self.assertEqual(info['algorithm'], 'chacha20-poly1305')
        self.call('decrypt', self.enc, '-o', self.out, '--password-stdin', password='wrong', code=2)
        self.assertFalse(self.out.exists())
        self.call('decrypt', self.enc, '-o', self.out, '--password-stdin', password=pw)
        self.assertEqual(self.source.read_bytes(), self.out.read_bytes())

    def test_trust_explicit_and_signature(self):
        private, public = self.keys()
        _, other = self.keys('other')
        fp, _ = trust.identify(public)
        other_fp, _ = trust.identify(other)
        store = trust.TrustStore(self.store_path)
        with self.assertRaises(ValueError):
            store.add(public, 'Author', other_fp)
        self.assertFalse(self.store_path.exists())
        store.add(public, 'Author', fp)
        store.add(other, 'Other', other_fp)
        sig = self.root / 'input.p16sig'
        signatures.sign(self.source, private, sig, b'long test password')
        loaded = trust.TrustStore(self.store_path)
        self.assertTrue(loaded.verify(self.source, sig, fp)['valid'])
        with self.assertRaises(ValueError):
            loaded.verify(self.source, sig, other_fp)
        self.source.write_bytes(b'tampered')
        with self.assertRaises(ValueError):
            loaded.verify(self.source, sig, fp)
        loaded.remove(fp)
        with self.assertRaises(ValueError):
            trust.TrustStore(self.store_path).verify(self.source, sig, fp)

    def test_store_corruption_and_stale_edit(self):
        _, public = self.keys()
        fp, _ = trust.identify(public)
        stale = trust.TrustStore(self.store_path)
        store = trust.TrustStore(self.store_path)
        store.add(public, 'Author', fp)
        with self.assertRaises(ValueError):
            stale.add(public, 'Author', fp)
        data = json.loads(self.store_path.read_text())
        data['keys'][fp]['key'] = 'AAAA'
        self.store_path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            trust.TrustStore(self.store_path)

    def test_cli_trust_workflow(self):
        private, public = self.keys()
        fp = json.loads(self.call('key-fingerprint', '--public-key', public, '--json'))['fingerprint']
        opts = ('--trust-store', self.store_path)
        self.call('trust-add', '--public-key', public, '--label', 'Author', '--fingerprint', fp, *opts)
        rows = json.loads(self.call('trust-list', *opts, '--json'))['keys']
        self.assertEqual(rows, [{'fingerprint': fp, 'label': 'Author'}])
        sig = self.root / 'sig.p16sig'
        self.call(
            'sign', self.source, '--private-key', private, '-o', sig, '--password-stdin', password='long test password'
        )
        self.call('verify-signature', self.source, '--signature', sig, '--fingerprint', fp, *opts)
        self.call('trust-remove', '--fingerprint', fp, *opts)
        self.call('verify-signature', self.source, '--signature', sig, '--fingerprint', fp, *opts, code=2)
