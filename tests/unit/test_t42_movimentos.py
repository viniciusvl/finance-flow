"""T42: modelos de entrada/investimento, pendente com tipo, extração e escrita na planilha."""

import asyncio
import json
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet

from app.crypto import TokenCipher
from app.lembrete import LembreteEntradas, texto_lembrete
from app.messages import MSG_NAO_E_ENTRADA, MSG_PERGUNTA_VALOR_INVESTIMENTO
from app.movimentos import Entrada, Investimento, RegistroPendente, tipo_do_registro
from app.payment import Pagamento
from app.payment_extractor import PaymentExtractor
from app.pending_store import PendingStore
from app.sheet_schema import SheetSchema
from app.sheets import SheetsError
from app.template_anual import (
    AreaCheia,
    DataOutroAno,
    TemplateAnualWriter,
    ler_investimentos,
    ler_resumo,
    normalizar_local,
    numero_da_celula,
)
from app.users import UserRepository

TZ = ZoneInfo("America/Sao_Paulo")
SCHEMA = SheetSchema.from_dict(
    {"aba": "Gastos", "colunas": [{"nome": "Data", "campo": "data", "tipo": "data"}]}
)


# --- modelos e pendente --------------------------------------------------------------------------


def test_entrada_e_investimento_serializam_no_padrao_brasileiro():
    entrada = Entrada(valor="5.000,00", descricao="  Salário  ", data=date(2027, 1, 5))
    dados = json.loads(entrada.model_dump_json())
    assert dados == {
        "tipo": "entrada",
        "valor": "5.000,00",
        "descricao": "Salário",
        "data": "2027-01-05",
        "texto_original": "",
    }
    inv = Investimento(
        valor=Decimal("500"), local="Tesouro", data=date(2027, 1, 5), valor_anterior="1.000,00"
    )
    dados = json.loads(inv.model_dump_json())
    assert dados["valor"] == "500,00" and dados["valor_anterior"] == "1.000,00"


@pytest.mark.parametrize("valor", ["0", "-5,00", "1.5", True, 1.5, None])
def test_valor_invalido_e_recusado(valor):
    with pytest.raises(ValueError):
        Entrada(valor=valor, descricao="x", data=date(2027, 1, 1))


def test_local_vazio_e_recusado():
    with pytest.raises(ValueError):
        Investimento(valor="1,00", local="   ", data=date(2027, 1, 1))


def test_pending_store_devolve_o_tipo_certo(tmp_path):
    store = PendingStore(str(tmp_path / "p.db"), model=RegistroPendente)
    store.init()
    entrada = Entrada(valor="5.000,00", descricao="Salário", data=date(2027, 1, 5))
    inv = Investimento(valor="500,00", local="Tesouro", data=date(2027, 1, 5))
    gasto = Pagamento(data=date(2027, 1, 5), valor_compra="35,00", descricao="almoço")
    ids = [store.save(1, 1, registro) for registro in (entrada, inv, gasto)]
    lidos = [store.get(pid).expense for pid in ids]
    assert lidos == [entrada, inv, gasto]
    assert [tipo_do_registro(r) for r in lidos] == ["entrada", "investimento", "gasto"]


def test_pendente_antigo_sem_tipo_continua_sendo_gasto():
    antigo = '{"data": "2026-12-01", "valor_compra": "35,00", "descricao": "almoço"}'
    assert isinstance(RegistroPendente.model_validate_json(antigo), Pagamento)


# --- extração ------------------------------------------------------------------------------------


def extrator(*respostas):
    chamadas = []

    async def create(**kwargs):
        chamadas.append(kwargs["messages"])
        conteudo = json.dumps(respostas[len(chamadas) - 1])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=conteudo))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return PaymentExtractor(api_key="x", schema=SCHEMA, client=client), chamadas


RECEBIDO = datetime(2027, 1, 5, 13, 0, tzinfo=TZ)


