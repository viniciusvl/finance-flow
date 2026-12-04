"""Rotas web do login com Google e da criação da planilha. Esqueleto: implementação na T23."""

from dataclasses import dataclass
from typing import Any


@dataclass
class LoginDeps:
    states: Any
    oauth: Any
    users: Any
    sessions: Any
    creator: Any
    notify: Any


def build_login_router(deps: LoginDeps) -> Any:
    raise NotImplementedError("T23")
