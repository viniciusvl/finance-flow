"""Verificação de números: toda cifra da resposta precisa vir das ferramentas, da pergunta ou do
contexto (o LLM não faz contas).

Spec: specs/tasks/T34-ferramentas-calculo.md
"""

import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

__all__ = ["extrair_numeros", "numeros_nao_fundamentados"]

# Trechos que parecem números mas não são valores: datas, meses AAAA-MM e marcadores de lista.
_IGNORAR = re.compile(
    r"\d{4}-\d{2}-\d{2}"
    r"|\d{4}-\d{2}(?!\d)"
    r"|(?<![\d/])\d{1,2}/\d{1,2}(?:/\d{2,4})?(?![\d/])"
    r"|(?m:^[ \t]*\d+[.)](?=\s))"
)
# Número em pt-BR: milhar com ".", decimal com ",".
_NUMERO_PT = re.compile(r"(?<![\w.,])(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?)(%?)(?!\d)")
# Decimal com ponto (JSON cru nas fontes): 1234.56
_NUMERO_PONTO = re.compile(r"(?<![\w.,])(\d+\.\d+)(%?)(?![\d.,])")
_DATA_ISO = re.compile(r"(\d{4})-(\d{2})(?:-(\d{2}))?(?!\d)")
_MOEDA_ANTES = re.compile(r"(?:R\$|US\$|€|\b[A-Z]{3})\s*$")
_ANO = re.compile(r"(?:19\d\d|20\d\d|2100)")


def _limpar(texto: str) -> str:
    """Troca por espaços os trechos que não são valores (datas, meses, marcadores)."""
    return _IGNORAR.sub(lambda m: " " * len(m.group()), texto)


def _para_decimal(token: str, formato_pt: bool) -> Decimal | None:
    normal = token.replace(".", "").replace(",", ".") if formato_pt else token
    try:
        return Decimal(normal)
    except InvalidOperation:  # pragma: no cover - o regex só deixa passar dígitos
        return None


def _achar(texto: str, aceitar_ponto: bool = False) -> list[tuple[str, Decimal]]:
    """Pares `(trecho, valor)` dos números do texto, sem datas nem anos isolados."""
    limpo = _limpar(texto)
    achados: list[tuple[int, str, Decimal]] = []
    for m in _NUMERO_PT.finditer(limpo):
        token, pct = m.group(1), m.group(2)
        eh_ano = _ANO.fullmatch(token) is not None
        if eh_ano and not pct and not _MOEDA_ANTES.search(limpo[: m.start()]):
            continue
        valor = _para_decimal(token, True)
        if valor is not None:
            achados.append((m.start(), token + pct, valor))
    if aceitar_ponto:
        for m in _NUMERO_PONTO.finditer(limpo):
            valor = _para_decimal(m.group(1), False)
            if valor is not None:
                achados.append((m.start(), m.group(1) + m.group(2), valor))
    achados.sort(key=lambda t: t[0])
    return [(trecho, valor) for _, trecho, valor in achados]


def extrair_numeros(texto: str) -> list[Decimal]:
    """Números de um texto em pt-BR (`1.234,56`, `35`, `12,5%`, `R$ 35`), sem sinal.

    Datas (`AAAA-MM-DD`, `DD/MM`, `DD/MM/AAAA`) e anos isolados de 1900 a 2100 são ignorados.
    """
    return [valor for _, valor in _achar(texto)]


def numeros_nao_fundamentados(resposta: str, fontes: Iterable[str]) -> list[str]:
    """Trechos numéricos da resposta cujo valor não aparece em nenhuma das fontes.

    A comparação é por valor: `R$ 1.234,56` na resposta casa com `1234.56` na fonte.

    Falsos negativos conhecidos (números inventados que passam): anos isolados de 1900 a 2100
    e datas (`AAAA-MM-DD`, `DD/MM`) nunca são checados; datas ISO inventadas passam; e os
    números são comparados globalmente entre todas as fontes, sem associar valor a rótulo.
    """
    conhecidos: set[Decimal] = set()
    for fonte in fontes:
        # Datas ISO das ferramentas viram dia, mês e ano soltos, para a resposta poder
        # escrevê-las em pt-BR ("5 de outubro", "de 1 a 31"). Só afrouxa as fontes.
        for m in _DATA_ISO.finditer(fonte):
            conhecidos.update(Decimal(int(g)) for g in m.groups() if g is not None)
        conhecidos.update(valor for _, valor in _achar(fonte, aceitar_ponto=True))
    return [trecho for trecho, valor in _achar(resposta) if valor not in conhecidos]
