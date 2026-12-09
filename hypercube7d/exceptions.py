"""Spezifische Ausnahmeklassen für Crypto-Robustheit."""


class CryptoError(Exception):
    """Basisklasse für alle Ausnahmen der Hypercube7D- und SHA-1024-Bibliothek."""
    pass


class DecryptionError(CryptoError):
    """Wird ausgelöst, wenn die SIV-Integritätsprüfung fehlschlägt."""
    pass


class WipedError(CryptoError):
    """Wird ausgelöst, wenn versucht wird, auf eine bereinigte Chiffre-Instanz zuzugreifen."""
    pass
