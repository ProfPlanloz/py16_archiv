"""GUI by default; CLI with arguments. Also supports IDLE's F5."""

if __package__:
    from .cli import main
else:
    import os
    import sys

    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(pkg_dir))
    main = __import__(f'{os.path.basename(pkg_dir)}.cli', fromlist=['main']).main

if __name__ == '__main__':
    raise SystemExit(main())
