import sqlite3
from contextlib import closing
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.crypto import TokenCipher
from app.google_credentials import ReconnectRequired
from app.google_oauth import (
    InvalidGrant,
    OAuthTemporaryError,
    ScopeMissing,
    TokenResult,
    code_challenge,
)
from app.messages import (
    MSG_CONEXAO_CANCELADA,
    MSG_CONTA_RECONECTADA,
    MSG_CRIANDO_PLANILHA,
    MSG_PLANILHA_CRIADA,
    MSG_PLANILHA_FALHA_CRIAR,
)
from app.oauth_state import OAuthStateStore
from app.setup_session import SessionInfo, SetupSessionStore
from app.sheet_creator import sheet_url
from app.sheets import SheetsError
from app.users import UserRepository
from app.web_login import LoginDeps, build_login_router

pytestmark = pytest.mark.task("T23")

VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CODE = "4/0codigo-secreto"
ACCESS = "ya29.access-secreto"
REFRESH = "1//refresh-secreto"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class FakeOAuth:
    def __init__(self):
        self.exc = None
        self.trocas = []

    def authorization_url(self, state, challenge):
        return f"https://google.test/auth?state={state}&cc={challenge}"

    async def exchange_code(self, code, verifier):
        self.trocas.append((code, verifier))
        if self.exc:
            raise self.exc
        return TokenResult(
            access_token=ACCESS,
            refresh_token=REFRESH,
            expires_at=2_000_000.0,
            scopes=("https://www.googleapis.com/auth/drive.file",),
            email="maria@x.com",
        )


class FakeCreator:
    def __init__(self, repo):
        self.repo, self.exc, self.calls = repo, None, []

    async def ensure_sheet(self, t_id):
        self.calls.append(t_id)
        if self.exc:
            raise self.exc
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
        self.avisos = []

        async def notify(t_id, text):
            self.avisos.append((t_id, text))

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


@pytest.fixture
def ctx(tmp_path):
    return Ctx(tmp_path)


def assert_headers(resp):
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["referrer-policy"] == "no-referrer"


def sem_segredos(resp):
    for segredo in (CODE, VERIFIER, ACCESS, REFRESH):
        assert segredo not in resp.text


# ---------- setup_sessions ----------


def test_setup_session_store(ctx):
    token = ctx.sessions.create(5)
    assert len(token) >= 43
    with closing(sqlite3.connect(ctx.sessions.db_path)) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(setup_sessions)")}
    assert cols == {"token", "t_id", "created_at", "expires_at", "used_at"}
    info = ctx.sessions.peek(token)
    assert isinstance(info, SessionInfo)
    assert (info.t_id, info.expires_at) == (5, ctx.clock.now + 1800)
    assert ctx.sessions.consume(token).t_id == 5
    assert ctx.sessions.consume(token) is None
    vencido = ctx.sessions.create(6)
    ctx.clock.now += 1801
    assert ctx.sessions.peek(vencido) is None
    assert ctx.sessions.purge_expired() == 2


# ---------- /conectar ----------


def test_conectar_redireciona_para_o_google(ctx):
    state = ctx.states.create(5, VERIFIER)
    r = ctx.http.get("/conectar", params={"t": state})
    assert r.status_code == 302
    assert r.headers["location"] == ctx.oauth.authorization_url(state, code_challenge(VERIFIER))
    assert_headers(r)
    assert ctx.states.peek(state) is not None


@pytest.mark.parametrize("params", [{"t": "invalido"}, {}])
def test_conectar_link_invalido(ctx, params):
    r = ctx.http.get("/conectar", params=params)
    assert r.status_code == 400
    assert "Link expirado" in r.text
    assert_headers(r)


# ---------- /oauth/callback ----------


def callback(ctx, **params):
    return ctx.http.get("/oauth/callback", params=params)


def test_callback_primeira_conexao(ctx):
    state = ctx.states.create(5, VERIFIER)
    r = callback(ctx, state=state, code=CODE)
    assert r.status_code == 303
    assert ctx.oauth.trocas == [(CODE, VERIFIER)]
    loc = urlparse(r.headers["location"])
    assert loc.path == "/planilha/nova"
    token = parse_qs(loc.query)["s"][0]
    assert ctx.sessions.peek(token).t_id == 5
    assert ctx.users.get_user(5).email == "maria@x.com"
    t = ctx.users.get_tokens(5)
    assert (t.refresh_token, t.access_token, t.expires_at) == (REFRESH, ACCESS, 2_000_000.0)
    assert ctx.states.peek(state) is None
    assert_headers(r)
    sem_segredos(r)


