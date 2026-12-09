"""
TEIL 2: HYPERCUBE-7D CHIP-LOGIK MIT FORWARD SECRECY & STREAMING

7-dimensionaler ARX-Permutator über 128 uint32-Wörter (2^7 = 128 Knoten),
genutzt als Keystream-Generator.

Wire-Format v2 (gehärtet) bietet:
  * SIV-AEAD (nonce-misuse-resistent) für In-Memory-Daten
  * Chunked-Streaming-AEAD mit:
      - zufälligem Per-Stream-Salt  -> verhindert Two-Time-Pad bei Nonce-Reuse
      - authentifiziertem Final-Marker (Lookahead) -> verhindert Truncation
  * Key-Commitment-Tag (verhindert Key-Confusion / Partitioning)
  * authentifiziertem, versioniertem Header (Magic + Version + Parameter)
  * Key-Ratcheting (Forward Secrecy)

ACHTUNG: SHA-1024 und der Hypercube7D-Permutator sind selbst entworfene,
NICHT auditierte Primitive. Die hier umgesetzten Härtungen betreffen die
Konstruktion (Framing/Authentifizierung) und sind unabhängig von der
Primitiv-Wahl korrekt; sie ersetzen aber KEINE Kryptanalyse der Primitive.
"""

from __future__ import annotations

import array
import os
import secrets
import struct
from typing import BinaryIO

from . import _features
from ._validation import _validate_bytes, _validate_bytearray
from .exceptions import DecryptionError, WipedError
from .mac import HMAC_SHA1024, hkdf_sha1024_into

# ---------------------------------------------------------------------
# FORMAT-KONSTANTEN (Wire-Format v2)
# ---------------------------------------------------------------------

_MAGIC = b"HC7D"
_FORMAT_VERSION = 2

_TAG_LEN = 128       # Länge eines HMAC-SHA1024-Tags
_COMMIT_LEN = 128    # Länge des Key-Commitment-Tags
_SALT_LEN = 32       # Länge des zufälligen Per-Stream-Salts

# In-Memory-Header:  MAGIC || VERSION || FLAGS
_AEAD_HEADER_LEN = 4 + 1 + 1
# Streaming-Header:  MAGIC || VERSION || INTERVAL(uint32 LE) || SALT
_STREAM_HEADER_LEN = 4 + 1 + 4 + _SALT_LEN

# Domain-Separation-Labels
_LBL_COMMIT_KEY = b"Hypercube7D_Commitment_Key"
_LBL_AEAD_COMMIT = b"Hypercube7D_AEAD_Commit"
_LBL_STREAM_COMMIT = b"Hypercube7D_Stream_Commit"
_LBL_STREAM_HEADER_MAC = b"Hypercube7D_Stream_HeaderMAC"
_LBL_STREAM_INIT = b"Hypercube7D_Stream_Init_v2"

_FINAL_FLAG = b"\x01"
_CONT_FLAG = b"\x00"


def _read_fully(stream: BinaryIO, n: int) -> bytes:
    """Liest bis zu n Bytes, akkumuliert über mehrere read()-Aufrufe.

    Gibt weniger als n nur bei echtem EOF zurück. Notwendig, damit der
    Lookahead-basierte Final-Marker auch bei partiellen Reads (Pipes,
    Sockets) zuverlässig funktioniert.
    """
    parts: list[bytes] = []
    remaining = n
    while remaining > 0:
        part = stream.read(remaining)
        if not part:
            break
        parts.append(part)
        remaining -= len(part)
    return b"".join(parts)


