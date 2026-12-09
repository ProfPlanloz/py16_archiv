"""
TEIL 1: SHA-1024 KRYPTOGRAFISCHE ENGINE (PURE PYTHON FALLBACK)

Hochskalierte SHA-512-Konstruktion mit 128-Bit-Wörtern und 80 Runden.
Konstanten werden aus den Nachkommastellen der Quadrat- bzw. Kubikwurzeln
der ersten Primzahlen abgeleitet.
"""

from __future__ import annotations

import math

from . import _features
from ._validation import _validate_bytes

MASK: int = (1 << 128) - 1


# ---------------------------------------------------------------------
# KONSTANTEN-ERZEUGUNG
# ---------------------------------------------------------------------

def get_primes(n: int) -> list[int]:
    if n <= 0:
        return []
    primes: list[int] = []
    candidate = 2
    while len(primes) < n:
        is_prime = True
        for p in primes:
            if p * p > candidate:
                break
            if candidate % p == 0:
                is_prime = False
                break
        if is_prime:
            primes.append(candidate)
        candidate += 1
    return primes


def _icbrt(n: int) -> int:
    if n == 0:
        return 0
    x = 1 << ((n.bit_length() + 2) // 3)
    while True:
        y = (2 * x + n // (x * x)) // 3
        if y >= x:
            return x
        x = y


def generate_constants() -> tuple[list[int], list[int]]:
    primes = get_primes(80)
    h0 = []
    for p in primes[:8]:
        val_256 = math.isqrt(p * (1 << 256))
        i_part = math.isqrt(p)
        h0.append(val_256 - (i_part << 128))
    k = []
    for p in primes:
        val_384 = _icbrt(p * (1 << 384))
        i_part = 0
        while (i_part + 1) ** 3 <= p:
            i_part += 1
        k.append(val_384 - (i_part << 128))
    return h0, k


H0_INIT, K_CONSTANTS = generate_constants()

K_CONSTANTS_NP = None
if _features.HAS_NUMPY:
    np = _features.np
    K_CONSTANTS_NP = np.zeros((80, 2), dtype=np.uint64)
    for i, val in enumerate(K_CONSTANTS):
        K_CONSTANTS_NP[i, 0] = (val >> 64) & 0xFFFFFFFFFFFFFFFF
        K_CONSTANTS_NP[i, 1] = val & 0xFFFFFFFFFFFFFFFF


# ---------------------------------------------------------------------
# BIT-PRIMITIVE
# ---------------------------------------------------------------------

def rotr(x: int, n: int) -> int: return ((x >> n) | (x << (128 - n))) & MASK
def shr(x: int, n: int) -> int: return (x >> n) & MASK
def ch(x: int, y: int, z: int) -> int: return (x & y) ^ ((~x & MASK) & z)
def maj(x: int, y: int, z: int) -> int: return (x & y) ^ (x & z) ^ (y & z)
def sigma0(x: int) -> int: return (rotr(x, 56) ^ rotr(x, 68) ^ rotr(x, 78)) & MASK
def sigma1(x: int) -> int: return (rotr(x, 28) ^ rotr(x, 36) ^ rotr(x, 82)) & MASK
def gamma0(x: int) -> int: return (rotr(x, 2) ^ rotr(x, 16) ^ shr(x, 14)) & MASK
def gamma1(x: int) -> int: return (rotr(x, 38) ^ rotr(x, 122) ^ shr(x, 12)) & MASK


class SHA1024:
    def __init__(self) -> None:
        self.state: list[int] = list(H0_INIT)
        self.buffer: bytearray = bytearray()
        self.bit_count: int = 0

    def update(self, data: bytes | bytearray) -> None:
        _validate_bytes(data, "data")
        self.bit_count += len(data) * 8
        view: memoryview = memoryview(data)
        offset: int = 0
        if self.buffer:
            needed: int = 256 - len(self.buffer)
            if len(view) >= needed:
                self.buffer.extend(view[:needed])
                self._process_block(self.buffer)
                self.buffer.clear()
                offset = needed
            else:
                self.buffer.extend(view)
                return
        while len(view) - offset >= 256:
            self._process_block(view[offset: offset + 256])
            offset += 256
        if offset < len(view):
            self.buffer.extend(view[offset:])

    def _process_block(self, block: memoryview | bytearray | bytes) -> None:
        if _features.HAS_AOT and _features.HAS_NUMPY:
            np = _features.np
            state_arr = np.zeros((8, 2), dtype=np.uint64)
            for i in range(8):
                val = self.state[i]
                state_arr[i, 0] = (val >> 64) & 0xFFFFFFFFFFFFFFFF
                state_arr[i, 1] = val & 0xFFFFFFFFFFFFFFFF

            block_bytes = np.frombuffer(block, dtype=np.uint8)
            _features.hypercube_core._process_block_aot(state_arr, block_bytes, K_CONSTANTS_NP)

            for i in range(8):
                self.state[i] = (int(state_arr[i, 0]) << 64) | int(state_arr[i, 1])
        else:
            W: list[int] = []
            for i in range(16):
                word_bytes = block[i * 16: (i + 1) * 16]
                W.append(int.from_bytes(bytes(word_bytes), byteorder='big'))
            W += [0] * 64
            for t in range(16, 80):
                W[t] = (gamma1(W[t - 2]) + W[t - 7] + gamma0(W[t - 15]) + W[t - 16]) & MASK
            a, b, c, d, e, f, g, h = self.state
            for t in range(80):
                T1: int = (h + sigma1(e) + ch(e, f, g) + K_CONSTANTS[t] + W[t]) & MASK
                T2: int = (sigma0(a) + maj(a, b, c)) & MASK
                h, g, f, e, d, c, b, a = g, f, e, (d + T1) & MASK, c, b, a, (T1 + T2) & MASK
            for i, val in enumerate((a, b, c, d, e, f, g, h)):
                self.state[i] = (self.state[i] + val) & MASK

    def _finalize(self) -> "SHA1024":
        """Erzeugt einen temporären Prozessor mit angewandtem Padding."""
        final_state: list[int] = list(self.state)
        final_buffer: bytearray = bytearray(self.buffer)
        final_buffer.append(0x80)
        Z: int = (224 - len(final_buffer)) % 256
        final_buffer.extend([0] * Z)
        final_buffer.extend(self.bit_count.to_bytes(32, byteorder='big'))

        temp_processor = SHA1024()
        temp_processor.state = final_state
        view: memoryview = memoryview(final_buffer)
        for i in range(0, len(view), 256):
            temp_processor._process_block(view[i: i + 256])
        return temp_processor

    def hexdigest(self) -> str:
        temp_processor = self._finalize()
        return "".join(f"{x:032x}" for x in temp_processor.state)

    def digest(self) -> bytes:
        return bytes.fromhex(self.hexdigest())

    def digest_into(self, out: bytearray, offset: int = 0) -> None:
        """Schreibt den 128-Byte Hash direkt (in-place) in ein existierendes bytearray."""
        final_state: list[int] = list(self.state)
        final_buffer: bytearray = bytearray(self.buffer)
        final_buffer.append(0x80)
        Z: int = (224 - len(final_buffer)) % 256
        final_buffer.extend([0] * Z)
        final_buffer.extend(self.bit_count.to_bytes(32, byteorder='big'))

        temp_processor = SHA1024()
        temp_processor.state = final_state
        view: memoryview = memoryview(final_buffer)
        for i in range(0, len(view), 256):
            temp_processor._process_block(view[i: i + 256])

        # Sicheres bitweises Schreiben in das bytearray (Vermeidet bytes-Allokationen durch Casting)
        for i, val in enumerate(temp_processor.state):
            for b in range(16):
                out[offset + i * 16 + 15 - b] = (val >> (b * 8)) & 0xFF

        # WIPE: Physisches Löschen der temporären Puffer
        for i in range(8):
            temp_processor.state[i] = 0
        for i in range(len(final_state)):
            final_state[i] = 0
        for i in range(len(final_buffer)):
            final_buffer[i] = 0
