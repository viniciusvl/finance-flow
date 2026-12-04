import asyncio
import json

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app.crypto import TokenCipher
from app.domain import Category, Currency
from app.google_credentials import ReconnectRequired
from app.payment import MetodoPagamento
from app.sheet_creator import (
    ENUM_VALORES,
    SHEETS_API,
    TITULO_PADRAO,
    SheetCreator,
    build_create_body,
    build_format_requests,
    sheet_url,
)
from app.sheet_schema import SheetSchema
from app.sheets import SheetsError
from app.users import UserRepository

pytestmark = pytest.mark.task("T24")

SCHEMA = SheetSchema.load("config/planilha.yaml")
TOKEN = "ya29.token-secreto"
CRIADA = {"spreadsheetId": "NEW1", "sheets": [{"properties": {"sheetId": 77, "title": "Gastos"}}]}
BATCH = f"{SHEETS_API}/NEW1:batchUpdate"


def coluna(nome):
    return [c.nome for c in SCHEMA.colunas].index(nome)


def pedido(requests, tipo, nome):
    i = coluna(nome)
    achados = [r[tipo] for r in requests if tipo in r and r[tipo]["range"]["startColumnIndex"] == i]
    assert len(achados) == 1, f"{tipo} para {nome}: {len(achados)}"
    return achados[0]


# ---------- funções puras ----------


def test_enum_valores():
    assert ENUM_VALORES == {
        "categoria": [c.value for c in Category],
        "metodo_pagamento": [m.value for m in MetodoPagamento],
        "moeda": [c.value for c in Currency],
    }


def test_sheet_url():
    assert sheet_url("abc") == "https://docs.google.com/spreadsheets/d/abc/edit"


def test_build_create_body():
    body = build_create_body(SCHEMA, TITULO_PADRAO, "America/Sao_Paulo")
    assert body["properties"] == {
        "title": "Controle de gastos",
        "locale": "pt_BR",
        "timeZone": "America/Sao_Paulo",
    }
    (aba,) = body["sheets"]
    assert aba["properties"]["title"] == SCHEMA.aba
    assert aba["properties"]["gridProperties"] == {
        "frozenRowCount": 1,
        "columnCount": len(SCHEMA.colunas),
    }
    (dados,) = aba["data"]
    assert (dados["startRow"], dados["startColumn"]) == (0, 0)
    celulas = dados["rowData"][0]["values"]
    assert [c["userEnteredValue"]["stringValue"] for c in celulas] == SCHEMA.header()
    assert all(c["userEnteredFormat"]["textFormat"]["bold"] is True for c in celulas)


def test_build_format_requests_listas_suspensas():
    reqs = build_format_requests(SCHEMA, 77)
    for nome, campo in [
        ("Categoria", "categoria"),
        ("Forma de pagamento", "metodo_pagamento"),
        ("Moeda", "moeda"),
    ]:
        v = pedido(reqs, "setDataValidation", nome)
        assert v["range"] == {
            "sheetId": 77,
            "startRowIndex": 1,
            "startColumnIndex": coluna(nome),
            "endColumnIndex": coluna(nome) + 1,
        }
        assert v["rule"]["condition"] == {
            "type": "ONE_OF_LIST",
            "values": [{"userEnteredValue": x} for x in ENUM_VALORES[campo]],
        }
        assert v["rule"]["showCustomUi"] is True
        assert v["rule"]["strict"] is False


@pytest.mark.parametrize(
    ("nome", "formato"),
    [
        ("Data", {"type": "DATE", "pattern": "dd/mm/yyyy"}),
        ("Valor", {"type": "NUMBER", "pattern": "#,##0.00"}),
        ("Valor da parcela", {"type": "NUMBER", "pattern": "#,##0.00"}),
        ("Parcelas", {"type": "NUMBER", "pattern": "0"}),
    ],
)
def test_build_format_requests_formatos(nome, formato):
    r = pedido(build_format_requests(SCHEMA, 77), "repeatCell", nome)
    assert r["range"]["sheetId"] == 77 and r["range"]["startRowIndex"] == 1
    assert r["cell"]["userEnteredFormat"]["numberFormat"] == formato
    assert r["fields"] == "userEnteredFormat.numberFormat"


def test_colunas_de_texto_sem_pedido():
    reqs = build_format_requests(SCHEMA, 77)
    usadas = {
        r[t]["range"]["startColumnIndex"]
        for r in reqs
        for t in ("setDataValidation", "repeatCell")
        if t in r
    }
    assert coluna("Descrição") not in usadas and coluna("ID") not in usadas
    assert len(reqs) == 7


