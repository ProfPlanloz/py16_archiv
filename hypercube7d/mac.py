"""
IN-PLACE HMAC & HKDF (ZEROING SAFE)

Inkrementelle Konstruktionen auf Basis von SHA-1024, die gigantische
bytes-Allokationen im RAM vermeiden und temporäre Schlüssel nullen.
"""

from __future__ import annotations

from .sha1024 import SHA1024


class HMAC_SHA1024:
    """Inkrementeller HMAC zur Vermeidung gigantischer bytes-Allokationen im RAM."""

    def __init__(self, key: bytes | bytearray):
        self.block_size = 256
        self.working_key = bytearray(self.block_size)

        if len(key) > self.block_size:
            h = SHA1024()
            h.update(key)
            h.digest_into(self.working_key)
        else:
            self.working_key[:len(key)] = key

        self.i_key_pad = bytearray(self.block_size)
        self.o_key_pad = bytearray(self.block_size)

        for i in range(self.block_size):
            self.i_key_pad[i] = self.working_key[i] ^ 0x36
            self.o_key_pad[i] = self.working_key[i] ^ 0x5c

        self.inner = SHA1024()
        self.inner.update(self.i_key_pad)

    def update(self, msg: bytes | bytearray) -> None:
        self.inner.update(msg)

    def digest_into(self, out: bytearray, offset: int = 0) -> None:
        inner_hash = bytearray(128)
        self.inner.digest_into(inner_hash)

        outer = SHA1024()
        outer.update(self.o_key_pad)
        outer.update(inner_hash)
        outer.digest_into(out, offset)

        # WIPE - Physisches Löschen der Hashes und Keys im RAM
        for i in range(128):
            inner_hash[i] = 0
        for i in range(self.block_size):
            self.working_key[i] = 0
            self.i_key_pad[i] = 0
            self.o_key_pad[i] = 0


def hkdf_sha1024_into(
    key: bytes | bytearray,
    length: int,
    salt: bytes | bytearray,
    info: bytes | bytearray,
    out: bytearray,
    out_offset: int = 0,
) -> None:
    """In-Place HKDF, schreibt das Ergebnis direkt in ein vorab allokiertes bytearray."""
    if not salt:
        salt = bytearray(128)

    prk = bytearray(128)
    mac_salt = HMAC_SHA1024(salt)
    mac_salt.update(key)
    mac_salt.digest_into(prk)

    t = bytearray(128)
    block_num = 1
    current_out_offset = out_offset
    bytes_remaining = length

    chunk_msg = bytearray(128 + len(info) + 1)

    while bytes_remaining > 0:
        msg_len = 0
        if block_num > 1:
            chunk_msg[:128] = t
            msg_len += 128

        chunk_msg[msg_len:msg_len + len(info)] = info
        msg_len += len(info)
        chunk_msg[msg_len] = block_num
        msg_len += 1

        mac_prk = HMAC_SHA1024(prk)
        mac_prk.update(memoryview(chunk_msg)[:msg_len])
        mac_prk.digest_into(t)

        chunk_size = min(128, bytes_remaining)
        out[current_out_offset: current_out_offset + chunk_size] = t[:chunk_size]

        current_out_offset += chunk_size
        bytes_remaining -= chunk_size
        block_num += 1

    # WIPE - Temporäre PRKs und Puffer vernichten
    for i in range(128):
        prk[i] = 0
        t[i] = 0
    for i in range(len(chunk_msg)):
        chunk_msg[i] = 0
