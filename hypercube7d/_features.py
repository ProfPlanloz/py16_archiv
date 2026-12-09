"""
Optionale Abhängigkeiten und Laufzeit-Feature-Flags.

WICHTIG: Andere Module greifen auf diese Flags IMMER qualifiziert zu, also
``_features.HAS_AOT`` statt ``from ._features import HAS_AOT``. Nur so bleiben
Laufzeit-Umschaltungen (z. B. in der Paritätsprüfung) modulübergreifend sichtbar.
"""

# ---------------------------------------------------------------------
# AOT-MODUL & NUMPY INTEGRATION (EXTREME PERFORMANCE OHNE WARMUP)
# ---------------------------------------------------------------------

HAS_AOT = False
hypercube_core = None
try:
    # Versuche, das vorab kompilierte C-Modul (AOT) zu laden
    import hypercube_core  # type: ignore
    HAS_AOT = True
except ImportError:
    HAS_AOT = False
    hypercube_core = None

HAS_NUMPY = False
np = None
try:
    import numpy as np  # type: ignore
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False
    np = None

# Optionale Argon2-Integration für das ultimative KDF
HAS_ARGON2 = False
try:
    import argon2  # type: ignore  # noqa: F401
    HAS_ARGON2 = True
except ImportError:
    HAS_ARGON2 = False
