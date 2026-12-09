"""
Hypercube7D — Custom Cryptographic Engine mit SHA-1024-Kern.

WARNUNG: SHA-1024 und Hypercube7D sind selbst entworfene, NICHT auditierte
Primitive. Für produktive Geheimnisse standardisierte Verfahren verwenden
(AES-GCM/-SIV, ChaCha20-Poly1305, BLAKE3, SHA-3). Dieses Paket ist als
Lern- und Experimentierprojekt gedacht.

Öffentliche API:
    SHA1024, HMAC_SHA1024, hkdf_sha1024_into
    derive_master_key
    Hypercube7D
    CryptoError, DecryptionError, WipedError
    build_aot_extension
"""

from __future__ import annotations

from . import _features
from .cipher import Hypercube7D
from .exceptions import CryptoError, DecryptionError, WipedError
from .kdf import derive_master_key
from .mac import HMAC_SHA1024, hkdf_sha1024_into
from .sha1024 import SHA1024

__version__ = "0.1.0"

# Laufzeit-Fähigkeiten (read-only Spiegel der erkannten Features)
HAS_AOT = _features.HAS_AOT
HAS_NUMPY = _features.HAS_NUMPY
HAS_ARGON2 = _features.HAS_ARGON2

__all__ = [
    "SHA1024",
    "HMAC_SHA1024",
    "hkdf_sha1024_into",
    "derive_master_key",
    "Hypercube7D",
    "CryptoError",
    "DecryptionError",
    "WipedError",
    "build_aot_extension",
    "__version__",
]


def build_aot_extension():
    """Lazy-Wrapper: importiert numba erst beim tatsächlichen Build."""
    from .aot_builder import build_aot_extension as _build
    return _build()
