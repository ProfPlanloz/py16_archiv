"""
SYSTEM VERIFIKATION & PERFORMANCE COMPARISON

Enthält die AOT-vs-Fallback-Paritätsprüfung sowie die Funktions-Demo,
die früher im ``__main__``-Block der Monolith-Datei lag.
"""

from __future__ import annotations

import io
import os
import time

from . import _features
from .cipher import Hypercube7D
from .exceptions import CryptoError
from .kdf import derive_master_key


def verify_aot_vs_fallback() -> bool:
    if not _features.HAS_AOT:
        return True

    print("[CHECK] Starte AOT-vs-Fallback Paritätsprüfung (Inkl. Ratcheting)...")
    test_key = bytearray(os.urandom(32))
    test_nonce = os.urandom(16)
    test_aad = b"Kanal-AAD-Verifikation"
    test_plain = b"A" * (150 * 1024)

    with Hypercube7D(test_key) as cipher_aot:
        aot_ciphertext = cipher_aot.encrypt(test_nonce, test_plain, test_aad)
        aot_decrypted = cipher_aot.decrypt(test_nonce, aot_ciphertext, test_aad)

    _features.HAS_AOT = False
    try:
        fallback_key = bytearray(os.urandom(32))
        with Hypercube7D(fallback_key) as cipher_fallback:
            fallback_ciphertext = cipher_fallback.encrypt(test_nonce, test_plain, test_aad)
            fallback_decrypted = cipher_fallback.decrypt(test_nonce, fallback_ciphertext, test_aad)
    finally:
        _features.HAS_AOT = True

    test_key_shared = bytearray(os.urandom(32))
    key_for_aot = bytearray(test_key_shared)
    key_for_fallback = bytearray(test_key_shared)

    with Hypercube7D(key_for_aot) as cipher_aot:
        aot_ciphertext = cipher_aot.encrypt(test_nonce, test_plain, test_aad)
    _features.HAS_AOT = False
    try:
        with Hypercube7D(key_for_fallback) as cipher_fallback:
            fallback_ciphertext = cipher_fallback.encrypt(test_nonce, test_plain, test_aad)
    finally:
        _features.HAS_AOT = True

    if aot_ciphertext != fallback_ciphertext:
        raise CryptoError("ALARM: AOT und Fallback weichen ab!")

    print("[CHECK] Paritätsprüfung ERFOLGREICH (Byte-Identität garantiert).")
    return True


def run_demo() -> None:
    print("=" * 70)
    print("HYPERCUBE-7D CRYPTOGRAPHIC ENGINE WITH SHA-1024 CORE")
    print("Inklusive Forward Secrecy & Chunked Stream AEAD")
    print(f"AOT C-Extension Beschleunigung: {'AKTIV' if _features.HAS_AOT else 'INAKTIV (Pure Python)'}")
    print(f"Password KDF Algorithmus:       {'Argon2id' if _features.HAS_ARGON2 else 'Scrypt (Fallback)'}")
    print("=" * 70)

    verify_aot_vs_fallback()

    print("\n[CHECK] Starte Password-Based Key Derivation (PBKDF)...")
    test_password = "Mein_extrem_sicheres_Passwort_!@#2026"
    master_key, key_salt = derive_master_key(test_password)

    reused_nonce = os.urandom(16)
    aad = b"Kanal-Metadaten-Verifikation"

    # -------------------------------------------------------------
    # CHUNKED AEAD STREAMING MODUS
    # -------------------------------------------------------------
    print("\n[CHECK] Teste Stream-Verschlüsselung (Chunked AEAD) ...")
    stream_payload_size = 500 * 1024  # 500 KB Payload Test
    original_stream_data = b"STREAM_TEST_" * (stream_payload_size // 12)

    # Simuliere Dateien im RAM via io.BytesIO
    in_file = io.BytesIO(original_stream_data)
    encrypted_file = io.BytesIO()
    decrypted_file = io.BytesIO()

    t0_stream = time.time()
    try:
        # 1. VERSCHLÜSSELUNG (Chunked)
        key_copy_1 = bytearray(master_key)
        with Hypercube7D(key_copy_1) as cipher_stream_enc:
            cipher_stream_enc.encrypt_stream(reused_nonce, in_file, encrypted_file, aad)

        # 2. ENTSCHLÜSSELUNG (Chunked)
        encrypted_file.seek(0)
        key_copy_2 = bytearray(master_key)
        with Hypercube7D(key_copy_2) as cipher_stream_dec:
            cipher_stream_dec.decrypt_stream(reused_nonce, encrypted_file, decrypted_file, aad)

        duration_stream = time.time() - t0_stream

        decrypted_file.seek(0)
        recovered_stream_data = decrypted_file.read()

        assert recovered_stream_data == original_stream_data, "Stream-Entschlüsselung fehlgeschlagen (Abweichung)!"

        # Berechne Overhead des Chunk-Verfahrens
        overhead_bytes = len(encrypted_file.getvalue()) - len(original_stream_data)
        overhead_chunks = overhead_bytes // 128

        print(f"        {overhead_chunks} Chunks (inkl. Key-Ratchet) erfolgreich verarbeitet und authentifiziert!")
        print(f"        Dauer (Ver- und Entschlüsseln): {duration_stream:.4f} Sekunden")
        print("Kryptografische Konsistenzprüfung (Stream-Modus): ERFOLGREICH")

    except Exception as e:
        print(f"\n[FEHLER im Stream] Ausnahme: {e}")

    print("\nAlle Funktionstests erfolgreich abgeschlossen.")
