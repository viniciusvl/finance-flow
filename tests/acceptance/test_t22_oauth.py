import base64
import json
import logging
import sqlite3
import threading
from contextlib import closing
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app.config import Settings
from app.crypto import TokenCipher
from app.google_credentials import CredentialProvider, ReconnectRequired
from app.google_oauth import (
    AUTH_URL,
    DRIVE_FILE_SCOPE,
    REVOKE_URL,
    TOKEN_URL,
    GoogleOAuthClient,
    InvalidGrant,
    OAuthError,
    OAuthTemporaryError,
    ScopeMissing,
    TokenResult,
    code_challenge,
    gerar_pkce,
)
from app.oauth_state import OAuthStateStore, StateInfo
from app.users import UserRepository

pytestmark = pytest.mark.task("T22")

VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
CLIENT_ID = "cid.apps.googleusercontent.com"
SECRET = "GOCSPX-segredo-123"
REDIRECT = "https://bot.test/oauth/callback"
CODE = "4/0codigo-secreto"
ACCESS = "ya29.access-secreto"
REFRESH = "1//refresh-secreto"


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


async def no_sleep(_seconds):
    return None


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cipher():
    return TokenCipher([Fernet.generate_key().decode()])


@pytest.fixture
def states(tmp_path, cipher, clock):
    store = OAuthStateStore(str(tmp_path / "data" / "bot.db"), cipher, clock=clock)
    store.init()
    return store


@pytest.fixture
def client(clock):
    return GoogleOAuthClient(
        CLIENT_ID, SECRET, REDIRECT, http=httpx.AsyncClient(), clock=clock, sleep=no_sleep
    )


def id_token(email):
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).rstrip(b"=")
    return f"eyJhbGciOiJSUzI1NiJ9.{payload.decode()}.assinatura"


def token_json(**over):
    data = {
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "expires_in": 3599,
        "scope": f"openid {DRIVE_FILE_SCOPE} https://www.googleapis.com/auth/userinfo.email",
        "token_type": "Bearer",
        "id_token": id_token("maria@x.com"),
    }
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


def form(route):
    return parse_qs(route.calls.last.request.content.decode())


# ---------- oauth_states ----------


def test_create_gera_states_unicos(states):
    a, b = states.create(1, "v1"), states.create(1, "v2")
    assert a != b
    assert len(a) >= 43 and len(b) >= 43


def test_verifier_cifrado_no_banco(states):
    states.create(1, VERIFIER)
    with closing(sqlite3.connect(states.db_path)) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(oauth_states)")}
        (blob,) = conn.execute("SELECT code_verifier FROM oauth_states").fetchone()
    assert cols == {"state", "t_id", "code_verifier", "created_at", "expires_at", "used_at"}
    assert VERIFIER.encode() not in blob
    with open(states.db_path, "rb") as f:
        assert VERIFIER.encode() not in f.read()


def test_consume_uso_unico(states, clock):
    s = states.create(7, VERIFIER)
    info = states.consume(s)
    assert isinstance(info, StateInfo)
    assert (info.state, info.t_id, info.code_verifier) == (s, 7, VERIFIER)
    assert info.expires_at == clock.now + 600
    assert VERIFIER not in repr(info)
    assert states.consume(s) is None
    assert states.peek(s) is None


def test_state_vencido(states, clock):
    s = states.create(7, VERIFIER)
    clock.now += 601
    assert states.peek(s) is None
    assert states.consume(s) is None


def test_state_inexistente(states):
    assert states.peek("nao-existe") is None
    assert states.consume("nao-existe") is None


def test_peek_nao_consome(states):
    s = states.create(7, VERIFIER)
    assert states.peek(s).t_id == 7
    assert states.consume(s).t_id == 7


def test_consume_concorrente_so_um_vence(states):
    s = states.create(7, VERIFIER)
    resultados = []
    barreira = threading.Barrier(20)

    def tentar():
        barreira.wait()
        resultados.append(states.consume(s))

    threads = [threading.Thread(target=tentar) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r is not None for r in resultados) == 1


def test_purge_expired(states, clock):
    vencido = states.create(1, "a")
    clock.now += 601
    usado = states.create(2, "b")
    states.consume(usado)
    valido = states.create(3, "c")
    assert states.purge_expired() == 2
    assert states.peek(valido).t_id == 3
    assert states.peek(vencido) is None


# ---------- PKCE e URL ----------


def test_code_challenge_rfc7636():
    assert code_challenge(VERIFIER) == CHALLENGE


def test_gerar_pkce():
    v1, c1 = gerar_pkce()
    v2, _ = gerar_pkce()
    assert v1 != v2
    assert 43 <= len(v1) <= 128
    assert set(v1) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert c1 == code_challenge(v1)


