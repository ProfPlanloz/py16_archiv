"""Optional detached Ed25519 signatures over a domain-separated SHA-256 digest.

Public keys must be supplied from a trusted source; the signature never embeds
or chooses its own trusted key. This is a P16-specific signature format.
"""

import base64
import hashlib
import json
from pathlib import Path
from .fileio import atomic_output, require_distinct
from .streaming import hash_file

DOMAIN = b'P16ARCHIV detached signature v1\0'


def _backend():
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature
    except ImportError as exc:
        raise RuntimeError('Install the optional crypto extra: pip install .[signatures]') from exc
    return serialization, Ed25519PrivateKey, Ed25519PublicKey, InvalidSignature


def generate_keys(private, public, password):
    """Generate encrypted PKCS8 private key and PEM public key, no overwrite."""
    ser, priv, _, _ = _backend()
    if not isinstance(password, bytes) or not password:
        raise ValueError('A nonempty private-key password is required')
    if Path(private).resolve() == Path(public).resolve():
        raise ValueError('Private and public paths must differ')
    for p in (private, public):
        if Path(p).exists() or Path(p).is_symlink():
            raise FileExistsError(str(p))
    key = priv.generate()
    with atomic_output(private, overwrite=False, private=True) as out:
        out.write(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(password)))
    with atomic_output(public, overwrite=False) as out:
        out.write(key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))


def _read(path, limit=65536):
    with open(path, 'rb') as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Oversized key or signature file')
    return data


def sign(path, private, output, password, *, overwrite=False):
    ser, priv, _, _ = _backend()
    require_distinct(path, output)
    require_distinct(private, output)
    key = ser.load_pem_private_key(_read(private), password=password)
    if not isinstance(key, priv):
        raise ValueError('Expected Ed25519 private key')
    digest = hash_file(path)
    sig = key.sign(DOMAIN + bytes.fromhex(digest))
    data = {
        'version': 1,
        'algorithm': 'ed25519-sha256-p16',
        'sha256': digest,
        'signature': base64.b64encode(sig).decode('ascii'),
    }
    with atomic_output(output, overwrite=overwrite) as out:
        out.write((json.dumps(data, indent=2) + '\n').encode('ascii'))
    return data


def verify(path, public, signature):
    ser, _, pub, invalid = _backend()
    key = ser.load_pem_public_key(_read(public))
    if not isinstance(key, pub):
        raise ValueError('Expected Ed25519 public key')
    result = verify_key(path, key, signature)
    raw = key.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    return {**result, 'fingerprint': hashlib.sha256(raw).hexdigest()}


def verify_key(path, key, signature):
    _, _, pub, invalid = _backend()
    if not isinstance(key, pub):
        raise ValueError('Expected Ed25519 public key')
    data = json.loads(_read(signature))
    if (
        not isinstance(data, dict)
        or set(data) != {'version', 'algorithm', 'sha256', 'signature'}
        or type(data['version']) is not int
        or data['version'] != 1
        or data['algorithm'] != 'ed25519-sha256-p16'
    ):
        raise ValueError('Unsupported signature format')
    digest = hash_file(path)
    if digest != data['sha256']:
        raise ValueError('Signed file hash mismatch')
    sig = base64.b64decode(data['signature'], validate=True)
    if len(sig) != 64:
        raise ValueError('Invalid signature length')
    try:
        key.verify(sig, DOMAIN + bytes.fromhex(digest))
    except invalid as exc:
        raise ValueError('Invalid signature or wrong public key') from exc
    return {'valid': True, 'sha256': digest, 'algorithm': data['algorithm']}
