"""Testes unitários da correção de gasto pendente (T38)."""

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.payment import Pagamento
from app.payment_extractor import PaymentExtractor
from app.prompts import CORRECTION_SYSTEM_PROMPT
from app.sheet_schema import SheetSchema

SCHEMA = SheetSchema.from_dict(
    {
        "aba": "Gastos",
        "colunas": [
            {"nome": "Data", "campo": "data", "tipo": "data"},
            {"nome": "Valor", "campo": "valor_compra", "tipo": "moeda"},
        ],
    }
)


class FakeCompletions:
    def __init__(self, conteudo):
        self.conteudo = conteudo
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.conteudo))]
        )


class FakeClient:
    def __init__(self, conteudo):
        self.chat = SimpleNamespace(completions=FakeCompletions(conteudo))


def make(conteudo):
    client = FakeClient(conteudo)
    extractor = PaymentExtractor(
        api_key="k",
        schema=SCHEMA,
        base_url="https://example.com",
        timezone="America/Sao_Paulo",
        client=client,
    )
    return extractor, client


def pagamento(**kw):
    dados = dict(
        metodo_pagamento="credito_parcelado",
        data=date(2026, 1, 10),
        hora=None,
        quant_parcelas=6,
        valor_compra=Decimal("3000"),
        moeda="BRL",
        categoria="compras gerais",
        descricao="geladeira",
        texto_original="geladeira 3000 em 6x",
    )
    dados.update(kw)
    return Pagamento(**dados)


async def test_corrigir_atualiza_so_o_campo_mencionado():
    extractor, _ = make('{"is_pagamento": true, "valor_compra": "3.200,00"}')
    atual = pagamento()

    resultado = await extractor.corrigir("o valor era 3.200", atual, datetime(2026, 1, 10, 12, 0))

    assert resultado.pagamento is not None
    p = resultado.pagamento
    assert p.valor_compra == Decimal("3200.00")
    assert p.descricao == "geladeira"
    assert p.categoria.value == "compras gerais"
    assert p.quant_parcelas == 6
    assert p.data == date(2026, 1, 10)
    assert p.texto_original == "geladeira 3000 em 6x"


async def test_corrigir_pode_trocar_para_avista():
    extractor, _ = make(
        '{"is_pagamento": true, "metodo_pagamento": "debito", "quant_parcelas": null}'
    )

    resultado = await extractor.corrigir(
        "foi no débito, não foi parcelado", pagamento(), datetime(2026, 1, 10, 12, 0)
    )

    assert resultado.pagamento is not None
    assert resultado.pagamento.metodo_pagamento.value == "debito"
    assert resultado.pagamento.quant_parcelas == 1


async def test_corrigir_respeita_is_pagamento_false():
    extractor, _ = make('{"is_pagamento": false, "motivo": "não é um gasto"}')
    resultado = await extractor.corrigir("bom dia", pagamento(), datetime(2026, 1, 10))
    assert resultado.pagamento is None
    assert resultado.erro == "não é um gasto"


async def test_prompt_da_correcao_leva_o_gasto_atual():
    extractor, client = make('{"is_pagamento": true, "valor_compra": "10,00"}')
    await extractor.corrigir("muda o valor", pagamento(), datetime(2026, 1, 10, 12, 0))

    mensagens = client.chat.completions.calls[0]["messages"]
    system = mensagens[0]["content"]
    assert "geladeira" in system
    assert "3000" in system
    assert "compras gerais" in system
    assert "Mantenha exatamente" in CORRECTION_SYSTEM_PROMPT
    assert mensagens[1] == {"role": "user", "content": "muda o valor"}


@pytest.mark.parametrize("campo", ["valor_compra", "descricao", "categoria", "data"])
def test_completar_com_atual_preenche_campos_ausentes(campo):
    atual = pagamento()
    completo = PaymentExtractor._completar_com_atual({"is_pagamento": True}, atual)
    esperado = {
        "valor_compra": atual.valor_compra,
        "descricao": atual.descricao,
        "categoria": atual.categoria,
        "data": atual.data.isoformat(),
    }[campo]
    assert completo[campo] == esperado
