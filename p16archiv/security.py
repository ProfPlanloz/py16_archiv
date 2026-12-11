"""Optional authenticated file encryption using standard library-backed KDFs
and cryptography AEAD implementations. P16A v1 is a separate envelope format.
"""

import os
import secrets
from . import crypto
from .fileio import atomic_output, require_distinct

MAGIC = b'P16A'
VERSION = 1
ALGORITHMS = {'aes-256-gcm': 1, 'chacha20-poly1305': 2}
MAX_PLAINTEXT = 128 * 1024**2
HEADER_SIZE = 4 + 3 + 9 + 16 + 12
TAG_SIZE = 16


def _backend(algorithm):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305
    except ImportError as exc:
        raise RuntimeError('Install the optional security extra: pip install .[security]') from exc
    return {'aes-256-gcm': AESGCM, 'chacha20-poly1305': ChaCha20Poly1305}[algorithm]


def _read_header(handle):
    header = crypto._read_exact(handle, HEADER_SIZE)
    if header[:5] != MAGIC + bytes([VERSION]):
        raise ValueError('Unsupported authenticated encryption format')
    algorithm = next((name for name, value in ALGORITHMS.items() if value == header[5]), None)
    if algorithm is None:
        raise ValueError('Unsupported encryption algorithm')
    kdf = header[6]
    params = crypto._unpack_params(kdf, header[7:16])
    crypto._validate_params(kdf, params)
    return algorithm, kdf, params, header[16:32], header[32:44], header


def inspect_file(path):
    """Read unauthenticated envelope metadata; does not prove validity."""
    with open(path, 'rb') as f:
        algorithm, kdf, params, _, _, _ = _read_header(f)
    size = os.path.getsize(path) - HEADER_SIZE - TAG_SIZE
    if not 0 <= size <= MAX_PLAINTEXT:
        raise ValueError('Invalid encrypted payload size')
    return {
        'algorithm': algorithm,
        'version': VERSION,
        'kdf': 'argon2id' if kdf == crypto.KDF_ARGON2ID else 'scrypt',
        'parameters': params,
        'plaintext_bytes': size,
        'authenticated': False,
    }


def is_modern(path):
    with open(path, 'rb') as f:
        return f.read(4) == MAGIC


def _password(password):
    if not isinstance(password, str) or not password:
        raise ValueError('A nonempty password is required')


def _bounded_read(handle, maximum):
    data = handle.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError('Authenticated encryption supports at most 128 MiB of plaintext')
    return data


def encrypt_file(source, output, password, *, algorithm='aes-256-gcm', kdf='auto', overwrite=False):
    """Encrypt arbitrary regular file bytes; no archive or code execution."""
    _password(password)
    require_distinct(source, output)
    if algorithm not in ALGORITHMS or kdf not in ('auto', 'argon2id', 'scrypt'):
        raise ValueError('Unsupported encryption algorithm or KDF')
    cipher = _backend(algorithm)
    use_argon = kdf == 'argon2id' or (kdf == 'auto' and crypto.ARGON2_AVAILABLE)
    kid = crypto.KDF_ARGON2ID if use_argon else crypto.KDF_SCRYPT
    params = dict(crypto.ARGON2_DEFAULTS) if use_argon else {'log2_n': 16, 'r': 8, 'p': 1}
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = MAGIC + bytes([VERSION, ALGORITHMS[algorithm], kid]) + crypto._pack_params(kid, params) + salt + nonce
    if os.path.getsize(source) > MAX_PLAINTEXT:
        raise ValueError('Authenticated encryption supports at most 128 MiB of plaintext')
    with open(source, 'rb') as f:
        data = _bounded_read(f, MAX_PLAINTEXT)
    key = crypto._derive_key(password, salt, kid, params)
    encrypted = cipher(key).encrypt(nonce, data, header)
    with atomic_output(output, overwrite=overwrite) as f:
        f.write(header)
        f.write(encrypted)


def decrypt_file(source, output, password, *, overwrite=False):
    """Authenticate the entire envelope before writing any plaintext to disk."""
    _password(password)
    require_distinct(source, output)
    if not HEADER_SIZE + TAG_SIZE <= os.path.getsize(source) <= HEADER_SIZE + TAG_SIZE + MAX_PLAINTEXT:
        raise ValueError('Invalid encrypted payload size')
    with open(source, 'rb') as f:
        algorithm, kid, params, salt, nonce, header = _read_header(f)
        cipher = _backend(algorithm)
        from cryptography.exceptions import InvalidTag

        payload = _bounded_read(f, MAX_PLAINTEXT + TAG_SIZE)
    if len(payload) < TAG_SIZE:
        raise ValueError('Truncated encrypted payload')
    key = crypto._derive_key(password, salt, kid, params)
    try:
        data = cipher(key).decrypt(nonce, payload, header)
    except InvalidTag as exc:
        raise ValueError('Authentication failed: wrong password or modified encrypted file') from exc
    with atomic_output(output, overwrite=overwrite, private=True) as f:
        f.write(data)
