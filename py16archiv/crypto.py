"""Optional Hypercube7D encryption layer for ``.p16archiv`` files.

Importing this module never fails. If the Hypercube7D cipher is not installed,
:data:`CRYPTO_AVAILABLE` is ``False`` and the operations raise ``RuntimeError``
instead of blowing up at import time.

Wire format **v2** (extension ``.p16Xarc7d``)::

    [ header ][ ciphertext stream ... ]

    header = MAGIC(4="P16E") | version(1) | kdf_id(1)
             | param_len(1) | params(param_len)
             | salt_len(1) | salt | nonce_len(1) | nonce

The *entire header* is passed as the AEAD associated data, so the KDF choice,
its parameters, the salt and the nonce are all authenticated: flipping any of
them makes decryption fail loudly instead of silently producing garbage.

The key-derivation parameters are recorded in the header, so a file encrypted
on one machine decrypts on another regardless of which KDF backend each happens
to have installed (a v2 file that needs Argon2id fails with a clear message if
``argon2-cffi`` is missing, rather than deriving a wrong key from scrypt).

> v2 is intentionally incompatible with the earlier raw ``salt|nonce`` format.
"""

import hashlib
import os
import secrets
import struct

from .fileio import atomic_output, require_distinct

SALT_LEN = 16
NONCE_LEN = 16

MAGIC = b"P16E"
VERSION = 2

KDF_ARGON2ID = 1
KDF_SCRYPT = 2

# Defaults used when *encrypting* (recorded in the header for decryption).
ARGON2_DEFAULTS = {"time_cost": 3, "memory_cost": 65536, "parallelism": 4}  # memory in KiB
SCRYPT_DEFAULTS = {"log2_n": 15, "r": 8, "p": 1}

# --- Backend detection -------------------------------------------------------
# Only the installed ``hypercube7d`` package is imported automatically. Loose
# ``cipher.py`` / ``exceptions.py`` files are generic names: importing them from
# sys.path would run whatever file of that name happens to be in the current
# folder (and hand it the password). A loose copy is therefore used only when
# the user names its folder explicitly with an absolute path in this variable.
BACKEND_DIR_ENV = "P16ARCHIV_HYPERCUBE7D_DIR"
BACKEND_ERROR = None


def _load_explicit_backend(folder):
    """Import loose Hypercube7D files from one explicitly configured folder."""
    import importlib
    import sys

    if not os.path.isabs(folder):
        raise ImportError(f"{BACKEND_DIR_ENV} must be an absolute path")
    folder = os.path.realpath(folder)
    if not os.path.isfile(os.path.join(folder, "cipher.py")):
        raise ImportError(f"{BACKEND_DIR_ENV}: no cipher.py in {folder}")
    names = ("cipher", "exceptions")
    for name in names:
        loaded = sys.modules.get(name)
        if loaded is not None and os.path.dirname(os.path.realpath(getattr(loaded, "__file__", "") or "")) != folder:
            raise ImportError(f"A different '{name}' module is already imported")
    sys.path.insert(0, folder)
    try:
        modules = [importlib.import_module(name) for name in names]
    finally:
        sys.path.remove(folder)
    for module in modules:
        if os.path.dirname(os.path.realpath(getattr(module, "__file__", "") or "")) != folder:
            raise ImportError(f"'{module.__name__}' was not loaded from {folder}")
    return modules[0].Hypercube7D, modules[1].DecryptionError


try:
    from hypercube7d.cipher import Hypercube7D
    from hypercube7d.exceptions import DecryptionError

    CRYPTO_AVAILABLE = True
except ImportError:
    CRYPTO_AVAILABLE = False
    if os.environ.get(BACKEND_DIR_ENV):
        try:
            Hypercube7D, DecryptionError = _load_explicit_backend(os.environ[BACKEND_DIR_ENV])
            CRYPTO_AVAILABLE = True
        except (ImportError, AttributeError) as exc:
            BACKEND_ERROR = str(exc)
    if not CRYPTO_AVAILABLE:

        class DecryptionError(Exception):  # noqa: F811 - placeholder type
            """Placeholder so callers can always reference the type."""


try:
    from argon2.low_level import Type as _Argon2Type, hash_secret_raw as _argon2_raw

    ARGON2_AVAILABLE = True
except ImportError:
    ARGON2_AVAILABLE = False


