"""Cliente OAuth 2.0 do Google (httpx). Esqueleto: implementação na task T22."""

from dataclasses import dataclass, field

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = (DRIVE_FILE_SCOPE, "openid", "email")


class OAuthError(Exception):
    pass


class InvalidGrant(OAuthError):
    pass


class ScopeMissing(OAuthError):
    pass


class OAuthTemporaryError(OAuthError):
    pass


@dataclass(frozen=True)
class TokenResult:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: float
    scopes: tuple[str, ...]
    email: str | None


def code_challenge(verifier: str) -> str:
    raise NotImplementedError("T22")


def gerar_pkce() -> tuple[str, str]:
    raise NotImplementedError("T22")


class GoogleOAuthClient:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError("T22")