# ---------- SheetCreator ----------


class FakeCredentials:
    def __init__(self, exc=None):
        self.exc, self.calls = exc, []

    async def access_token(self, t_id):
        self.calls.append(t_id)
        if self.exc:
            raise self.exc
        return TOKEN


async def no_sleep(_s):
    return None


@pytest.fixture
def repo(tmp_path):
    r = UserRepository(str(tmp_path / "bot.db"), TokenCipher([Fernet.generate_key().decode()]))
    r.init()
    r.upsert_user(1)
    return r


def criador(repo, creds=None):
    return SheetCreator(
        creds or FakeCredentials(),
        repo,
        SCHEMA,
        "America/Sao_Paulo",
        http=httpx.AsyncClient(),
        sleep=no_sleep,
    )


@respx.mock
async def test_cria_e_formata(repo):
    create = respx.post(SHEETS_API).mock(return_value=httpx.Response(200, json=CRIADA))
    batch = respx.post(BATCH).mock(return_value=httpx.Response(200, json={}))
    assert await criador(repo).ensure_sheet(1) == ("NEW1", True)
    assert repo.get_sheet(1) == "NEW1"
    req = create.calls.last.request
    assert req.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(req.content) == build_create_body(SCHEMA, TITULO_PADRAO, "America/Sao_Paulo")
    breq = batch.calls.last.request
    assert breq.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(breq.content) == {"requests": build_format_requests(SCHEMA, 77)}


@respx.mock
async def test_ja_tem_planilha_nao_chama_nada(repo):
    repo.set_sheet(1, "S1")
    create = respx.post(SHEETS_API).mock(return_value=httpx.Response(200, json=CRIADA))
    creds = FakeCredentials()
    assert await criador(repo, creds).ensure_sheet(1) == ("S1", False)
    assert create.call_count == 0 and creds.calls == []


@respx.mock
async def test_chamadas_simultaneas_criam_uma_so(repo):
    create = respx.post(SHEETS_API).mock(return_value=httpx.Response(200, json=CRIADA))
    respx.post(BATCH).mock(return_value=httpx.Response(200, json={}))
    c = criador(repo)
    resultados = await asyncio.gather(*(c.ensure_sheet(1) for _ in range(3)))
    assert create.call_count == 1
    assert {r[0] for r in resultados} == {"NEW1"}
    assert sorted(r[1] for r in resultados) == [False, False, True]


@respx.mock
async def test_401_pede_reconexao(repo):
    respx.post(SHEETS_API).mock(return_value=httpx.Response(401))
    with pytest.raises(ReconnectRequired):
        await criador(repo).ensure_sheet(1)
    assert repo.get_sheet(1) is None


async def test_sem_credenciais_pede_reconexao(repo):
    with pytest.raises(ReconnectRequired):
        await criador(repo, FakeCredentials(exc=ReconnectRequired())).ensure_sheet(1)


@respx.mock
async def test_falha_temporaria_e_nova_tentativa(repo):
    create = respx.post(SHEETS_API).mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=CRIADA)]
    )
    respx.post(BATCH).mock(return_value=httpx.Response(200, json={}))
    assert await criador(repo).ensure_sheet(1) == ("NEW1", True)
    assert create.call_count == 2


@respx.mock
@pytest.mark.parametrize("resposta", [httpx.Response(503), httpx.ConnectError("sem rede")])
async def test_falha_persistente(repo, resposta):
    kw = (
        {"side_effect": resposta} if isinstance(resposta, Exception) else {"return_value": resposta}
    )
    create = respx.post(SHEETS_API).mock(**kw)
    with pytest.raises(SheetsError) as exc:
        await criador(repo).ensure_sheet(1)
    assert create.call_count == 2
    assert TOKEN not in str(exc.value)
    assert repo.get_sheet(1) is None


@respx.mock
async def test_outro_erro(repo):
    respx.post(SHEETS_API).mock(return_value=httpx.Response(400, json={"error": {}}))
    with pytest.raises(SheetsError):
        await criador(repo).ensure_sheet(1)


@respx.mock
async def test_formatacao_falha_mas_planilha_fica_salva(repo):
    respx.post(SHEETS_API).mock(return_value=httpx.Response(200, json=CRIADA))
    respx.post(BATCH).mock(return_value=httpx.Response(500))
    with pytest.raises(SheetsError):
        await criador(repo).ensure_sheet(1)
    assert repo.get_sheet(1) == "NEW1"
