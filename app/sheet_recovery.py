"""Planilha excluída: avisar a pessoa e oferecer criar de novo.

Spec: specs/tasks/T29-planilha-excluida.md
"""

from typing import Any, Protocol

from app.google_credentials import ReconnectRequired
from app.idempotency import EXECUTADO, IdempotencyStore, executar_uma_vez
from app.messages import (
    MSG_CALLBACK_PLANILHA_CRIADA,
    MSG_JA_CRIANDO,
    MSG_PLANILHA_EXCLUIDA,
    MSG_PLANILHA_FALHA_CRIAR,
    MSG_PLANILHA_NAO_RECRIADA,
    MSG_PLANILHA_RECRIADA,
    MSG_RECONECTAR,
)
from app.sheet_creator import sheet_url
from app.sheets import SheetsError

CALLBACK_RECRIAR = "planilha:recriar"
CALLBACK_MANTER = "planilha:manter"


class TelegramGateway(Protocol):
    """O que a recuperação precisa do cliente do Telegram (T02)."""

    async def send_message(
        self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
    ) -> Any: ...

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, reply_markup: dict[str, Any] | None = None
    ) -> Any: ...

    async def answer_callback_query(
        self, callback_query_id: str, text: str | None = None
    ) -> Any: ...


class CreatorGateway(Protocol):
    """O que a recuperação precisa do criador de planilha (T24)."""

    async def recreate(self, t_id: int) -> str: ...


class UserSheetsGateway(Protocol):
    """O que a recuperação precisa do acesso às planilhas por usuário (T25)."""

    def forget(self, t_id: int) -> None: ...


def planilha_excluida_keyboard() -> dict:
    """Teclado inline com as opções de criar uma planilha nova ou manter sem uma."""
    return {
        "inline_keyboard": [
            [
                {"text": "📄 Criar nova planilha", "callback_data": CALLBACK_RECRIAR},
                {"text": "Agora não", "callback_data": CALLBACK_MANTER},
            ]
        ]
    }


def handles(data: str) -> bool:
    """True só para os callbacks desta tela."""
    return data in (CALLBACK_RECRIAR, CALLBACK_MANTER)


class SheetRecovery:
    """Avisa que a planilha sumiu e recria por escolha da pessoa."""

    def __init__(
        self,
        telegram: TelegramGateway,
        creator: CreatorGateway,
        user_sheets: UserSheetsGateway,
        idempotency: IdempotencyStore | None = None,
    ) -> None:
        self.telegram = telegram
        self.creator = creator
        self.user_sheets = user_sheets
        self.idempotency = idempotency

    async def avisar(self, chat_id: int) -> None:
        """Explica que a planilha não existe mais e oferece criar uma nova."""
        await self.telegram.send_message(
            chat_id,
            MSG_PLANILHA_EXCLUIDA,
            reply_markup=planilha_excluida_keyboard(),
        )

    async def handle_callback(
        self,
        callback_id: str,
        t_id: int,
        chat_id: int,
        message_id: int,
        data: str,
    ) -> None:
        """Trata `planilha:recriar` / `planilha:manter`; outros callbacks só são confirmados."""
        if data == CALLBACK_RECRIAR:
            await self._recriar(callback_id, t_id, chat_id, message_id)
            return
        if data == CALLBACK_MANTER:
            await self.telegram.edit_message_text(chat_id, message_id, MSG_PLANILHA_NAO_RECRIADA)
            await self.telegram.answer_callback_query(callback_id)
            return
        await self.telegram.answer_callback_query(callback_id)

    async def _recriar(self, callback_id: str, t_id: int, chat_id: int, message_id: int) -> None:
        """Cria a planilha nova; em falha do Google, mantém os botões para nova tentativa.

        Toques repetidos no mesmo botão usam a mesma chave de idempotência: só o primeiro
        cria; os outros ouvem "já estou criando" (ou só confirmam, se já terminou).
        """
        chave = f"cb:{t_id}:{message_id}:{CALLBACK_RECRIAR}"
        try:
            execucao = await executar_uma_vez(
                self.idempotency, chave, t_id, lambda: self.creator.recreate(t_id)
            )
        except ReconnectRequired:
            await self.telegram.edit_message_text(chat_id, message_id, MSG_RECONECTAR)
            await self.telegram.answer_callback_query(callback_id)
            return
        except SheetsError:
            await self.telegram.answer_callback_query(callback_id, MSG_PLANILHA_FALHA_CRIAR)
            return
        if execucao.em_andamento:
            await self.telegram.answer_callback_query(callback_id, MSG_JA_CRIANDO)
            return
        if execucao.estado != EXECUTADO:
            # Já criada por um toque anterior: a mensagem já mostra o link.
            await self.telegram.answer_callback_query(callback_id, MSG_CALLBACK_PLANILHA_CRIADA)
            return
        sheet_id = execucao.resultado
        self.user_sheets.forget(t_id)
        await self.telegram.edit_message_text(
            chat_id,
            message_id,
            MSG_PLANILHA_RECRIADA.format(url=sheet_url(sheet_id)),
        )
        await self.telegram.answer_callback_query(callback_id, MSG_CALLBACK_PLANILHA_CRIADA)
