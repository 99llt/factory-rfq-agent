from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import jwt

from factory_rfq.domain.model import Actor, ActorRole
from factory_rfq.security.jwt import JwtActorAuthenticator
from factory_rfq.security.ports import AuthenticationError

_ISSUER = "factory-rfq-local-owner"
_AUDIENCE = "factory-rfq-admin"


class OwnerSessionManager:
    """Issues and verifies one fixed owner's short-lived local sessions."""

    def __init__(
        self,
        *,
        owner_id: str,
        password: str,
        signing_key: str,
        clock: Callable[[], datetime] | None = None,
        lifetime: timedelta = timedelta(hours=8),
    ) -> None:
        if not owner_id.strip():
            raise ValueError("Owner id must not be empty.")
        if not password:
            raise ValueError("Owner password must not be empty.")
        if len(signing_key) < 16:
            raise ValueError("Owner session signing key must contain at least 16 characters.")
        if lifetime <= timedelta(0):
            raise ValueError("Owner session lifetime must be positive.")
        self._owner_id = owner_id
        self._signing_key = signing_key
        self._password_digest = _password_digest(password, signing_key)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lifetime = lifetime
        self._authenticator = JwtActorAuthenticator(
            key=signing_key,
            algorithms=("HS256",),
            issuer=_ISSUER,
            audience=_AUDIENCE,
            owner_subject=owner_id,
            clock=self._clock,
        )

    def create(self, password: str) -> str:
        supplied = _password_digest(password, self._signing_key)
        if not hmac.compare_digest(supplied, self._password_digest):
            raise AuthenticationError("Owner credentials are invalid.")
        now = self._clock()
        return jwt.encode(
            {
                "sub": self._owner_id,
                "role": ActorRole.OWNER.value,
                "iss": _ISSUER,
                "aud": _AUDIENCE,
                "exp": int((now + self._lifetime).timestamp()),
            },
            self._signing_key,
            algorithm="HS256",
        )

    def authenticate(self, bearer_token: str) -> Actor:
        return self._authenticator.authenticate(bearer_token)


def _password_digest(password: str, signing_key: str) -> bytes:
    return hmac.new(
        signing_key.encode("utf-8"),
        password.encode("utf-8"),
        hashlib.sha256,
    ).digest()
