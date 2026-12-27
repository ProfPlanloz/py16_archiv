"""p16archiv - create, unpack and (optionally) encrypt .p16archiv files.

The package separates the file format and crypto logic (GUI-independent and
testable) from the Tkinter front-end:

    archive  -- build / parse / safely extract the .p16archiv text format
    crypto   -- optional Hypercube7D streaming encryption layer
    sfx      -- self-extracting py16 cart (.py) generation
    gui      -- the Tkinter application

Run the GUI with ``python -m py16archiv``.
"""

from __future__ import annotations

from ._version import __version__
from . import archive, crypto, sfx, security, trust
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
from .explorer import ArchiveDocument, Metadata
from .streaming import verify_file, extract_file, Cancelled

from .packing import pack_file
from .recovery import recover_file
from .batch import Job, run_jobs, load_plan, save_plan


__all__ = [
    "archive",
    "crypto",
    "security",
    "trust",
    "sfx",
    "build_archive",
    "parse_archive",
    "extract_archive",
    "norm_arcname",
    "safe_extract_path",
    "ExtractResult",
    "ArchiveInfo",
    "ArchiveDocument",
    "Metadata",
    "verify_archive",
    "verify_file",
    "pack_file",
    "recover_file",
    "Job",
    "run_jobs",
    "load_plan",
    "save_plan",
    "extract_file",
    "Cancelled",
    "FileRecord",
    "encrypt_file",
    "decrypt_file",
    "CRYPTO_AVAILABLE",
    "build_sfx_script",
    "__version__",
]
