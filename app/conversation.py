"""Memória curta de conversa por chat (SQLite).

Cabeça fixa (resumo estruturado) + cauda recente (turnos literais), com expiração por
inatividade. Esta task entrega apenas o armazenamento.

Spec: specs/tasks/T30-memoria-conversa.md
"""

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

_ROLES = frozenset({"user", "assistant"})

_CREATE_TURNS = """
CREATE TABLE IF NOT EXISTS conversation_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at REAL NOT NULL
)
"""

_CREATE_TURNS_INDEX = """
CREATE INDEX IF NOT EXISTS idx_conversation_turns_chat_id
ON conversation_turns (chat_id)
"""

_CREATE_SUMMARIES = """
CREATE TABLE IF NOT EXISTS conversation_summaries (
    chat_id INTEGER PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at REAL NOT NULL
)
"""


@dataclass(frozen=True)
class Turn:
    """Uma troca de mensagem (usuário ou assistente) de um chat."""

    id: int
    chat_id: int
    role: str
    text: str
    created_at: float


@dataclass(frozen=True)
class Summary:
    """Resumo estruturado do que veio antes na conversa."""

    topico: str = ""
    periodo_em_foco: str = ""
    filtros: str = ""
    pagamento_em_edicao: str = ""
    preferencias: str = ""
    fatos: tuple[str, ...] = ()

    def is_empty(self) -> bool:
        """Indica se todos os campos estão vazios."""
        return not (
            self.topico
            or self.periodo_em_foco
            or self.filtros
            or self.pagamento_em_edicao
            or self.preferencias
            or self.fatos
        )

    def to_text(self) -> str:
        """Renderiza em pt-BR, uma linha por campo não vazio."""
        linhas: list[str] = []
        for rotulo, valor in (
            ("Tópico", self.topico),
            ("Período em foco", self.periodo_em_foco),
            ("Filtros", self.filtros),
            ("Pagamento em edição", self.pagamento_em_edicao),
            ("Preferências", self.preferencias),
        ):
            if valor:
                linhas.append(f"{rotulo}: {valor}")
        fatos = [f"- {fato}" for fato in self.fatos if fato]
        if fatos:
            linhas.append("Fatos:")
            linhas.extend(fatos)
        return "\n".join(linhas)

    def to_dict(self) -> dict:
        """Serializa para JSON (ida e volta com `from_dict`)."""
        return {
            "topico": self.topico,
            "periodo_em_foco": self.periodo_em_foco,
            "filtros": self.filtros,
            "pagamento_em_edicao": self.pagamento_em_edicao,
            "preferencias": self.preferencias,
            "fatos": list(self.fatos),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Summary":
        """Reconstrói o resumo, ignorando chaves desconhecidas."""
        return cls(
            topico=data.get("topico", ""),
            periodo_em_foco=data.get("periodo_em_foco", ""),
            filtros=data.get("filtros", ""),
            pagamento_em_edicao=data.get("pagamento_em_edicao", ""),
            preferencias=data.get("preferencias", ""),
            fatos=tuple(data.get("fatos", ())),
        )


class ConversationStore:
    """Persiste turnos e resumos de conversa por `chat_id`."""

    def __init__(
        self,
        db_path: str,
        clock: Callable[[], float] = time.time,
        ttl_seconds: int = 6 * 3600,
        max_chars: int = 2000,
    ) -> None:
        self.db_path = db_path
        self.clock = clock
        self.ttl_seconds = ttl_seconds
        self.max_chars = max_chars

    def init(self) -> None:
        """Cria diretório, tabelas e índice (idempotente)."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(_CREATE_TURNS)
            conn.execute(_CREATE_TURNS_INDEX)
            conn.execute(_CREATE_SUMMARIES)

    def add(self, chat_id: int, role: str, text: str) -> Turn:
        """Grava uma troca e devolve o turno criado."""
        if role not in _ROLES:
            raise ValueError(f"role inválido: {role!r}")
        if not text.strip():
            raise ValueError("texto vazio")
        text = self._truncate(text)
        created_at = self.clock()
        with closing(self._connect()) as conn, conn:
            self._expire_if_inactive(conn, chat_id, created_at)
            cursor = conn.execute(
                "INSERT INTO conversation_turns (chat_id, role, text, created_at) "
                "VALUES (?, ?, ?, ?)",
                (chat_id, role, text, created_at),
            )
            turn_id = int(cursor.lastrowid)
        return Turn(
            id=turn_id,
            chat_id=chat_id,
            role=role,
            text=text,
            created_at=created_at,
        )

    def turns(self, chat_id: int) -> list[Turn]:
        """Turnos do chat em ordem crescente de `id`, após expirar se inativo."""
        now = self.clock()
        with closing(self._connect()) as conn, conn:
            self._expire_if_inactive(conn, chat_id, now)
            rows = conn.execute(
                "SELECT id, chat_id, role, text, created_at FROM conversation_turns "
                "WHERE chat_id = ? ORDER BY id",
                (chat_id,),
            ).fetchall()
        return [Turn(*row) for row in rows]

    def summary(self, chat_id: int) -> Summary | None:
        """Resumo estruturado do chat, após expirar se inativo."""
        now = self.clock()
        with closing(self._connect()) as conn, conn:
            self._expire_if_inactive(conn, chat_id, now)
            row = conn.execute(
                "SELECT data FROM conversation_summaries WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        if row is None:
            return None
        return Summary.from_dict(json.loads(row[0]))

    def compact(self, chat_id: int, summary: Summary, upto_id: int) -> None:
        """Grava o resumo (substituindo o anterior) e apaga turnos com `id <= upto_id`."""
        now = self.clock()
        data = json.dumps(summary.to_dict(), ensure_ascii=False)
        with closing(self._connect()) as conn, conn:
            self._expire_if_inactive(conn, chat_id, now)
            conn.execute(
                "INSERT INTO conversation_summaries (chat_id, data, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET data = excluded.data, "
                "updated_at = excluded.updated_at",
                (chat_id, data, now),
            )
            conn.execute(
                "DELETE FROM conversation_turns WHERE chat_id = ? AND id <= ?",
                (chat_id, upto_id),
            )

    def reset(self, chat_id: int) -> bool:
        """Apaga turnos e resumo do chat; `True` se havia algo."""
        with closing(self._connect()) as conn, conn:
            turns = conn.execute("DELETE FROM conversation_turns WHERE chat_id = ?", (chat_id,))
            summaries = conn.execute(
                "DELETE FROM conversation_summaries WHERE chat_id = ?", (chat_id,)
            )
        return turns.rowcount > 0 or summaries.rowcount > 0

    def last_activity(self, chat_id: int) -> float | None:
        """Maior instante de atividade (turno ou resumo), `None` se não houver nada."""
        now = self.clock()
        with closing(self._connect()) as conn, conn:
            self._expire_if_inactive(conn, chat_id, now)
            return self._raw_last_activity(conn, chat_id)

    def purge_expired(self) -> int:
        """Apaga todas as conversas inativas; devolve quantos chats foram apagados."""
        now = self.clock()
        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                "SELECT chat_id FROM conversation_turns "
                "UNION SELECT chat_id FROM conversation_summaries"
            ).fetchall()
            expired = [
                chat_id
                for (chat_id,) in rows
                if (last := self._raw_last_activity(conn, chat_id)) is not None
                and now - last > self.ttl_seconds
            ]
            for chat_id in expired:
                self._delete(conn, chat_id)
        return len(expired)

    def _connect(self) -> sqlite3.Connection:
        """Abre uma conexão com o banco da conversa."""
        return sqlite3.connect(self.db_path)

    def _expire_if_inactive(self, conn: sqlite3.Connection, chat_id: int, now: float) -> bool:
        """Apaga a conversa inteira se estiver inativa além de `ttl_seconds`."""
        last = self._raw_last_activity(conn, chat_id)
        if last is None or now - last <= self.ttl_seconds:
            return False
        self._delete(conn, chat_id)
        return True

    def _raw_last_activity(self, conn: sqlite3.Connection, chat_id: int) -> float | None:
        """Última atividade sem aplicar expiração."""
        turns_row = conn.execute(
            "SELECT MAX(created_at) FROM conversation_turns WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        summary_row = conn.execute(
            "SELECT updated_at FROM conversation_summaries WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        values = [
            value
            for value in (
                turns_row[0] if turns_row else None,
                summary_row[0] if summary_row else None,
            )
            if value is not None
        ]
        return max(values) if values else None

    def _delete(self, conn: sqlite3.Connection, chat_id: int) -> None:
        """Apaga turnos e resumo do chat na conexão recebida."""
        conn.execute("DELETE FROM conversation_turns WHERE chat_id = ?", (chat_id,))
        conn.execute("DELETE FROM conversation_summaries WHERE chat_id = ?", (chat_id,))

    def _truncate(self, text: str) -> str:
        """Corta textos longos mantendo o tamanho final em `max_chars`."""
        if len(text) <= self.max_chars:
            return text
        return text[: self.max_chars - 1] + "…"
