import pytest

from deeco.modules.platform.cookies import CookieSigner

KEY = "a" * 40
NEW_KEY = "b" * 40


def test_round_trip() -> None:
    signer = CookieSigner(KEY)
    value = signer.dumps("session", {"uid": "1"}, 60)
    assert signer.loads("session", value)["uid"] == "1"


def test_purpose_is_bound() -> None:
    signer = CookieSigner(KEY)
    flow = signer.dumps("flow", {"uid": "1"}, 60)
    assert signer.loads("session", flow) is None


def test_expired_and_tampered_values_are_refused() -> None:
    signer = CookieSigner(KEY)
    assert signer.loads("session", signer.dumps("session", {"uid": "1"}, -1)) is None
    value = signer.dumps("session", {"uid": "1"}, 60)
    kid, payload, signature = value.split(".")
    forged = signer.dumps("session", {"uid": "2"}, 60).split(".")[1]
    assert signer.loads("session", f"{kid}.{forged}.{signature}") is None
    assert signer.loads("session", None) is None
    assert signer.loads("session", "a.b") is None


def test_rotation_keeps_old_cookies_valid_and_signs_with_the_new_key() -> None:
    old = CookieSigner(KEY)
    old_value = old.dumps("session", {"uid": "1"}, 60)
    rotated = CookieSigner(NEW_KEY, previous_key=KEY)
    assert rotated.loads("session", old_value)["uid"] == "1"
    new_value = rotated.dumps("session", {"uid": "1"}, 60)
    assert old.loads("session", new_value) is None
    assert CookieSigner(NEW_KEY).loads("session", old_value) is None


def test_short_key_is_refused() -> None:
    with pytest.raises(ValueError):
        CookieSigner("short")
