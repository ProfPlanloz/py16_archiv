"""Read py-16 Animator full-screen indexed paintings, without dependencies."""

import re
from pathlib import Path

WIDTH, HEIGHT = 256, 224
PIXELS = WIDTH * HEIGHT


def load_p16canvas(path):
    """Return 57344 palette indices. Accept complete V1 or V2, never mixed rows.

    Comments/blank lines are tolerated; malformed or incomplete paintings are
    rejected rather than silently shifting pixels as a lenient loader might.
    """
    with Path(path).open('rb') as handle:
        data = handle.read(512 * 1024 + 1)
    if len(data) > 512 * 1024:
        raise ValueError('Canvas file exceeds 512 KiB')
    try:
        lines = data.decode('ascii').splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError('Canvas must be ASCII hex text') from exc
    rows = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith('#')]
    if len(rows) != HEIGHT:
        raise ValueError(f'Canvas needs exactly {HEIGHT} rows; found {len(rows)}')
    size = len(rows[0])
    if size not in (WIDTH, 2 * WIDTH):
        raise ValueError('Canvas rows must contain 256 (V1) or 512 (V2) hex characters')
    out = bytearray()
    for i, row in enumerate(rows, 1):
        if len(row) != size or not re.fullmatch(r'[0-9A-Fa-f]+', row):
            raise ValueError(f'Invalid canvas data row {i}: expected {size} hex characters')
        out.extend(bytes.fromhex(row) if size == 2 * WIDTH else (int(c, 16) for c in row))
    return bytes(out)
