"""Testes unitários das funções de cálculo da T34 (bordas além do aceite)."""

from datetime import date
from decimal import Decimal as D

import pytest

from app.queries import (
    ComparacaoMoeda,
    Registro,
    comparar_periodos,
    contar_gastos,
    evolucao_mensal,
    format_percentual,
    maiores_gastos,
    media_por_periodo,
    participacao_por_categoria,
    total_periodo,
)

A = (date(2026, 9, 1), date(2026, 9, 30))
B = (date(2026, 10, 1), date(2026, 10, 31))


def reg(dia, valor, **kw):
    return Registro(dia, D(valor), **kw)


def test_total_periodo_lista_vazia_de_categorias_nao_soma_nada():
    regs = [reg(date(2026, 9, 3), "10", categoria="a")]
    assert total_periodo(regs, *A, categoria=[]) == {}


def test_total_periodo_lista_com_filtro_de_metodo():
    regs = [
        reg(date(2026, 9, 3), "10", categoria="a", metodo_pagamento="pix"),
        reg(date(2026, 9, 4), "5", categoria="b"),
    ]
    assert total_periodo(regs, *A, categoria=["a", "b"], metodo_pagamento="pix") == {"BRL": D("10")}


def test_comparar_periodos_vazio_nos_dois_lados():
    assert comparar_periodos([], A, B) == {}


def test_comparar_periodos_queda_e_arredondamento_half_up():
    regs = [reg(date(2026, 9, 3), "3"), reg(date(2026, 10, 3), "2")]
    comp = comparar_periodos(regs, A, B)["BRL"]
    assert comp == ComparacaoMoeda(D("3"), D("2"), D("-1"), D("-33.3"))
    # 0,25% → 0,3 (ROUND_HALF_UP) e -0,25% → -0,3 (afasta de zero)
    regs = [reg(date(2026, 9, 3), "400"), reg(date(2026, 10, 3), "401")]
    assert comparar_periodos(regs, A, B)["BRL"].variacao_percentual == D("0.3")
    regs = [reg(date(2026, 9, 3), "400"), reg(date(2026, 10, 3), "399")]
    assert comparar_periodos(regs, A, B)["BRL"].variacao_percentual == D("-0.3")


def test_comparar_periodos_multiplas_moedas_e_lado_ausente():
    regs = [
        reg(date(2026, 9, 3), "10", moeda="USD"),
        reg(date(2026, 10, 3), "5", moeda="EUR"),
        reg(date(2026, 10, 4), "20"),
    ]
    comp = comparar_periodos(regs, A, B)
    assert list(comp) == ["BRL", "EUR", "USD"]
    assert comp["USD"].total_b == D("0") and comp["USD"].variacao_percentual == D("-100.0")
    assert comp["EUR"].variacao_percentual is None


def test_media_vazia_e_filtros():
    assert media_por_periodo([], *A, "dia") == {}
    regs = [reg(date(2026, 9, 3), "10", categoria="x"), reg(date(2026, 9, 4), "90")]
    assert media_por_periodo(regs, *A, "mes", categoria="x") == {"BRL": D("10.00")}


def test_media_arredonda_half_up_e_conta_baldes_vazios():
    # 1 / 8 dias = 0,125 → 0,13
    regs = [reg(date(2026, 9, 1), "1")]
    assert media_por_periodo(regs, date(2026, 9, 1), date(2026, 9, 8), "dia") == {"BRL": D("0.13")}
    # 8 dias = 2 semanas
    assert media_por_periodo(regs, date(2026, 9, 1), date(2026, 9, 8), "semana") == {
        "BRL": D("0.50")
    }
    # um único dia
    assert media_por_periodo(regs, date(2026, 9, 1), date(2026, 9, 1), "dia") == {"BRL": D("1.00")}


def test_media_meses_cruzando_ano():
    regs = [reg(date(2026, 12, 31), "30"), reg(date(2027, 1, 1), "30")]
    media = media_por_periodo(regs, date(2026, 12, 31), date(2027, 1, 1), "mes")
    assert media == {"BRL": D("30.00")}


def test_media_intervalo_invertido_levanta():
    with pytest.raises(ValueError):
        media_por_periodo([], B[1], B[0], "dia")


