"""Memória curta de conversa por chat (SQLite).

Cabeça fixa (resumo estruturado) + cauda recente (turnos literais), com expiração por
inatividade. Esta task entrega apenas o armazenamento.

Spec: specs/tasks/T30-memoria-conversa.md
"""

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
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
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
        """Turnos do chat em ordem crescente de `id`."""
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT id, chat_id, role, text, created_at FROM conversation_turns "
                "WHERE chat_id = ? ORDER BY id",
                (chat_id,),
            ).fetchall()
        return [Turn(*row) for row in rows]

    def reset(self, chat_id: int) -> bool:
        """Apaga turnos e resumo do chat; `True` se havia algo."""
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            turns = conn.execute("DELETE FROM conversation_turns WHERE chat_id = ?", (chat_id,))
            summaries = conn.execute(
                "DELETE FROM conversation_summaries WHERE chat_id = ?", (chat_id,)
            )
        return turns.rowcount > 0 or summaries.rowcount > 0

    def _truncate(self, text: str) -> str:
        """Corta textos longos mantendo o tamanho final em `max_chars`."""
        if len(text) <= self.max_chars:
            return text
        return text[: self.max_chars - 1] + "…"
