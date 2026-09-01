from app.core.security import hash_password, verify_password


def test_hash_and_verify_correct_password():
    hashed = hash_password("mein-geheimes-passwort")
    assert verify_password("mein-geheimes-passwort", hashed) is True


def test_verify_wrong_password_fails():
    hashed = hash_password("mein-geheimes-passwort")
    assert verify_password("falsches-passwort", hashed) is False


def test_hash_is_salted_differently_each_time():
    h1 = hash_password("gleiches-passwort")
    h2 = hash_password("gleiches-passwort")
    assert h1 != h2  # unterschiedliches Salt -> unterschiedlicher Hash
    assert verify_password("gleiches-passwort", h1) is True
    assert verify_password("gleiches-passwort", h2) is True


def test_verify_rejects_malformed_hash():
    assert verify_password("irgendwas", "kein-gueltiges-hash-format") is False
    assert verify_password("irgendwas", "") is False