def test_maiores_gastos_n_zero_negativo_e_maior_que_total():
    regs = [reg(date(2026, 9, 3), "10"), reg(date(2026, 9, 4), "20")]
    assert maiores_gastos(regs, *A, 0) == []
    assert maiores_gastos(regs, *A, -1) == []
    assert [r.valor_compra for r in maiores_gastos(regs, *A, 10)] == [D("20"), D("10")]
    assert maiores_gastos(regs, *B, 3) == []


def test_maiores_gastos_com_filtro_de_categoria():
    regs = [reg(date(2026, 9, 3), "99", categoria="a"), reg(date(2026, 9, 4), "20", categoria="b")]
    assert [r.categoria for r in maiores_gastos(regs, *A, 5, categoria=["b"])] == ["b"]


def test_contar_gastos_vazio_e_ticket_por_moeda_half_up():
    assert contar_gastos([], *A) == (0, {})
    regs = [
        reg(date(2026, 9, 3), "1"),
        reg(date(2026, 9, 4), "1.10"),
        reg(date(2026, 9, 5), "5", moeda="USD"),
    ]
    n, ticket = contar_gastos(regs, *A)
    assert n == 3
    assert ticket == {"BRL": D("1.05"), "USD": D("5.00")}  # 1,05 exato
    regs = [reg(date(2026, 9, 3), "0.01"), reg(date(2026, 9, 4), "0.02")]
    assert contar_gastos(regs, *A)[1] == {"BRL": D("0.02")}  # 0,015 → 0,02


def test_participacao_vazia_multimoeda_e_arredondamento_individual():
    assert participacao_por_categoria([], *A) == {}
    regs = [
        reg(date(2026, 9, 3), "1", categoria="a"),
        reg(date(2026, 9, 3), "1", categoria="b"),
        reg(date(2026, 9, 3), "1", categoria="c"),
        reg(date(2026, 9, 3), "7", moeda="USD", categoria="z"),
    ]
    part = participacao_por_categoria(regs, *A)
    assert [p for _, _, p in part["BRL"]] == [D("33.3")] * 3  # soma 99,9: individuais
    assert part["USD"] == [("z", D("7"), D("100.0"))]
    assert [c for c, _, _ in part["BRL"]] == ["a", "b", "c"]  # empate → ordem alfabética


def test_evolucao_um_mes_e_sem_gastos():
    assert evolucao_mensal([], *A) == [{"mes": "2026-09", "totais": {}, "variacao_percentual": {}}]


def test_evolucao_cruza_ano_moedas_e_variacao_negativa():
    regs = [
        reg(date(2026, 12, 5), "100"),
        reg(date(2027, 1, 5), "50"),
        reg(date(2027, 2, 5), "10", moeda="USD"),
    ]
    evo = evolucao_mensal(regs, date(2026, 12, 1), date(2027, 2, 28))
    assert [e["mes"] for e in evo] == ["2026-12", "2027-01", "2027-02"]
    assert evo[0]["totais"] == {"BRL": D("100"), "USD": D("0")}
    assert evo[1]["variacao_percentual"] == {"BRL": D("-50.0"), "USD": None}
    assert evo[2]["variacao_percentual"] == {"BRL": D("-100.0"), "USD": None}


def test_evolucao_respeita_limites_do_intervalo():
    regs = [reg(date(2026, 9, 1), "10"), reg(date(2026, 9, 20), "10")]
    evo = evolucao_mensal(regs, date(2026, 9, 10), date(2026, 9, 30))
    assert evo[0]["totais"]["BRL"] == D("10")


def test_evolucao_intervalo_invertido_levanta():
    with pytest.raises(ValueError):
        evolucao_mensal([], B[1], B[0])


@pytest.mark.parametrize(
    "valor,esperado",
    [
        (D("0.04"), "0,0%"),
        (D("-0.04"), "0,0%"),
        (D("0.05"), "+0,1%"),
        (D("1234.56"), "+1.234,6%"),
        (D("-1000"), "-1.000,0%"),
        (D("33.333"), "+33,3%"),
    ],
)
def test_format_percentual_bordas(valor, esperado):
    assert format_percentual(valor) == esperado


def test_format_percentual_sem_sinal():
    assert format_percentual(D("75"), com_sinal=False) == "75,0%"
    assert format_percentual(D("-5"), com_sinal=False) == "-5,0%"
