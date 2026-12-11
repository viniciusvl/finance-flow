"""Sessões de uso único da tela "Criar planilha" no SQLite do app.

Cada token vale uma única vez e expira; datas em epoch, no padrão do `OAuthStateStore`.
Spec: specs/tasks/T23-rotas-login.md
"""

import secrets
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

_CREATE_SETUP_SESSIONS = """
CREATE TABLE IF NOT EXISTS setup_sessions (
    token TEXT PRIMARY KEY,
    t_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL
)
"""

_TTL_SECONDS = 1800
# Mesmo tamanho do `token_urlsafe(32)` usado nos demais tokens opacos.
_TOKEN_BYTES = 32


@dataclass(frozen=True)
class SessionInfo:
    """Dados de uma sessão de criação de planilha ainda válida."""

    token: str
    t_id: int
    expires_at: float


class SetupSessionStore:
    """Guarda tokens de sessão com uso único e expiração."""

    def __init__(
        self,
        db_path: str,
        clock: Callable[[], float] = time.time,
        ttl_seconds: int = _TTL_SECONDS,
    ) -> None:
        self.db_path = db_path
        self.clock = clock
        self.ttl_seconds = ttl_seconds

    def init(self) -> None:
        """Cria o diretório e a tabela (idempotente)."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(_CREATE_SETUP_SESSIONS)

    def create(self, t_id: int) -> str:
        """Cria uma sessão nova e devolve o token opaco."""
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        agora = self.clock()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO setup_sessions "
                "(token, t_id, created_at, expires_at, used_at) "
                "VALUES (?, ?, ?, ?, NULL)",
                (token, t_id, agora, agora + self.ttl_seconds),
            )
        return token

    def peek(self, token: str) -> SessionInfo | None:
        """Lê a sessão sem consumi-la; `None` se inexistente, vencida ou usada."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT token, t_id, expires_at FROM setup_sessions "
                "WHERE token = ? AND used_at IS NULL AND expires_at > ?",
                (token, self.clock()),
            ).fetchone()
        return None if row is None else self._to_info(row)

    def consume(self, token: str) -> SessionInfo | None:
        """Consome a sessão de forma atômica; só um chamador recebe o registro."""
        agora = self.clock()
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "UPDATE setup_sessions SET used_at = ? "
                "WHERE token = ? AND used_at IS NULL AND expires_at > ?",
                (agora, token, agora),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT token, t_id, expires_at FROM setup_sessions WHERE token = ?",
                (token,),
            ).fetchone()
        return None if row is None else self._to_info(row)

    def purge_expired(self) -> int:
        """Apaga sessões vencidas e já usadas; devolve quantas foram removidas."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "DELETE FROM setup_sessions WHERE expires_at <= ? OR used_at IS NOT NULL",
                (self.clock(),),
            )
        return cursor.rowcount

    def _to_info(self, row: tuple) -> SessionInfo:
        token, t_id, expires_at = row
        return SessionInfo(token=token, t_id=t_id, expires_at=expires_at)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)
