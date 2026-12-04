"""Testes unitários extras do cliente OAuth do Google (T22)."""

import httpx
import pytest
import respx

from app.google_oauth import (
    TOKEN_URL,
    GoogleOAuthClient,
    OAuthError,
)

CID = "cid"
SECRET = "segredo"
REDIRECT = "https://bot.test/callback"


def make_client(clock):
    return GoogleOAuthClient(
        CID,
        SECRET,
        REDIRECT,
        http=httpx.AsyncClient(),
        clock=clock,
        sleep=_no_sleep,
    )


async def _no_sleep(_seconds):
    return None


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@respx.mock
async def test_id_token_malformado_vira_none():
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 10,
                "scope": "https://www.googleapis.com/auth/drive.file",
                "id_token": "nao-e-um-jwt",
            },
        )
    )
    r = await make_client(Clock()).exchange_code("c", "v")
    assert r.email is None


@respx.mock
async def test_refresh_sem_expires_in_expira_agora():
    clock = Clock()
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json={"access_token": "a"}))
    r = await make_client(clock).refresh("r")
    assert r.expires_at == clock.now
    assert r.refresh_token is None
    assert r.scopes == ()


@respx.mock
async def test_status_inesperado_nao_e_temporario():
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(403, json={"error": "forbidden"}))
    with pytest.raises(OAuthError) as exc:
        await make_client(Clock()).refresh("r")
    assert type(exc.value) is OAuthError