def _require():
    if not CRYPTO_AVAILABLE:
        hint = (
            f" ({BACKEND_ERROR})"
            if BACKEND_ERROR
            else f". Install the hypercube7d package or set {BACKEND_DIR_ENV} to the absolute folder of a loose copy."
        )
        raise RuntimeError("The Hypercube7D crypto modules could not be loaded" + hint)


def _validate_params(kdf_id, params):
    """Reject resource-exhaustion parameters before invoking a KDF."""
    if kdf_id == KDF_ARGON2ID:
        t, m, p = (params[k] for k in ('time_cost', 'memory_cost', 'parallelism'))
        if not (1 <= t <= 10 and 1 <= p <= 16 and 8 * p <= m <= 262144 and t * m <= 1048576):
            raise ValueError('Argon2id parameters exceed supported resource limits')
    elif kdf_id == KDF_SCRYPT:
        logn, r, p = (params[k] for k in ('log2_n', 'r', 'p'))
        if not (1 <= logn <= 20 and 1 <= r <= 32 and 1 <= p <= 8):
            raise ValueError('scrypt parameters exceed supported resource limits')
        memory = 128 * r * (1 << logn)
        if memory > 256 * 1024**2 or memory * p > 512 * 1024**2:
            raise ValueError('scrypt parameters exceed supported resource limits')
    else:
        raise ValueError(f'Unknown KDF id: {kdf_id}')


# --- Key derivation ----------------------------------------------------------
def _derive_key(password, salt, kdf_id, params):
    """Derive a 32-byte key from ``password`` using the recorded KDF + params."""
    _validate_params(kdf_id, params)
    pw = password.encode("utf-8")
    if kdf_id == KDF_ARGON2ID:
        if not ARGON2_AVAILABLE:
            raise RuntimeError(
                "This file was encrypted with Argon2id, but 'argon2-cffi' is not "
                "installed. Install it (pip install argon2-cffi) to decrypt."
            )
        return _argon2_raw(
            secret=pw,
            salt=salt,
            time_cost=params["time_cost"],
            memory_cost=params["memory_cost"],
            parallelism=params["parallelism"],
            hash_len=32,
            type=_Argon2Type.ID,
        )
    if kdf_id == KDF_SCRYPT:
        n = 1 << params["log2_n"]
        r = params["r"]
        p = params["p"]
        maxmem = 128 * r * n * 2  # generous upper bound, well above the ~128*r*N need
        return hashlib.scrypt(pw, salt=salt, n=n, r=r, p=p, dklen=32, maxmem=maxmem)
    raise ValueError(f"Unknown KDF id: {kdf_id}")


# --- Header (de)serialisation ------------------------------------------------
def _pack_params(kdf_id, params):
    if kdf_id == KDF_ARGON2ID:
        return struct.pack(">IIB", params["time_cost"], params["memory_cost"], params["parallelism"])
    if kdf_id == KDF_SCRYPT:
        return struct.pack(">BII", params["log2_n"], params["r"], params["p"])
    raise ValueError(f"Unknown KDF id: {kdf_id}")


def _unpack_params(kdf_id, blob):
    if kdf_id == KDF_ARGON2ID:
        time_cost, memory_cost, parallelism = struct.unpack(">IIB", blob)
        return {"time_cost": time_cost, "memory_cost": memory_cost, "parallelism": parallelism}
    if kdf_id == KDF_SCRYPT:
        log2_n, r, p = struct.unpack(">BII", blob)
        return {"log2_n": log2_n, "r": r, "p": p}
    raise ValueError(f"Unknown KDF id: {kdf_id}")


def _pack_header(kdf_id, params, salt, nonce):
    pblob = _pack_params(kdf_id, params)
    return b"".join(
        [
            MAGIC,
            bytes([VERSION, kdf_id, len(pblob)]),
            pblob,
            bytes([len(salt)]),
            salt,
            bytes([len(nonce)]),
            nonce,
        ]
    )


def _read_exact(fileobj, n):
    data = fileobj.read(n)
    if len(data) != n:
        raise ValueError("File is too small or header is corrupted.")
    return data


