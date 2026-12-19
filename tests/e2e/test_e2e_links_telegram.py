"""E2E: conversa de verdade com o bot, clicando nos links e botões que ele manda.

Sobe o app real (`create_app`, banco SQLite, rotas de login, webhook) e conversa com ele como o
Telegram faz: cada mensagem da pessoa é um update JSON no webhook, com o header secreto. As
respostas do bot são as chamadas à Bot API, capturadas com respx, e as APIs do Google também
são simuladas com respx.

"Clicar" num link: ele precisa ser absoluto e começar no `PUBLIC_BASE_URL`, como um celular o
abriria. O nginx tira o prefixo `/finance-flow` antes de passar para o app, e o teste faz o
mesmo antes de abrir a URL no app.
"""

from __future__ import annotations

import itertools
import json
import re
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import SECRET_HEADER, WEBHOOK_PATH, create_app

ORIGEM = "https://bot.exemplo.com"
BASE = f"{ORIGEM}/finance-flow"
SEGREDO = "segredo-webhook"
PESSOA = 4242
MODELO = "MODELO123"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Caminho solto no texto (ex.: "/finance-flow/planilha/escolher?s=x"): no Telegram isso não
# vira link. Comandos como "/usar_planilha" não casam, porque não têm uma segunda "/".
CAMINHO_SOLTO = re.compile(r"(?<![\w:/.])/[\w-]+/[^\s<\"]*")


class Conversa:
    """Uma pessoa conversando com o bot pelo Telegram."""

    def __init__(self, client: TestClient, telegram: list[dict]) -> None:
        self.client = client
        self.telegram = telegram
        self._ids = itertools.count(1)

    def envia(self, texto: str) -> list[dict]:
        """Manda uma mensagem como o Telegram mandaria e devolve as respostas do bot."""
        antes = len(self.telegram)
        n = next(self._ids)
        update = {
            "update_id": 1000 + n,
            "message": {
                "message_id": n,
                "date": 1_766_000_000,
                "from": {"id": PESSOA, "is_bot": False, "first_name": "Ana"},
                "chat": {"id": PESSOA, "type": "private", "first_name": "Ana"},
                "text": texto,
                **(
                    {"entities": [{"type": "bot_command", "offset": 0, "length": len(texto)}]}
                    if texto.startswith("/")
                    else {}
                ),
            },
        }
        resp = self.client.post(WEBHOOK_PATH, json=update, headers={SECRET_HEADER: SEGREDO})
        assert resp.status_code == 200
        return self.telegram[antes:]

    def abre(self, url: str) -> httpx.Response:
        """Abre um link como o navegador do celular abriria (sem seguir redirects)."""
        assert url.startswith(BASE + "/"), f"link não abre fora do app: {url!r}"
        caminho = url[len(BASE) :]  # o nginx tira o prefixo /finance-flow
        return self.client.get(caminho, follow_redirects=False)

    def segue(self, resposta: httpx.Response) -> str:
        """URL absoluta para onde um redirect leva, resolvida como o navegador faz."""
        assert resposta.status_code in (302, 303, 307), resposta.text
        return urljoin(BASE + "/", resposta.headers["location"])


def botao(msg: dict) -> tuple[str, str]:
    """(rótulo, url) do único botão de link da mensagem."""
    teclado = msg.get("reply_markup") or {}
    botoes = [b for linha in teclado.get("inline_keyboard", []) for b in linha if "url" in b]
    assert len(botoes) == 1, f"esperava 1 botão de link em {msg!r}"
    return botoes[0]["text"], botoes[0]["url"]


def sem_caminho_solto(msgs: list[dict]) -> None:
    for msg in msgs:
        soltos = CAMINHO_SOLTO.findall(msg["text"])
        assert not soltos, f"link sem domínio no texto: {soltos} em {msg['text']!r}"


