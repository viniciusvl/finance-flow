"""Estados de uso único do login OAuth (SQLite). Esqueleto: implementação na task T22."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class StateInfo:
    state: str
    t_id: int
    code_verifier: str = field(repr=False)
    expires_at: float


class OAuthStateStore:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T22")
