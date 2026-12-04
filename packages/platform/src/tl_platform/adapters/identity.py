from collections.abc import Mapping
from typing import Any

import jwt

from tl_platform.ports import Identity, Unauthenticated

ALGS = ["RS256", "ES256"]


class DemoIdentityVerifier:
    def verify(self, headers: Mapping[str, str]) -> Identity:
        key = {k.lower(): v for k, v in headers.items()}.get("x-demo-principal")
        if not key:
            raise Unauthenticated
        return Identity(key, "demo", "demo")


class OidcIdentityVerifier:
    """`jwks` maps issuer -> object with get_signing_key_from_jwt(token).key (jwt.PyJWKClient)."""

    def __init__(
        self, issuers: list[str], audience: str, jwks: Mapping[str, Any] | None = None
    ) -> None:
        self._aud = audience
        # shortcut: JWKS at <issuer>/.well-known/jwks.json, no OIDC discovery
        self._jwks = (
            dict(jwks)
            if jwks is not None
            else {
                i: jwt.PyJWKClient(i.rstrip("/") + "/.well-known/jwks.json", lifespan=300)
                for i in issuers
            }
        )

    def verify(self, headers: Mapping[str, str]) -> Identity:
        auth = {k.lower(): v for k, v in headers.items()}.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise Unauthenticated
        try:
            iss = jwt.decode(token, options={"verify_signature": False}).get("iss")
            client = self._jwks.get(iss) if isinstance(iss, str) else None
            if client is None:  # exact issuer match only
                raise Unauthenticated
            claims = jwt.decode(
                token,
                client.get_signing_key_from_jwt(token).key,
                algorithms=ALGS,
                audience=self._aud,
                issuer=iss,
                leeway=60,
                options={"require": ["exp", "iss", "sub"]},
            )
        except (jwt.PyJWTError, OSError) as e:
            raise Unauthenticated from e
        return Identity(str(claims["sub"]), iss, "oidc")
