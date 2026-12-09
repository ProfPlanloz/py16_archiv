"""Entry point for the p16archiv GUI.

Recommended launch (from the folder *containing* this package)::

    python -m p16archiv

This file also tolerates being run directly (e.g. IDLE's Run > Run Module / F5),
where Python provides no package context and a plain ``from .gui import launch``
would raise ImportError.
"""
if __package__:
    # Normal case: started via ``python -m <package>``.
    from .gui import launch
else:
    # Direct execution (IDLE F5, ``python __main__.py``): rebuild the package
    # context from the folder name so the relative imports inside the modules
    # resolve correctly. Works regardless of what the folder is called.
    import os
    import sys

    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(pkg_dir))
    pkg_name = os.path.basename(pkg_dir)
    launch = __import__(f"{pkg_name}.gui", fromlist=["launch"]).launch

if __name__ == "__main__":
    launch()
