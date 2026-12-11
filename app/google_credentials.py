"""Access token válido por usuário, renovando com o refresh token quando preciso.

Spec: specs/tasks/T22-oauth-google.md
"""

import time
from collections.abc import Callable
from typing import Protocol

from app.google_oauth import InvalidGrant, TokenResult
from app.users import UserRepository


class ReconnectRequired(Exception):
    """A pessoa precisa fazer o login com o Google de novo (`/conectar`)."""


class TokenRefresher(Protocol):
    """O que o provider precisa do cliente OAuth (facilita testes e desacoplamento)."""

    async def refresh(self, refresh_token: str) -> TokenResult: ...


class CredentialProvider:
    """Entrega um access token válido por `t_id`, renovando quando estiver vencendo."""

    def __init__(
        self,
        repo: UserRepository,
        oauth: TokenRefresher,
        clock: Callable[[], float] = time.time,
        margin_seconds: float = 60,
    ) -> None:
        self.repo = repo
        self.oauth = oauth
        self.clock = clock
        self.margin_seconds = margin_seconds

    async def access_token(self, t_id: int) -> str:
        """Access token válido; `ReconnectRequired` se não houver como renovar."""
        tokens = self.repo.get_tokens(t_id)
        if tokens is None:
            raise ReconnectRequired("Sem tokens salvos: faça o login com o Google de novo")

        if tokens.access_token is not None and tokens.expires_at is not None:
            if tokens.expires_at - self.margin_seconds > self.clock():
                return tokens.access_token

        try:
            resultado = await self.oauth.refresh(tokens.refresh_token)
        except InvalidGrant:
            self.repo.delete_tokens(t_id)
            raise ReconnectRequired(
                "A autorização do Google foi revogada: conecte de novo"
            ) from None

        if resultado.refresh_token:
            self.repo.save_tokens(
                t_id,
                resultado.refresh_token,
                access_token=resultado.access_token,
                expires_at=resultado.expires_at,
            )
        else:
            self.repo.update_access_token(t_id, resultado.access_token, resultado.expires_at)
        return resultado.access_token
