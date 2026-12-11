"""Explicit local trust registry. Fingerprints identify raw Ed25519 public keys.
This is not a CA, and the local store must be protected by the user's OS.
"""

import base64
import hashlib
import json
from pathlib import Path
from . import signatures
from .fileio import atomic_output

DEFAULT_STORE = Path.home() / '.p16archiv' / 'trusted_keys.json'
MAX_KEYS = 1000


def _raw(key):
    ser, _, pub, _ = signatures._backend()
    if not isinstance(key, pub):
        raise ValueError('Expected Ed25519 public key')
    return key.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)


def identify(public):
    ser, _, _, _ = signatures._backend()
    raw = _raw(ser.load_pem_public_key(signatures._read(public)))
    return hashlib.sha256(raw).hexdigest(), base64.b64encode(raw).decode('ascii')


class TrustStore:
    def __init__(self, path=DEFAULT_STORE):
        self.path = Path(path).expanduser()
        self.keys = {}
        if self.path.is_symlink():
            raise ValueError('Trust store must not be a symbolic link')
        self._original = signatures._read(self.path, 1024**2) if self.path.exists() else None
        if self._original is not None:
            data = json.loads(self._original)
            if (
                not isinstance(data, dict)
                or set(data) != {'version', 'keys'}
                or type(data['version']) is not int
                or data['version'] != 1
                or not isinstance(data['keys'], dict)
                or len(data['keys']) > MAX_KEYS
            ):
                raise ValueError('Invalid trust store')
            for fp, record in data['keys'].items():
                if (
                    not isinstance(record, dict)
                    or set(record) != {'label', 'key'}
                    or not isinstance(record['label'], str)
                    or not record['label'].strip()
                    or len(record['label']) > 200
                    or not record['label'].isprintable()
                ):
                    raise ValueError('Invalid trust record')
                raw = base64.b64decode(record['key'], validate=True)
                if len(raw) != 32 or hashlib.sha256(raw).hexdigest() != fp:
                    raise ValueError('Invalid public key fingerprint in store')
            self.keys = data['keys']

    def list(self):
        return [{'fingerprint': fp, 'label': record['label']} for fp, record in sorted(self.keys.items())]

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        current = signatures._read(self.path, 1024**2) if self.path.exists() else None
        if current != self._original:
            raise ValueError('Trust store changed; reload before editing')
        data = (json.dumps({'version': 1, 'keys': self.keys}, indent=2, ensure_ascii=True) + '\n').encode('ascii')
        if len(data) > 1024**2:
            raise ValueError('Trust store size limit exceeded')
        with atomic_output(self.path, overwrite=current is not None, private=True) as f:
            f.write(data)
        self._original = data

    def add(self, public, label, expected_fingerprint):
        fp, encoded = identify(public)
        if fp != expected_fingerprint.lower():
            raise ValueError('Fingerprint does not match the independently confirmed key')
        if not isinstance(label, str) or not label.strip() or len(label) > 200 or not label.isprintable():
            raise ValueError('Enter a printable label of 1–200 characters')
        if fp in self.keys:
            raise ValueError('Key already trusted')
        if len(self.keys) >= MAX_KEYS:
            raise ValueError('Trust store is full')
        self.keys[fp] = {'label': label, 'key': encoded}
        try:
            self._save()
        except Exception:
            del self.keys[fp]
            raise
        return fp

    def remove(self, fingerprint):
        if fingerprint not in self.keys:
            raise ValueError('Unknown trusted fingerprint')
        old = self.keys.pop(fingerprint)
        try:
            self._save()
        except Exception:
            self.keys[fingerprint] = old
            raise

    def verify(self, path, signature, fingerprint):
        if fingerprint not in self.keys:
            raise ValueError('Unknown trusted fingerprint')
        _, _, pub, _ = signatures._backend()
        record = self.keys[fingerprint]
        key = pub.from_public_bytes(base64.b64decode(record['key'], validate=True))
        return {**signatures.verify_key(path, key, signature), 'fingerprint': fingerprint, 'label': record['label']}
