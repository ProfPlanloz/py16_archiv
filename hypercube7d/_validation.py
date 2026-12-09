"""Strikte Parameter-Validierung."""

from __future__ import annotations


def _validate_bytes(data: bytes | bytearray | memoryview, name: str, expected_len: int | None = None) -> None:
    # memoryview wird zugelassen: HKDF/HMAC reichen intern memoryview-Slices durch,
    # und SHA1024.update verarbeitet diese korrekt (kein Einfluss auf den Hash-Output).
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError(
            f"Parameter '{name}' muss vom Typ 'bytes', 'bytearray' oder 'memoryview' sein, "
            f"nicht '{type(data).__name__}'."
        )
    if expected_len is not None and len(data) != expected_len:
        raise ValueError(
            f"Parameter '{name}' muss exakt {expected_len} Bytes lang sein "
            f"(übergeben wurden: {len(data)} Bytes)."
        )


def _validate_bytearray(data: bytearray, name: str, expected_len: int | None = None) -> None:
    if not isinstance(data, bytearray):
        raise TypeError(
            f"Sicherheitskritischer Parameter '{name}' MUSS ein veränderbares 'bytearray' sein "
            f"(erhalten: '{type(data).__name__}'). Immutable 'bytes'-Objekte können im RAM "
            f"nicht sicher gelöscht werden!"
        )
    if expected_len is not None and len(data) != expected_len:
        raise ValueError(
            f"Parameter '{name}' muss exakt {expected_len} Bytes lang sein "
            f"(übergeben wurden: {len(data)} Bytes)."
        )