async def test_entrada_sem_data_usa_a_data_da_mensagem():
    ext, _ = extrator({"is_entrada": True, "valor": "300,00", "descricao": "Pix do João"})
    r = await ext.extrair_entrada("caiu 300 do João", RECEBIDO)
    assert r.registro == Entrada(
        valor="300,00",
        descricao="Pix do João",
        data=date(2027, 1, 5),
        texto_original=r.registro.texto_original,
    )


async def test_nao_e_entrada_devolve_o_motivo_ou_o_padrao():
    ext, _ = extrator({"is_entrada": False, "motivo": None})
    r = await ext.extrair_entrada("oi", RECEBIDO)
    assert r.registro is None and r.erro == MSG_NAO_E_ENTRADA


async def test_investimento_sem_valor_pergunta():
    ext, chamadas = extrator({"is_investimento": True, "valor": None, "local": "Tesouro"})
    r = await ext.extrair_investimento("investi no tesouro", RECEBIDO, [])
    assert r.pergunta == MSG_PERGUNTA_VALOR_INVESTIMENTO
    assert "(nenhum ainda)" in chamadas[0][0]["content"]


async def test_investimento_sem_local_usa_um_nome_padrao():
    ext, _ = extrator({"is_investimento": True, "valor": "100,00", "local": ""})
    r = await ext.extrair_investimento("guardei 100", RECEBIDO, ["Tesouro"])
    assert r.registro.local == "Investimentos"
    assert r.registro.data == date(2027, 1, 5)


# --- planilha ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bruto", "esperado"),
    [
        (None, 0),
        ("", 0),
        (1000, 1000),
        (1500.5, Decimal("1500.5")),
        ("1.234,56", Decimal("1234.56")),
        (-3.5, Decimal("-3.5")),
    ],
)
def test_numero_da_celula(bruto, esperado):
    assert numero_da_celula(bruto) == Decimal(esperado)


@pytest.mark.parametrize("bruto", ["abc", "1.5", True, [1]])
def test_numero_da_celula_recusa_o_que_nao_entende(bruto):
    with pytest.raises(ValueError):
        numero_da_celula(bruto)


def test_normalizar_local():
    assert normalizar_local("  Ações   da  BOLSA ") == "acoes da bolsa"


class Aba:
    def __init__(self, linhas=None, titulo="Jan"):
        self.title = titulo
        self.linhas = linhas or []
        self.batches = []

    def get(self, intervalo, **kwargs):
        return self.linhas

    def batch_update(self, dados, value_input_option=None):
        self.batches.append(dados)


def test_ler_investimentos_com_linhas_omitidas_e_buracos():
    aba = Aba([["Tesouro", "", 1000], [], ["", "", ""], ["CDB", "", "2.000,00"]])
    area = ler_investimentos(aba)
    assert [(loc.nome, loc.valor, loc.linha) for loc in area.locais] == [
        ("Tesouro", Decimal(1000), 20),
        ("CDB", Decimal("2000.00"), 23),
    ]
    assert area.linha_livre == 21


def test_ler_investimentos_valor_ilegivel_nao_soma():
    with pytest.raises(SheetsError):
        ler_investimentos(Aba([["Tesouro", "", "mil"]]))


def test_ler_resumo_aceita_celulas_vazias_e_saldo_negativo():
    planilha = SimpleNamespace(
        values_batch_get=lambda ranges, params=None: {
            "valueRanges": [{"values": [[100, 250.5, "", -150.5]]}, {}]
        }
    )
    resumo = ler_resumo(planilha, 3, 2027)
    assert (resumo.entradas, resumo.saidas, resumo.investido, resumo.saldo) == (
        Decimal(100),
        Decimal("250.5"),
        Decimal(0),
        Decimal("-150.5"),
    )
    assert resumo.total_investido_ano == 0


