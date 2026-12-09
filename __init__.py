"""p16archiv - create, unpack and (optionally) encrypt .p16archiv files.

The package separates the file format and crypto logic (GUI-independent and
testable) from the Tkinter front-end:

    archive  -- build / parse / safely extract the .p16archiv text format
    crypto   -- optional Hypercube7D streaming encryption layer
    sfx      -- self-extracting py16 cart (.py) generation
    gui      -- the Tkinter application

Run the GUI with ``python -m p16archiv``.
"""
from __future__ import annotations

from . import archive, crypto, sfx
from .archive import (
    ExtractResult,
    ArchiveInfo,
    verify_archive,
    FileRecord,
    build_archive,
    extract_archive,
    norm_arcname,
    parse_archive,
    safe_extract_path,
)
from .crypto import CRYPTO_AVAILABLE, decrypt_file, encrypt_file
from .sfx import build_sfx_script

__version__ = "2.2.0"

__all__ = [
    "archive",
    "crypto",
    "sfx",
    "build_archive",
    "parse_archive",
    "extract_archive",
    "norm_arcname",
    "safe_extract_path",
    "ExtractResult",
    "ArchiveInfo",
    "verify_archive",
    "FileRecord",
    "encrypt_file",
    "decrypt_file",
    "CRYPTO_AVAILABLE",
    "build_sfx_script",
    "__version__",
]
