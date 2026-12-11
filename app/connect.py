"""Serviço de conexão da conta Google pelo bot: `/conectar`, `/desconectar` e link.

Spec: specs/tasks/T26-multiusuario-bot.md
"""

from typing import Protocol

from app.google_oauth import gerar_pkce
from app.oauth_state import OAuthStateStore
from app.sheet_creator import sheet_url
from app.users import UserRepository


class UserSheetsForgetter(Protocol):
    """O que o serviço precisa do `UserSheets` (T25)."""

    def forget(self, t_id: int) -> None: ...


class ConnectService:
    """Gera o link de login e apaga tokens/planilha no `/desconectar`.

    A planilha no Drive da pessoa **não** é apagada: só o vínculo guardado no app.
    """

    def __init__(
        self,
        states: OAuthStateStore,
        users: UserRepository,
        user_sheets: UserSheetsForgetter,
        public_base_url: str,
    ) -> None:
        self.states = states
        self.users = users
        self.user_sheets = user_sheets
        self.public_base_url = public_base_url

    async def link(self, t_id: int) -> str:
        """Cria um state novo (PKCE) e devolve a URL de conexão para a pessoa."""
        verifier, _challenge = gerar_pkce()
        state = self.states.create(t_id, verifier)
        return f"{self.public_base_url}/conectar?t={state}"

    def disconnect(self, t_id: int) -> bool:
        """Apaga tokens e vínculo da planilha; `True` se havia algum dos dois."""
        tinha_tokens = self.users.delete_tokens(t_id)
        tinha_planilha = self.users.delete_sheet(t_id)
        self.user_sheets.forget(t_id)
        return tinha_tokens or tinha_planilha

    def sheet_link(self, t_id: int) -> str | None:
        """URL da planilha da pessoa, ou `None` se ela ainda não tiver uma."""
        sheet_id = self.users.get_sheet(t_id)
        return None if sheet_id is None else sheet_url(sheet_id)