def test_authorization_url(client):
    url = client.authorization_url("STATE-1", CHALLENGE)
    parsed = urlparse(url)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == AUTH_URL
    q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    assert set(q.pop("scope").split()) == {DRIVE_FILE_SCOPE, "openid", "email"}
    assert q == {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "response_type": "code",
        "access_type": "offline",
        "prompt": "consent",
        "state": "STATE-1",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
    }
    assert SECRET not in url


# ---------- troca do code ----------


@respx.mock
async def test_exchange_code(client, clock):
    route = respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=token_json()))
    r = await client.exchange_code(CODE, VERIFIER)
    assert form(route) == {
        "code": [CODE],
        "client_id": [CLIENT_ID],
        "client_secret": [SECRET],
        "redirect_uri": [REDIRECT],
        "grant_type": ["authorization_code"],
        "code_verifier": [VERIFIER],
    }
    assert isinstance(r, TokenResult)
    assert (r.access_token, r.refresh_token) == (ACCESS, REFRESH)
    assert r.expires_at == clock.now + 3599
    assert DRIVE_FILE_SCOPE in r.scopes
    assert r.email == "maria@x.com"
    assert ACCESS not in repr(r) and REFRESH not in repr(r)


@respx.mock
async def test_exchange_sem_id_token(client):
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=token_json(id_token=None)))
    assert (await client.exchange_code(CODE, VERIFIER)).email is None


@respx.mock
async def test_exchange_sem_drive_file(client):
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json=token_json(scope="openid email"))
    )
    with pytest.raises(ScopeMissing):
        await client.exchange_code(CODE, VERIFIER)


@respx.mock
async def test_exchange_sem_refresh_token(client):
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json=token_json(refresh_token=None))
    )
    with pytest.raises(OAuthError):
        await client.exchange_code(CODE, VERIFIER)


@respx.mock
async def test_exchange_invalid_grant(client):
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(400, json={"error": "invalid_grant", "error_description": "x"})
    )
    with pytest.raises(InvalidGrant):
        await client.exchange_code(CODE, VERIFIER)


@respx.mock
async def test_exchange_outro_erro_4xx(client):
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(401, json={"error": "invalid_client"}))
    with pytest.raises(OAuthError) as exc:
        await client.exchange_code(CODE, VERIFIER)
    assert not isinstance(exc.value, (InvalidGrant, OAuthTemporaryError))


@respx.mock
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_tentativa_extra_e_sucesso(client, status):
    route = respx.post(TOKEN_URL).mock(
        side_effect=[httpx.Response(status), httpx.Response(200, json=token_json())]
    )
    assert (await client.exchange_code(CODE, VERIFIER)).access_token == ACCESS
    assert route.call_count == 2


@respx.mock
async def test_falha_temporaria_persistente(client):
    route = respx.post(TOKEN_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(OAuthTemporaryError):
        await client.exchange_code(CODE, VERIFIER)
    assert route.call_count == 2


@respx.mock
async def test_erro_de_rede(client):
    respx.post(TOKEN_URL).mock(side_effect=httpx.ConnectError("sem rede"))
    with pytest.raises(OAuthTemporaryError):
        await client.exchange_code(CODE, VERIFIER)


@respx.mock
async def test_nada_sensivel_em_erros_e_logs(client, caplog):
    caplog.set_level(logging.DEBUG)
    respx.post(TOKEN_URL).mock(
        side_effect=[
            httpx.Response(200, json=token_json()),
            httpx.Response(400, json={"error": "invalid_grant"}),
        ]
    )
    await client.exchange_code(CODE, VERIFIER)
    with pytest.raises(InvalidGrant) as exc:
        await client.exchange_code(CODE, VERIFIER)
    texto = caplog.text + str(exc.value) + repr(exc.value)
    for segredo in (CODE, VERIFIER, SECRET, ACCESS, REFRESH):
        assert segredo not in texto


# ---------- renovação e revogação ----------


@respx.mock
async def test_refresh(client, clock):
    route = respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={"access_token": "ya29.novo", "expires_in": 3599, "scope": DRIVE_FILE_SCOPE},
        )
    )
    r = await client.refresh(REFRESH)
    assert form(route) == {
        "grant_type": ["refresh_token"],
        "refresh_token": [REFRESH],
        "client_id": [CLIENT_ID],
        "client_secret": [SECRET],
    }
    assert (r.access_token, r.refresh_token, r.expires_at) == ("ya29.novo", None, clock.now + 3599)


@respx.mock
async def test_refresh_com_refresh_token_novo(client):
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "ya29.novo",
                "refresh_token": "1//novo",
                "expires_in": 3599,
                "scope": DRIVE_FILE_SCOPE,
            },
        )
    )
    assert (await client.refresh(REFRESH)).refresh_token == "1//novo"


@respx.mock
async def test_refresh_revogado(client):
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(InvalidGrant):
        await client.refresh(REFRESH)


@respx.mock
@pytest.mark.parametrize("status", [200, 400])
async def test_revoke(client, status):
    route = respx.post(REVOKE_URL).mock(return_value=httpx.Response(status))
    await client.revoke(REFRESH)
    assert form(route) == {"token": [REFRESH]}


