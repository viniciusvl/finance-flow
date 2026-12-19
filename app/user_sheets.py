"""Writer e leitura na planilha de cada usuário (OAuth, uma planilha por pessoa).

Spec: specs/tasks/T25-planilha-por-usuario.md
"""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import gspread
from google.oauth2.credentials import Credentials

from app.queries import GastosRepository, Registro
from app.sheet_schema import SheetSchema
from app.sheets import PagamentoSheetWriter
from app.template_anual import (
    LAYOUT_ANUAL,
    LAYOUT_DESCONHECIDO,
    TemplateAnualRepository,
    TemplateAnualWriter,
    ano_da_planilha,
    detectar_layout,
)
from app.users import UserRepository

logger = logging.getLogger(__name__)

# Por quanto tempo uma checagem "ok" no Drive vale (evita uma chamada por mensagem).
_VERIFICACAO_TTL = 300.0


class SheetNotCreated(Exception):
    """Usuário ainda não tem planilha criada (sem `sheet_id`)."""


class SheetMissing(Exception):
    """Planilha apagada, na lixeira do Drive, sem acesso ou sem a aba do schema.

    `motivo`: ``"apagada"``, ``"lixeira"`` (checagem no Drive) ou ``None``.
    """

    def __init__(self, mensagem: str = "", motivo: str | None = None) -> None:
        super().__init__(mensagem)
        self.motivo = motivo


class LayoutNaoSuportado(Exception):
    """Planilha conectada não segue nem o modelo anual nem o formato do schema."""


