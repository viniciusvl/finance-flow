"""Virada de ano do modelo anual: cria a planilha do ano seguinte e grava parcelas (T39).

A cópia preserva abas, cabeçalhos, listas e fórmulas do arquivo atual; as tabelas de
gastos (fixos e variáveis) são limpas para o ano novo começar vazio.
Spec: specs/tasks/T39-virada-de-ano.md
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from decimal import Decimal
from typing import Any, Protocol

from app.idempotency import IdempotencyStore, executar_uma_vez
from app.sheet_creator import sheet_url
from app.sheet_template import titulo_planilha
from app.template_anual import (
    ABAS,
    FIXOS_PRIMEIRA_LINHA,
    FIXOS_ULTIMA_LINHA,
    PRIMEIRA_LINHA,
    ULTIMA_LINHA,
    TemplateAnualWriter,
)
from app.user_sheets import gspread_client

logger = logging.getLogger(__name__)

_ANO_RE = re.compile(r"\b20\d{2}\b")


class CredentialsGateway(Protocol):
    async def access_token(self, t_id: int) -> str: ...


class UsersGateway(Protocol):
    def get_sheet(self, t_id: int) -> str | None: ...

    def get_sheet_ano(self, t_id: int, ano: int) -> str | None: ...

    def set_sheet_ano(self, t_id: int, ano: int, sheet_id: str) -> None: ...


def titulo_com_ano(titulo: str, ano: int) -> str:
    """Nome do arquivo do ano: sempre "ANO - Controle de gastos" (padrão do dono, T41).

    `titulo` (nome da planilha atual) é mantido na assinatura por compatibilidade.
    """
    del titulo
    return titulo_planilha(ano)


class PlanilhaEmCriacao(Exception):
    """Outra chamada já está criando a planilha deste ano (chave de idempotência)."""


class AnnualSheetCloner:
    """Copia o modelo anual do usuário para outro ano e grava as parcelas nele."""

    def __init__(
        self,
        credentials: CredentialsGateway,
        users: UsersGateway,
        client_factory: Any = gspread_client,
        idempotency: IdempotencyStore | None = None,
    ) -> None:
        self.credentials = credentials
        self.users = users
        self.client_factory = client_factory
        self.idempotency = idempotency
        # Um lock por usuário: dois pedidos simultâneos não copiam a planilha duas vezes.
        self._locks: dict[int, asyncio.Lock] = {}
        # Cópias já registradas cuja limpeza falhou: a retentativa termina a limpeza nelas
        # em vez de copiar de novo.
        self._limpeza_pendente: dict[tuple[int, int], str] = {}

    async def criar_para_ano(self, t_id: int, ano: int) -> tuple[str, str]:
        """Copia a planilha atual para `ano`, limpa os gastos e devolve `(id, url)`."""
        async with self._lock_for(t_id):
            sheet_id = await self._criar_uma_vez(t_id, ano)
        return sheet_id, sheet_url(sheet_id)

    async def garantir_para_ano(self, t_id: int, ano: int) -> tuple[str, str | None]:
        """Devolve `(sheet_id, url_nova)`; a URL só vem quando acabou de criar.

        `PlanilhaEmCriacao` quando outra chamada (outro processo) está criando agora.
        """
        async with self._lock_for(t_id):
            existente = self.users.get_sheet_ano(t_id, ano)
            if existente is not None and self._limpeza_pendente.get((t_id, ano)) != existente:
                return existente, None
            sheet_id = await self._criar_uma_vez(t_id, ano)
            return sheet_id, sheet_url(sheet_id)

    async def _criar_uma_vez(self, t_id: int, ano: int) -> str:
        """Cria a cópia do ano protegida pela chave de idempotência `ano:{t_id}:{ano}`."""
        execucao = await executar_uma_vez(
            self.idempotency,
            f"ano:{t_id}:{ano}",
            t_id,
            lambda: self._criar(t_id, ano),
            ainda_valido=lambda resultado: self.users.get_sheet_ano(t_id, ano) == resultado,
        )
        if execucao.em_andamento:
            raise PlanilhaEmCriacao(f"planilha de {ano} sendo criada")
        assert execucao.resultado is not None
        return execucao.resultado

    async def _criar(self, t_id: int, ano: int) -> str:
        """Copia (ou retoma a limpeza da cópia já registrada) e devolve o id da planilha."""
        token = await self.credentials.access_token(t_id)
        client = self.client_factory(token)
        pendente = self._limpeza_pendente.get((t_id, ano))
        if pendente is not None and self.users.get_sheet_ano(t_id, ano) == pendente:
            nova = await asyncio.to_thread(client.open_by_key, pendente)
            logger.info("Retomando a limpeza da planilha de %s do usuário %s", ano, t_id)
        else:
            origem_id = self.users.get_sheet(t_id)
            if origem_id is None:
                raise RuntimeError("usuário sem planilha para copiar")
            origem = await asyncio.to_thread(client.open_by_key, origem_id)
            titulo = titulo_com_ano(getattr(origem, "title", ""), ano)
            nova = await asyncio.to_thread(client.copy, origem_id, titulo)
            # Registra logo após a cópia: uma falha na limpeza não deixa cópia órfã e a
            # retentativa só termina a limpeza.
            self.users.set_sheet_ano(t_id, ano, nova.id)
            self._limpeza_pendente[(t_id, ano)] = nova.id
        await asyncio.to_thread(self._limpar_gastos, nova)
        self._limpeza_pendente.pop((t_id, ano), None)
        logger.info("Planilha de %s criada para o usuário %s", ano, t_id)
        return nova.id

    def _lock_for(self, t_id: int) -> asyncio.Lock:
        """Lock do usuário, criado sob demanda (sem `await` entre get e set)."""
        lock = self._locks.get(t_id)
        if lock is None:
            lock = self._locks[t_id] = asyncio.Lock()
        return lock

    async def gravar_parcelas(
        self,
        t_id: int,
        sheet_id: str,
        ano: int,
        pagamento: Any,
        parcelas: list[tuple[date, Decimal]],
        total_parcelas: int,
    ) -> bool:
        """Grava as parcelas daquele ano na planilha indicada."""
        token = await self.credentials.access_token(t_id)
        spreadsheet = await asyncio.to_thread(self.client_factory(token).open_by_key, sheet_id)
        writer = TemplateAnualWriter(spreadsheet, ano=ano)
        return await asyncio.to_thread(writer.append_parcelas, pagamento, parcelas, total_parcelas)

    @staticmethod
    def _limpar_gastos(spreadsheet: Any) -> None:
        """Limpa as duas tabelas de gastos de cada aba mensal (mantém o modelo)."""
        for aba in ABAS.values():
            worksheet = spreadsheet.worksheet(aba)
            worksheet.batch_clear(
                [
                    f"K{FIXOS_PRIMEIRA_LINHA}:Q{FIXOS_ULTIMA_LINHA}",
                    f"K{PRIMEIRA_LINHA}:Q{ULTIMA_LINHA}",
                ]
            )
