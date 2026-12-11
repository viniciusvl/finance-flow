---
id: T33
title: Deploy em agents.viniciusvl.com/finance-flow (subcaminho, nginx e compose isolados)
branch: feature/T33-deploy-subpath
depends_on: T26
acceptance: tests/acceptance/test_t33_deploy_subpath.py
allowed_paths:
  - app/config.py
  - app/web_login.py
  - app/main.py
  - docker-compose.yml
  - deploy/nginx/agents.viniciusvl.com.d/finance-flow.conf
  - deploy/nginx/finance-flow-zones.conf
  - docs/deploy.md
---
## Contexto

O bot vai rodar no servidor pessoal (Lightsail) sob **https://agents.viniciusvl.com/finance-flow**,
**totalmente separado** do my-life-hub, que é o dono do domínio:
- **Rotas no nginx:** o conf principal do domínio (do my-life-hub) faz
  `include /etc/nginx/agents.viniciusvl.com.d/*.conf`. Este projeto instala ali **o próprio
  arquivo de `location`**, apontando para o **próprio container** em `127.0.0.1:3030`.
- **Isolamento:** compose, `.env`, volume e rede são próprios. Nenhuma rota do finance-flow
  chega à api do my-life-hub (`127.0.0.1:3020`), e vice-versa.
- **Prefixo:** o nginx remove `/finance-flow` antes de repassar, então o app continua servindo
  `/health`, `/telegram/webhook`, `/conectar`, `/oauth/callback` e `/planilha/*`. Mas tudo o
  que o app **gera** (links e `action` de formulário) precisa levar o prefixo.

Regras do conf incluído (vêm do my-life-hub):
- só `location` de prefixo ou exato (`=`), nunca `~` ou `^~`;
- `location = /finance-flow { return 301 /finance-flow/; }`;
- rate limit com zona própria;
- sem `add_header` dentro dos `location`.

## Requisitos

### 1. Prefixo no app
- `Settings.base_path` (property): o *path* de `public_base_url` sem barra final
  (`"https://x.com/finance-flow/"` → `"/finance-flow"`; sem path → `""`).
- `LoginDeps` ganha `base_path: str = ""` (o padrão mantém os testes atuais).
  `_form_criar` usa `action="{base_path}/planilha/criar"`. Qualquer outro link absoluto
  gerado pelas rotas de login também leva o prefixo.
- `create_app` passa `settings.base_path` ao montar o `LoginDeps` real.
- O link do `/conectar` (T26) já usa `public_base_url`, então não muda.
- `OAUTH_REDIRECT_URI` em produção: `https://agents.viniciusvl.com/finance-flow/oauth/callback`.

### 2. `docker-compose.yml`
- `name: finance-flow` no topo (nome do projeto fixo).
- Serviço `bot`:
  - `ports: ["127.0.0.1:3030:8000"]`, a **única** porta publicada;
  - `mem_limit: 256m`;
  - `restart: unless-stopped`;
  - os volumes atuais (`./data`, `./secrets:ro`, `./config:ro`);
  - o healthcheck atual.
- Sem `network_mode: host` e sem redes externas: só a rede padrão do projeto.

### 3. Nginx
- `deploy/nginx/finance-flow-zones.conf`: `limit_req_zone $binary_remote_addr zone=finance_flow:10m rate=10r/s;`
  (vai para `/etc/nginx/conf.d/`).
- `deploy/nginx/agents.viniciusvl.com.d/finance-flow.conf` (vai para
  `/etc/nginx/agents.viniciusvl.com.d/`), somente:
  - `location = /finance-flow { return 301 /finance-flow/; }`;
  - `location = /finance-flow/health` → `proxy_pass http://127.0.0.1:3030/health;`;
  - `location = /finance-flow/telegram/webhook` → `/telegram/webhook`, com
    `limit_except POST { deny all; }` e `client_max_body_size 1m`;
  - `location = /finance-flow/conectar` → `/conectar`;
  - `location = /finance-flow/oauth/callback` → `/oauth/callback`;
  - `location /finance-flow/planilha/` → `/planilha/`;
  - `location /finance-flow/ { return 404; }`, para o resto.

  Todos os `proxy_pass` vão para `127.0.0.1:3030`, com
  `limit_req zone=finance_flow burst=20 nodelay;` e os headers `Host`, `X-Real-IP`,
  `X-Forwarded-For` e `X-Forwarded-Proto`.

### 4. `docs/deploy.md`
Seção **"agents.viniciusvl.com/finance-flow"**, com o passo a passo no servidor:
1. clonar em `/opt/finance-flow` e criar o `.env` (root 600);
2. definir `PUBLIC_BASE_URL=https://agents.viniciusvl.com/finance-flow` e `OAUTH_REDIRECT_URI`;
3. gerar `TOKEN_ENCRYPTION_KEYS` com `python -m tools.gen_encryption_key`;
4. preencher `ALLOWED_USER_IDS`;
5. rodar `docker compose up -d --build`;
6. instalar os dois confs do nginx;
7. rodar `nginx -t` e dar reload;
8. rodar `python scripts/set_webhook.py`;
9. adicionar o redirect URI no Google Cloud Console.

Inclua também como atualizar e como desfazer sem afetar outros projetos (`docker compose -p
finance-flow down`, remover os dois confs, `nginx -t` e reload).

## Fora do escopo
CI/CD automático (o deploy é manual por enquanto); mudanças no my-life-hub.

## Subtarefas (uma por sessão)
1. `base_path` em `Settings`/`LoginDeps`/`create_app` e `action` com prefixo.
2. `docker-compose.yml` e os dois confs do nginx.
3. `docs/deploy.md`.

## Critérios de aceite
- `ACCEPTANCE_TASKS=T33 python -m pytest tests/acceptance/test_t33_deploy_subpath.py` passa 100%.
- `python -m pytest` passa e `ruff` limpo. Somente os caminhos permitidos (+ `tests/unit/`).
