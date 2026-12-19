"""Auditoria #3 e #4: idempotência por pendente e parcelas que faltaram no modelo anual."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from app.sheets import SheetsError
from app.template_anual import TemplateAnualWriter, dividir_parcelas
from tests.unit.test_t36_template_anual import pagamento, planilha_anual

AGORA = datetime(2026, 1, 15, 10, 0)


def linhas_com(planilha, descricao):
    return [
        (aba, linha)
        for aba, ws in planilha.abas.items()
        for linha in ws.grid
        if linha[1] == descricao
    ]


def parcelado(**kw):
    dados = dict(
        metodo_pagamento="credito_parcelado",
        quant_parcelas=6,
        valor_compra=Decimal("600"),
        categoria="compras gerais",
        descricao="tv",
        data=date(2026, 1, 10),
    )
    dados.update(kw)
    return pagamento(**dados)


def quebrar_na_gravacao(planilha, numero):
    """A `numero`-ésima gravação (contando todas as abas) falha uma única vez."""
    contador = {"n": 0}
    for ws in planilha.abas.values():
        original = ws.update

        def update(range_name, values, value_input_option=None, _original=original):
            contador["n"] += 1
            if contador["n"] == numero:
                raise RuntimeError("Google fora do ar")
            return _original(range_name, values, value_input_option)

        ws.update = update


# --- #3 -----------------------------------------------------------------------------------------


def test_dois_pendentes_iguais_sao_gravados_os_dois():
    planilha = planilha_anual()
    writer = TemplateAnualWriter(planilha)
    p = pagamento(valor_compra=Decimal("30"), descricao="uber", categoria="transporte")

    assert writer.append_pagamento(p, "Vini", AGORA, "id-1") is True
    assert writer.append_pagamento(p, "Vini", AGORA, "id-2") is True

    assert len(linhas_com(planilha, "uber")) == 2


def test_repetir_o_mesmo_pendente_nao_duplica():
    planilha = planilha_anual()
    writer = TemplateAnualWriter(planilha)
    p = pagamento(valor_compra=Decimal("30"), descricao="uber", categoria="transporte")

    assert writer.append_pagamento(p, "Vini", AGORA, "id-1") is True
    assert writer.append_pagamento(p, "Vini", AGORA, "id-1") is False

    assert len(linhas_com(planilha, "uber")) == 1


def test_ids_gravados_sobrevivem_a_um_writer_novo_da_mesma_planilha():
    planilha = planilha_anual()
    gravados: dict = {}
    p = pagamento(valor_compra=Decimal("30"), descricao="uber", categoria="transporte")

    assert TemplateAnualWriter(planilha, gravados=gravados).append_pagamento(
        p, "Vini", AGORA, "id-1"
    )
    # Token renovado → writer recriado: o mesmo pendente continua reconhecido.
    novo = TemplateAnualWriter(planilha, gravados=gravados)
    assert novo.append_pagamento(p, "Vini", AGORA, "id-1") is False
    assert len(linhas_com(planilha, "uber")) == 1


# --- #4 -----------------------------------------------------------------------------------------


def test_retentativa_do_pendente_completa_so_as_parcelas_que_faltaram():
    planilha = planilha_anual()
    writer = TemplateAnualWriter(planilha)
    quebrar_na_gravacao(planilha, 3)

    with pytest.raises(SheetsError):
        writer.append_pagamento(parcelado(), "Vini", AGORA, "id-1")
    assert len(linhas_com(planilha, "tv")) == 2

    assert writer.append_pagamento(parcelado(), "Vini", AGORA, "id-1") is True

    linhas = linhas_com(planilha, "tv")
    assert sorted(aba for aba, _ in linhas) == sorted(["Jan", "Fev", "Mar", "Abr", "Mai", "Jun"])


def test_append_parcelas_sem_id_confere_cada_parcela():
    planilha = planilha_anual()
    writer = TemplateAnualWriter(planilha)
    parcelas = dividir_parcelas(parcelado())[2026]
    quebrar_na_gravacao(planilha, 4)

    with pytest.raises(SheetsError):
        writer.append_parcelas(parcelado(), parcelas, 6)
    assert len(linhas_com(planilha, "tv")) == 3

    assert writer.append_parcelas(parcelado(), parcelas, 6) is True
    assert len(linhas_com(planilha, "tv")) == 6
    assert writer.append_parcelas(parcelado(), parcelas, 6) is False
    assert len(linhas_com(planilha, "tv")) == 6