@respx.mock
async def test_revoke_falha_temporaria(client):
    route = respx.post(REVOKE_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(OAuthTemporaryError):
        await client.revoke(REFRESH)
    assert route.call_count == 2


# ---------- CredentialProvider ----------


class FakeOAuth:
    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.calls = result, exc, []

    async def refresh(self, refresh_token):
        self.calls.append(refresh_token)
        if self.exc:
            raise self.exc
        return self.result


def resultado(clock, refresh_token=None):
    return TokenResult(
        access_token="ya29.novo",
        refresh_token=refresh_token,
        expires_at=clock.now + 3600,
        scopes=(DRIVE_FILE_SCOPE,),
        email=None,
    )


@pytest.fixture
def repo(tmp_path, cipher):
    r = UserRepository(str(tmp_path / "data" / "bot.db"), cipher)
    r.init()
    r.upsert_user(1)
    r.set_sheet(1, "S1")
    return r


async def test_token_valido_nao_chama_google(repo, clock):
    repo.save_tokens(1, REFRESH, access_token=ACCESS, expires_at=clock.now + 3600)
    oauth = FakeOAuth()
    assert await CredentialProvider(repo, oauth, clock=clock).access_token(1) == ACCESS
    assert oauth.calls == []


@pytest.mark.parametrize("access, delta", [(ACCESS, 30), (None, None)])
async def test_renova_quando_vencendo(repo, clock, access, delta):
    expires = None if delta is None else clock.now + delta
    repo.save_tokens(1, REFRESH, access_token=access, expires_at=expires)
    oauth = FakeOAuth(result=resultado(clock))
    assert await CredentialProvider(repo, oauth, clock=clock).access_token(1) == "ya29.novo"
    assert oauth.calls == [REFRESH]
    t = repo.get_tokens(1)
    assert (t.access_token, t.refresh_token, t.expires_at) == (
        "ya29.novo",
        REFRESH,
        clock.now + 3600,
    )


async def test_grava_refresh_token_novo(repo, clock):
    repo.save_tokens(1, REFRESH, access_token=ACCESS, expires_at=clock.now)
    oauth = FakeOAuth(result=resultado(clock, refresh_token="1//novo"))
    await CredentialProvider(repo, oauth, clock=clock).access_token(1)
    assert repo.get_tokens(1).refresh_token == "1//novo"


async def test_revogado_pede_reconexao_e_mantem_planilha(repo, clock):
    repo.save_tokens(1, REFRESH, access_token=ACCESS, expires_at=clock.now)
    oauth = FakeOAuth(exc=InvalidGrant("revogado"))
    with pytest.raises(ReconnectRequired):
        await CredentialProvider(repo, oauth, clock=clock).access_token(1)
    assert repo.get_tokens(1) is None
    assert repo.get_user(1) is not None
    assert repo.get_sheet(1) == "S1"


async def test_sem_tokens_pede_reconexao(repo, clock):
    oauth = FakeOAuth()
    with pytest.raises(ReconnectRequired):
        await CredentialProvider(repo, oauth, clock=clock).access_token(1)
    assert oauth.calls == []


async def test_erro_temporario_nao_apaga_tokens(repo, clock):
    repo.save_tokens(1, REFRESH, access_token=ACCESS, expires_at=clock.now)
    oauth = FakeOAuth(exc=OAuthTemporaryError("503"))
    with pytest.raises(OAuthTemporaryError):
        await CredentialProvider(repo, oauth, clock=clock).access_token(1)
    assert repo.get_tokens(1).refresh_token == REFRESH


def test_delete_tokens(repo):
    repo.save_tokens(1, REFRESH)
    assert repo.delete_tokens(1) is True
    assert repo.delete_tokens(1) is False
    assert repo.get_user(1) is not None and repo.get_sheet(1) == "S1"


# ---------- configuração ----------

VARS = ["GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "OAUTH_REDIRECT_URI"]


def test_config_multiusuario(monkeypatch):
    for nome in [*VARS, "TOKEN_ENCRYPTION_KEYS"]:
        monkeypatch.delenv(nome, raising=False)
    s = Settings(_env_file=None)
    assert s.oauth_config_faltando() == []
    assert s.multiusuario_ativo is False

    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", CLIENT_ID)
    s = Settings(_env_file=None)
    assert s.google_oauth_client_id == CLIENT_ID
    assert s.oauth_config_faltando() == [
        "GOOGLE_OAUTH_CLIENT_SECRET",
        "OAUTH_REDIRECT_URI",
        "TOKEN_ENCRYPTION_KEYS",
    ]
    assert s.multiusuario_ativo is False

    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", SECRET)
    monkeypatch.setenv("OAUTH_REDIRECT_URI", REDIRECT)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEYS", Fernet.generate_key().decode())
    s = Settings(_env_file=None)
    assert s.oauth_config_faltando() == []
    assert s.multiusuario_ativo is True
