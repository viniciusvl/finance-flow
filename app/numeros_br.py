"""Valores em dinheiro só no padrão brasileiro: "1.500,00" (ponto no milhar, vírgula no decimal).

A leitura usa o Babel (`parse_decimal` com `locale="pt_BR"` e `strict=True`), não código feito à
mão. O modo estrito recusa texto ambíguo ou em outro padrão: "1.5", "1.50" e "1,500.00" dão erro
em vez de virar um número errado.
"""

from __future__ import annotations

from decimal import Decimal

from babel.numbers import NumberFormatError, format_decimal, parse_decimal

LOCALE = "pt_BR"
_PREFIXOS = ("R$", "US$", "€")


def ler_valor_br(texto: str) -> Decimal:
    """Converte um valor escrito no padrão brasileiro em `Decimal`.

    Aceita "1.500", "1.500,00", "32,90", "R$ 1.500,00" (o símbolo da moeda é ignorado).
    Recusa com `ValueError` tudo que não for o padrão brasileiro, como "1.5" ou "1,500.00".
    """
    limpo = texto.replace("\xa0", " ").strip()
    for prefixo in _PREFIXOS:
        if limpo.startswith(prefixo):
            limpo = limpo[len(prefixo) :].strip()
            break
    if not limpo:
        raise ValueError(f"valor vazio: {texto!r}")
    try:
        return parse_decimal(limpo, locale=LOCALE, strict=True)
    except NumberFormatError as exc:
        raise ValueError(f"valor fora do padrão brasileiro: {texto!r}") from exc


def escrever_valor_br(valor: Decimal) -> str:
    """`Decimal("1500.5")` → "1.500,50" (sempre com duas casas)."""
    return format_decimal(valor, format="#,##0.00", locale=LOCALE)


def valor_do_modelo(valor: object) -> Decimal | None:
    """Valida o valor que o modelo de IA devolveu: texto no padrão brasileiro ou `None`.

    O prompt manda o modelo escrever "1.500,00". Número solto (1500, 1.5) ou texto em outro
    padrão é recusado com `ValueError`, sem tentar adivinhar o que o modelo quis dizer.
    """
    if valor is None or valor == "":
        return None
    if not isinstance(valor, str):
        raise ValueError(f"o modelo devolveu o valor fora do padrão brasileiro: {valor!r}")
    return ler_valor_br(valor)
