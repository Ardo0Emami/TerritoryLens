"""HMAC-signed opaque tokens (doc 04 section 8): cursors, snapshot refs, preview refs.
token = b64url(json payload) "." b64url(HMAC-SHA256(key[kid], payload)). Payload keys are short
(cursor limit is 512 chars): v kid iat exp t(tenant) r(territory) p(principal) s(snapshot)
f(filters) l(last row)."""

import base64
import hashlib
import hmac
import json
from typing import Any


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class TokenKeys:
    def __init__(self, spec: str) -> None:
        """`kid:secret,kid:secret` newest first: the first signs, all verify."""
        self._keys = dict(p.strip().split(":", 1) for p in spec.split(",") if ":" in p)
        if not self._keys:
            raise ValueError("CURSOR_HMAC_KEYS must list at least one kid:secret")
        self._sign_kid = next(iter(self._keys))

    def _mac(self, kid: str, payload: bytes) -> bytes:
        return hmac.new(self._keys[kid].encode(), payload, hashlib.sha256).digest()

    def sign(self, payload: dict[str, Any]) -> str:
        raw = json.dumps({**payload, "kid": self._sign_kid}, sort_keys=True, separators=(",", ":"))
        return f"{_b64(raw.encode())}.{_b64(self._mac(self._sign_kid, raw.encode()))}"

    def verify(self, token: str) -> dict[str, Any] | None:
        """Payload if the signature is valid, else None (no reason given)."""
        try:
            body, sig = token.split(".")
            raw = _unb64(body)
            payload = json.loads(raw)
            kid = payload["kid"]
            ok = kid in self._keys and hmac.compare_digest(self._mac(kid, raw), _unb64(sig))
        except (ValueError, KeyError, TypeError):
            return None
        return payload if ok and isinstance(payload, dict) else None
