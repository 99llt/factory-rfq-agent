from __future__ import annotations

from typing import Protocol

from factory_rfq.domain.model import Actor


class AuthenticationError(ValueError):
    """The presented credential cannot be trusted as an actor identity."""


class ActorAuthenticator(Protocol):
    def authenticate(self, bearer_token: str) -> Actor: ...
