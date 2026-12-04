"""Rotas web do login com Google e da criação da planilha (T23).

Spec: specs/tasks/T23-rotas-login.md
"""

from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter


@dataclass
class LoginDeps:
    """Dependências injetadas nas rotas (fakes nos testes)."""

    states: Any
    oauth: Any
    users: Any
    sessions: Any
    creator: Any
    notify: Any


def build_login_router(deps: LoginDeps) -> APIRouter:
    """Monta o router com as rotas de login e criação da planilha."""
    router = APIRouter()
    # Rotas adicionadas nas subtarefas 2 e 3 da T23.
    return router
