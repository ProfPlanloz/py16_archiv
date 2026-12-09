
"""
NUMBA AOT KOMPILER-ROUTINE

Erzeugt das vorab kompilierte C-Modul ``hypercube_core`` für maximale
Performance ohne JIT-Warmup. Aufruf via ``python -m hypercube7d --compile``.
"""

from __future__ import annotations

import sys


def build_aot_extension():
    try:
        import numpy as np
        from numba import njit, uint32, int32, uint64, uint8, void, prange
        from numba.pycc import CC
    except ImportError:
        print("[FEHLER] Numba ist nicht installiert. Bitte installiere Numba für die AOT-Kompilierung.")
        sys.exit(1)

    print("Initialisiere AOT-Compiler-Umgebung...")
    cc = CC('hypercube_core')
    cc.verbose = True

    @njit(inline='always')
    def add128(h1, l1, h2, l2):
        l_out = l1 + l2
        carry = np.uint64(1) if l_out < l1 else np.uint64(0)
        return h1 + h2 + carry, l_out

    @njit(inline='always')
    def shr128(h, l, n):
        n = np.uint64(n)
        if n == np.uint64(0):
            return h, l
        elif n < np.uint64(64):
            return h >> n, (l >> n) | (h << (np.uint64(64) - n))
        elif n < np.uint64(128):
            return np.uint64(0), h >> (n - np.uint64(64))
        else:
            return np.uint64(0), np.uint64(0)

    @njit(inline='always')
    def shl128(h, l, n):
        n = np.uint64(n)
        if n == np.uint64(0):
            return h, l
        elif n < np.uint64(64):
            return (h << n) | (l >> (np.uint64(64) - n)), l << n
        elif n < np.uint64(128):
            return l << (n - np.uint64(64)), np.uint64(0)
        else:
            return np.uint64(0), np.uint64(0)

    @njit(inline='always')
    def rotr128(h, l, n):
        n = np.uint64(n) % np.uint64(128)
        h1, l1 = shr128(h, l, n)
        h2, l2 = shl128(h, l, np.uint64(128) - n)
        return h1 | h2, l1 | l2

    @njit(inline='always')
    def ch128(xh, xl, yh, yl, zh, zl):
        return (xh & yh) ^ (~xh & zh), (xl & yl) ^ (~xl & zl)

    @njit(inline='always')
    def maj128(xh, xl, yh, yl, zh, zl):
        return (xh & yh) ^ (xh & zh) ^ (yh & zh), (xl & yl) ^ (xl & zl) ^ (yl & zl)

    @njit(inline='always')
    def sigma0_128(h, l):
        h1, l1 = rotr128(h, l, 56)
        h2, l2 = rotr128(h, l, 68)
        h3, l3 = rotr128(h, l, 78)
        return h1 ^ h2 ^ h3, l1 ^ l2 ^ l3

    @njit(inline='always')
    def sigma1_128(h, l):
        h1, l1 = rotr128(h, l, 28)
        h2, l2 = rotr128(h, l, 36)
        h3, l3 = rotr128(h, l, 82)
        return h1 ^ h2 ^ h3, l1 ^ l2 ^ l3

    @njit(inline='always')
    def gamma0_128(h, l):
        h1, l1 = rotr128(h, l, 2)
        h2, l2 = rotr128(h, l, 16)
        h3, l3 = shr128(h, l, 14)
        return h1 ^ h2 ^ h3, l1 ^ l2 ^ l3

    @njit(inline='always')
    def gamma1_128(h, l):
        h1, l1 = rotr128(h, l, 38)
        h2, l2 = rotr128(h, l, 122)
        h3, l3 = shr128(h, l, 12)
        return h1 ^ h2 ^ h3, l1 ^ l2 ^ l3

    @njit(inline='always', fastmath=True)
    def _mix_hypercube_jit_internal(state, rotations, diagonal_masks, diagonal_rotations, rounds):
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
                            state[neighbor] = (state[neighbor] + state[i]) & np.uint32(0xFFFFFFFF)
                            state[i] ^= state[neighbor]
                            val = state[i]
                            state[i] = ((val << np.uint32(rot)) | (val >> np.uint32(inv_rot))) & np.uint32(0xFFFFFFFF)
                        else:
                            state[i] = (state[i] + state[neighbor]) & np.uint32(0xFFFFFFFF)
                            state[neighbor] ^= state[i]
                            val = state[neighbor]
                            state[neighbor] = ((val << np.uint32(rot)) | (val >> np.uint32(inv_rot))) & np.uint32(0xFFFFFFFF)

            for d_idx in range(7):
                diag_mask = diagonal_masks[d_idx]
                rot = diagonal_rotations[d_idx]
                inv_rot = 32 - rot
                lowest_bit = diag_mask & -diag_mask
                for i in range(128):
                    if (i & lowest_bit) == 0:
                        neighbor = i ^ diag_mask
                        if swap_roles:
                            state[neighbor] = (state[neighbor] + state[i]) & np.uint32(0xFFFFFFFF)
                            state[i] ^= state[neighbor]
                            val = state[i]
                            state[i] = ((val << np.uint32(rot)) | (val >> np.uint32(inv_rot))) & np.uint32(0xFFFFFFFF)
                        else:
                            state[i] = (state[i] + state[neighbor]) & np.uint32(0xFFFFFFFF)
                            state[neighbor] ^= state[i]
                            val = state[neighbor]
                            state[neighbor] = ((val << np.uint32(rot)) | (val >> np.uint32(inv_rot))) & np.uint32(0xFFFFFFFF)

    @cc.export('_process_block_aot', 'void(uint64[:, ::1], uint8[::1], uint64[:, ::1])')
    def _process_block_aot(state, block_bytes, K_constants_np):
        W_h = np.zeros(80, dtype=np.uint64)
        W_l = np.zeros(80, dtype=np.uint64)
        for i in range(16):
            offset = i * 16
            h = np.uint64(0)
            for b in range(8):
                h = (h << np.uint64(8)) | np.uint64(block_bytes[offset + b])
            l = np.uint64(0)
            for b in range(8):
                l = (l << np.uint64(8)) | np.uint64(block_bytes[offset + 8 + b])
            W_h[i], W_l[i] = h, l

        for t in range(16, 80):
            g1_h, g1_l = gamma1_128(W_h[t - 2], W_l[t - 2])
            g0_h, g0_l = gamma0_128(W_h[t - 15], W_l[t - 15])
            sh, sl = add128(g1_h, g1_l, W_h[t - 7], W_l[t - 7])
            sh, sl = add128(sh, sl, g0_h, g0_l)
            W_h[t], W_l[t] = add128(sh, sl, W_h[t - 16], W_l[t - 16])

        ah, al = state[0, 0], state[0, 1]
        bh, bl = state[1, 0], state[1, 1]
        ch_, cl = state[2, 0], state[2, 1]
        dh, dl = state[3, 0], state[3, 1]
        eh, el = state[4, 0], state[4, 1]
        fh, fl = state[5, 0], state[5, 1]
        gh, gl = state[6, 0], state[6, 1]
        hh, hl = state[7, 0], state[7, 1]

        for t in range(80):
            s1_h, s1_l = sigma1_128(eh, el)
            che_h, che_l = ch128(eh, el, fh, fl, gh, gl)
            t1_h, t1_l = add128(hh, hl, s1_h, s1_l)
            t1_h, t1_l = add128(t1_h, t1_l, che_h, che_l)
            t1_h, t1_l = add128(t1_h, t1_l, K_constants_np[t, 0], K_constants_np[t, 1])
            t1_h, t1_l = add128(t1_h, t1_l, W_h[t], W_l[t])

            s0_h, s0_l = sigma0_128(ah, al)
            maj_h, maj_l = maj128(ah, al, bh, bl, ch_, cl)
            t2_h, t2_l = add128(s0_h, s0_l, maj_h, maj_l)

            hh, hl = gh, gl
            gh, gl = fh, fl
            fh, fl = eh, el
            eh, el = add128(dh, dl, t1_h, t1_l)
            dh, dl = ch_, cl
            ch_, cl = bh, bl
            bh, bl = ah, al
            ah, al = add128(t1_h, t1_l, t2_h, t2_l)

        state[0, 0], state[0, 1] = add128(state[0, 0], state[0, 1], ah, al)
        state[1, 0], state[1, 1] = add128(state[1, 0], state[1, 1], bh, bl)
        state[2, 0], state[2, 1] = add128(state[2, 0], state[2, 1], ch_, cl)
        state[3, 0], state[3, 1] = add128(state[3, 0], state[3, 1], dh, dl)
        state[4, 0], state[4, 1] = add128(state[4, 0], state[4, 1], eh, el)
        state[5, 0], state[5, 1] = add128(state[5, 0], state[5, 1], fh, fl)
        state[6, 0], state[6, 1] = add128(state[6, 0], state[6, 1], gh, gl)
        state[7, 0], state[7, 1] = add128(state[7, 0], state[7, 1], hh, hl)

    @cc.export('_process_raw_aot', 'void(uint32[::1], int32[::1], int32[::1], int32[::1], uint64[::1], uint8[::1], uint8[::1])')
    def _process_raw_aot(base_state, rotations, diagonal_masks, diagonal_rotations, counter_ref, data, out):
        block_size = 512
        num_blocks = (len(data) + block_size - 1) // block_size
        counter_start = counter_ref[0]

        for b_idx in prange(num_blocks):
            initial_state = base_state.copy()
            curr_counter = counter_start + np.uint64(b_idx)
            initial_state[16] = np.uint32(curr_counter & np.uint64(0xFFFFFFFF))
            initial_state[17] = np.uint32((curr_counter >> np.uint32(32)) & np.uint64(0xFFFFFFFF))

            working_state = initial_state.copy()
            _mix_hypercube_jit_internal(working_state, rotations, diagonal_masks, diagonal_rotations, 42)

            for i in range(128):
                working_state[i] = (working_state[i] + initial_state[i]) & np.uint32(0xFFFFFFFF)

            start_byte = b_idx * block_size
            end_byte = min(start_byte + block_size, len(data))
            chunk_len = end_byte - start_byte

            for i in range(chunk_len):
                word_idx = i // 4
                byte_shift = (i % 4) * 8
                keystream_byte = (working_state[word_idx] >> np.uint32(byte_shift)) & np.uint32(0xFF)
                out[start_byte + i] = data[start_byte + i] ^ np.uint8(keystream_byte)

        counter_ref[0] += np.uint64(num_blocks)

    print("Kompiliere 'hypercube_core' (C-Extension). Bitte warten...")
    cc.compile()
    print("Erfolgreich! Die Datei wurde im aktuellen Verzeichnis erstellt.")