class ModeloAnualNecessario(Exception):
    """Entrada/investimento (T42) pedido numa planilha que não é o modelo anual."""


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
    writer: Any
    gastos: Any
    layout: str
    ano: int | None = None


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
        drive: Any = None,
        verificacao_ttl: float = _VERIFICACAO_TTL,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.credentials = credentials
        self.repo = repo
        self.schema = schema
        self.client_factory = client_factory
        # Checagem no Drive (apagada/lixeira), no máximo 1x a cada `verificacao_ttl` por
        # usuário. Sem `drive`, não confere (fakes antigos).
        self.drive = drive
        self.verificacao_ttl = verificacao_ttl
        self._monotonic = monotonic
        self._verificado: dict[int, tuple[str, float]] = {}
        # Cache por usuário: mesmo token + mesma planilha → mesmos objetos.
        self._cache: dict[int, _Entry] = {}
        # Um lock por usuário evita abrir o cliente duas vezes em paralelo.
        self._locks: dict[int, asyncio.Lock] = {}
        # Ids já gravados por planilha (modelo anual): sobrevivem à troca do writer quando o
        # token é renovado, para a retentativa de um pendente não duplicar linhas.
        self._gravados_anual: dict[str, dict] = {}

    async def writer(self, t_id: int) -> PagamentoSheetWriter:
        """Writer da planilha do usuário (idempotente por `id_gasto`)."""
        return (await self._entry(t_id)).writer

    async def gastos(self, t_id: int) -> GastosRepository:
        """Leitura da planilha do usuário (cache curto interno)."""
        return (await self._entry(t_id)).gastos

    def forget(self, t_id: int) -> None:
        """Descarta os objetos do usuário (usado no `/desconectar`)."""
        self._cache.pop(t_id, None)
        self._verificado.pop(t_id, None)

    async def verificar(self, t_id: int) -> None:
        """Confere se a planilha do usuário está acessível (`SheetMissing` se não estiver)."""
        await self._entry(t_id)

    async def append_pagamento(
        self,
        t_id: int,
        pagamento: Any,
        usuario: str,
        registrado_em: datetime,
        id_gasto: str,
    ) -> bool:
        """Grava um pagamento na planilha do usuário (idempotente por `id_gasto`).

        Planilha excluída/sem acesso vira `SheetMissing` e descarta o cache.
        """
        return await self._run_sheet_operation(
            t_id,
            self.writer,
            "append_pagamento",
            pagamento,
            usuario,
            registrado_em,
            id_gasto,
        )

    async def registros(self, t_id: int) -> list[Registro]:
        """Registros da planilha do usuário, com o cache curto do repositório."""
        return await self._run_sheet_operation(t_id, self.gastos, "registros")

    async def ano(self, t_id: int) -> int | None:
        """Ano do modelo anual conectado (ou `None` no modelo antigo)."""
        return (await self._entry(t_id)).ano

    async def layout(self, t_id: int) -> str:
        """Layout da planilha conectada (`"anual"` ou `"flat"`)."""
        return (await self._entry(t_id)).layout

    async def append_entrada(self, t_id: int, entrada: Any, id_registro: str) -> bool:
        """Grava uma entrada na aba do mês (só no modelo anual, T42)."""
        return await self._run_anual(t_id, "append_entrada", entrada, id_registro)

    async def somar_investimento(self, t_id: int, investimento: Any, id_registro: str) -> Any:
        """Soma (ou cria) o local do investimento na aba do mês (só no modelo anual, T42)."""
        return await self._run_anual(t_id, "somar_investimento", investimento, id_registro)

    async def investimentos(self, t_id: int, mes: int) -> Any:
        """Locais de "Quanto vou guardar/investir?" do mês (só no modelo anual, T42)."""
        return await self._run_anual(t_id, "investimentos", mes)

    async def resumo(self, t_id: int, mes: int) -> Any:
        """Resumo do mês e total investido no ano; `None` fora do modelo anual (T42)."""
        if (await self._entry(t_id)).layout != LAYOUT_ANUAL:
            return None
        return await self._run_sheet_operation(t_id, self.writer, "resumo", mes)

    async def _run_anual(self, t_id: int, metodo: str, *args: Any) -> Any:
        """Operação que só existe no modelo anual; no layout simples, `ModeloAnualNecessario`."""
        if (await self._entry(t_id)).layout != LAYOUT_ANUAL:
            raise ModeloAnualNecessario("entradas e investimentos exigem o modelo anual")
        return await self._run_sheet_operation(t_id, self.writer, metodo, *args)

    async def append_parcelas(
        self,
        t_id: int,
        pagamento: Any,
        parcelas: list[Any],
        total_parcelas: int,
    ) -> bool:
        """Grava as parcelas de um ano na planilha atual (modelo anual)."""
        return await self._run_sheet_operation(
            t_id, self.writer, "append_parcelas", pagamento, parcelas, total_parcelas
        )

    async def _run_sheet_operation(self, t_id: int, obter: Any, metodo: str, *args: Any) -> Any:
        """Executa `metodo` do objeto da planilha numa thread, traduzindo ausência."""
        try:
            alvo = await obter(t_id)
            return await asyncio.to_thread(getattr(alvo, metodo), *args)
        except Exception as exc:
            if not is_sheet_missing_error(exc):
                raise
            self.forget(t_id)
            raise SheetMissing("planilha do usuário não existe mais") from exc

    async def _entry(self, t_id: int) -> _Entry:
        """Objetos do usuário, depois de conferir no Drive que a planilha ainda existe."""
        entry = await self._entry_em_cache(t_id)
        await self._verificar_no_drive(t_id, entry.token, entry.sheet_id)
        return entry

    async def _verificar_no_drive(self, t_id: int, token: str, sheet_id: str) -> None:
        """`SheetMissing` se a planilha foi apagada ou está na lixeira (resultado ok em cache)."""
        if self.drive is None:
            return
        agora = self._monotonic()
        anterior = self._verificado.get(t_id)
        if anterior is not None and anterior[0] == sheet_id:
            if agora - anterior[1] < self.verificacao_ttl:
                return
        estado = await self.drive.estado(token, sheet_id)
        if estado in ("apagada", "lixeira"):
            self._verificado.pop(t_id, None)
            self._cache.pop(t_id, None)
            logger.warning("Planilha do usuário %s inacessível no Drive (%s)", t_id, estado)
            raise SheetMissing(f"planilha {estado}", motivo=estado)
        if estado == "ok":
            self._verificado[t_id] = (sheet_id, agora)

    async def _entry_em_cache(self, t_id: int) -> _Entry:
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
        """Abre a planilha, detecta o layout e cria o escritor/leitor adequado."""
        try:
            spreadsheet = await asyncio.to_thread(self._open_spreadsheet, token, sheet_id)
        except gspread.exceptions.SpreadsheetNotFound as exc:
            self._cache.pop(t_id, None)
            raise SheetMissing("planilha do usuário não encontrada") from exc
        except gspread.exceptions.WorksheetNotFound as exc:
            self._cache.pop(t_id, None)
            raise SheetMissing("aba da planilha do usuário não encontrada") from exc
        except gspread.exceptions.APIError as exc:
            if _api_error_status(exc) not in (403, 404):
                raise
            self._cache.pop(t_id, None)
            raise SheetMissing("sem acesso à planilha do usuário") from exc

        try:
            layout = await asyncio.to_thread(detectar_layout, spreadsheet, self.schema)
        except Exception as exc:
            self._cache.pop(t_id, None)
            raise SheetMissing("falha ao reconhecer a planilha do usuário") from exc

        if layout == LAYOUT_ANUAL:
            ano = await asyncio.to_thread(ano_da_planilha, spreadsheet)
            return _Entry(
                token=token,
                sheet_id=sheet_id,
                writer=TemplateAnualWriter(
                    spreadsheet, ano=ano, gravados=self._gravados_anual.setdefault(sheet_id, {})
                ),
                gastos=TemplateAnualRepository(spreadsheet),
                layout=layout,
                ano=ano,
            )
        if layout == LAYOUT_DESCONHECIDO:
            self._cache.pop(t_id, None)
            raise LayoutNaoSuportado("planilha em formato não suportado")

        try:
            worksheet = await asyncio.to_thread(spreadsheet.worksheet, self.schema.aba)
        except gspread.exceptions.WorksheetNotFound as exc:
            self._cache.pop(t_id, None)
            raise SheetMissing(f"aba {self.schema.aba!r} não encontrada na planilha") from exc
        return _Entry(
            token=token,
            sheet_id=sheet_id,
            writer=PagamentoSheetWriter(worksheet, self.schema),
            gastos=GastosRepository(worksheet, self.schema),
            layout=layout,
        )

    def _open_spreadsheet(self, token: str, sheet_id: str) -> Any:
        """Abre a planilha do usuário (chamado numa thread)."""
        return self.client_factory(token).open_by_key(sheet_id)

    def _lock_for(self, t_id: int) -> asyncio.Lock:
        """Lock do usuário, criado sob demanda (sem `await` entre get e set)."""
        lock = self._locks.get(t_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[t_id] = lock
        return lock


def is_sheet_missing_error(exc: BaseException) -> bool:
    """True se `exc` (ou a cadeia) indica planilha excluída ou sem acesso.

    Percorre `__cause__` e, na falta dele, `__context__`, sem repetir exceções
    (cadeias circulares não travam).
    """
    vistos: set[int] = set()
    atual: BaseException | None = exc
    while atual is not None and id(atual) not in vistos:
        vistos.add(id(atual))
        if isinstance(
            atual, (gspread.exceptions.SpreadsheetNotFound, gspread.exceptions.WorksheetNotFound)
        ):
            return True
        if isinstance(atual, gspread.exceptions.APIError) and _api_error_status(atual) in (
            403,
            404,
        ):
            return True
        atual = atual.__cause__ if atual.__cause__ is not None else atual.__context__
    return False