def _parse_header(fileobj):
    """Read and validate a v2 header. Returns (kdf_id, params, salt, nonce, header_bytes)."""
    magic = _read_exact(fileobj, 4)
    if magic != MAGIC:
        raise ValueError("Unsupported or corrupted file (bad magic).")
    version = _read_exact(fileobj, 1)[0]
    if version != VERSION:
        raise ValueError(f"Unsupported format version: {version}")
    kdf_id = _read_exact(fileobj, 1)[0]
    plen = _read_exact(fileobj, 1)[0]
    if kdf_id not in (KDF_ARGON2ID, KDF_SCRYPT) or plen != 9:
        raise ValueError('Invalid KDF header')
    pblob = _read_exact(fileobj, plen)
    slen = _read_exact(fileobj, 1)[0]
    if slen != SALT_LEN:
        raise ValueError('Invalid salt length')
    salt = _read_exact(fileobj, slen)
    nlen = _read_exact(fileobj, 1)[0]
    if nlen != NONCE_LEN:
        raise ValueError('Invalid nonce length')
    nonce = _read_exact(fileobj, nlen)

    params = _unpack_params(kdf_id, pblob)
    _validate_params(kdf_id, params)
    # Reconstruct the exact header bytes for use as the AEAD associated data.
    header = b"".join(
        [
            magic,
            bytes([version, kdf_id, plen]),
            pblob,
            bytes([slen]),
            salt,
            bytes([nlen]),
            nonce,
        ]
    )
    return kdf_id, params, salt, nonce, header


# --- Byte-counting reader for progress reporting -----------------------------
class _CountingReader:
    """Wrap a binary file object and report read progress.

    The cipher drives its stream loop by reading from the input file, so the
    fraction of the input consumed is a reliable, API-agnostic progress signal
    for both encryption and decryption. Updates are throttled to whole-percent
    changes to avoid flooding the GUI event queue.
    """

    def __init__(self, fileobj, total, progress_cb):
        self._f = fileobj
        self._total = total or 1
        self._cb = progress_cb
        self._read = 0
        self._last_pct = -1

    def _report(self, n):
        if n:
            self._read += n
            pct = int(min(99.0, self._read / self._total * 100.0))
            if pct != self._last_pct:
                self._last_pct = pct
                self._cb(pct)

    def read(self, size=-1):
        chunk = self._f.read(size)
        self._report(len(chunk))
        return chunk

    def readinto(self, b):
        n = self._f.readinto(b)
        self._report(n or 0)
        return n

    def __getattr__(self, name):
        return getattr(self._f, name)


# --- Public API --------------------------------------------------------------
def encrypt_file(in_path, out_path, password, progress_cb=None, *, overwrite=True):
    """Stream-encrypt ``in_path`` to ``out_path`` using ``password`` (v2 format).

    ``progress_cb`` (optional) receives an integer 0..99 as work proceeds; the
    caller shows 100 % once this returns. Raises ``RuntimeError`` if the crypto
    backend is unavailable.
    """
    _require()
    require_distinct(in_path, out_path)
    kdf_id = KDF_ARGON2ID if ARGON2_AVAILABLE else KDF_SCRYPT
    params = dict(ARGON2_DEFAULTS if kdf_id == KDF_ARGON2ID else SCRYPT_DEFAULTS)
    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)

    key = _derive_key(password, salt, kdf_id, params)
    header = _pack_header(kdf_id, params, salt, nonce)
    total = os.path.getsize(in_path)

    with open(in_path, "rb") as f_in, atomic_output(out_path, overwrite=overwrite) as f_out:
        f_out.write(header)
        src = _CountingReader(f_in, total, progress_cb) if progress_cb else f_in
        # The whole header is the AEAD associated data -> salt, nonce and KDF
        # parameters are all authenticated.
        with Hypercube7D(bytearray(key)) as cipher:
            cipher.encrypt_stream(nonce, src, f_out, header)


def decrypt_file(in_path, out_path, password, progress_cb=None, *, overwrite=True):
    """Reverse of :func:`encrypt_file`.

    Raises ``DecryptionError`` on a wrong password or tampered data (including a
    tampered header), and ``ValueError`` on an unsupported/corrupt header.
    """
    _require()
    require_distinct(in_path, out_path)
    with open(in_path, "rb") as f_in:
        kdf_id, params, salt, nonce, header = _parse_header(f_in)
        key = _derive_key(password, salt, kdf_id, params)
        total = max(0, os.path.getsize(in_path) - len(header))
        src = _CountingReader(f_in, total, progress_cb) if progress_cb else f_in
        with atomic_output(out_path, overwrite=overwrite, private=True) as f_out:
            with Hypercube7D(bytearray(key)) as cipher:
                cipher.decrypt_stream(nonce, src, f_out, header)
