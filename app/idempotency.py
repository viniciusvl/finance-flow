"""Chaves de idempotência para as ações que criam planilhas no Google (SQLite do app).

Toques duplos/triplos no mesmo botão, dois cliques no "Criar planilha" ou o mesmo comando
repetido mapeiam para a mesma chave: só quem reserva a chave cria a planilha; os demais
recebem "já estou criando" (em andamento) ou o resultado já pronto (concluído).
Datas em epoch, no padrão do `SetupSessionStore`.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_CREATE_IDEMPOTENCY_KEYS = """
CREATE TABLE IF NOT EXISTS idempotency_keys (
    chave TEXT PRIMARY KEY,
    t_id INTEGER NOT NULL,
    estado TEXT NOT NULL,
    resultado TEXT,
    criado_em REAL NOT NULL
)
"""

EM_ANDAMENTO = "em_andamento"
CONCLUIDO = "concluido"

# Chaves concluídas valem por 24h; depois disso, a limpeza de hora em hora apaga.
_TTL_SECONDS = 24 * 3600
# Reserva "em andamento" mais velha que isso é de um processo que caiu no meio: outra
# chamada pode assumir (senão a pessoa ficaria bloqueada até a limpeza).
_RESERVA_ORFA_SECONDS = 600


@dataclass(frozen=True)
class Reserva:
    """Resultado de `reservar`: se esta chamada é a dona e o estado atual da chave."""

    dono: bool
    estado: str
    resultado: str | None = None


class IdempotencyStore:
    """Guarda as chaves de idempotência (reserva atômica com `INSERT OR IGNORE`)."""

    def __init__(
        self,
        db_path: str,
        clock: Callable[[], float] = time.time,
        ttl_seconds: float = _TTL_SECONDS,
        reserva_orfa_seconds: float = _RESERVA_ORFA_SECONDS,
    ) -> None:
        self.db_path = db_path
        self.clock = clock
        self.ttl_seconds = ttl_seconds
        self.reserva_orfa_seconds = reserva_orfa_seconds

    def init(self) -> None:
        """Cria o diretório e a tabela (idempotente)."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(_CREATE_IDEMPOTENCY_KEYS)

    def reservar(self, chave: str, t_id: int) -> Reserva:
        """Reserva `chave` para esta chamada; se já existir, devolve o estado dela."""
        agora = self.clock()
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO idempotency_keys (chave, t_id, estado, resultado, "
                "criado_em) VALUES (?, ?, ?, NULL, ?)",
                (chave, t_id, EM_ANDAMENTO, agora),
            )
            if cursor.rowcount == 1:
                return Reserva(dono=True, estado=EM_ANDAMENTO)
            # Reserva órfã (processo caiu no meio): assume, renovando o horário.
            cursor = conn.execute(
                "UPDATE idempotency_keys SET criado_em = ?, t_id = ? "
                "WHERE chave = ? AND estado = ? AND criado_em < ?",
                (agora, t_id, chave, EM_ANDAMENTO, agora - self.reserva_orfa_seconds),
            )
            if cursor.rowcount == 1:
                return Reserva(dono=True, estado=EM_ANDAMENTO)
            row = conn.execute(
                "SELECT estado, resultado FROM idempotency_keys WHERE chave = ?", (chave,)
            ).fetchone()
        if row is None:  # pragma: no cover - apagada entre o INSERT e o SELECT
            return self.reservar(chave, t_id)
        return Reserva(dono=False, estado=row[0], resultado=row[1])

    def consultar(self, chave: str) -> Reserva | None:
        """Estado atual da chave (sem reservar), ou `None` se não existir."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT estado, resultado FROM idempotency_keys WHERE chave = ?", (chave,)
            ).fetchone()
        return None if row is None else Reserva(dono=False, estado=row[0], resultado=row[1])

    def concluir(self, chave: str, resultado: str) -> None:
        """Marca a chave como concluída, guardando o resultado (ex.: o id da planilha)."""
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE idempotency_keys SET estado = ?, resultado = ? WHERE chave = ?",
                (CONCLUIDO, resultado, chave),
            )

    def liberar(self, chave: str) -> None:
        """Apaga a chave (falha na ação): a pessoa pode tentar de novo."""
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM idempotency_keys WHERE chave = ?", (chave,))

    def purge_expired(self) -> int:
        """Apaga chaves mais velhas que o TTL; devolve quantas foram removidas."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "DELETE FROM idempotency_keys WHERE criado_em < ?",
                (self.clock() - self.ttl_seconds,),
            )
        return cursor.rowcount

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)


@dataclass(frozen=True)
class Execucao:
    """O que aconteceu em `executar_uma_vez`.

    `estado`: ``"executado"`` (esta chamada criou), ``EM_ANDAMENTO`` (outra chamada está
    criando agora) ou ``CONCLUIDO`` (já foi feito; `resultado` é o de antes).
    """

    estado: str
    resultado: str | None = None

    @property
    def em_andamento(self) -> bool:
        return self.estado == EM_ANDAMENTO


EXECUTADO = "executado"


async def executar_uma_vez(
    store: IdempotencyStore | None,
    chave: str,
    t_id: int,
    acao: Callable[[], Awaitable[str]],
    ainda_valido: Callable[[str | None], bool] | None = None,
) -> Execucao:
    """Executa `acao` uma única vez por `chave`.

    Quem reserva a chave executa e marca como concluída (falha libera a chave e propaga a
    exceção). Quem chega depois recebe o estado: em andamento ou concluído (com o resultado).
    Um resultado concluído que `ainda_valido` rejeita (ex.: planilha trocada depois) é
    descartado e a ação roda de novo. Sem `store`, apenas executa a ação.
    """
    if store is None:
        return Execucao(EXECUTADO, await acao())
    reserva = store.reservar(chave, t_id)
    if (
        not reserva.dono
        and reserva.estado == CONCLUIDO
        and ainda_valido is not None
        and not ainda_valido(reserva.resultado)
    ):
        store.liberar(chave)
        reserva = store.reservar(chave, t_id)
    if not reserva.dono:
        logger.info("Ação já %s para o usuário %s", reserva.estado, t_id)
        return Execucao(reserva.estado, reserva.resultado)
    try:
        resultado = await acao()
    except BaseException:
        store.liberar(chave)
        raise
    store.concluir(chave, resultado)
    return Execucao(EXECUTADO, resultado)
