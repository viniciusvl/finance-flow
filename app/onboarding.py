"""Onboarding: verifica a conta/planilha e define os comandos do menu do Telegram.

Spec: specs/tasks/T35-onboarding-e-comandos.md
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Comando:
    """Um comando do bot, como aparece no menu do Telegram (``/``)."""

    command: str
    description: str


# Menu do modo multiusuário: conectar o Google, criar/ver a planilha e conversar.
COMANDOS_MULTIUSUARIO: tuple[Comando, ...] = (
    Comando("start", "Começar e ver como funciona"),
    Comando("conectar_google", "Conectar a sua conta Google"),
    Comando("criar_planilha", "Criar a sua planilha de gastos"),
    Comando("usar_planilha", "Usar uma planilha que já tenho"),
    Comando("trocar_planilha", "Trocar de planilha"),
    Comando("planilha", "Ver o link da sua planilha"),
    Comando("desconectar", "Desconectar a sua conta Google"),
    Comando("novo", "Começar uma conversa nova"),
    Comando("financas", "💰 Usar o sistema de Finanças"),
    Comando("calendario", "📅 Usar o sistema de Calendário"),
    Comando("help", "Ajuda e comandos disponíveis"),
)

# Modo dono: só o básico (a planilha é única, configurada pelo dono).
COMANDOS_DONO: tuple[Comando, ...] = (
    Comando("start", "Começar e ver como funciona"),
    Comando("help", "Ajuda e comandos disponíveis"),
)


def comandos_do_bot(multiusuario: bool) -> list[dict[str, str]]:
    """Lista de comandos para o ``setMyCommands`` (formato da Bot API)."""
    comandos = COMANDOS_MULTIUSUARIO if multiusuario else COMANDOS_DONO
    return [{"command": c.command, "description": c.description} for c in comandos]
