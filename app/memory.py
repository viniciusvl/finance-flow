"""Compactação do contexto de conversa: resumo estruturado + cauda recente.

Spec: specs/tasks/T31-compactacao-contexto.md
"""

from dataclasses import dataclass
from typing import Protocol

from app.conversation import ConversationStore, Summary, Turn

SUMMARY_PREFIX = "Resumo da conversa até aqui:\n"


class SummarizerError(Exception):
    """Falha ao resumir turnos; a compactação deve ser adiada."""


class Summarizer(Protocol):
    """Contrato mínimo de um resumidor de turnos."""

    async def summarize(self, previous: Summary | None, turns: list[Turn]) -> Summary:
        """Atualiza o resumo anterior com os turnos novos."""
        ...


@dataclass(frozen=True)
class Context:
    """O que vai para o modelo a cada mensagem: resumo + turnos recentes."""

    summary: Summary | None
    recent: tuple[Turn, ...]

    def as_messages(self) -> list[dict]:
        """Converte o contexto na lista de mensagens da API de chat."""
        messages: list[dict] = []
        if self.summary is not None and not self.summary.is_empty():
            messages.append({"role": "system", "content": SUMMARY_PREFIX + self.summary.to_text()})
        messages.extend({"role": turn.role, "content": turn.text} for turn in self.recent)
        return messages

    def is_empty(self) -> bool:
        """Indica se não há nada para enviar ao modelo."""
        sem_resumo = self.summary is None or self.summary.is_empty()
        return sem_resumo and not self.recent


class ConversationMemory:
    """Decide o que vai para o modelo, respeitando o orçamento de caracteres."""

    def __init__(
        self,
        store: ConversationStore,
        summarizer: Summarizer,
        keep_recent: int = 6,
        compact_after: int = 12,
        hard_limit: int = 40,
        max_context_chars: int = 6000,
    ) -> None:
        self.store = store
        self.summarizer = summarizer
        self.keep_recent = keep_recent
        self.compact_after = compact_after
        self.hard_limit = hard_limit
        self.max_context_chars = max_context_chars

    def context(self, chat_id: int) -> Context:
        """Resumo atual + turnos recentes que caibam no orçamento de caracteres.

        O resumo nunca sai; da cauda saem primeiro os turnos mais antigos. O último
        turno fica sempre, mesmo que sozinho estoure o orçamento.
        """
        summary = self.store.summary(chat_id)
        turns = self.store.turns(chat_id)
        budget = self.max_context_chars
        if summary is not None:
            budget -= len(summary.to_text())

        recent: list[Turn] = []
        usados = 0
        for turn in reversed(turns):
            custo = len(turn.text)
            if recent and usados + custo > budget:
                break
            recent.append(turn)
            usados += custo
        recent.reverse()
        return Context(summary=summary, recent=tuple(recent))

    def reset(self, chat_id: int) -> bool:
        """Apaga a conversa do chat; `True` se havia algo."""
        return self.store.reset(chat_id)
