"""
CLI-Einstiegspunkt.

    python -m hypercube7d --compile   # AOT-Extension bauen
    python -m hypercube7d             # Funktions-Demo & Selbsttests ausführen
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    if "--compile" in argv:
        from .aot_builder import build_aot_extension
        build_aot_extension()
        return 0

    from .selftest import run_demo
    run_demo()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