@pytest.fixture
def conversa(tmp_path):
    settings = Settings(
        _env_file=None,
        telegram_bot_token="123:abc",
        telegram_webhook_secret=SEGREDO,
        public_base_url=BASE + "/",
        db_path=str(tmp_path / "bot.db"),
        google_oauth_client_id="cliente.apps.googleusercontent.com",
        google_oauth_client_secret="segredo-google",
        oauth_redirect_uri=f"{BASE}/oauth/callback",
        token_encryption_keys=Fernet.generate_key().decode(),
        google_api_key="chave-picker",
        google_project_number="371695125630",
        sheet_template_id=MODELO,
        allowed_user_ids=[PESSOA],
        chat_enabled=False,
        # Chaves falsas: os comandos deste teste não chamam LLM nem transcrição.
        deepseek_api_key="falsa",
        whisper_api_key="falsa",
        typesafe_api_key="falsa",
    )
    enviadas: list[dict] = []

    def bot_api(request: httpx.Request) -> httpx.Response:
        metodo = request.url.path.rsplit("/", 1)[-1]
        corpo = json.loads(request.content or b"{}")
        if metodo == "sendMessage":
            enviadas.append(corpo)
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": len(enviadas), "chat": {}}}
            )
        return httpx.Response(200, json={"ok": True, "result": True})

    with respx.mock(assert_all_called=False) as google:
        google.route(host="api.telegram.org").mock(side_effect=bot_api)
        google.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "at-1",
                    "refresh_token": "rt-1",
                    "expires_in": 3600,
                    "scope": "openid https://www.googleapis.com/auth/drive.file",
                },
            )
        )
        google.get(f"https://docs.google.com/spreadsheets/d/{MODELO}/export").mock(
            return_value=httpx.Response(200, content=b"PK-xlsx", headers={"content-type": XLSX})
        )
        google.post(url__startswith="https://www.googleapis.com/upload/drive/v3/files").mock(
            return_value=httpx.Response(200, json={"id": "NOVA"})
        )
        google.post("https://sheets.googleapis.com/v4/spreadsheets/NOVA/values:batchClear").mock(
            return_value=httpx.Response(200, json={})
        )
        with TestClient(create_app(settings)) as client:
            yield Conversa(client, enviadas)


def test_conectar_criar_e_escolher_planilha_clicando_nos_links(conversa):
    # 1) Pede para conectar: vem um botão que abre o login do Google.
    [msg] = conversa.envia("/conectar_google")
    rotulo, url = botao(msg)
    assert "Conectar" in rotulo
    assert url in msg["text"]  # o link segue no texto, para quem não vê o botão
    sem_caminho_solto([msg])

    google = conversa.segue(conversa.abre(url))
    assert google.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    state = parse_qs(urlsplit(google).query)["state"][0]

    # 2) O Google devolve a pessoa ao app, que leva à tela de criar a planilha.
    volta = conversa.segue(conversa.abre(f"{BASE}/oauth/callback?state={state}&code=ok"))
    tela = conversa.abre(volta)
    assert tela.status_code == 200
    acao = re.search(r'action="([^"]+)"', tela.text).group(1)
    token = re.search(r'name="s" value="([^"]+)"', tela.text).group(1)
    assert acao == "/finance-flow/planilha/criar"

    # 3) Clica em "Criar planilha": o bot avisa que está criando e depois manda o botão.
    antes = len(conversa.telegram)
    criada = conversa.client.post(acao.removeprefix("/finance-flow"), data={"s": token})
    assert criada.status_code == 200
    avisos = conversa.telegram[antes:]
    assert "Criando" in avisos[0]["text"]
    rotulo, url = botao(avisos[-1])
    assert url == "https://docs.google.com/spreadsheets/d/NOVA/edit"
    sem_caminho_solto(avisos)

    # 4) /planilha: botão para abrir a planilha.
    [msg] = conversa.envia("/planilha")
    assert botao(msg)[1] == "https://docs.google.com/spreadsheets/d/NOVA/edit"

    # 5) /usar_planilha e /trocar_planilha: botão que abre o seletor do Google Drive.
    for comando in ("/usar_planilha", "/trocar_planilha"):
        [msg] = conversa.envia(comando)
        sem_caminho_solto([msg])
        rotulo, url = botao(msg)
        assert url.startswith(f"{BASE}/planilha/escolher?s="), url
        assert url in msg["text"]
        tela = conversa.abre(url)
        assert tela.status_code == 200, tela.text
        assert "chave-picker" in tela.text  # a tela do Picker carregou configurada


def test_nenhuma_resposta_tem_caminho_sem_dominio(conversa):
    """Varre os comandos do menu: nenhuma resposta pode ter um link sem domínio."""
    respostas = []
    for comando in (
        "/start",
        "/ajuda",
        "/conectar_google",
        "/planilha",
        "/usar_planilha",
        "/trocar_planilha",
        "/criar_planilha",
        "/desconectar",
    ):
        respostas += conversa.envia(comando)
    assert respostas
    sem_caminho_solto(respostas)
    for msg in respostas:
        for linha in (msg.get("reply_markup") or {}).get("inline_keyboard", []):
            for b in linha:
                if "url" in b:
                    assert b["url"].startswith(("https://", BASE)), b
