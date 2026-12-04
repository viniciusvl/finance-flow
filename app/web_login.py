"""Rotas web do login com Google e da criação da planilha (T23).

Spec: specs/tasks/T23-rotas-login.md
"""

import html
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Protocol

from fastapi import APIRouter, Query, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.google_oauth import (
    OAuthError,
    OAuthTemporaryError,
    ScopeMissing,
    TokenResult,
    code_challenge,
)
from app.messages import MSG_CONEXAO_CANCELADA, MSG_CONTA_RECONECTADA
from app.oauth_state import OAuthStateStore
from app.setup_session import SetupSessionStore
from app.users import UserRepository

logger = logging.getLogger(__name__)

# O `code` do Google fica na URL do callback: nada de cache nem de Referer.
_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}


class OAuthGateway(Protocol):
    """O que as rotas precisam do cliente OAuth (T22)."""

    def authorization_url(self, state: str, code_challenge: str) -> str: ...

    async def exchange_code(self, code: str, code_verifier: str) -> TokenResult: ...


class SheetCreatorGateway(Protocol):
    """O que as rotas precisam do criador de planilha (T24)."""

    async def ensure_sheet(self, t_id: int) -> tuple[str, bool]: ...


@dataclass
class LoginDeps:
    """Dependências injetadas nas rotas (fakes nos testes)."""

    states: OAuthStateStore
    oauth: OAuthGateway
    users: UserRepository
    sessions: SetupSessionStore
    creator: SheetCreatorGateway
    notify: Callable[[int, str], Awaitable[None]]


def _page(titulo: str, corpo: str, status_code: int) -> HTMLResponse:
    """Página HTML simples em pt-BR, com os cabeçalhos de segurança."""
    pagina = f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(titulo)}</title>
</head>
<body>
<main>
<h1>{html.escape(titulo)}</h1>
{corpo}
</main>
</body>
</html>"""
    return HTMLResponse(pagina, status_code=status_code, headers=_SECURITY_HEADERS)


def _redirect(url: str, status_code: int) -> RedirectResponse:
    """Redirecionamento com os mesmos cabeçalhos de segurança."""
    return RedirectResponse(url, status_code=status_code, headers=_SECURITY_HEADERS)


def _link_expirado() -> HTMLResponse:
    return _page(
        "Link expirado",
        "<p>Este link expirou ou já foi usado.</p>"
        "<p>Envie <code>/conectar</code> no Telegram para gerar um novo.</p>",
        400,
    )


def build_login_router(deps: LoginDeps) -> APIRouter:
    """Monta o router com as rotas de login e criação da planilha."""
    router = APIRouter()

    @router.get("/conectar")
    def conectar(t: Annotated[str | None, Query()] = None) -> Response:
        """Leva a pessoa ao consentimento do Google."""
        info = deps.states.peek(t) if t else None
        if info is None:
            return _link_expirado()
        url = deps.oauth.authorization_url(info.state, code_challenge(info.code_verifier))
        return _redirect(url, 302)

    @router.get("/oauth/callback")
    async def oauth_callback(
        state: Annotated[str | None, Query()] = None,
        code: Annotated[str | None, Query()] = None,
        error: Annotated[str | None, Query()] = None,
    ) -> Response:
        """Volta do Google: troca o código, grava os tokens e segue para a planilha."""
        info = deps.states.consume(state) if state else None

        if error is not None:
            if info is not None:
                await deps.notify(info.t_id, MSG_CONEXAO_CANCELADA)
            return _page(
                "Conexão cancelada",
                "<p>Você cancelou a conexão com o Google.</p>"
                "<p>Envie <code>/conectar</code> no Telegram quando quiser tentar de novo.</p>",
                200,
            )

        if info is None or not code:
            return _link_expirado()

        try:
            resultado = await deps.oauth.exchange_code(code, info.code_verifier)
        except ScopeMissing:
            logger.warning("Login sem a permissão de arquivos do Drive")
            return _page(
                "Permissão necessária",
                "<p>Para criar a planilha, é preciso dar permissão de acesso aos arquivos "
                "do seu Google Drive.</p>"
                "<p>Envie <code>/conectar</code> e aceite essa permissão.</p>",
                400,
            )
        except OAuthTemporaryError:
            logger.warning("Google indisponível durante o login")
            return _page(
                "Tente novamente",
                "<p>O Google está indisponível agora.</p>"
                "<p>Tente novamente em instantes enviando <code>/conectar</code>.</p>",
                503,
            )
        except OAuthError:
            logger.warning("Falha ao concluir o login com o Google")
            return _page(
                "Não foi possível concluir o login",
                "<p>Não foi possível concluir o login com o Google.</p>"
                "<p>Envie <code>/conectar</code> para tentar de novo.</p>",
                400,
            )

        if resultado.refresh_token is None:
            logger.warning("Google não devolveu refresh token")
            return _page(
                "Não foi possível concluir o login",
                "<p>Não foi possível concluir o login com o Google.</p>"
                "<p>Envie <code>/conectar</code> para tentar de novo.</p>",
                400,
            )

        deps.users.upsert_user(info.t_id, email=resultado.email)
        deps.users.save_tokens(
            info.t_id,
            resultado.refresh_token,
            access_token=resultado.access_token,
            expires_at=resultado.expires_at,
        )

        if deps.users.get_sheet(info.t_id) is None:
            token = deps.sessions.create(info.t_id)
            return _redirect(f"/planilha/nova?s={token}", 303)

        await deps.notify(info.t_id, MSG_CONTA_RECONECTADA)
        return _page(
            "Conta reconectada",
            "<p>Sua conta Google foi reconectada.</p>"
            "<p>Sua planilha continua a mesma; pode seguir mandando seus gastos.</p>",
            200,
        )

    return router
