"""
PASSWORD-BASED KEY DERIVATION (PBKDF)

Bevorzugt Argon2id, fällt auf scrypt zurück, falls argon2 nicht installiert ist.
"""

from __future__ import annotations

import hashlib
import os

from . import _features


def derive_master_key(
    password: str | bytes | bytearray,
    salt: bytes | None = None,
) -> tuple[bytearray, bytes]:
    if isinstance(password, str):
        password_bytes = password.encode('utf-8')
    elif isinstance(password, (bytes, bytearray)):
        password_bytes = bytes(password)
    else:
        raise TypeError("Passwort muss str, bytes oder bytearray sein.")

    if salt is None:
        salt = os.urandom(16)

    if _features.HAS_ARGON2:
        import argon2.low_level
        raw_key = argon2.low_level.hash_secret_raw(
            secret=password_bytes, salt=salt, time_cost=3, memory_cost=65536,
            parallelism=4, hash_len=32, type=argon2.low_level.Type.ID
        )
    else:
        raw_key = hashlib.scrypt(
            password_bytes, salt=salt, n=65536, r=8, p=1, dklen=32
        )
    return bytearray(raw_key), salt
