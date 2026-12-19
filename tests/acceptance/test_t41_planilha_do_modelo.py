"""Aceite da T41: planilha criada a partir do modelo do dono e feedback sempre.

Spec: specs/tasks/T41-planilha-do-modelo-e-feedback.md
"""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app import messages as M
from app.crypto import TokenCipher
from app.sheet_creator import DRIVE_UPLOAD, SHEETS_API, SheetCreator
from app.sheet_schema import SheetSchema
from app.sheet_template import (
    AREAS_DE_PREENCHIMENTO,
    EXPORT_URL,
    XLSX_MIME,
    TemplateSource,
    intervalos_para_limpar,
    titulo_planilha,
)
from app.sheets import SheetsError
from app.users import UserRepository
from tests.acceptance.test_t25_planilha_por_usuario import FakeCredentials
from tests.acceptance.test_t35_onboarding_comandos import (
    USER,
    FakeCreator,
    FakeUsers,
    make_bot,
    text_update,
)

pytestmark = pytest.mark.task("T41")

SCHEMA = SheetSchema.load("config/planilha.yaml")
MODELO_ID = "modelo-123"
XLSX = b"PK\x03\x04conteudo-do-modelo"
AGORA = datetime(2026, 12, 19, 10, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))


# ---------- nome e áreas de preenchimento ----------


def test_nome_segue_o_padrao_ano_controle_de_gastos():
    assert titulo_planilha(2026) == "2026 - Controle de gastos"
    assert titulo_planilha(2027) == "2027 - Controle de gastos"


def test_limpa_as_areas_de_preenchimento_dos_doze_meses():
    intervalos = intervalos_para_limpar()
    assert len(intervalos) == 12 * len(AREAS_DE_PREENCHIMENTO)
    for area in ("G5:I15", "G20:I25", "K6:Q24", "K31:Q105"):
        assert f"'Jan'!{area}" in intervalos and f"'Dez'!{area}" in intervalos
    # O cabeçalho das tabelas (linhas 5 e 30) e as fórmulas das faturas (H30:H35) ficam.
    assert not any(i.endswith(("K5:Q5", "K30:Q30", "H30:H35")) for i in intervalos)


# ---------- criação a partir do modelo ----------


@pytest.fixture
def repo(tmp_path):
    r = UserRepository(str(tmp_path / "bot.db"), TokenCipher([Fernet.generate_key().decode()]))
    r.init()
    r.upsert_user(1)
    return r


async def no_sleep(_s):
    return None


def creator(repo, http):
    return SheetCreator(
        FakeCredentials(),
        repo,
        SCHEMA,
        "America/Sao_Paulo",
        http=http,
        sleep=no_sleep,
        template=TemplateSource(MODELO_ID, http=http),
        now=lambda: AGORA,
    )


@respx.mock
async def test_cria_copia_do_modelo_no_drive_e_limpa_as_entradas(repo):
    export = respx.get(EXPORT_URL.format(template_id=MODELO_ID)).mock(
        return_value=httpx.Response(200, content=XLSX, headers={"content-type": XLSX_MIME})
    )
    upload = respx.post(DRIVE_UPLOAD).mock(return_value=httpx.Response(200, json={"id": "NOVA"}))
    limpar = respx.post(f"{SHEETS_API}/NOVA/values:batchClear").mock(
        return_value=httpx.Response(200, json={})
    )
    async with httpx.AsyncClient() as http:
        sheet_id, criada = await creator(repo, http).ensure_sheet(1)

    assert (sheet_id, criada) == ("NOVA", True)
    assert repo.get_sheet(1) == "NOVA"
    assert export.call_count == 1 and upload.call_count == 1

    pedido = upload.calls[0].request
    assert pedido.headers["content-type"].startswith("multipart/related; boundary=")
    corpo = pedido.content
    assert XLSX in corpo
    assert b'"name": "2026 - Controle de gastos"' in corpo
    assert b'"mimeType": "application/vnd.google-apps.spreadsheet"' in corpo

    assert json.loads(limpar.calls[0].request.content) == {"ranges": intervalos_para_limpar()}


@respx.mock
async def test_modelo_indisponivel_nao_cria_nada(repo):
    respx.get(EXPORT_URL.format(template_id=MODELO_ID)).mock(
        return_value=httpx.Response(401, text="login", headers={"content-type": "text/html"})
    )
    upload = respx.post(DRIVE_UPLOAD)
    async with httpx.AsyncClient() as http:
        with pytest.raises(SheetsError):
            await creator(repo, http).ensure_sheet(1)
    assert upload.call_count == 0
    assert repo.get_sheet(1) is None


@respx.mock
async def test_modelo_fica_em_cache():
    rota = respx.get(EXPORT_URL.format(template_id=MODELO_ID)).mock(
        return_value=httpx.Response(200, content=XLSX, headers={"content-type": XLSX_MIME})
    )
    async with httpx.AsyncClient() as http:
        fonte = TemplateSource(MODELO_ID, http=http)
        assert await fonte.xlsx() == XLSX
        assert await fonte.xlsx() == XLSX
    assert rota.call_count == 1


# ---------- feedback sempre ----------


async def test_criar_planilha_avisa_que_esta_criando_e_o_resultado():
    bot, deps = make_bot(users=FakeUsers(tokens="refresh", sheet_id=None))
    await bot.handle_update(text_update("/criar_planilha"))

    textos = [m["text"] for m in deps["telegram"].sent]
    assert textos[0] == M.MSG_CRIANDO_PLANILHA
    assert textos[-1] == M.MSG_PLANILHA_CRIADA.format(
        url="https://docs.google.com/spreadsheets/d/sheet-novo/edit"
    )


async def test_criar_planilha_com_erro_inesperado_avisa_a_pessoa():
    bot, deps = make_bot(
        users=FakeUsers(tokens="refresh", sheet_id=None),
        creator=FakeCreator(exc=RuntimeError("banco somente leitura")),
    )
    await bot.handle_update(text_update("/criar_planilha"))

    assert deps["telegram"].sent[-1]["text"] == M.MSG_CRIAR_PLANILHA_FALHA


async def test_qualquer_erro_inesperado_vira_mensagem():
    bot, deps = make_bot()

    async def explode(*_a, **_kw):
        raise RuntimeError("falha qualquer")

    bot._processar_mensagem = explode
    await bot.handle_update(text_update("gastei 10 no café"))

    assert deps["telegram"].sent == [
        {"chat_id": USER, "text": M.MSG_ERRO_INESPERADO, "reply_markup": None}
    ]
