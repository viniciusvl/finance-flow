"""Writer e leitura na planilha de cada usuário (OAuth, uma planilha por pessoa).

Spec: specs/tasks/T25-planilha-por-usuario.md
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Protocol

import gspread
from google.oauth2.credentials import Credentials

from app.queries import GastosRepository
from app.sheet_schema import SheetSchema
from app.sheets import PagamentoSheetWriter
from app.users import UserRepository

logger = logging.getLogger(__name__)


class SheetNotCreated(Exception):
    """Usuário ainda não tem planilha criada (sem `sheet_id`)."""


class SheetMissing(Exception):
    """Planilha apagada, sem acesso ou sem a aba do schema."""


def gspread_client(access_token: str) -> gspread.Client:
    """Cliente gspread autenticado com o access token do usuário (OAuth)."""
    return gspread.authorize(Credentials(token=access_token))


class TokenProvider(Protocol):
    """O que a fábrica precisa do provider de credenciais (T22)."""

    async def access_token(self, t_id: int) -> str: ...


@dataclass(frozen=True)
class _Entry:
    """Objetos de um usuário, recriados quando o token ou a planilha mudam."""

    token: str
    sheet_id: str
    writer: PagamentoSheetWriter
    gastos: GastosRepository


def _api_error_status(exc: gspread.exceptions.APIError) -> int | None:
    """Status HTTP do erro da API do Google (403/404 indicam planilha inacessível)."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is None:
        status = getattr(exc, "code", None)
    try:
        return None if status is None else int(status)
    except (TypeError, ValueError):
        return None


class UserSheets:
    """Entrega, por `t_id`, o writer e a leitura da planilha daquela pessoa."""

    def __init__(
        self,
        credentials: TokenProvider,
        repo: UserRepository,
        schema: SheetSchema,
        client_factory: Any = gspread_client,
    ) -> None:
        self.credentials = credentials
        self.repo = repo
        self.schema = schema
        self.client_factory = client_factory
        # Cache por usuário: mesmo token + mesma planilha → mesmos objetos.
        self._cache: dict[int, _Entry] = {}
        # Um lock por usuário evita abrir o cliente duas vezes em paralelo.
        self._locks: dict[int, asyncio.Lock] = {}

    async def writer(self, t_id: int) -> PagamentoSheetWriter:
        """Writer da planilha do usuário (idempotente por `id_gasto`)."""
        return (await self._entry(t_id)).writer

    async def gastos(self, t_id: int) -> GastosRepository:
        """Leitura da planilha do usuário (cache curto interno)."""
        return (await self._entry(t_id)).gastos

    def forget(self, t_id: int) -> None:
        """Descarta os objetos do usuário (usado no `/desconectar`)."""
        self._cache.pop(t_id, None)

    async def _entry(self, t_id: int) -> _Entry:
        """Objetos do usuário, reaproveitados enquanto token e planilha não mudarem."""
        sheet_id = self.repo.get_sheet(t_id)
        if sheet_id is None:
            raise SheetNotCreated(f"Usuário {t_id} ainda não tem planilha")
        # `ReconnectRequired` (T22) propaga para quem chamou.
        token = await self.credentials.access_token(t_id)

        entry = self._cache.get(t_id)
        if entry is not None and entry.token == token and entry.sheet_id == sheet_id:
            return entry

        async with self._lock_for(t_id):
            # Outra chamada pode ter preenchido o cache enquanto esperávamos o lock.
            entry = self._cache.get(t_id)
            if entry is not None and entry.token == token and entry.sheet_id == sheet_id:
                return entry
            entry = await self._build(t_id, token, sheet_id)
            self._cache[t_id] = entry
            return entry

    async def _build(self, t_id: int, token: str, sheet_id: str) -> _Entry:
        """Abre a aba do schema com o token do usuário e cria os objetos."""
        try:
            worksheet = await asyncio.to_thread(self._open_worksheet, token, sheet_id)
        except gspread.exceptions.SpreadsheetNotFound as exc:
            self._cache.pop(t_id, None)
            raise SheetMissing("planilha do usuário não encontrada") from exc
        except gspread.exceptions.WorksheetNotFound as exc:
            self._cache.pop(t_id, None)
            raise SheetMissing(f"aba {self.schema.aba!r} não encontrada na planilha") from exc
        except gspread.exceptions.APIError as exc:
            if _api_error_status(exc) not in (403, 404):
                raise
            self._cache.pop(t_id, None)
            raise SheetMissing("sem acesso à planilha do usuário") from exc
        return _Entry(
            token=token,
            sheet_id=sheet_id,
            writer=PagamentoSheetWriter(worksheet, self.schema),
            gastos=GastosRepository(worksheet, self.schema),
        )

    def _open_worksheet(self, token: str, sheet_id: str) -> Any:
        """Abre a aba do schema na planilha do usuário (chamado numa thread)."""
        return self.client_factory(token).open_by_key(sheet_id).worksheet(self.schema.aba)

    def _lock_for(self, t_id: int) -> asyncio.Lock:
        """Lock do usuário, criado sob demanda (sem `await` entre get e set)."""
        lock = self._locks.get(t_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[t_id] = lock
        return lock


def is_sheet_missing_error(exc: BaseException) -> bool:
    """Esqueleto: implementação na task T29."""
    raise NotImplementedError("T29")
