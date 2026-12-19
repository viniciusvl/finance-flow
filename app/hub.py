"""Hub de sistemas: um só bot do Telegram com Finanças (este app) e Calendário (calendar-flow).

O finance-flow é dono do webhook. Cada pessoa tem um modo ativo (``financas`` por padrão):
- ``/calendario`` (``/agendamentos``, ``/bot_calendario``) muda para o Calendário e repassa o
  comando para o calendar-flow, que responde com as boas-vindas dele;
- ``/financas`` (``/bot_financas``) volta para Finanças e mostra a ajuda daqui;
- no modo Calendário, toda mensagem vai para o calendar-flow (``POST /hub/update`` com o header
  ``X-Hub-Secret``); callbacks ``cal:`` vão para lá em qualquer modo.

O calendar-flow responde direto ao Telegram (mesmo token), com o prefixo "📅 Calendário".
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable
from typing import Any, Protocol

import httpx

from app.messages import MSG_CALENDARIO_INDISPONIVEL

logger = logging.getLogger(__name__)

MODO_FINANCAS = "financas"
MODO_CALENDARIO = "calendario"

COMANDOS_CALENDARIO = frozenset({"/calendario", "/agendamentos", "/bot_calendario"})
COMANDOS_FINANCAS = frozenset({"/financas", "/bot_financas"})
PREFIXO_CALLBACK_CALENDARIO = "cal:"
HUB_SECRET_HEADER = "X-Hub-Secret"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS modo_usuario (
    t_id INTEGER PRIMARY KEY,
    modo TEXT NOT NULL
)
"""


class UpdateHandler(Protocol):
    async def handle_update(self, update: dict[str, Any]) -> None: ...


class ModoStore:
    """Modo ativo de cada pessoa (persistido no SQLite)."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def init(self) -> None:
        with self._conn() as conn:
            conn.execute(_SCHEMA)

    def get(self, t_id: int) -> str:
        with self._conn() as conn:
            row = conn.execute("SELECT modo FROM modo_usuario WHERE t_id = ?", (t_id,)).fetchone()
        return row[0] if row else MODO_FINANCAS

    def set(self, t_id: int, modo: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO modo_usuario (t_id, modo) VALUES (?, ?) "
                "ON CONFLICT(t_id) DO UPDATE SET modo = excluded.modo",
                (t_id, modo),
            )


def _comando(texto: str) -> str | None:
    partes = texto.strip().split()
    if not partes or not partes[0].startswith("/"):
        return None
    return partes[0].split("@", 1)[0].lower()


def _origem(update: dict[str, Any]) -> tuple[int | None, int | None, str, str | None]:
    """(t_id, chat_id, texto, callback_data) do update."""
    callback = update.get("callback_query")
    if isinstance(callback, dict):
        user = callback.get("from") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        return user.get("id"), chat.get("id"), "", callback.get("data")
    message = update.get("message")
    if isinstance(message, dict):
        user = message.get("from") or {}
        chat = message.get("chat") or {}
        return user.get("id"), chat.get("id"), message.get("text") or "", None
    return None, None, "", None


class HubRouter:
    """Envolve o BotService de Finanças e encaminha o modo Calendário ao calendar-flow."""

    def __init__(
        self,
        financas: UpdateHandler,
        modos: ModoStore,
        calendario_url: str,
        segredo: str,
        permitidos: Iterable[int] = (),
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.financas = financas
        self.modos = modos
        self.calendario_url = calendario_url
        self.segredo = segredo
        self.permitidos = frozenset(permitidos)
        self._http = http
        self._owns_http = http is None

    def __getattr__(self, nome: str) -> Any:
        # telegram, router, aclose... continuam acessíveis como no BotService.
        return getattr(self.financas, nome)

    @property
    def calendario_ativo(self) -> bool:
        return bool(self.calendario_url and self.segredo)

    def _autorizado(self, t_id: int | None) -> bool:
        return t_id is not None and (not self.permitidos or t_id in self.permitidos)

    async def handle_update(self, update: dict[str, Any]) -> None:
        t_id, chat_id, texto, callback = _origem(update)
        if not self._autorizado(t_id):
            # Quem não é autorizado recebe a resposta padrão de Finanças.
            await self.financas.handle_update(update)
            return
        comando = _comando(texto)

        if comando in COMANDOS_FINANCAS:
            self.modos.set(t_id, MODO_FINANCAS)
            await self.financas.handle_update(_com_texto(update, "/help"))
            return
        if comando in COMANDOS_CALENDARIO:
            if not self.calendario_ativo:
                await self._avisar(chat_id)
                return
            self.modos.set(t_id, MODO_CALENDARIO)
            await self._encaminhar(update, chat_id)
            return
        if callback is not None and callback.startswith(PREFIXO_CALLBACK_CALENDARIO):
            await self._encaminhar(update, chat_id)
            return
        if callback is None and self.modos.get(t_id) == MODO_CALENDARIO:
            if self.calendario_ativo:
                await self._encaminhar(update, chat_id)
                return
            self.modos.set(t_id, MODO_FINANCAS)
        await self.financas.handle_update(update)

    async def _encaminhar(self, update: dict[str, Any], chat_id: int | None) -> None:
        http = self._cliente()
        try:
            resposta = await http.post(
                self.calendario_url,
                json=update,
                headers={HUB_SECRET_HEADER: self.segredo},
                timeout=10,
            )
            if resposta.status_code == 200:
                return
            logger.warning("calendar-flow respondeu %s", resposta.status_code)
        except httpx.HTTPError as exc:
            logger.warning("Falha ao repassar ao calendar-flow: %s", type(exc).__name__)
        await self._avisar(chat_id)

    async def _avisar(self, chat_id: int | None) -> None:
        telegram = getattr(self.financas, "telegram", None)
        if telegram is None or chat_id is None:
            return
        try:
            await telegram.send_message(chat_id, MSG_CALENDARIO_INDISPONIVEL)
        except Exception:  # noqa: BLE001 - aviso é acessório
            logger.warning("Falha ao avisar que o calendário está indisponível")

    def _cliente(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient()
        return self._http

    async def aclose(self) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
        fechar = getattr(self.financas, "aclose", None)
        if fechar is not None:
            await fechar()


def _com_texto(update: dict[str, Any], texto: str) -> dict[str, Any]:
    """Cópia do update com outro texto (usado para mostrar a ajuda ao voltar a Finanças)."""
    copia = dict(update)
    message = dict(copia.get("message") or {})
    message["text"] = texto
    copia["message"] = message
    return copia
