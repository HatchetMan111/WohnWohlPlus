import hashlib
import os
import secrets

_ALGORITHM = "pbkdf2_sha256"
_ITERATIONS = 260_000


def hash_password(password: str) -> str:
    """Erzeugt einen selbstbeschreibenden Hash-String
    ('pbkdf2_sha256$<iterations>$<salt_hex>$<hash_hex>'), damit
    Iterationszahl/Salt spaeter ohne Migrationsaufwand angepasst werden
    koennen."""
    salt = os.urandom(16)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return f"{_ALGORITHM}${_ITERATIONS}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Konstante Laufzeit unabhaengig vom Ergebnis (secrets.compare_digest),
    um Timing-Angriffe zu erschweren. Gibt bei jedem Parsing-/Formatfehler
    sicher False zurueck statt eine Exception zu werfen."""
    try:
        algorithm, iterations_str, salt_hex, hash_hex = stored_hash.split("$")
        if algorithm != _ALGORITHM:
            return False
        iterations = int(iterations_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (ValueError, AttributeError):
        return False

    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return secrets.compare_digest(derived, expected)
