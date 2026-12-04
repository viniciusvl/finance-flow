---
id: T22
title: Cliente OAuth do Google, estados do login e credenciais por usuário
branch: feature/T22-oauth-google
depends_on: T21
acceptance: tests/acceptance/test_t22_oauth.py
allowed_paths:
  - app/oauth_state.py
  - app/google_oauth.py
  - app/google_credentials.py
  - app/users.py
  - app/config.py
  - .env.example
---
## Contexto

Plano multiusuário: login com Google (escopo `drive.file`) e uma planilha por pessoa. A T21
criou `users`, `sheets` e `tokens`. Esta task cria a parte que **conversa com o Google** no
login e na renovação de tokens. **Sem rotas web** (T23), **sem criar planilha** (T24), **sem
mudar o bot** (T26). Chamadas HTTP com `httpx` (já usado no projeto); nos testes o Google é
simulado com `respx`. Nenhuma dependência nova.

## 1. Tabela `oauth_states` (`app/oauth_state.py`)

Mesmo SQLite (`settings.db_path`), datas em epoch (REAL), como a T21.

| coluna | tipo | regras |
|---|---|---|
| `state` | TEXT | PRIMARY KEY — `secrets.token_urlsafe(32)` |
| `t_id` | INTEGER | NOT NULL (sem FK: quem conecta pela 1ª vez ainda não está em `users`) |
| `code_verifier` | BLOB | NOT NULL, **cifrado** com `TokenCipher` |
| `created_at` | REAL | NOT NULL |
| `expires_at` | REAL | NOT NULL — criação + `ttl_seconds` |
| `used_at` | REAL | nulo = ainda vale |

- `@dataclass(frozen=True) StateInfo`: `state: str`, `t_id: int`,
  `code_verifier: str` (`field(repr=False)`), `expires_at: float`.
- `OAuthStateStore(db_path, cipher, clock=time.time, ttl_seconds=600)`:
  - `init()` — cria diretório e tabela; idempotente.
  - `create(t_id, code_verifier) -> str` — devolve o `state`.
  - `peek(state) -> StateInfo | None` — lê **sem** consumir; `None` se inexistente, vencido ou
    usado.
  - `consume(state) -> StateInfo | None` — uso único e **atômico**: um único
    `UPDATE oauth_states SET used_at=? WHERE state=? AND used_at IS NULL AND expires_at>?`;
    só devolve o registro se `rowcount == 1`. Inexistente, vencido e usado → `None`
    (indistinguíveis, de propósito).
  - `purge_expired() -> int` — apaga vencidos **e** já usados; devolve quantos.
- Conexão por operação, `PRAGMA foreign_keys = ON` não é necessário aqui; use
  `sqlite3.connect(..., timeout=10)` para aguentar acessos simultâneos.

## 2. Cliente OAuth (`app/google_oauth.py`)

Constantes públicas:
```python
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = (DRIVE_FILE_SCOPE, "openid", "email")
```

PKCE (RFC 7636, método S256):
- `code_challenge(verifier: str) -> str` — `base64url(sha256(verifier))` sem `=`.
- `gerar_pkce() -> tuple[str, str]` — `(verifier, challenge)`; verifier com
  `secrets.token_urlsafe(48)` (43–128 caracteres, só `[A-Za-z0-9-_]`).

Exceções (todas herdam de `OAuthError(Exception)`):
- `InvalidGrant` — resposta 400 com `{"error": "invalid_grant"}` (código vencido/usado,
  acesso revogado).
- `ScopeMissing` — o `drive.file` não foi concedido.
- `OAuthTemporaryError` — 429, 5xx ou erro de rede (`httpx.TransportError`) após as tentativas.
- Qualquer outra resposta inesperada → `OAuthError`.

`@dataclass(frozen=True) TokenResult`: `access_token: str` (repr=False),
`refresh_token: str | None` (repr=False), `expires_at: float`, `scopes: tuple[str, ...]`,
`email: str | None`.

`GoogleOAuthClient(client_id, client_secret, redirect_uri, http: httpx.AsyncClient | None = None,
clock=time.time, sleep=asyncio.sleep)`:
- `authorization_url(state, code_challenge) -> str` — `AUTH_URL` com os parâmetros
  `client_id`, `redirect_uri`, `response_type=code`, `scope` (os 3 de `SCOPES` separados por
  espaço), `access_type=offline`, `prompt=consent`, `state`, `code_challenge`,
  `code_challenge_method=S256`. **Nunca** inclui o client secret.
