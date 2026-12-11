---
id: T23
title: Rotas web do login com Google e da criação da planilha
branch: feature/T23-rotas-login
depends_on: T22, T24
acceptance: tests/acceptance/test_t23_rotas_login.py
allowed_paths:
  - app/setup_session.py
  - app/web_login.py
---
## Contexto

Plano multiusuário. Fluxo: `/conectar` no Telegram → link `https://<domínio>/conectar?t=<state>`
→ login no Google → `/oauth/callback` → tela "Criar sua planilha agora?" → botão → planilha
criada no Drive da pessoa → mensagem no Telegram. Esta task cria **as rotas e as páginas**,
com dependências injetadas (fakes nos testes). A montagem no app real (`create_app`) e o
comando `/conectar` do bot são da T26.

**Siga a skill FastAPI do projeto:** `.opencode/skills/fastapi/SKILL.md` (e as referências).

## 1. Tabela `setup_sessions` (`app/setup_session.py`)

Mesmo SQLite, datas em epoch, padrão do `OAuthStateStore` (T22):

| coluna | tipo | regras |
|---|---|---|
| `token` | TEXT | PRIMARY KEY — `secrets.token_urlsafe(32)` |
| `t_id` | INTEGER | NOT NULL |
| `created_at` | REAL | NOT NULL |
| `expires_at` | REAL | NOT NULL — criação + `ttl_seconds` |
| `used_at` | REAL | nulo = ainda vale |

- `@dataclass(frozen=True) SessionInfo(token: str, t_id: int, expires_at: float)`.
- `SetupSessionStore(db_path, clock=time.time, ttl_seconds=1800)`: `init()`,
  `create(t_id) -> str`, `peek(token)`, `consume(token)` (atômico, uso único — mesma regra do
  `OAuthStateStore.consume`), `purge_expired() -> int`.

## 2. Rotas (`app/web_login.py`)

`@dataclass LoginDeps`: `states` (OAuthStateStore), `oauth` (GoogleOAuthClient), `users`
(UserRepository), `sessions` (SetupSessionStore), `creator` (algo com
`async ensure_sheet(t_id) -> tuple[str, bool]`, a T24), `notify`
(`async (t_id: int, text: str) -> None`, envia mensagem no Telegram).

`build_login_router(deps: LoginDeps) -> APIRouter` com:

| rota | comportamento |
|---|---|
| `GET /conectar?t=<state>` | `states.peek` (não consome). Inválido/ausente → **400** página "Link expirado". Válido → **302** para `oauth.authorization_url(state, code_challenge(verifier))`. |
| `GET /oauth/callback?state&code` | `states.consume`. Inválido → **400** "Link expirado" (sem chamar o Google). `oauth.exchange_code(code, verifier)`. Sucesso → `users.upsert_user(t_id, email=email)`, `users.save_tokens(t_id, refresh, access_token=..., expires_at=...)`. Sem planilha → `sessions.create(t_id)` e **303** para `/planilha/nova?s=<token>`. Já tem planilha (reconexão) → **200** página "Conta reconectada" e `notify(t_id, MSG_CONTA_RECONECTADA)`. |
| `GET /oauth/callback?state&error=...` | consome o state (se válido); **200** página "Conexão cancelada"; `notify(t_id, MSG_CONEXAO_CANCELADA)` se o state era válido; não chama o Google. |
| erros do `exchange_code` | `ScopeMissing` → **400** página explicando que a permissão de arquivos do Drive é necessária (texto contém "permissão"); `OAuthTemporaryError` → **503** "Tente novamente em instantes"; `InvalidGrant`/`OAuthError` → **400** "Não foi possível concluir o login". Em todos: nada gravado. |
| `GET /planilha/nova?s=<token>` | `sessions.peek`. Inválido → **400** "Link expirado". Válido → **200** página com `<form method="post" action="/planilha/criar">`, `<input type="hidden" name="s" value="<token>">` e botão "Criar planilha". |
| `POST /planilha/criar` (form `s`) | `sessions.consume`. Inválido/usado → **400** "Link expirado" (sem criar). `creator.ensure_sheet(t_id)` → **200** página "Pronto!" com link `sheet_url(id)` e `notify(t_id, MSG_PLANILHA_CRIADA.format(url=sheet_url(id)))`. `ReconnectRequired` → **400** página pedindo `/conectar` de novo. `SheetsError`/`OAuthTemporaryError` → **503** página com um **novo** formulário (nova sessão) para "Tentar de novo". |

- `sheet_url` vem de `app.sheet_creator` (T24).
- Textos para o Telegram: `MSG_PLANILHA_CRIADA`, `MSG_CONTA_RECONECTADA`,
  `MSG_CONEXAO_CANCELADA` de `app.messages` (já existem; não altere).
- Páginas: HTML simples em pt-BR, `lang="pt-BR"`, `<meta charset="utf-8">`, viewport para
  celular; valores dinâmicos escapados com `html.escape`.
- **Toda** resposta dessas rotas tem `Cache-Control: no-store` e `Referrer-Policy: no-referrer`
  (o `code` do Google fica na URL do callback e não pode vazar).
- Nenhuma página ou log contém `code`, `code_verifier` ou tokens.

- `python-multipart` (necessário para o `Form`) já está em `requirements.txt`.

## Fora do escopo
Montar o router no `create_app`, comando `/conectar` (T26); criação real da planilha (T24).

## Subtarefas (uma por sessão)
1. `app/setup_session.py`.
2. `app/web_login.py`: `/conectar` e `/oauth/callback`.
3. `app/web_login.py`: `/planilha/nova` e `/planilha/criar`.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T23 python -m pytest tests/acceptance/test_t23_rotas_login.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
