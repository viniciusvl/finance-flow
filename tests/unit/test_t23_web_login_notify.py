"""Falha no aviso do Telegram não pode derrubar as páginas do login (T23 — revisão)."""

import logging

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.crypto import TokenCipher
from app.google_oauth import TokenResult
from app.messages import MSG_CONEXAO_CANCELADA, MSG_CONTA_RECONECTADA, MSG_PLANILHA_CRIADA
from app.oauth_state import OAuthStateStore
from app.setup_session import SetupSessionStore
from app.sheet_creator import sheet_url
from app.users import UserRepository
from app.web_login import LoginDeps, build_login_router

VERIFIER = "verificador-secreto"
CODE = "4/0codigo-secreto"
REFRESH = "1//refresh-secreto"
ACCESS = "ya29.access-secreto"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class FakeOAuth:
    def authorization_url(self, state, challenge):
        return f"https://google.test/auth?state={state}&cc={challenge}"

    async def exchange_code(self, code, verifier):
        return TokenResult(
            access_token=ACCESS,
            refresh_token=REFRESH,
            expires_at=2_000_000.0,
            scopes=("https://www.googleapis.com/auth/drive.file",),
            email="maria@x.com",
        )


class FakeCreator:
    def __init__(self, repo):
        self.repo = repo
        self.calls = []

    async def ensure_sheet(self, t_id):
        self.calls.append(t_id)
        self.repo.set_sheet(t_id, "NEW1")
        return "NEW1", True


class Ctx:
    def __init__(self, tmp_path):
        db = str(tmp_path / "bot.db")
        self.clock = Clock()
        cipher = TokenCipher([Fernet.generate_key().decode()])
        self.states = OAuthStateStore(db, cipher, clock=self.clock)
        self.states.init()
        self.users = UserRepository(db, cipher)
        self.users.init()
        self.sessions = SetupSessionStore(db, clock=self.clock)
        self.sessions.init()
        self.oauth = FakeOAuth()
        self.creator = FakeCreator(self.users)

        async def notify(_t_id, _text):
            raise RuntimeError("telegram indisponível")

        app = FastAPI()
        app.include_router(
            build_login_router(
                LoginDeps(
                    states=self.states,
                    oauth=self.oauth,
                    users=self.users,
                    sessions=self.sessions,
                    creator=self.creator,
                    notify=notify,
                )
            )
        )
        self.http = TestClient(app, follow_redirects=False)

    def conectado(self):
        self.users.upsert_user(5)
        self.users.save_tokens(5, REFRESH)
        return self.sessions.create(5)


@pytest.fixture
def ctx(tmp_path):
    return Ctx(tmp_path)


def _sem_dados_no_log(caplog, *textos):
    registros = [r.getMessage() for r in caplog.records]
    assert "Falha ao avisar no Telegram" in registros
    for texto in textos:
        assert all(texto not in registro for registro in registros)


def test_criar_planilha_com_notify_falhando_ainda_devolve_200(ctx, caplog):
    token = ctx.conectado()
    with caplog.at_level(logging.WARNING, logger="app.web_login"):
        r = ctx.http.post("/planilha/criar", data={"s": token})

    assert r.status_code == 200
    assert sheet_url("NEW1") in r.text
    assert ctx.creator.calls == [5]
    assert ctx.sessions.peek(token) is None
    _sem_dados_no_log(caplog, sheet_url("NEW1"), MSG_PLANILHA_CRIADA.format(url=""))


def test_reconexao_com_notify_falhando_ainda_devolve_200(ctx, caplog):
    ctx.users.upsert_user(5)
    ctx.users.set_sheet(5, "S1")
    state = ctx.states.create(5, VERIFIER)
    with caplog.at_level(logging.WARNING, logger="app.web_login"):
        r = ctx.http.get("/oauth/callback", params={"state": state, "code": CODE})

    assert r.status_code == 200
    assert "reconectada" in r.text.lower()
    _sem_dados_no_log(caplog, MSG_CONTA_RECONECTADA)


def test_callback_cancelado_com_notify_falhando_ainda_devolve_200(ctx, caplog):
    state = ctx.states.create(5, VERIFIER)
    with caplog.at_level(logging.WARNING, logger="app.web_login"):
        r = ctx.http.get("/oauth/callback", params={"state": state, "error": "access_denied"})

    assert r.status_code == 200
    assert "cancelad" in r.text.lower()
    _sem_dados_no_log(caplog, MSG_CONEXAO_CANCELADA)


def test_paginas_mantem_cabecalhos_de_seguranca_com_notify_falhando(ctx):
    token = ctx.conectado()
    r = ctx.http.post("/planilha/criar", data={"s": token})
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
