"""Prefixo público (/finance-flow) nos links gerados pelas rotas de login (T33)."""

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.crypto import TokenCipher
from app.google_oauth import TokenResult
from app.oauth_state import OAuthStateStore
from app.setup_session import SetupSessionStore
from app.sheets import SheetsError
from app.users import UserRepository
from app.web_login import LoginDeps, build_login_router

VERIFIER = "verificador-secreto"
CODE = "4/0codigo-secreto"
PREFIXO = "/finance-flow"


@pytest.mark.parametrize(
    "url,esperado",
    [
        ("https://x.com/", ""),
        ("https://x.com/a/b/", "/a/b"),
        ("https://x.com/a/b?x=1", "/a/b"),
        ("/finance-flow", "/finance-flow"),
    ],
)
def test_base_path_extra(url, esperado):
    assert Settings(_env_file=None, public_base_url=url).base_path == esperado


class FakeOAuth:
    def authorization_url(self, state, challenge):
        return f"https://google.test/auth?state={state}&cc={challenge}"

    async def exchange_code(self, code, verifier):
        return TokenResult(
            access_token="ya29.access",
            refresh_token="1//refresh",
            expires_at=2_000_000.0,
            scopes=("https://www.googleapis.com/auth/drive.file",),
            email="maria@x.com",
        )


class FakeCreator:
    def __init__(self, falhar=False):
        self.falhar = falhar

    async def ensure_sheet(self, t_id):
        if self.falhar:
            raise SheetsError("indisponível")
        return "NOVA", True


class Ctx:
    def __init__(self, tmp_path, creator):
        db = str(tmp_path / "bot.db")
        cipher = TokenCipher([Fernet.generate_key().decode()])
        self.states = OAuthStateStore(db, cipher)
        self.states.init()
        self.users = UserRepository(db, cipher)
        self.users.init()
        self.sessions = SetupSessionStore(db)
        self.sessions.init()
        self.oauth = FakeOAuth()

        async def notify(_t_id, _text):
            return None

        app = FastAPI()
        app.include_router(
            build_login_router(
                LoginDeps(
                    states=self.states,
                    oauth=self.oauth,
                    users=self.users,
                    sessions=self.sessions,
                    creator=creator,
                    notify=notify,
                    base_path=PREFIXO,
                )
            )
        )
        self.http = TestClient(app, follow_redirects=False)


def test_callback_redireciona_com_prefixo(tmp_path):
    ctx = Ctx(tmp_path, FakeCreator())
    state = ctx.states.create(5, VERIFIER)
    r = ctx.http.get("/oauth/callback", params={"state": state, "code": CODE})
    assert r.status_code == 303
    assert r.headers["location"].startswith(f"{PREFIXO}/planilha/nova?s=")


def test_formulario_de_nova_tentativa_com_prefixo(tmp_path):
    ctx = Ctx(tmp_path, FakeCreator(falhar=True))
    ctx.users.upsert_user(5)
    ctx.users.save_tokens(5, "1//refresh")
    token = ctx.sessions.create(5)
    r = ctx.http.post("/planilha/criar", data={"s": token})
    assert r.status_code == 503
    assert f'action="{PREFIXO}/planilha/criar"' in r.text
