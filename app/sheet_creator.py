"""Cria a planilha do usuário no Drive dele (Sheets API v4).

O app cria o arquivo, então o escopo `drive.file` já cobre o acesso.
Spec: specs/tasks/T24-criar-planilha.md
"""

from app.domain import Category, Currency
from app.payment import MetodoPagamento
from app.sheet_schema import SheetSchema

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
TITULO_PADRAO = "Controle de gastos"

# Valores das listas suspensas por campo do schema (ordem da enumeração).
ENUM_VALORES: dict[str, list[str]] = {
    "categoria": [c.value for c in Category],
    "metodo_pagamento": [m.value for m in MetodoPagamento],
    "moeda": [c.value for c in Currency],
}

# Formato de número por tipo de coluna que precisa de formatação.
_FORMATOS_NUMERO = {
    "data": {"type": "DATE", "pattern": "dd/mm/yyyy"},
    "moeda": {"type": "NUMBER", "pattern": "#,##0.00"},
    "inteiro": {"type": "NUMBER", "pattern": "0"},
}


def sheet_url(sheet_id: str) -> str:
    """URL de edição da planilha no Google Sheets."""
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"


def _intervalo(sheet_gid: int, indice: int) -> dict:
    """Intervalo da coluna `indice`, a partir da linha 2 (abaixo do cabeçalho)."""
    return {
        "sheetId": sheet_gid,
        "startRowIndex": 1,
        "startColumnIndex": indice,
        "endColumnIndex": indice + 1,
    }


def build_create_body(schema: SheetSchema, titulo: str, timezone: str) -> dict:
    """Corpo do `spreadsheets.create`, com a aba e o cabeçalho em negrito."""
    celulas = [
        {
            "userEnteredValue": {"stringValue": coluna.nome},
            "userEnteredFormat": {"textFormat": {"bold": True}},
        }
        for coluna in schema.colunas
    ]
    return {
        "properties": {"title": titulo, "locale": "pt_BR", "timeZone": timezone},
        "sheets": [
            {
                "properties": {
                    "title": schema.aba,
                    "gridProperties": {
                        "frozenRowCount": 1,
                        "columnCount": len(schema.colunas),
                    },
                },
                "data": [
                    {
                        "startRow": 0,
                        "startColumn": 0,
                        "rowData": [{"values": celulas}],
                    }
                ],
            }
        ],
    }


def build_format_requests(schema: SheetSchema, sheet_gid: int) -> list[dict]:
    """Pedidos do `batchUpdate`: listas suspensas e formatos de número por coluna."""
    pedidos: list[dict] = []
    for indice, coluna in enumerate(schema.colunas):
        if coluna.tipo == "enum":
            valores = ENUM_VALORES.get(coluna.campo)
            if valores is None:
                continue
            pedidos.append(
                {
                    "setDataValidation": {
                        "range": _intervalo(sheet_gid, indice),
                        "rule": {
                            "condition": {
                                "type": "ONE_OF_LIST",
                                "values": [{"userEnteredValue": v} for v in valores],
                            },
                            "showCustomUi": True,
                            "strict": False,
                        },
                    }
                }
            )
        elif coluna.tipo in _FORMATOS_NUMERO:
            pedidos.append(
                {
                    "repeatCell": {
                        "range": _intervalo(sheet_gid, indice),
                        "cell": {
                            "userEnteredFormat": {
                                "numberFormat": dict(_FORMATOS_NUMERO[coluna.tipo])
                            }
                        },
                        "fields": "userEnteredFormat.numberFormat",
                    }
                }
            )
    return pedidos


class SheetCreator:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T24")
