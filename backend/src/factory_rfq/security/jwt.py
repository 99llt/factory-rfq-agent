from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from factory_rfq.domain.model import Actor, ActorRole
from factory_rfq.security.ports import AuthenticationError


class JwtDecoder(Protocol):
    def decode(
        self,
        token: str,
        *,
        key: str,
        algorithms: tuple[str, ...],
        audience: str,
        issuer: str,
    ) -> Mapping[str, Any]: ...


class JwtActorAuthenticator:
    def __init__(
        self,
        *,
        key: str,
        algorithms: tuple[str, ...],
        issuer: str,
        audience: str,
        owner_subject: str,
        decoder: JwtDecoder | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._key = key
        self._algorithms = algorithms
        self._issuer = issuer
        self._audience = audience
        self._owner_subject = owner_subject
        self._decoder = decoder or _PyJwtDecoder()
        self._clock = clock or (lambda: datetime.now(UTC))

    def authenticate(self, bearer_token: str) -> Actor:
        claims = self._decoder.decode(
            bearer_token,
            key=self._key,
            algorithms=self._algorithms,
            audience=self._audience,
            issuer=self._issuer,
        )
        if claims.get("iss") != self._issuer:
            raise AuthenticationError("JWT issuer is not trusted")
        token_audience = claims.get("aud")
        audiences = (
            (token_audience,)
            if isinstance(token_audience, str)
            else tuple(token_audience)
            if isinstance(token_audience, list)
            else ()
        )
        if self._audience not in audiences:
            raise AuthenticationError("JWT audience is not intended for this service")
        expires_at = claims.get("exp")
        if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
            raise AuthenticationError("JWT expiry is missing or invalid")
        if expires_at <= self._clock().timestamp():
            raise AuthenticationError("JWT has expired")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            raise AuthenticationError("JWT subject is missing or invalid")
        role_claim = claims.get("role")
        if not isinstance(role_claim, str):
            raise AuthenticationError("JWT actor role is missing or invalid")
        try:
            role = ActorRole(role_claim)
        except (TypeError, ValueError) as error:
            raise AuthenticationError("JWT actor role is missing or invalid") from error
        if role is ActorRole.OWNER and subject != self._owner_subject:
            raise AuthenticationError("Owner role is not bound to the configured owner subject")
        return Actor(id=subject, role=role)


class _PyJwtDecoder:
    def decode(
        self,
        token: str,
        *,
        key: str,
        algorithms: tuple[str, ...],
        audience: str,
        issuer: str,
    ) -> Mapping[str, Any]:
        try:
            import jwt
        except ImportError as error:  # pragma: no cover - deployment dependency guard
            raise RuntimeError("PyJWT is required by JwtActorAuthenticator") from error

        try:
            return jwt.decode(
                token,
                key=key,
                algorithms=list(algorithms),
                audience=audience,
                issuer=issuer,
                options={
                    "require": ["sub", "role", "iss", "aud", "exp"],
                    # JwtActorAuthenticator checks expiry through its injected
                    # clock, keeping tests and deployments on one time source.
                    "verify_exp": False,
                },
            )
        except jwt.PyJWTError as error:
            raise AuthenticationError("JWT verification failed") from error