def test_callback_reconexao(ctx):
    ctx.users.upsert_user(5)
    ctx.users.set_sheet(5, "S1")
    state = ctx.states.create(5, VERIFIER)
    r = callback(ctx, state=state, code=CODE)
    assert r.status_code == 200
    assert "reconectada" in r.text.lower()
    assert ctx.avisos == [(5, MSG_CONTA_RECONECTADA)]
    assert ctx.users.get_sheet(5) == "S1"
    assert ctx.users.get_tokens(5).refresh_token == REFRESH
    sem_segredos(r)


def test_callback_state_invalido(ctx):
    r = callback(ctx, state="invalido", code=CODE)
    assert r.status_code == 400
    assert "Link expirado" in r.text
    assert ctx.oauth.trocas == []
    sem_segredos(r)


def test_callback_state_reutilizado(ctx):
    state = ctx.states.create(5, VERIFIER)
    callback(ctx, state=state, code=CODE)
    r = callback(ctx, state=state, code=CODE)
    assert r.status_code == 400
    assert len(ctx.oauth.trocas) == 1


def test_callback_cancelado(ctx):
    state = ctx.states.create(5, VERIFIER)
    r = callback(ctx, state=state, error="access_denied")
    assert r.status_code == 200
    assert "cancelad" in r.text.lower()
    assert ctx.oauth.trocas == []
    assert ctx.avisos == [(5, MSG_CONEXAO_CANCELADA)]
    assert ctx.states.peek(state) is None
    assert_headers(r)


@pytest.mark.parametrize(
    ("exc", "status", "texto"),
    [
        (ScopeMissing("x"), 400, "permissão"),
        (InvalidGrant("x"), 400, "Não foi possível concluir o login"),
        (OAuthTemporaryError("x"), 503, "Tente novamente em instantes"),
    ],
)
def test_callback_erros_do_google(ctx, exc, status, texto):
    ctx.oauth.exc = exc
    state = ctx.states.create(5, VERIFIER)
    r = callback(ctx, state=state, code=CODE)
    assert r.status_code == status
    assert texto in r.text
    assert ctx.users.get_user(5) is None
    assert ctx.users.get_tokens(5) is None
    assert_headers(r)
    sem_segredos(r)


# ---------- /planilha/nova e /planilha/criar ----------


def conectado(ctx):
    ctx.users.upsert_user(5)
    ctx.users.save_tokens(5, REFRESH)
    return ctx.sessions.create(5)


def test_tela_criar_planilha(ctx):
    token = conectado(ctx)
    r = ctx.http.get("/planilha/nova", params={"s": token})
    assert r.status_code == 200
    assert 'method="post"' in r.text and 'action="/planilha/criar"' in r.text
    assert 'name="s"' in r.text and f'value="{token}"' in r.text
    assert "Criar planilha" in r.text
    assert 'lang="pt-BR"' in r.text
    assert_headers(r)
    assert ctx.sessions.peek(token) is not None


def test_tela_criar_link_invalido(ctx):
    r = ctx.http.get("/planilha/nova", params={"s": "invalido"})
    assert r.status_code == 400 and "Link expirado" in r.text


def test_criar_planilha(ctx):
    token = conectado(ctx)
    r = ctx.http.post("/planilha/criar", data={"s": token})
    assert r.status_code == 200
    assert sheet_url("NEW1") in r.text
    assert ctx.creator.calls == [5]
    # T41: avisa que está criando e depois o resultado (a pessoa nunca fica sem resposta).
    assert ctx.avisos == [
        (5, MSG_CRIANDO_PLANILHA),
        (5, MSG_PLANILHA_CRIADA.format(url=sheet_url("NEW1"))),
    ]
    assert_headers(r)


def test_criar_duas_vezes_cria_uma(ctx):
    token = conectado(ctx)
    ctx.http.post("/planilha/criar", data={"s": token})
    r = ctx.http.post("/planilha/criar", data={"s": token})
    assert r.status_code == 400 and "Link expirado" in r.text
    assert ctx.creator.calls == [5]


def test_criar_falha_temporaria_oferece_nova_tentativa(ctx):
    ctx.creator.exc = SheetsError("google fora")
    token = conectado(ctx)
    r = ctx.http.post("/planilha/criar", data={"s": token})
    assert r.status_code == 503
    assert "Tentar de novo" in r.text
    novo = r.text.split('name="s" value="')[1].split('"')[0]
    assert novo != token
    assert ctx.sessions.peek(novo).t_id == 5
    assert ctx.avisos == [(5, MSG_CRIANDO_PLANILHA), (5, MSG_PLANILHA_FALHA_CRIAR)]


def test_criar_sem_acesso_pede_conectar(ctx):
    ctx.creator.exc = ReconnectRequired()
    token = conectado(ctx)
    r = ctx.http.post("/planilha/criar", data={"s": token})
    assert r.status_code == 400
    assert "/conectar" in r.text


def test_valores_escapados(ctx):
    r = ctx.http.get("/planilha/nova", params={"s": "<script>alert(1)</script>"})
    assert "<script>alert(1)</script>" not in r.text
