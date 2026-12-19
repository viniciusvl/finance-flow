"""Aceite da T40: comando /conectar_google e link de login único.

Spec: specs/tasks/T40-conectar-google-e-link-unico.md
"""

import re
from pathlib import Path

import pytest

from app import messages as M
from app.onboarding import COMANDOS_MULTIUSUARIO, comandos_do_bot
from tests.acceptance.test_t23_rotas_login import VERIFIER, Ctx
from tests.acceptance.test_t35_onboarding_comandos import USER, FakeUsers, make_bot, text_update

pytestmark = pytest.mark.task("T40")

# `/google` ou `/conectar` usados como comando (o `/conectar_google` é o certo).
COMANDO_ANTIGO = re.compile(r"/google\b|/conectar(?!_google)\b")


@pytest.fixture
def ctx(tmp_path):
    return Ctx(tmp_path)


# ---------- comando ----------


@pytest.mark.parametrize(
    "cmd",
    [
        "/conectar_google",
        "/conectar-google",
        "/Conectar_Google",
        "/conectar_google@FinanceFlowBot",
        "/google",
        "/conectar",
    ],
)
async def test_conectar_google_e_apelidos_mandam_o_link(cmd):
    bot, deps = make_bot(users=FakeUsers(tokens=None))
    await bot.handle_update(text_update(cmd))

    assert deps["connect"].calls == [("link", USER)]
    assert deps["telegram"].sent[-1]["text"] == M.MSG_CONECTAR.format(url="https://g.example/link")


def test_menu_tem_conectar_google_no_lugar_de_google():
    nomes = [c.command for c in COMANDOS_MULTIUSUARIO]
    assert "conectar_google" in nomes
    assert "google" not in nomes
    assert nomes.index("conectar_google") == 1  # mesma posição do antigo `google`
    menu = {c["command"]: c["description"] for c in comandos_do_bot(multiusuario=True)}
    assert menu["conectar_google"] == "Conectar a sua conta Google"


# ---------- textos ----------


def test_textos_do_bot_citam_conectar_google():
    textos = {nome: v for nome, v in vars(M).items() if nome.isupper() and isinstance(v, str)}
    antigos = {nome for nome, texto in textos.items() if COMANDO_ANTIGO.search(texto)}
    assert antigos == set()
    for nome in ("MSG_HELP", "MSG_ONBOARDING", "MSG_RECONECTAR", "MSG_PRECISA_CONECTAR"):
        assert "/conectar_google" in textos[nome], nome


def test_mensagem_do_link_avisa_validade_e_link_unico():
    texto = M.MSG_CONECTAR.lower()
    assert "10 minutos" in texto
    assert "mais recente" in texto


def test_paginas_de_login_nao_citam_comando_antigo():
    fonte = Path("app/web_login.py").read_text(encoding="utf-8")
    assert "<code>/conectar</code>" not in fonte
    assert "<code>/google</code>" not in fonte
    assert "<code>/conectar_google</code>" in fonte


@pytest.mark.parametrize("params", [{"t": "invalido"}, {}])
def test_pagina_link_expirado_explica_e_cita_o_comando(ctx, params):
    r = ctx.http.get("/conectar", params=params)
    assert r.status_code == 400
    assert "Link expirado" in r.text
    assert "substituído" in r.text
    assert "/conectar_google" in r.text
    assert not COMANDO_ANTIGO.search(r.text)


def test_pagina_conexao_cancelada_cita_o_comando(ctx):
    state = ctx.states.create(5, VERIFIER)
    r = ctx.http.get("/oauth/callback", params={"state": state, "error": "access_denied"})
    assert "/conectar_google" in r.text
    assert not COMANDO_ANTIGO.search(r.text)


# ---------- link único ----------


def test_link_novo_substitui_o_anterior(ctx):
    antigo = ctx.states.create(5, "verifier-antigo")
    novo = ctx.states.create(5, "verifier-novo")

    assert ctx.states.peek(antigo) is None
    assert ctx.states.consume(antigo) is None
    info = ctx.states.peek(novo)
    assert info is not None and info.code_verifier == "verifier-novo"


def test_link_novo_nao_afeta_outra_pessoa(ctx):
    de_outra = ctx.states.create(6, VERIFIER)
    ctx.states.create(5, "a")
    ctx.states.create(5, "b")

    assert ctx.states.peek(de_outra) is not None


def test_link_antigo_mostra_pagina_de_link_expirado(ctx):
    antigo = ctx.states.create(5, VERIFIER)
    novo = ctx.states.create(5, VERIFIER)

    r = ctx.http.get("/conectar", params={"t": antigo})
    assert r.status_code == 400 and "substituído" in r.text
    assert ctx.http.get("/conectar", params={"t": novo}).status_code == 302


def test_callback_com_link_antigo_nao_conecta(ctx):
    antigo = ctx.states.create(5, VERIFIER)
    ctx.states.create(5, VERIFIER)

    r = ctx.http.get("/oauth/callback", params={"state": antigo, "code": "codigo"})
    assert r.status_code == 400
    assert ctx.users.get_tokens(5) is None
