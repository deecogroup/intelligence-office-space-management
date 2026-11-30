"""Signed cookie values for staff sign-in (#19).

A value is `<key id>.<payload>.<signature>`: the payload is JSON with an expiry, signed with
HMAC-SHA256. The key id names the key that signed it, so a key can be rotated: the new key
signs, the previous key still verifies until its cookies have expired. Each value is bound to
a purpose ("session", "flow"), so a sign-in flow cookie can never pass as a session. Values are
signed, not encrypted: they hold ids and random strings, no personal data.
"""

import base64
import hashlib
import hmac
import json
import time
from typing import Any


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def key_id(key: bytes) -> str:
    """Short public name of a key, so a cookie says which key signed it."""
    return hashlib.sha256(key).hexdigest()[:8]


class CookieSigner:
    def __init__(self, key: str, previous_key: str | None = None) -> None:
        if len(key) < 32:
            raise ValueError("The session key must be at least 32 characters.")
        current = key.encode()
        self._current_id = key_id(current)
        self._keys = {self._current_id: current}
        if previous_key:
            previous = previous_key.encode()
            self._keys.setdefault(key_id(previous), previous)

    def _signature(self, key: bytes, purpose: str, kid: str, payload: str) -> str:
        message = f"{purpose}.{kid}.{payload}".encode()
        return _encode(hmac.new(key, message, hashlib.sha256).digest())

    def dumps(self, purpose: str, data: dict[str, Any], max_age_seconds: int) -> str:
        body = {**data, "exp": int(time.time()) + max_age_seconds}
        payload = _encode(json.dumps(body, separators=(",", ":")).encode())
        signature = self._signature(
            self._keys[self._current_id], purpose, self._current_id, payload
        )
        return f"{self._current_id}.{payload}.{signature}"

    def loads(self, purpose: str, value: str | None) -> dict[str, Any] | None:
        """The data of a valid, unexpired value for this purpose; None for anything else."""
        if not value:
            return None
        parts = value.split(".")
        if len(parts) != 3:
            return None
        kid, payload, signature = parts
        key = self._keys.get(kid)
        if key is None:
            return None
        if not hmac.compare_digest(signature, self._signature(key, purpose, kid, payload)):
            return None
        try:
            body = json.loads(_decode(payload))
        except ValueError:
            return None
        if not isinstance(body, dict) or not isinstance(body.get("exp"), int):
            return None
        if body["exp"] < time.time():
            return None
        return body
