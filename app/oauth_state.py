"""Estados do login OAuth do Google (PKCE) no SQLite do app.

O `code_verifier` é sempre cifrado com `TokenCipher` e cada state vale uma única vez.
Spec: specs/tasks/T22-oauth-google.md
"""

import secrets
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from app.crypto import TokenCipher

_CREATE_OAUTH_STATES = """
CREATE TABLE IF NOT EXISTS oauth_states (
    state TEXT PRIMARY KEY,
    t_id INTEGER NOT NULL,
    code_verifier BLOB NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL
)
"""

_TTL_SECONDS = 600
# Gera o state; o mesmo tamanho usado no protocolo (token_urlsafe(32)).
_STATE_BYTES = 32


@dataclass(frozen=True)
class StateInfo:
    """Dados de um state ainda válido."""

    state: str
    t_id: int
    code_verifier: str = field(repr=False)
    expires_at: float


class OAuthStateStore:
    """Guarda states de login com uso único e expiração."""

    def __init__(
        self,
        db_path: str,
        cipher: TokenCipher,
        clock: Callable[[], float] = time.time,
        ttl_seconds: int = _TTL_SECONDS,
    ) -> None:
        self.db_path = db_path
        self.cipher = cipher
        self.clock = clock
        self.ttl_seconds = ttl_seconds

    def init(self) -> None:
        """Cria o diretório e a tabela (idempotente)."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(_CREATE_OAUTH_STATES)

    def create(self, t_id: int, code_verifier: str) -> str:
        """Cria um state novo e devolve o valor opaco.

        O link novo substitui os anteriores: os states ainda abertos da mesma pessoa são
        invalidados (marcados como usados) na mesma transação (T40).
        """
        state = secrets.token_urlsafe(_STATE_BYTES)
        agora = self.clock()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "UPDATE oauth_states SET used_at = ? WHERE t_id = ? AND used_at IS NULL",
                (agora, t_id),
            )
            conn.execute(
                "INSERT INTO oauth_states "
                "(state, t_id, code_verifier, created_at, expires_at, used_at) "
                "VALUES (?, ?, ?, ?, ?, NULL)",
                (
                    state,
                    t_id,
                    self.cipher.encrypt(code_verifier),
                    agora,
                    agora + self.ttl_seconds,
                ),
            )
        return state

    def peek(self, state: str) -> StateInfo | None:
        """Lê o state sem consumi-lo; `None` se inexistente, vencido ou usado."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT state, t_id, code_verifier, expires_at FROM oauth_states "
                "WHERE state = ? AND used_at IS NULL AND expires_at > ?",
                (state, self.clock()),
            ).fetchone()
        return None if row is None else self._to_info(row)

    def consume(self, state: str) -> StateInfo | None:
        """Consome o state de forma atômica; só um chamador recebe o registro."""
        agora = self.clock()
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "UPDATE oauth_states SET used_at = ? "
                "WHERE state = ? AND used_at IS NULL AND expires_at > ?",
                (agora, state, agora),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT state, t_id, code_verifier, expires_at FROM oauth_states WHERE state = ?",
                (state,),
            ).fetchone()
        return None if row is None else self._to_info(row)

    def purge_expired(self) -> int:
        """Apaga states vencidos e já usados; devolve quantos foram removidos."""
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "DELETE FROM oauth_states WHERE expires_at <= ? OR used_at IS NOT NULL",
                (self.clock(),),
            )
        return cursor.rowcount

    def _to_info(self, row: tuple) -> StateInfo:
        state, t_id, code_blob, expires_at = row
        return StateInfo(
            state=state,
            t_id=t_id,
            code_verifier=self.cipher.decrypt(code_blob),
            expires_at=expires_at,
        )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10)
