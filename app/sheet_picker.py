"""Conectar uma planilha existente escolhida no Google Picker (T37).

O Picker roda no navegador e devolve o ID do arquivo escolhido; o backend valida se a
planilha é acessível com o token da pessoa e se segue o modelo anual ou o modelo antigo.
Spec: specs/tasks/T37-conectar-planilha-existente.md
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Protocol

import gspread

from app.sheet_schema import SheetSchema
from app.template_anual import LAYOUT_ANUAL, LAYOUT_DESCONHECIDO, ano_da_planilha, detectar_layout
from app.user_sheets import gspread_client

# ID de planilha do Google (44 caracteres na prática, mas aceitamos uma faixa segura).
_ID_RE = re.compile(r"[A-Za-z0-9_-]{20,}")
_URL_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")


class SheetInvalida(Exception):
    """A planilha escolhida não é acessível ou não está num formato suportado."""


def extrair_sheet_id(valor: str | None) -> str | None:
    """Extrai o ID de uma URL do Google Sheets ou aceita um ID puro."""
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    if not texto:
        return None
    match = _URL_RE.search(texto)
    if match is not None:
        return match.group(1)
    return texto if _ID_RE.fullmatch(texto) else None


class SessionStore(Protocol):
    def create(self, t_id: int) -> str: ...


class UserSheetsGateway(Protocol):
    def forget(self, t_id: int) -> None: ...


class UsersGateway(Protocol):
    def set_sheet(self, t_id: int, sheet_id: str) -> None: ...


class CredentialsGateway(Protocol):
    async def access_token(self, t_id: int) -> str: ...


class SheetPickerService:
    """Gera o link da tela do Picker e valida/grava a planilha escolhida."""

    def __init__(
        self,
        credentials: CredentialsGateway,
        users: UsersGateway,
        user_sheets: UserSheetsGateway,
        sessions: SessionStore,
        schema: SheetSchema,
        base_url: str = "",
        client_factory: Any = gspread_client,
    ) -> None:
        self.credentials = credentials
        self.users = users
        self.user_sheets = user_sheets
        self.sessions = sessions
        self.schema = schema
        self.base_url = base_url.rstrip("/")
        self.client_factory = client_factory

    def link(self, t_id: int) -> str:
        """Link completo (com domínio) da tela do Picker, com uma sessão de uso único.

        `base_url` é o `PUBLIC_BASE_URL`: sem o domínio, o Telegram mostra um caminho solto
        (`/finance-flow/planilha/escolher`) que não abre nada.
        """
        token = self.sessions.create(t_id)
        return f"{self.base_url}/planilha/escolher?s={token}"

    async def selecionar(self, t_id: int, sheet_id: str | None) -> str:
        """Valida a planilha escolhida, grava o vínculo e devolve o layout detectado."""
        identificador = extrair_sheet_id(sheet_id)
        if identificador is None:
            raise SheetInvalida("link de planilha inválido")
        token = await self.credentials.access_token(t_id)
        try:
            spreadsheet = await asyncio.to_thread(
                self.client_factory(token).open_by_key, identificador
            )
            layout = await asyncio.to_thread(detectar_layout, spreadsheet, self.schema)
        except gspread.exceptions.APIError as exc:
            raise SheetInvalida("sem acesso à planilha escolhida") from exc
        except gspread.exceptions.SpreadsheetNotFound as exc:
            raise SheetInvalida("planilha não encontrada") from exc
        except SheetInvalida:
            raise
        except Exception as exc:  # noqa: BLE001 - qualquer falha vira "não deu para usar"
            raise SheetInvalida("falha ao abrir a planilha escolhida") from exc

        if layout == LAYOUT_DESCONHECIDO:
            raise SheetInvalida("formato de planilha não suportado")
        self.users.set_sheet(t_id, identificador)
        if layout == LAYOUT_ANUAL:
            ano = ano_da_planilha(spreadsheet)
            definir_ano = getattr(self.users, "set_sheet_ano", None)
            if ano is not None and definir_ano is not None:
                definir_ano(t_id, ano, identificador)
        self.user_sheets.forget(t_id)
        return layout
