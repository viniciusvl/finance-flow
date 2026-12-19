"""Entradas de dinheiro e valores guardados/investidos (T42) e o pendente de cada tipo.

Os valores ficam em `Decimal` e, no JSON do pendente, no padrão brasileiro ("5.000,00"),
como o `Pagamento`. Spec: specs/tasks/T42-entradas-investimentos-saldo.md
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_serializer, field_validator

from app.numeros_br import escrever_valor_br, ler_valor_br
from app.payment import Pagamento

TIPO_GASTO = "gasto"
TIPO_ENTRADA = "entrada"
TIPO_INVESTIMENTO = "investimento"

_CENTAVOS = Decimal("0.01")


def _valor_positivo(value: object) -> Decimal:
    """Valor em `Decimal` > 0; texto só no padrão brasileiro (Babel)."""
    if isinstance(value, bool):
        raise ValueError(f"valor inválido: {value!r}")
    if isinstance(value, str):
        valor = ler_valor_br(value)
    elif isinstance(value, (int, Decimal)):
        valor = Decimal(value)
    else:
        raise ValueError(f"valor inválido: {value!r}")
    if not valor.is_finite() or valor <= 0:
        raise ValueError(f"valor deve ser maior que zero: {value!r}")
    return valor.quantize(_CENTAVOS)


def _texto_curto(value: object, limite: int) -> str:
    """Texto sem espaços sobrando, limitado a `limite` caracteres (vazio é erro)."""
    texto = " ".join(str(value or "").split())[:limite].strip()
    if not texto:
        raise ValueError("texto vazio")
    return texto


class Entrada(BaseModel):
    """Dinheiro que entrou na conta (aba do mês, "Fontes de renda": G5:I15)."""

    model_config = ConfigDict(extra="ignore")

    tipo: Literal["entrada"] = TIPO_ENTRADA
    valor: Decimal
    descricao: str
    data: date
    texto_original: str = ""

    @field_validator("valor", mode="before")
    @classmethod
    def _validar_valor(cls, value: object) -> Decimal:
        return _valor_positivo(value)

    @field_validator("descricao", mode="before")
    @classmethod
    def _validar_descricao(cls, value: object) -> str:
        return _texto_curto(value, 60)

    @field_serializer("valor", when_used="json")
    def _valor_br(self, value: Decimal) -> str:
        return escrever_valor_br(value)


class Investimento(BaseModel):
    """Valor guardado/investido no mês (aba do mês, "Quanto vou guardar/investir?": G20:I24).

    `valor_anterior` é o que já estava no local quando a prévia foi montada (só para a
    mensagem); a soma de verdade é feita na gravação, com o valor lido da planilha naquele
    momento.
    """

    model_config = ConfigDict(extra="ignore")

    tipo: Literal["investimento"] = TIPO_INVESTIMENTO
    valor: Decimal
    local: str
    data: date
    valor_anterior: Decimal | None = None
    texto_original: str = ""

    @field_validator("valor", mode="before")
    @classmethod
    def _validar_valor(cls, value: object) -> Decimal:
        return _valor_positivo(value)

    @field_validator("valor_anterior", mode="before")
    @classmethod
    def _validar_anterior(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        if isinstance(value, str):
            return ler_valor_br(value)
        return Decimal(value)  # type: ignore[arg-type]

    @field_validator("local", mode="before")
    @classmethod
    def _validar_local(cls, value: object) -> str:
        return _texto_curto(value, 40)

    @field_serializer("valor", when_used="json")
    def _valor_br(self, value: Decimal) -> str:
        return escrever_valor_br(value)

    @field_serializer("valor_anterior", when_used="json")
    def _anterior_br(self, value: Decimal | None) -> str | None:
        return None if value is None else escrever_valor_br(value)


def tipo_do_registro(registro: Any) -> str:
    """`"gasto"`, `"entrada"` ou `"investimento"`."""
    if isinstance(registro, Entrada):
        return TIPO_ENTRADA
    if isinstance(registro, Investimento):
        return TIPO_INVESTIMENTO
    return TIPO_GASTO


class RegistroPendente:
    """ "Modelo" do `PendingStore` que devolve o tipo certo a partir do JSON salvo.

    O JSON de entrada/investimento tem o campo `tipo`; o do gasto (`Pagamento`, inclusive os
    pendentes salvos antes da T42) não tem.
    """

    @staticmethod
    def model_validate_json(raw: str | bytes) -> BaseModel:
        dados = json.loads(raw)
        tipo = dados.get("tipo") if isinstance(dados, dict) else None
        if tipo == TIPO_ENTRADA:
            return Entrada.model_validate(dados)
        if tipo == TIPO_INVESTIMENTO:
            return Investimento.model_validate(dados)
        return Pagamento.model_validate_json(raw)
