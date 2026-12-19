"""Lembrete do dia 1: pergunta a cada pessoa se ela tem entradas para registrar (T42).

Um laço assíncrono no lifespan do FastAPI acorda a cada poucos minutos. No dia 1 de cada mês,
a partir das 09:00 (America/Sao_Paulo), manda o lembrete para cada pessoa com conta Google
conectada e planilha. A chave `lembrete:{t_id}:{AAAA-MM}` da `IdempotencyStore` garante uma
mensagem por pessoa por mês, mesmo com o processo reiniciando.
Spec: specs/tasks/T42-entradas-investimentos-saldo.md
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.idempotency import EXECUTADO, IdempotencyStore, executar_uma_vez
from app.messages import MSG_LEMBRETE_ENTRADAS
from app.template_anual import MESES

logger = logging.getLogger(__name__)

HORA_LEMBRETE = 9
INTERVALO_SEGUNDOS = 300.0


def chave_lembrete(t_id: int, agora: datetime) -> str:
    """`lembrete:{t_id}:{AAAA-MM}`."""
    return f"lembrete:{t_id}:{agora:%Y-%m}"


def texto_lembrete(mes: int) -> str:
    """ "📥 Começou janeiro! ..." (nome do mês em minúsculas, como no meio da frase)."""
    return MSG_LEMBRETE_ENTRADAS.format(mes=MESES[mes].lower())


class LembreteEntradas:
    """Manda o lembrete do dia 1 uma vez por pessoa por mês."""

    def __init__(
        self,
        telegram: Any,
        users: Any,
        idempotency: IdempotencyStore,
        timezone: str = "America/Sao_Paulo",
        clock: Callable[[], datetime] | None = None,
        permitidos: Iterable[int] | None = None,
        intervalo: float = INTERVALO_SEGUNDOS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.telegram = telegram
        self.users = users
        self.idempotency = idempotency
        self.tz = ZoneInfo(timezone)
        self.clock = clock if clock is not None else (lambda: datetime.now(self.tz))
        # Só quem pode usar o bot recebe o lembrete (mesma lista do `BotService`).
        self.permitidos = set(permitidos) if permitidos is not None else None
        self.intervalo = intervalo
        self.sleep = sleep

    def _agora(self) -> datetime:
        agora = self.clock()
        return agora.astimezone(self.tz) if agora.tzinfo is not None else agora

    def e_hora(self, agora: datetime) -> bool:
        """Dia 1, a partir das 09:00 (horário de Brasília)."""
        return agora.day == 1 and agora.hour >= HORA_LEMBRETE

    async def verificar(self) -> int:
        """Uma rodada: manda os lembretes que faltam; devolve quantos foram enviados agora."""
        agora = self._agora()
        if not self.e_hora(agora):
            return 0
        enviados = 0
        for t_id in await asyncio.to_thread(self.users.list_conectados):
            if self.permitidos is not None and t_id not in self.permitidos:
                continue
            if await self._enviar(t_id, agora):
                enviados += 1
        return enviados

    async def _enviar(self, t_id: int, agora: datetime) -> bool:
        """Manda o lembrete de uma pessoa; falha só gera log (e tenta de novo na próxima)."""
        texto = texto_lembrete(agora.month)

        async def mandar() -> str:
            await self.telegram.send_message(t_id, texto)
            return "enviado"

        try:
            execucao = await executar_uma_vez(
                self.idempotency, chave_lembrete(t_id, agora), t_id, mandar
            )
        except Exception:  # noqa: BLE001 - uma pessoa não impede as outras
            logger.warning("Falha ao mandar o lembrete do dia 1 para o usuário %s", t_id)
            return False
        if execucao.estado == EXECUTADO:
            logger.info("Lembrete do dia 1 enviado para o usuário %s", t_id)
            return True
        return False

    async def rodar(self) -> None:
        """Laço do agendador: espera o intervalo e confere de novo (até ser cancelado)."""
        while True:
            await self.sleep(self.intervalo)
            try:
                await self.verificar()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - o agendador nunca para por uma falha
                logger.exception("Falha na rodada do lembrete do dia 1")