def test_ler_resumo_falha_vira_sheets_error():
    def falha(ranges, params=None):
        raise RuntimeError("x")

    with pytest.raises(SheetsError):
        ler_resumo(SimpleNamespace(values_batch_get=falha), 1, 2027)


class Planilha:
    title = "2027 - Controle de gastos"

    def __init__(self, aba):
        self.aba = aba

    def worksheet(self, titulo):
        return self.aba


def test_entrada_de_outro_ano_nao_grava():
    aba = Aba()
    writer = TemplateAnualWriter(Planilha(aba))
    with pytest.raises(DataOutroAno):
        writer.append_entrada(Entrada(valor="1,00", descricao="x", data=date(2028, 1, 2)), "id-1")
    assert aba.batches == []


def test_area_de_entradas_cheia_nao_grava():
    aba = Aba([["2027-01-01", "x", 1]] * 11)
    writer = TemplateAnualWriter(Planilha(aba))
    with pytest.raises(AreaCheia) as exc:
        writer.append_entrada(Entrada(valor="1,00", descricao="x", data=date(2027, 1, 2)), "id")
    assert exc.value.area == "entradas"
    assert aba.batches == []


def test_entrada_repetida_com_o_mesmo_id_grava_uma_vez():
    aba = Aba()
    writer = TemplateAnualWriter(Planilha(aba))
    entrada = Entrada(valor="1,00", descricao="=SOMA(A1)", data=date(2027, 1, 2))
    assert writer.append_entrada(entrada, "id-1") is True
    assert writer.append_entrada(entrada, "id-1") is False
    assert aba.batches == [[{"range": "G5:I5", "values": [["2027-01-02", "'=SOMA(A1)", 1.0]]}]]


# --- usuários e lembrete -------------------------------------------------------------------------


def test_list_conectados_exige_tokens_e_planilha(tmp_path):
    users = UserRepository(str(tmp_path / "u.db"), TokenCipher([Fernet.generate_key().decode()]))
    users.init()
    for t_id in (3, 1, 2):
        users.upsert_user(t_id)
    users.save_tokens(1, "r")
    users.save_tokens(3, "r")
    users.set_sheet(3, "s3")
    users.set_sheet(2, "s2")
    users.set_sheet(1, "s1")
    assert users.list_conectados() == [1, 3]


def test_texto_do_lembrete_usa_o_mes_em_minusculas():
    assert texto_lembrete(3).startswith("📥 Começou março!")


async def test_laco_do_lembrete_continua_depois_de_uma_falha():
    rodadas = []

    class Users:
        def list_conectados(self):
            rodadas.append(1)
            if len(rodadas) == 1:
                raise RuntimeError("banco ocupado")
            return []

    esperas = []

    async def sleep(segundos):
        esperas.append(segundos)
        if len(esperas) > 2:
            raise asyncio.CancelledError

    lembrete = LembreteEntradas(
        None,
        Users(),
        idempotency=None,
        clock=lambda: datetime(2027, 1, 1, 9, 0, tzinfo=TZ),
        intervalo=7,
        sleep=sleep,
    )
    with pytest.raises(asyncio.CancelledError):
        await lembrete.rodar()
    assert esperas == [7, 7, 7] and len(rodadas) == 2


async def test_lifespan_so_agenda_o_lembrete_no_modo_multiusuario():
    from app.main import _iniciar_lembrete

    settings = SimpleNamespace(timezone="America/Sao_Paulo", allowed_user_ids=[1])
    handler = SimpleNamespace(telegram=object())
    assert _iniciar_lembrete(settings, None, handler) is None
    partes = SimpleNamespace(idempotency=None, users=object())
    assert _iniciar_lembrete(settings, partes, handler) is None

    partes = SimpleNamespace(idempotency=object(), users=object())
    tarefa = _iniciar_lembrete(settings, partes, handler)
    assert tarefa is not None and tarefa.get_name() == "lembrete-dia-1"
    tarefa.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarefa
