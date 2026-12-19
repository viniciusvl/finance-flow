"""Valores só no padrão brasileiro, validados pelo Babel (sem IA)."""

import json
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.messages import MSG_VALOR_NAO_INSERIDO
from app.numeros_br import escrever_valor_br, ler_valor_br, valor_do_modelo
from app.payment import Pagamento
from app.payment_extractor import PaymentExtractor
from app.prompts import CORRECTION_SYSTEM_PROMPT, PAYMENT_EXTRACTION_SYSTEM_PROMPT
from app.sheet_schema import SheetSchema


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("1.500", Decimal("1500")),
        ("1.500,00", Decimal("1500.00")),
        ("32,90", Decimal("32.90")),
        ("32", Decimal("32")),
        ("12.000.000,99", Decimal("12000000.99")),
        ("R$ 1.500,00", Decimal("1500.00")),
        ("R$\xa01.234,56", Decimal("1234.56")),
        (" 0,5 ", Decimal("0.5")),
    ],
)
def test_le_padrao_brasileiro(texto, esperado):
    assert ler_valor_br(texto) == esperado


@pytest.mark.parametrize("texto", ["1.5", "1.50", "1,500.00", "12.34", "abc", "", "R$", "1 500"])
def test_recusa_o_que_nao_e_padrao_brasileiro(texto):
    with pytest.raises(ValueError):
        ler_valor_br(texto)


def test_escreve_padrao_brasileiro():
    assert escrever_valor_br(Decimal("1500.5")) == "1.500,50"
    assert escrever_valor_br(Decimal("0.5")) == "0,50"
    assert escrever_valor_br(Decimal("1234567.891")) == "1.234.567,89"


@pytest.mark.parametrize("valor", [1500, 1.5, "1.5", "1,500.00", True])
def test_valor_do_modelo_recusa_numero_solto_ou_outro_padrao(valor):
    with pytest.raises(ValueError):
        valor_do_modelo(valor)


def test_valor_do_modelo_aceita_texto_br_e_vazio():
    assert valor_do_modelo("3.000,00") == Decimal("3000.00")
    assert valor_do_modelo(None) is None
    assert valor_do_modelo("") is None


def test_prompts_pedem_o_padrao_brasileiro():
    for prompt in (PAYMENT_EXTRACTION_SYSTEM_PROMPT, CORRECTION_SYSTEM_PROMPT):
        assert "padrão brasileiro" in prompt
        assert "number" not in prompt.split('"valor_compra"')[1].split("\n")[0]
    assert '"valor_compra": "3.000,00"' in PAYMENT_EXTRACTION_SYSTEM_PROMPT


def test_json_do_pagamento_vai_no_padrao_brasileiro_e_volta_igual():
    p = Pagamento(
        metodo_pagamento="pix",
        data="2026-10-08",
        valor_compra="1.500,00",
        moeda="BRL",
        categoria="moradia",
        descricao="aluguel",
    )
    dados = json.loads(p.model_dump_json())
    assert dados["valor_compra"] == "1.500,00"
    assert Pagamento.model_validate_json(p.model_dump_json()).valor_compra == Decimal("1500.00")


def _extrator(valor):
    conteudo = json.dumps(
        {
            "is_pagamento": True,
            "valor_compra": valor,
            "moeda": "BRL",
            "metodo_pagamento": "pix",
            "quant_parcelas": None,
            "categoria": "moradia",
            "descricao": "aluguel",
            "data": None,
            "hora": None,
            "motivo": None,
        }
    )

    async def create(**_kwargs):
        msg = SimpleNamespace(content=conteudo)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    schema = SheetSchema.from_dict(
        {"aba": "G", "colunas": [{"nome": "Valor", "campo": "valor_compra", "tipo": "moeda"}]}
    )
    return PaymentExtractor(api_key="k", schema=schema, client=client)


RECEBIDO = datetime(2026, 10, 8, 22, 30, tzinfo=ZoneInfo("UTC"))


async def test_ia_no_padrao_brasileiro_grava_1500():
    r = await _extrator("1.500").extract("aluguel 1.500 no pix", RECEBIDO)
    assert r.pagamento.valor_compra == Decimal("1500.00")


def _extrator_em_sequencia(*valores):
    """Extrator cuja IA responde um valor diferente a cada chamada; guarda as mensagens."""
    chamadas = []

    async def create(**kwargs):
        chamadas.append(kwargs["messages"])
        valor = valores[min(len(chamadas), len(valores)) - 1]
        conteudo = json.dumps(
            {
                "is_pagamento": True,
                "valor_compra": valor,
                "moeda": "BRL",
                "metodo_pagamento": "pix",
                "categoria": "moradia",
                "descricao": "aluguel",
            }
        )
        msg = SimpleNamespace(content=conteudo)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    extrator = _extrator("1,00")
    extrator.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    return extrator, chamadas


@pytest.mark.parametrize("errado", ["1.5", 1500, 1.5, "1,500.00"])
async def test_valor_fora_do_padrao_volta_para_a_ia_e_a_segunda_resposta_vale(errado):
    extrator, chamadas = _extrator_em_sequencia(errado, "1.500,00")
    r = await extrator.extract("aluguel 1.500 no pix", RECEBIDO)
    assert r.pagamento.valor_compra == Decimal("1500.00")
    assert len(chamadas) == 2
    # A segunda chamada leva a resposta errada da IA e o pedido de correção.
    assert chamadas[1][-2]["role"] == "assistant"
    assert "fora do padrão brasileiro" in chamadas[1][-1]["content"]
    assert json.dumps(errado) in chamadas[1][-1]["content"]


@pytest.mark.parametrize("errado", ["1.5", 1500, "1,500.00"])
async def test_valor_errado_duas_vezes_nao_grava_e_avisa(errado):
    extrator, chamadas = _extrator_em_sequencia(errado, errado, "1.500,00")
    r = await extrator.extract("aluguel 1.500 no pix", RECEBIDO)
    assert r.pagamento is None
    assert r.erro == MSG_VALOR_NAO_INSERIDO
    assert len(chamadas) == 2  # só uma segunda chance


async def test_correcao_tambem_tem_segunda_chance():
    extrator, chamadas = _extrator_em_sequencia("2.5", "2.500,00")
    atual = Pagamento(
        metodo_pagamento="pix",
        data="2026-10-08",
        valor_compra="1.500,00",
        moeda="BRL",
        categoria="moradia",
        descricao="aluguel",
    )
    r = await extrator.corrigir("na verdade foi 2.500", atual, RECEBIDO)
    assert r.pagamento.valor_compra == Decimal("2500.00")
    assert len(chamadas) == 2


async def test_valor_certo_de_primeira_chama_a_ia_uma_vez():
    extrator, chamadas = _extrator_em_sequencia("32,90")
    r = await extrator.extract("uber 32,90 no pix", RECEBIDO)
    assert r.pagamento.valor_compra == Decimal("32.90")
    assert len(chamadas) == 1
