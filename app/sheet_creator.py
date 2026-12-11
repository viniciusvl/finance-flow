"""Cria a planilha do usuário no Drive dele (Sheets API v4).

O app cria o arquivo, então o escopo `drive.file` já cobre o acesso.
Spec: specs/tasks/T24-criar-planilha.md
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx

from app.domain import Category, Currency
from app.google_credentials import ReconnectRequired
from app.payment import MetodoPagamento
from app.sheet_schema import SheetSchema
from app.sheets import SheetsError
from app.users import UserRepository

logger = logging.getLogger(__name__)

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
TITULO_PADRAO = "Controle de gastos"

# Duas tentativas no total: a original e uma extra após falha temporária.
_MAX_TENTATIVAS = 2
_RETRY_DELAY = 1
_HTTP_TIMEOUT = 15.0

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


class TokenProvider(Protocol):
    """O que o criador precisa do provider de credenciais (T22)."""

    async def access_token(self, t_id: int) -> str: ...


class SheetCreator:
    """Cria e formata a planilha do usuário no Drive dele, uma vez por `t_id`."""

    def __init__(
        self,
        credentials: TokenProvider,
        repo: UserRepository,
        schema: SheetSchema,
        timezone: str,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        titulo: str = TITULO_PADRAO,
    ) -> None:
        self.credentials = credentials
        self.repo = repo
        self.schema = schema
        self.timezone = timezone
        self.http = http
        self.sleep = sleep
        self.titulo = titulo
        # Um lock por usuário: chamadas simultâneas criam uma planilha só.
        self._locks: dict[int, asyncio.Lock] = {}

    async def ensure_sheet(self, t_id: int) -> tuple[str, bool]:
        """Devolve `(sheet_id, criada)`; cria e formata a planilha se ainda não existir."""
        sheet_id = self.repo.get_sheet(t_id)
        if sheet_id is not None:
            return sheet_id, False

        async with self._lock_for(t_id):
            # Dentro do lock outra chamada pode ter criado a planilha enquanto esperávamos.
            sheet_id = self.repo.get_sheet(t_id)
            if sheet_id is not None:
                return sheet_id, False

            return await self._criar(t_id), True

    async def recreate(self, t_id: int) -> str:
        """Descarta a referência antiga e cria uma planilha nova para o usuário.

        Usado quando a planilha anterior foi excluída do Drive ou o acesso se perdeu.
        Erros iguais aos do `ensure_sheet`: `ReconnectRequired` em 401 e `SheetsError`
        nos demais casos.
        """
        async with self._lock_for(t_id):
            self.repo.delete_sheet(t_id)
            return await self._criar(t_id)

    async def _criar(self, t_id: int) -> str:
        """Cria e formata a planilha no Drive do usuário, devolvendo o novo `sheet_id`."""
        token = await self.credentials.access_token(t_id)
        criada = await self._post_json(
            SHEETS_API,
            build_create_body(self.schema, self.titulo, self.timezone),
            token,
        )
        spreadsheet_id, gid = self._ler_criacao(criada)
        # Grava logo: uma falha na formatação não deve gerar planilha duplicada.
        self.repo.set_sheet(t_id, spreadsheet_id)
        await self._post_json(
            f"{SHEETS_API}/{spreadsheet_id}:batchUpdate",
            {"requests": build_format_requests(self.schema, gid)},
            token,
        )
        return spreadsheet_id

    def _lock_for(self, t_id: int) -> asyncio.Lock:
        """Lock do usuário, criado sob demanda (sem `await` entre get e set)."""
        lock = self._locks.get(t_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[t_id] = lock
        return lock

    @staticmethod
    def _ler_criacao(resposta: Any) -> tuple[str, int]:
        """Extrai `spreadsheetId` e o `sheetId` da primeira aba da resposta do create."""
        try:
            spreadsheet_id = resposta["spreadsheetId"]
            gid = resposta["sheets"][0]["properties"]["sheetId"]
        except (KeyError, IndexError, TypeError):
            raise SheetsError("resposta do Google sem a planilha criada") from None
        if not isinstance(spreadsheet_id, str) or not spreadsheet_id:
            raise SheetsError("resposta do Google sem a planilha criada")
        try:
            return spreadsheet_id, int(gid)
        except (TypeError, ValueError):
            raise SheetsError("resposta do Google com aba inválida") from None

    async def _post_json(self, url: str, payload: dict, token: str) -> Any:
        """POST autenticado com uma retentativa em 429/5xx/erro de rede.

        401 pede reconexão; demais status viram `SheetsError`. Mensagens e logs
        nunca incluem o access token.
        """
        headers = {"Authorization": f"Bearer {token}"}
        for tentativa in range(1, _MAX_TENTATIVAS + 1):
            try:
                response = await self._request(url, payload, headers)
            except httpx.TransportError:
                logger.debug("Falha de rede no Google Sheets (tentativa %s)", tentativa)
                if tentativa < _MAX_TENTATIVAS:
                    await self.sleep(_RETRY_DELAY)
                    continue
                raise SheetsError("Falha temporária ao falar com o Google Sheets") from None

            if response.status_code == 401:
                raise ReconnectRequired("O Google recusou o acesso: conecte de novo")
            if response.status_code == 429 or response.status_code >= 500:
                logger.debug("Google Sheets indisponível (status %s)", response.status_code)
                if tentativa < _MAX_TENTATIVAS:
                    await self.sleep(_RETRY_DELAY)
                    continue
                raise SheetsError(f"Google Sheets indisponível (status {response.status_code})")
            if not 200 <= response.status_code < 300:
                raise SheetsError(
                    f"Google Sheets recusou a requisição (status {response.status_code})"
                )
            return self._json(response)
        raise SheetsError("Google Sheets indisponível")  # pragma: no cover

    async def _request(self, url: str, payload: dict, headers: dict[str, str]) -> httpx.Response:
        if self.http is not None:
            return await self.http.post(url, json=payload, headers=headers)
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            return await client.post(url, json=payload, headers=headers)

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        """JSON da resposta; corpo vazio ou inválido vira `{}`."""
        try:
            return response.json()
        except ValueError:
            return {}
