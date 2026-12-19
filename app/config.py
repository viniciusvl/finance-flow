"""Configuração da aplicação, lida de variáveis de ambiente / arquivo .env."""

from functools import lru_cache
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Telegram
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    public_base_url: str = ""
    allowed_user_ids: Annotated[list[int], NoDecode] = []

    # Whisper (STT) — endpoint compatível com a API da OpenAI
    whisper_api_key: str = ""
    whisper_base_url: str | None = None
    whisper_model: str = "whisper-1"
    whisper_language: str = "pt"

    # DeepSeek (extração)
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"

    # Jev (TypeSafe) — roteador de intenção
    typesafe_api_key: str = ""
    jev_model: str = "jev-1.13.0"
    jev_base_url: str = "https://api.typesafe.ai"
    router_confidence_threshold: float = 0.6

    # Schema da planilha (formato padrão)
    sheet_schema_path: str = "config/planilha.yaml"

    # Google Sheets (modo multiusuário)
    # Login com Google (OAuth) – vazio = modo multiusuário desligado
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    oauth_redirect_uri: str = ""
    # Google Picker (conectar planilha existente): API key pública do projeto no Google Cloud
    # e, opcionalmente, o número do projeto (AppId do Picker).
    google_api_key: str = ""
    # Planilha modelo copiada ao criar a planilha de cada pessoa (T41); vazio = layout simples.
    sheet_template_id: str = ""
    google_project_number: str = ""
    # Chaves Fernet separadas por vírgula (a primeira cifra, todas decifram).
    # Vazio = modo multiusuário desligado.
    token_encryption_keys: str = ""
    google_service_account_file: str = "secrets/google-service-account.json"
    google_sheet_id: str = ""
    google_worksheet_name: str = "Gastos"

    # App
    timezone: str = "America/Sao_Paulo"
    default_currency: str = "BRL"
    db_path: str = "data/bot.db"
    pending_ttl_seconds: int = 86400
    log_level: str = "INFO"

    # Agente conversacional (T32)
    memory_ttl_seconds: int = 21600
    memory_keep_recent: int = 6
    memory_compact_after: int = 12
    memory_max_context_chars: int = 6000
    chat_enabled: bool = True

    # Hub com o calendar-flow: URL do POST /hub/update e segredo compartilhado (vazios = o
    # /calendario avisa que está indisponível). Prefixo de toda mensagem enviada por Finanças.
    calendar_hub_url: str = ""
    hub_shared_secret: str = ""
    mensagem_prefixo: str = "💰 <b>Finanças</b>\n"

    @field_validator("allowed_user_ids", mode="before")
    @classmethod
    def _split_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return [int(part) for part in value.split(",") if part.strip()]
        return value

    @field_validator("whisper_base_url", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        return value or None

    @field_validator("public_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    def _oauth_valores(self) -> dict[str, str]:
        """Variáveis do modo multiusuário, na ordem da spec."""
        return {
            "GOOGLE_OAUTH_CLIENT_ID": self.google_oauth_client_id,
            "GOOGLE_OAUTH_CLIENT_SECRET": self.google_oauth_client_secret,
            "OAUTH_REDIRECT_URI": self.oauth_redirect_uri,
            "TOKEN_ENCRYPTION_KEYS": self.token_encryption_keys,
        }

    def oauth_config_faltando(self) -> list[str]:
        """Variáveis do modo multiusuário faltando.

        Se nenhuma foi preenchida, o modo está desligado e a lista é vazia. Se alguma foi,
        devolve os nomes (em maiúsculas) das que faltam.
        """
        valores = self._oauth_valores()
        if not any(valor.strip() for valor in valores.values()):
            return []
        return [nome for nome, valor in valores.items() if not valor.strip()]

    @property
    def base_path(self) -> str:
        """Prefixo público do app (path de `public_base_url`), sem barra final.

        `"https://x.com/finance-flow/"` → `"/finance-flow"`; sem path → `""`.
        """
        return urlsplit(self.public_base_url).path.rstrip("/")

    @property
    def multiusuario_ativo(self) -> bool:
        """`True` só com as 4 variáveis do modo multiusuário preenchidas."""
        return all(valor.strip() for valor in self._oauth_valores().values())


@lru_cache
def get_settings() -> Settings:
    return Settings()