- `async exchange_code(code, code_verifier) -> TokenResult` — POST form em `TOKEN_URL` com
  **exatamente** `code`, `client_id`, `client_secret`, `redirect_uri`,
  `grant_type=authorization_code`, `code_verifier`.
  - `expires_at = clock() + expires_in`; `scopes` = campo `scope` separado por espaço.
  - `DRIVE_FILE_SCOPE` ausente → `ScopeMissing`.
  - `refresh_token` ausente → `OAuthError`.
  - `email` lido do payload do `id_token` (JWT: decodificar a parte do meio em base64url,
    sem verificar assinatura — o token veio direto do Google por HTTPS); sem `id_token` → `None`.
- `async refresh(refresh_token) -> TokenResult` — POST form com **exatamente**
  `grant_type=refresh_token`, `refresh_token`, `client_id`, `client_secret`. Se o Google não
  devolver refresh token novo, `refresh_token=None`. `email` pode ser `None`.
- `async revoke(token) -> None` — POST form `token=<token>` em `REVOKE_URL`. 200 → ok;
  400 (token já inválido) → ok, sem erro; 429/5xx → regra de tentativas.
- **Tentativas:** 429, 5xx e `httpx.TransportError` → espera (`await sleep(1)`) e tenta
  **mais uma vez** (2 tentativas no total); falhou de novo → `OAuthTemporaryError`.
- **Sigilo:** mensagens de exceção e logs **nunca** contêm `code`, `code_verifier`, tokens ou
  client secret.

## 3. Credenciais por usuário (`app/google_credentials.py`)

- `class ReconnectRequired(Exception)` — a pessoa precisa fazer `/conectar` de novo.
- `CredentialProvider(repo: UserRepository, oauth, clock=time.time, margin_seconds=60)`:
  - `async access_token(t_id) -> str`:
    1. sem tokens salvos → `ReconnectRequired` (não chama o Google);
    2. `access_token` presente e `expires_at - margin_seconds > clock()` → devolve sem chamar
       o Google;
    3. senão `oauth.refresh(refresh_token)`:
       - sucesso com `refresh_token` novo → `repo.save_tokens(t_id, novo_refresh,
         access_token=..., expires_at=...)`;
       - sucesso sem refresh novo → `repo.update_access_token(...)`;
       - devolve o access token novo;
       - `InvalidGrant` → `repo.delete_tokens(t_id)` (mantém usuário e planilha) e
         `ReconnectRequired`;
       - outros erros (`OAuthTemporaryError` etc.) propagam sem apagar nada.

## 4. `app/users.py`

- Novo `UserRepository.delete_tokens(t_id) -> bool` — apaga só a linha de `tokens`; `True` se
  existia. Não mexe em `users` nem `sheets`.

## 5. Configuração (`app/config.py`, `.env.example`)

- Campos `google_oauth_client_id`, `google_oauth_client_secret`, `oauth_redirect_uri`
  (todos `str = ""`; env `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`,
  `OAUTH_REDIRECT_URI`).
- `Settings.oauth_config_faltando() -> list[str]` — se **nenhuma** das 4 variáveis do modo
  multiusuário (`GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `OAUTH_REDIRECT_URI`,
  `TOKEN_ENCRYPTION_KEYS`) estiver preenchida → `[]`; se **alguma** estiver → lista os nomes
  (em maiúsculas, nessa ordem) das que faltam.
- `Settings.multiusuario_ativo` (property) — `True` só com as 4 preenchidas.
- **Não** falhar a inicialização por configuração parcial (quem decide é a T26).
- `.env.example`: documentar as 3 variáveis novas (o redirect deve ser idêntico ao cadastrado
  no cliente OAuth do Google Cloud).

## Fora do escopo
Rotas/telas (T23), criação de planilha (T24), writer por usuário (T25), comandos (T26).

## Subtarefas (uma por sessão)

1. `app/oauth_state.py` (tabela e `OAuthStateStore`).
2. `app/google_oauth.py` (PKCE, URL, troca, renovação, revogação, erros e tentativas).
3. `app/google_credentials.py`, `delete_tokens` e configuração.

## Critérios de aceite

- `ACCEPTANCE_TASKS=T22 python -m pytest tests/acceptance/test_t22_oauth.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