class Hypercube7D:
    ROTATIONS = array.array('i', [7, 11, 13, 17, 19, 23, 29])
    DIAGONAL_MASKS = array.array('i', [3, 6, 12, 24, 48, 96, 65])
    DIAGONAL_ROTATIONS = array.array('i', [5, 9, 14, 16, 21, 25, 27])

    # Nach wie vielen Bytes soll der Schlüssel rotiert werden (Forward Secrecy)?
    ROTATION_INTERVAL = 64 * 1024

    def __init__(self, master_key: bytearray):
        _validate_bytearray(master_key, "master_key", 32)
        self.master_key = master_key

        self.k_enc = bytearray(128)          # Originaler Encryption Key
        self.current_k_enc = bytearray(128)  # Ephemeraler Key für Ratcheting
        self.k_mac = bytearray(128)
        self.k_commit = bytearray(128)       # Schlüssel für Key-Commitment

        self.base_state = array.array('I', [0] * 128)
        self.nonce_bytes = bytearray(128)
        self.counter = 0
        self._is_wiped = False
        self._derive_keys()

    def _derive_keys(self) -> None:
        hkdf_sha1024_into(self.master_key, 128, b"", b"Hypercube7D_Encryption_Key", self.k_enc)
        hkdf_sha1024_into(self.master_key, 128, b"", b"Hypercube7D_SIV_MAC_Key", self.k_mac)
        hkdf_sha1024_into(self.master_key, 128, b"", _LBL_COMMIT_KEY, self.k_commit)

    def wipe(self) -> None:
        """Sicheres Nulling (Zeroing) aller Schlüssel und Zustände im RAM."""
        for attr in ("master_key", "k_enc", "current_k_enc", "k_mac", "k_commit", "nonce_bytes"):
            buf = getattr(self, attr, None)
            if buf is not None:
                try:
                    memoryview(buf)[:] = b'\x00' * len(buf)
                except Exception:
                    pass
                setattr(self, attr, None)

        if getattr(self, "base_state", None) is not None:
            try:
                for i in range(len(self.base_state)):
                    self.base_state[i] = 0
            except Exception:
                pass
            self.base_state = None

        self.counter = 0
        self._is_wiped = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.wipe()

    def __del__(self) -> None:
        try:
            self.wipe()
        except Exception:
            pass

    # -----------------------------------------------------------------
    # KEY-COMMITMENT
    # -----------------------------------------------------------------

    def _commitment(self, label: bytes, header: bytes) -> bytearray:
        """Bindendes Commitment ueber Schluessel (via k_commit) und Header.

        Verhindert, dass ein Ciphertext unter zwei verschiedenen Schluesseln
        gueltig verifiziert (Key-Confusion / Partitioning-Resistenz).
        """
        mac = HMAC_SHA1024(self.k_commit)
        mac.update(label)
        mac.update(header)
        out = bytearray(_COMMIT_LEN)
        mac.digest_into(out)
        return out

    def _reset_state(self, cipher_nonce: bytes | bytearray) -> None:
        """Setzt die Parameter für eine neue Operation (Encrypt/Decrypt) zurück."""
        if self._is_wiped:
            raise WipedError("Chiffre-Instanz wurde bereits bereinigt (wiped).")
        _validate_bytes(cipher_nonce, "cipher_nonce", 128)

        self.nonce_bytes[:] = cipher_nonce
        self.counter = 0
        # WICHTIG für Forward Secrecy: Stelle den initialen Schlüssel für diesen Lauf wieder her
        self.current_k_enc[:] = self.k_enc
        self._seed_base_state()

    def _seed_base_state(self) -> None:
        """Leitet den base_state basierend auf dem 'current_k_enc' ab."""
        base_state_bytes = bytearray(512)
        hkdf_sha1024_into(
            key=self.current_k_enc,
            length=512,
            salt=self.nonce_bytes,
            info=b"Hypercube7D_Full_State_Seeding",
            out=base_state_bytes
        )
        self.base_state[:] = array.array('I', struct.unpack('<128I', base_state_bytes))
        for i in range(512):
            base_state_bytes[i] = 0  # RAM freimachen

    def _ratchet(self) -> None:
        """
        Führt einen Key-Ratchet (Schlüssel-Rotation) aus.
        Der aktuelle Schlüssel wird unwiderruflich weitergehasht.
        """
        new_k = bytearray(128)
        hkdf_sha1024_into(
            key=self.current_k_enc,
            length=128,
            salt=self.nonce_bytes,
            info=b"Hypercube7D_Key_Ratchet",
            out=new_k
        )
        self.current_k_enc[:] = new_k
        for i in range(128):
            new_k[i] = 0  # RAM freimachen
        self.counter = 0
        self._seed_base_state()

    def _build_initial_state(self) -> array.array:
        state = array.array('I', self.base_state)
        state[16] = self.counter & 0xFFFFFFFF
        state[17] = (self.counter >> 32) & 0xFFFFFFFF
        return state

    def _mix_hypercube_fallback(self, state: array.array, rounds: int = 42) -> None:
        rotations, diag_masks, diag_rots = self.ROTATIONS, self.DIAGONAL_MASKS, self.DIAGONAL_ROTATIONS
        for r in range(rounds):
            swap_roles = (r % 2 == 1)
            for dim in range(7):
                dim_mask = 1 << dim
                rot = rotations[dim]
                inv_rot = 32 - rot
                for i in range(128):
                    if (i & dim_mask) == 0:
                        neighbor = i ^ dim_mask
                        if swap_roles:
                            state[neighbor] = (state[neighbor] + state[i]) & 0xFFFFFFFF
                            state[i] ^= state[neighbor]
                            val = state[i]
                            state[i] = ((val << rot) | (val >> inv_rot)) & 0xFFFFFFFF
                        else:
                            state[i] = (state[i] + state[neighbor]) & 0xFFFFFFFF
                            state[neighbor] ^= state[i]
                            val = state[neighbor]
                            state[neighbor] = ((val << rot) | (val >> inv_rot)) & 0xFFFFFFFF
            for d_idx in range(7):
                diag_mask = diag_masks[d_idx]
                rot = diag_rots[d_idx]
                inv_rot = 32 - rot
                lowest_bit = diag_mask & -diag_mask
                for i in range(128):
                    if (i & lowest_bit) == 0:
                        neighbor = i ^ diag_mask
                        if swap_roles:
                            state[neighbor] = (state[neighbor] + state[i]) & 0xFFFFFFFF
                            state[i] ^= state[neighbor]
                            val = state[i]
                            state[i] = ((val << rot) | (val >> inv_rot)) & 0xFFFFFFFF
                        else:
                            state[i] = (state[i] + state[neighbor]) & 0xFFFFFFFF
                            state[neighbor] ^= state[i]
                            val = state[neighbor]
                            state[neighbor] = ((val << rot) | (val >> inv_rot)) & 0xFFFFFFFF

    def _generate_keystream_block_fallback(self) -> bytes:
        initial_state = self._build_initial_state()
        working_state = initial_state
        self._mix_hypercube_fallback(working_state, rounds=42)
        for i in range(128):
            working_state[i] = (working_state[i] + initial_state[i]) & 0xFFFFFFFF
        return struct.pack('<128I', *working_state)

    def _process_raw_fallback(self, data: bytes) -> bytes:
        data_len = len(data)
        result = bytearray(data_len)
        view_in = memoryview(data)
        view_out = memoryview(result)
        block_size = 512
        for i in range(0, data_len, block_size):
            end = min(i + block_size, data_len)
            chunk_len = end - i
            keystream_block = self._generate_keystream_block_fallback()
            view_out[i:end] = bytes(b ^ k for b, k in zip(view_in[i:end], keystream_block[:chunk_len]))
            self.counter += 1
        return bytes(result)

    def _process_raw(self, data: bytes) -> bytes:
        """Verarbeitet Daten in Chunks und wendet automatische Schlüssel-Rotation an."""
        data_len = len(data)
        if data_len == 0:
            return b""

        result = bytearray(data_len)
        view_in = memoryview(data)
        view_out = memoryview(result)

        offset = 0
        while offset < data_len:
            chunk_end = min(offset + self.ROTATION_INTERVAL, data_len)
            chunk_len = chunk_end - offset
            chunk_data = view_in[offset:chunk_end]

            if _features.HAS_AOT and _features.HAS_NUMPY:
                np = _features.np
                base_state_np = np.frombuffer(self.base_state, dtype=np.uint32).copy()
                counter_ref = np.array([self.counter], dtype=np.uint64)
                data_np = np.frombuffer(chunk_data, dtype=np.uint8)
                out_np = np.zeros(chunk_len, dtype=np.uint8)

                _features.hypercube_core._process_raw_aot(
                    base_state_np,
                    np.frombuffer(self.ROTATIONS, dtype=np.int32),
                    np.frombuffer(self.DIAGONAL_MASKS, dtype=np.int32),
                    np.frombuffer(self.DIAGONAL_ROTATIONS, dtype=np.int32),
                    counter_ref,
                    data_np,
                    out_np
                )
                self.counter = int(counter_ref[0])
                view_out[offset:chunk_end] = out_np.tobytes()
            else:
                chunk_result = self._process_raw_fallback(bytes(chunk_data))
                view_out[offset:chunk_end] = chunk_result

            offset = chunk_end
            if offset < data_len:
                self._ratchet()

        return bytes(result)

    # -----------------------------------------------------------------
    # IN-MEMORY AEAD (SIV, nonce-misuse-resistent) -- Wire-Format v2
    # Layout:  HEADER(6) || COMMIT(128) || CIPHERTEXT || SIV(128)
    # -----------------------------------------------------------------

    @staticmethod
    def _aead_header() -> bytes:
        return _MAGIC + bytes([_FORMAT_VERSION]) + b"\x00"  # letztes Byte: Flags (reserviert)

    def _calculate_siv_tag(self, nonce: bytes, aad: bytes, header: bytes, plaintext: bytes) -> bytearray:
        mac = HMAC_SHA1024(self.k_mac)

        # Längen-Präfixe verhindern Mehrdeutigkeit zwischen den Feldern
        mac.update(struct.pack('<Q', len(aad)))
        mac.update(struct.pack('<Q', len(nonce)))
        mac.update(struct.pack('<Q', len(header)))
        mac.update(struct.pack('<Q', len(plaintext)))
        mac.update(aad)
        mac.update(nonce)
        mac.update(header)        # Header authentifiziert (Versionierung/Parameter)
        mac.update(plaintext)

        tag = bytearray(_TAG_LEN)
        mac.digest_into(tag)
        return tag

    def encrypt(self, nonce: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
        if self._is_wiped:
            raise WipedError("Chiffre-Instanz wurde bereinigt.")
        _validate_bytes(nonce, "nonce")
        _validate_bytes(plaintext, "plaintext")
        _validate_bytes(aad, "aad")

        header = self._aead_header()
        commit = self._commitment(_LBL_AEAD_COMMIT, header)

        siv = self._calculate_siv_tag(nonce, bytes(aad), header, bytes(plaintext))
        self._reset_state(siv)
        body = self._process_raw(bytes(plaintext))

        result = header + bytes(commit) + body + bytes(siv)

        for i in range(_COMMIT_LEN):
            commit[i] = 0
        for i in range(_TAG_LEN):
            siv[i] = 0
        return result

    def decrypt(self, nonce: bytes, encrypted_data: bytes, aad: bytes = b"") -> bytes:
        if self._is_wiped:
            raise WipedError("Chiffre-Instanz wurde bereinigt.")
        _validate_bytes(nonce, "nonce")
        _validate_bytes(encrypted_data, "encrypted_data")
        _validate_bytes(aad, "aad")

        min_len = _AEAD_HEADER_LEN + _COMMIT_LEN + _TAG_LEN
        if len(encrypted_data) < min_len:
            self.wipe()
            raise DecryptionError("Daten zu kurz (Header/Commit/SIV fehlt!).")

        header = bytes(encrypted_data[:_AEAD_HEADER_LEN])
        if header[:4] != _MAGIC:
            self.wipe()
            raise DecryptionError("Ungültiges Format (Magic stimmt nicht).")
        if header[4] != _FORMAT_VERSION:
            self.wipe()
            raise DecryptionError(f"Inkompatible Formatversion: {header[4]} (erwartet: {_FORMAT_VERSION}).")

        commit_recv = bytes(encrypted_data[_AEAD_HEADER_LEN:_AEAD_HEADER_LEN + _COMMIT_LEN])
        commit_exp = self._commitment(_LBL_AEAD_COMMIT, header)
        commit_ok = secrets.compare_digest(commit_exp, commit_recv)
        for i in range(_COMMIT_LEN):
            commit_exp[i] = 0
        if not commit_ok:
            self.wipe()
            raise DecryptionError("Key-Commitment ungültig (falscher Schlüssel?).")

        body_and_siv = encrypted_data[_AEAD_HEADER_LEN + _COMMIT_LEN:]
        ciphertext, received_siv = bytes(body_and_siv[:-_TAG_LEN]), bytes(body_and_siv[-_TAG_LEN:])

        self._reset_state(received_siv)
        plaintext = self._process_raw(ciphertext)

        expected_siv = self._calculate_siv_tag(nonce, bytes(aad), header, plaintext)
        is_valid = secrets.compare_digest(expected_siv, received_siv)
        for i in range(_TAG_LEN):
            expected_siv[i] = 0

        if not is_valid:
            self.wipe()
            raise DecryptionError("Integritätsfehler (SIV-Tag ungültig).")
        return plaintext

    # -----------------------------------------------------------------
    # CHUNKED AEAD STREAMING -- Wire-Format v2 (O(1) Memory)
    # Layout:  HEADER(41) || COMMIT(128) || [ CT(<=INTERVAL) || TAG(128) ]+
    # Jeder Chunk-Tag bindet: prev_tag (Verkettung), idx, FINAL-Flag, aad, ct.
    # -----------------------------------------------------------------

    def _stream_header(self, salt: bytes) -> bytes:
        return _MAGIC + bytes([_FORMAT_VERSION]) + struct.pack('<I', self.ROTATION_INTERVAL) + salt

    def _stream_chunk_tag(self, prev_tag: bytes, idx: int, is_final: bool, aad: bytes, ct: bytes) -> bytearray:
        mac = HMAC_SHA1024(self.k_mac)
        mac.update(prev_tag)
        mac.update(struct.pack('<Q', idx))
        mac.update(_FINAL_FLAG if is_final else _CONT_FLAG)
        mac.update(aad)
        mac.update(ct)
        tag = bytearray(_TAG_LEN)
        mac.digest_into(tag)
        return tag

    def encrypt_stream(self, nonce: bytes, in_stream: BinaryIO, out_stream: BinaryIO, aad: bytes = b"") -> None:
        """
        Chunked AEAD Streaming-Modus (O(1) RAM). Gehärtet gegen:
          - Truncation (authentifizierter Final-Marker per Lookahead)
          - Reordering / Auslassen (Index + Tag-Verkettung)
          - Nonce-Reuse Two-Time-Pad (zufälliger Per-Stream-Salt)
          - Key-Confusion (Key-Commitment im Header)
        """
        if self._is_wiped:
            raise WipedError("Chiffre-Instanz wurde bereinigt.")
        _validate_bytes(nonce, "nonce")
        _validate_bytes(aad, "aad")
        aad = bytes(aad)

        # Zufälliger Per-Stream-Salt -> keine Keystream-Wiederholung bei Nonce-Reuse
        salt = os.urandom(_SALT_LEN)
        header = self._stream_header(salt)
        commit = self._commitment(_LBL_STREAM_COMMIT, header)

        out_stream.write(header)
        out_stream.write(bytes(commit))
        for i in range(_COMMIT_LEN):
            commit[i] = 0

        # Stream-Seed bindet Nonce UND zufälligen Salt
        stream_seed = bytearray(128)
        hkdf_sha1024_into(nonce, 128, salt, _LBL_STREAM_INIT, stream_seed)
        self._reset_state(stream_seed)
        for i in range(128):
            stream_seed[i] = 0

        # Tag-Kette an den Header verankern (Header-Manipulation bricht Chunk 0)
        prev_tag = bytearray(_TAG_LEN)
        hdr_mac = HMAC_SHA1024(self.k_mac)
        hdr_mac.update(_LBL_STREAM_HEADER_MAC)
        hdr_mac.update(header)
        hdr_mac.digest_into(prev_tag)

        chunk_idx = 0
        current = _read_fully(in_stream, self.ROTATION_INTERVAL)
        while True:
            nxt = _read_fully(in_stream, self.ROTATION_INTERVAL)
            is_final = (len(nxt) == 0)

            chunk_ct = self._process_raw(current)
            tag = self._stream_chunk_tag(prev_tag, chunk_idx, is_final, aad, chunk_ct)

            out_stream.write(chunk_ct)
            out_stream.write(bytes(tag))

            prev_tag[:] = tag
            for i in range(_TAG_LEN):
                tag[i] = 0

            chunk_idx += 1
            if is_final:
                break
            self._ratchet()
            current = nxt

        for i in range(_TAG_LEN):
            prev_tag[i] = 0

    def decrypt_stream(self, nonce: bytes, in_stream: BinaryIO, out_stream: BinaryIO, aad: bytes = b"") -> None:
        """
        Entschlüsselt einen via `encrypt_stream` (v2) erzeugten Strom und
        verifiziert Header, Key-Commitment und jeden Chunk-Tag (inkl. Final-
        Marker) ON-THE-FLY, bevor Plaintext geschrieben wird.
        """
        if self._is_wiped:
            raise WipedError("Chiffre-Instanz wurde bereinigt.")
        _validate_bytes(nonce, "nonce")
        _validate_bytes(aad, "aad")
        aad = bytes(aad)

        header = _read_fully(in_stream, _STREAM_HEADER_LEN)
        if len(header) < _STREAM_HEADER_LEN:
            self.wipe()
            raise DecryptionError("Stream-Header unvollständig oder leer.")
        if header[:4] != _MAGIC:
            self.wipe()
            raise DecryptionError("Ungültiges Format (Magic stimmt nicht).")
        if header[4] != _FORMAT_VERSION:
            self.wipe()
            raise DecryptionError(f"Inkompatible Formatversion: {header[4]} (erwartet: {_FORMAT_VERSION}).")

        interval = struct.unpack('<I', header[5:9])[0]
        if interval != self.ROTATION_INTERVAL:
            self.wipe()
            raise DecryptionError(
                f"Inkompatibles ROTATION_INTERVAL: {interval} (Instanz: {self.ROTATION_INTERVAL})."
            )
        salt = header[9:9 + _SALT_LEN]

        commit_recv = _read_fully(in_stream, _COMMIT_LEN)
        if len(commit_recv) < _COMMIT_LEN:
            self.wipe()
            raise DecryptionError("Key-Commitment fehlt/unvollständig.")
        commit_exp = self._commitment(_LBL_STREAM_COMMIT, header)
        commit_ok = secrets.compare_digest(commit_exp, commit_recv)
        for i in range(_COMMIT_LEN):
            commit_exp[i] = 0
        if not commit_ok:
            self.wipe()
            raise DecryptionError("Key-Commitment ungültig (falscher Schlüssel?).")

        stream_seed = bytearray(128)
        hkdf_sha1024_into(nonce, 128, salt, _LBL_STREAM_INIT, stream_seed)
        self._reset_state(stream_seed)
        for i in range(128):
            stream_seed[i] = 0

        prev_tag = bytearray(_TAG_LEN)
        hdr_mac = HMAC_SHA1024(self.k_mac)
        hdr_mac.update(_LBL_STREAM_HEADER_MAC)
        hdr_mac.update(header)
        hdr_mac.digest_into(prev_tag)

        chunk_idx = 0
        buf = _read_fully(in_stream, self.ROTATION_INTERVAL + _TAG_LEN)
        while True:
            if len(buf) < _TAG_LEN:
                # Fehlender/unvollständiger Tag => abgeschnitten oder leerer Body
                self.wipe()
                if chunk_idx == 0 and len(buf) == 0:
                    raise DecryptionError("Stream-Body fehlt (nach Header abgeschnitten).")
                raise DecryptionError(f"Stream-Fehler: Chunk {chunk_idx} unvollständig (Tag fehlt).")

            nxt = _read_fully(in_stream, self.ROTATION_INTERVAL + _TAG_LEN)
            is_final = (len(nxt) == 0)

            chunk_ct = buf[:-_TAG_LEN]
            received_tag = buf[-_TAG_LEN:]

            expected_tag = self._stream_chunk_tag(prev_tag, chunk_idx, is_final, aad, chunk_ct)
            is_valid = secrets.compare_digest(expected_tag, received_tag)
            for i in range(_TAG_LEN):
                expected_tag[i] = 0

            if not is_valid:
                # Schlägt u.a. zu, wenn der echte Final-Chunk entfernt wurde:
                # der neue letzte Chunk wurde mit FINAL=0 getaggt.
                self.wipe()
                raise DecryptionError(f"Integritätsverletzung in Chunk {chunk_idx} (modifiziert/abgeschnitten/falscher Key).")

            chunk_pt = self._process_raw(chunk_ct)
            out_stream.write(chunk_pt)

            prev_tag[:] = received_tag
            chunk_idx += 1
            if is_final:
                break
            self._ratchet()
            buf = nxt

        for i in range(_TAG_LEN):
            prev_tag[i] = 0
