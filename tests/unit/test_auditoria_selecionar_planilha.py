"""Auditoria #6: `POST /planilha/selecionar` não pode dar 500 quando o token falha."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.google_credentials import ReconnectRequired
from app.google_oauth import OAuthTemporaryError
from app.setup_session import SessionInfo
from app.web_login import LoginDeps, build_login_router

SHEET = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"


class FakeSessions:
    def __init__(self):
        self.tokens = {"tok-1": 1}
        self.criadas = 0

    def create(self, t_id):
        self.criadas += 1
        token = f"novo-{self.criadas}"
        self.tokens[token] = t_id
        return token

    def peek(self, token):
        t_id = self.tokens.get(token)
        return None if t_id is None else SessionInfo(token=token, t_id=t_id, expires_at=9e9)

    def consume(self, token):
        info = self.peek(token)
        self.tokens.pop(token, None)
        return info


class PickerQueFalha:
    def __init__(self, exc):
        self.exc = exc

    async def selecionar(self, t_id, sheet_id):
        raise self.exc


def build(exc):
    avisos = []

    async def notify(t_id, texto):
        avisos.append((t_id, texto))

    deps = LoginDeps(
        states=None,
        oauth=None,
        users=None,
        sessions=FakeSessions(),
        creator=None,
        notify=notify,
        base_path="/finance-flow",
        picker=PickerQueFalha(exc),
    )
    app = FastAPI()
    app.include_router(build_login_router(deps))
    return TestClient(app, raise_server_exceptions=False), deps, avisos


def test_selecionar_sem_acesso_ao_google_pede_para_conectar_de_novo():
    client, _, _ = build(ReconnectRequired("sem tokens"))
    resp = client.post("/planilha/selecionar", data={"s": "tok-1", "sheet_id": SHEET})
    assert resp.status_code == 400
    assert "/conectar_google" in resp.text


def test_selecionar_com_google_fora_do_ar_oferece_nova_tentativa():
    client, deps, _ = build(OAuthTemporaryError("Google indisponível"))
    resp = client.post("/planilha/selecionar", data={"s": "tok-1", "sheet_id": SHEET})
    assert resp.status_code == 503
    assert "/finance-flow/planilha/escolher?s=novo-1" in resp.text
    assert deps.sessions.peek("novo-1") is not None
