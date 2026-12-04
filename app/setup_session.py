"""Sessões de uso único da tela "Criar planilha". Esqueleto: implementação na task T23."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SessionInfo:
    token: str
    t_id: int
    expires_at: float


class SetupSessionStore:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T23")
