"""Cliente OAuth 2.0 do Google usado no login e na renovação de tokens.

PKCE (RFC 7636), troca/renovação/revogação de tokens e retentativa única em falhas
temporárias. Nenhuma mensagem ou log contém códigos, verifier, tokens ou o client secret.
Spec: specs/tasks/T22-oauth-google.md
"""

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = (DRIVE_FILE_SCOPE, "openid", "email")

# Duas tentativas no total: a original e uma extra após falha temporária.
_MAX_TENTATIVAS = 2
_RETRY_DELAY = 1
_HTTP_TIMEOUT = 10.0
_PKCE_BYTES = 48


class OAuthError(Exception):
    """Erro genérico na conversa com o Google (mensagens sem segredos)."""


class InvalidGrant(OAuthError):
    """Código vencido/usado ou acesso revogado (`invalid_grant`)."""


class ScopeMissing(OAuthError):
    """O escopo `drive.file` não foi concedido."""


class OAuthTemporaryError(OAuthError):
    """429, 5xx ou erro de rede depois das tentativas."""


@dataclass(frozen=True)
class TokenResult:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: float
    scopes: tuple[str, ...]
    email: str | None


def code_challenge(verifier: str) -> str:
    """`base64url(sha256(verifier))` sem padding (RFC 7636, método S256)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def gerar_pkce() -> tuple[str, str]:
    """Gera `(verifier, challenge)` para o fluxo PKCE."""
    verifier = secrets.token_urlsafe(_PKCE_BYTES)
    return verifier, code_challenge(verifier)


def _email_from_id_token(id_token: str | None) -> str | None:
    """Lê o `email` do payload do JWT, sem verificar assinatura (veio do Google por HTTPS)."""
    if not id_token:
        return None
    try:
        partes = id_token.split(".")
        if len(partes) < 2:
            return None
        padding = "=" * (-len(partes[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(partes[1] + padding))
    except (ValueError, TypeError):
        return None
    email = payload.get("email") if isinstance(payload, dict) else None
    return email if isinstance(email, str) else None


def _error_code(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if isinstance(payload, dict) and isinstance(payload.get("error"), str):
        return payload["error"]
    return None


def _scopes(payload: dict) -> tuple[str, ...]:
    scope = payload.get("scope")
    return tuple(scope.split()) if isinstance(scope, str) else ()


def _expires_in(payload: dict) -> float:
    try:
        return float(payload.get("expires_in", 0))
    except (TypeError, ValueError):
        return 0.0


class GoogleOAuthClient:
    """Fala com os endpoints OAuth do Google via `httpx`."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.http = http
        self.clock = clock
        self.sleep = sleep

    def authorization_url(self, state: str, code_challenge: str) -> str:
        """URL de consentimento do Google (PKCE, sem client secret)."""
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    async def exchange_code(self, code: str, code_verifier: str) -> TokenResult:
        """Troca o `code` do callback por tokens; exige `drive.file` e refresh token."""
        response = await self._post(
            TOKEN_URL,
            {
                "code": code,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "redirect_uri": self.redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
        )
        payload = self._payload(response)
        scopes = _scopes(payload)
        if DRIVE_FILE_SCOPE not in scopes:
            raise ScopeMissing("Permissão de acesso ao Drive (drive.file) não concedida")
        refresh_token = payload.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            raise OAuthError("O Google não devolveu refresh token; conecte de novo")
        return TokenResult(
            access_token=str(payload["access_token"]),
            refresh_token=refresh_token,
            expires_at=self.clock() + _expires_in(payload),
            scopes=scopes,
            email=_email_from_id_token(payload.get("id_token")),
        )

    async def refresh(self, refresh_token: str) -> TokenResult:
        """Renova o access token; o refresh token novo só vem às vezes."""
        response = await self._post(
            TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
        )
        payload = self._payload(response)
        novo_refresh = payload.get("refresh_token")
        return TokenResult(
            access_token=str(payload["access_token"]),
            refresh_token=novo_refresh if isinstance(novo_refresh, str) else None,
            expires_at=self.clock() + _expires_in(payload),
            scopes=_scopes(payload),
            email=_email_from_id_token(payload.get("id_token")),
        )

    async def revoke(self, token: str) -> None:
        """Revoga um token; 200 e 400 (já inválido) contam como sucesso."""
        response = await self._post(REVOKE_URL, {"token": token})
        if 200 <= response.status_code < 300 or response.status_code == 400:
            return
        raise OAuthError("Não foi possível revogar o token no Google")

    def _payload(self, response: httpx.Response) -> dict:
        """Valida a resposta de token e devolve o JSON (erros sem corpo sensível)."""
        if response.status_code == 400:
            if _error_code(response) == "invalid_grant":
                raise InvalidGrant("Autorização vencida, já usada ou revogada")
            raise OAuthError("O Google recusou a requisição de token")
        if not 200 <= response.status_code < 300:
            raise OAuthError("Resposta inesperada do Google ao pedir token")
        try:
            payload = response.json()
        except ValueError:
            raise OAuthError("Resposta inválida do Google ao pedir token") from None
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise OAuthError("Resposta do Google sem access token")
        return payload

    async def _post(self, url: str, data: dict[str, str]) -> httpx.Response:
        """POST de formulário com uma retentativa em 429/5xx/erro de rede."""
        for tentativa in range(1, _MAX_TENTATIVAS + 1):
            try:
                response = await self._request(url, data)
            except httpx.TransportError:
                logger.debug("Falha de rede no Google (tentativa %s)", tentativa)
                if tentativa < _MAX_TENTATIVAS:
                    await self.sleep(_RETRY_DELAY)
                    continue
                raise OAuthTemporaryError("Falha temporária ao falar com o Google") from None
            if response.status_code == 429 or response.status_code >= 500:
                logger.debug("Google indisponível (status %s)", response.status_code)
                if tentativa < _MAX_TENTATIVAS:
                    await self.sleep(_RETRY_DELAY)
                    continue
                raise OAuthTemporaryError("Google indisponível no momento")
            return response
        raise OAuthTemporaryError("Google indisponível no momento")  # pragma: no cover

    async def _request(self, url: str, data: dict[str, str]) -> httpx.Response:
        if self.http is not None:
            return await self.http.post(url, data=data)
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            return await client.post(url, data=data)
