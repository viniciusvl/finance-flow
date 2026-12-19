# Deploy do ai-agent-financas na EC2

Passo a passo para colocar o bot em produção numa instância **EC2 (Ubuntu)** com
**Docker**, **Nginx** terminando o TLS (Let's Encrypt/`certbot`) e o webhook do
Telegram registrado no domínio público.

Ao longo deste guia, substitua o placeholder **`bot.SEU-DOMINIO.com`** pelo
domínio real do bot.

> **Produção atual:** o bot roda no servidor pessoal (Lightsail) sob
> **https://agents.viniciusvl.com/finance-flow**, isolado do my-life-hub (que é o
> dono do domínio). O passo a passo desse cenário está na
> [seção 9](#9-deploy-em-agentsviniciusvlcomfinance-flow). As seções 1–8 descrevem
> o deploy autônomo numa EC2 dedicada (domínio próprio e Nginx terminando o TLS).

## 1. EC2

1. Crie uma instância **Ubuntu** (24.04 LTS recomendado) na AWS, tipo `t3.small`
   ou superior (Whisper/DeepSeek são chamadas externas, mas há tráfego de áudio).
2. No **Security Group**, libere as portas **22 (SSH)**, **80 (HTTP)** e
   **443 (HTTPS)** para a internet. A porta **8000 não deve** ser exposta: o
   container só a publica em `127.0.0.1` e o Nginx faz o proxy.
3. Acesse via SSH e instale o Docker + o plugin do Compose:

   ```bash
   sudo apt-get update
   sudo apt-get install -y ca-certificates curl git
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker "$USER"
   ```

   Saia e entre de novo na sessão SSH para o grupo `docker` valer.
4. Clone o repositório; a produção acompanha a branch `main`:

   ```bash
   git clone <url-do-repositorio> ai-agent-financas
   cd ai-agent-financas
   git checkout main
   ```

## 2. DNS

1. No seu provedor de DNS, crie um registro **A** apontando
   `bot.SEU-DOMINIO.com` para o **IP público (Elastic IP)** da EC2.
2. (Opcional) Crie também o registro `www` como alias do mesmo IP.
3. Confirme a propagação antes de seguir (o `certbot` precisa que o domínio já
   resolva para o servidor):

   ```bash
   dig +short bot.SEU-DOMINIO.com
   ```

## 3. Docker

1. Crie o arquivo `.env` na raiz do projeto (não versione): veja a seção
   [6. Variáveis de ambiente](#6-variáveis-de-ambiente).
2. Crie as pastas de dados e a de segredos:

   ```bash
   mkdir -p data secrets
   ```

3. Construa e suba o container:

   ```bash
   docker compose up -d --build
   ```

   O Compose executa o serviço `bot` a partir do `Dockerfile`
   (`python:3.12-slim`, usuário não-root `app`), com `restart: unless-stopped`,
   o healthcheck em `http://127.0.0.1:8000/health` e os volumes
   `./data` (banco SQLite), `./secrets` (credenciais Google, somente leitura) e
   `./config` (schema da planilha, somente leitura, editável sem rebuild).
4. Acompanhe os logs e o status:

   ```bash
   docker compose logs -f bot
   docker compose ps
   curl -fsS http://127.0.0.1:8000/health
   ```

## 4. Nginx e HTTPS

O certificado é emitido com `certbot certonly --webroot`, então o Nginx precisa
estar no ar servindo o desafio ACME **antes** de existir HTTPS. Por isso o
bootstrap do TLS é feito em duas fases: primeiro um bloco somente HTTP (porta 80),
depois a config completa com TLS.

1. Instale o Nginx e o `certbot`:

   ```bash
   sudo apt-get install -y nginx certbot
   ```

2. **Fase 1 — config somente HTTP (porta 80).** Habilite
   `ai-agent-financas.http-only.conf`, que serve `/.well-known/acme-challenge/`
   para o desafio, ajuste o domínio, valide e suba o Nginx:

   ```bash
   sudo cp deploy/nginx/ai-agent-financas.http-only.conf \
     /etc/nginx/sites-available/ai-agent-financas.conf
   sudo sed -i 's/bot.SEU-DOMINIO.com/SEU-DOMINIO-REAL.com/g' \
     /etc/nginx/sites-available/ai-agent-financas.conf
   sudo ln -sf /etc/nginx/sites-available/ai-agent-financas.conf \
     /etc/nginx/sites-enabled/ai-agent-financas.conf
   sudo rm -f /etc/nginx/sites-enabled/default
   sudo nginx -t
   sudo systemctl reload nginx
   ```

3. Emita o certificado apontando para o `webroot`. O `--deploy-hook` fica salvo
   na renovação e recarrega o Nginx a cada renovação:

   ```bash
   sudo mkdir -p /var/www/certbot
   sudo certbot certonly --webroot -w /var/www/certbot \
     -d bot.SEU-DOMINIO.com \
     --deploy-hook "systemctl reload nginx"
   ```

4. **Fase 2 — config completa com TLS.** Agora que os certificados existem,
   substitua a config e recarregue:

   ```bash
   sudo cp deploy/nginx/ai-agent-financas.conf \
     /etc/nginx/sites-available/ai-agent-financas.conf
   sudo sed -i 's/bot.SEU-DOMINIO.com/SEU-DOMINIO-REAL.com/g' \
     /etc/nginx/sites-available/ai-agent-financas.conf
   sudo nginx -t
   sudo systemctl reload nginx
   ```

   O Nginx expõe publicamente apenas `location /telegram/webhook` e
   `location /health` (proxy para `127.0.0.1:8000`); qualquer outra rota retorna
   `404`. O HTTP é redirecionado para HTTPS com `return 301`.

5. Teste o redirect e o health:

   ```bash
   curl -I https://bot.SEU-DOMINIO.com/health
   ```

6. A renovação já é agendada pelo pacote do `certbot`
   (`systemctl list-timers | grep certbot`); o `--deploy-hook` do passo 3
   recarrega o Nginx automaticamente após renovar. Valide o fluxo com:

   ```bash
   sudo certbot renew --dry-run
   ```

## 5. Google Sheets

1. No **Google Cloud Console**, crie um projeto e habilite a **Google Sheets API**
   e a **Google Drive API**.
2. Crie uma **conta de serviço** e gere uma **chave JSON**. Salve o arquivo como
   `secrets/google-service-account.json` na raiz do projeto — ele é montado em
   `/app/secrets/google-service-account.json` (somente leitura).
3. Abra o JSON e copie o campo `client_email`
   (algo como `bot@projeto.iam.gserviceaccount.com`).
4. **Compartilhe a planilha com o e-mail da conta de serviço** com permissão de
   **Editor** — sem isso o bot não consegue ler nem escrever.
5. Copie o **ID da planilha** (trecho entre `/d/` e `/edit` na URL) para a
   variável `GOOGLE_SHEET_ID`. O nome da aba **não** é variável de ambiente: ele
   vem do campo `aba:` em `config/planilha.yaml` (padrão `Gastos`) — ajuste ali
   se a planilha usar outro nome.

## 6. Variáveis de ambiente

Crie o arquivo `.env` na raiz do projeto (não versionado; o `.dockerignore` já o
exclui da imagem). Exemplo:

```dotenv
# Telegram
TELEGRAM_BOT_TOKEN=123456:ABC...
TELEGRAM_WEBHOOK_SECRET=uma-string-secreta-aleatoria
PUBLIC_BASE_URL=https://bot.SEU-DOMINIO.com
ALLOWED_USER_IDS=11111111,22222222

# Whisper (STT)
WHISPER_API_KEY=...
WHISPER_BASE_URL=
WHISPER_MODEL=whisper-1
WHISPER_LANGUAGE=pt

# DeepSeek (extração)
DEEPSEEK_API_KEY=...
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash

# Jev / TypeSafe (roteador de intenção)
TYPESAFE_API_KEY=...
JEV_MODEL=jev-1.13.0
JEV_BASE_URL=https://api.typesafe.ai
ROUTER_CONFIDENCE_THRESHOLD=0.6

# Schema da planilha
SHEET_SCHEMA_PATH=config/planilha.yaml

# Google Sheets
GOOGLE_SERVICE_ACCOUNT_FILE=secrets/google-service-account.json
GOOGLE_SHEET_ID=...

# Google Picker (conectar uma planilha existente). Habilite a "Google Picker API" no
# projeto do Google Cloud e crie uma API key restrita ao domínio do bot.
GOOGLE_API_KEY=...
GOOGLE_PROJECT_NUMBER=...

# App
TIMEZONE=America/Sao_Paulo
DEFAULT_CURRENCY=BRL
DB_PATH=data/bot.db
PENDING_TTL_SECONDS=86400
LOG_LEVEL=INFO
```

Reinicie o container para aplicar: `docker compose up -d`.

## 7. Registrar o webhook

Com o domínio apontando para a EC2 e o HTTPS ativo, registre o webhook no
Telegram a partir de dentro da EC2 (ou de qualquer máquina com o mesmo `.env`):

```bash
docker compose exec bot python -m scripts.set_webhook
```

Ou, com o ambiente local instalado:

```bash
python -m scripts.set_webhook
```

O script lê `PUBLIC_BASE_URL` e `TELEGRAM_WEBHOOK_SECRET` do `.env` e chama
`set_webhook("https://bot.SEU-DOMINIO.com/telegram/webhook", <secret>)`. Ele
retorna erro se `PUBLIC_BASE_URL` ou `TELEGRAM_WEBHOOK_SECRET` estiverem vazios.

Confira o estado do webhook na API do Telegram:

```bash
curl -s "https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/getWebhookInfo"
```

## 8. Atualizar a aplicação

Para publicar uma nova versão:

```bash
cd ai-agent-financas
git pull
docker compose up -d --build
docker compose logs -f bot
```

O banco (`./data`) e as credenciais (`./secrets`) persistem entre rebuilds. Se o
formato da planilha mudar, basta editar `config/planilha.yaml` e reiniciar o
container (`docker compose restart bot`) — não é necessário rebuild.

## 9. Deploy em agents.viniciusvl.com/finance-flow

Este é o deploy em produção: o bot fica sob
**https://agents.viniciusvl.com/finance-flow**, no mesmo servidor do my-life-hub,
mas com **Compose, `.env`, volume e rede próprios**. O domínio pertence ao
my-life-hub; este projeto instala apenas o próprio arquivo de `location` em
`/etc/nginx/agents.viniciusvl.com.d/`, que faz proxy para o container deste
projeto em `127.0.0.1:3030`. Nenhuma rota do finance-flow chega à API do
my-life-hub (`127.0.0.1:3020`) e vice-versa.

O `docker-compose.yml` fixa `name: finance-flow` e publica **somente**
`127.0.0.1:3030:8000`, então containers, rede (`finance-flow_default`) e volume
não colidem com outros projetos do servidor.

> **Não instale** `deploy/nginx/ai-agent-financas.conf` nem a versão `http-only` neste
> servidor: elas são do deploy autônomo (seções 1–8) e declaram um `server` próprio. Aqui só
> entram `finance-flow-zones.conf` e `agents.viniciusvl.com.d/finance-flow.conf`.
>
> No servidor pessoal o usuário `ec2-user` não está no grupo `docker`: use `sudo docker
> compose`. O container roda como uid 1000, então a pasta de dados precisa ser dele:
> `sudo chown -R 1000:1000 data`.

### 9.1 Clonar e criar o `.env`

1. Clone o repositório em `/opt/finance-flow` e entre no diretório (a produção
   acompanha a branch `main`):

   ```bash
   sudo mkdir -p /opt/finance-flow
   sudo chown "$USER":"$USER" /opt/finance-flow
   git clone <url-do-repositorio> /opt/finance-flow
   cd /opt/finance-flow
   git checkout main
   ```

2. Crie as pastas de dados/segredos e o `.env` com permissão restrita:

   ```bash
   mkdir -p data secrets
   cp .env.example .env
   chmod 600 .env
   ```

   O `.env` guarda tokens e chaves: mantenha `600` (somente o dono lê/escreve) e
   nunca versione.

### 9.2 Variáveis de ambiente do subcaminho

Edite o `.env` e ajuste pelo menos:

```dotenv
PUBLIC_BASE_URL=https://agents.viniciusvl.com/finance-flow
OAUTH_REDIRECT_URI=https://agents.viniciusvl.com/finance-flow/oauth/callback
```

- `PUBLIC_BASE_URL` **sem barra final**. O app deriva dela o prefixo
  `/finance-flow` e usa esse prefixo nos links e no `action` dos formulários.
- `OAUTH_REDIRECT_URI` precisa ser **idêntico** ao cadastrado no cliente OAuth do
  Google (passo 9.9), inclusive o prefixo e sem barra final.
- Preencha também `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`,
  `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` e `GOOGLE_SHEET_ID`
  (veja a [seção 6](#6-variáveis-de-ambiente)).
- Para permitir `/usar_planilha` (escolher uma planilha existente), habilite a **Google
  Picker API** no mesmo projeto do Google Cloud, crie uma **API key** e preencha
  `GOOGLE_API_KEY` (e, se o Picker pedir, `GOOGLE_PROJECT_NUMBER` com o número do projeto).
  Restrinja a API key ao domínio do bot.

  Passo a passo:

  1. Abra <https://console.cloud.google.com/> e selecione o **mesmo projeto** do cliente
     OAuth (`GOOGLE_OAUTH_CLIENT_ID`).
  2. Em **APIs e serviços → Biblioteca**, procure **Google Picker API** e clique em
     **Ativar**.
  3. Em **APIs e serviços → Credenciais → Criar credenciais → Chave de API**, copie a
     chave gerada (`AIza…`).
  4. Clique na chave para restringir:
     - **Restrições de aplicativo → Sites**: adicione
       `https://agents.viniciusvl.com/*` (e `http://localhost:*` se for testar local);
     - **Restrições de API → Restringir chave**: marque **Google Picker API**.
     A chave é pública (vai para o navegador), por isso a restrição por site/API é
     importante — nunca use a chave sem restrição.
  5. (Opcional) `GOOGLE_PROJECT_NUMBER`: em **Painel/Informações do projeto**, copie o
     **Número do projeto** (só números) e use como `AppId` do Picker.
  6. No `.env`:

     ```dotenv
     GOOGLE_API_KEY=AIza...
     GOOGLE_PROJECT_NUMBER=123456789
     ```

  7. Aplique: `docker compose up -d` (recria o container com as novas variáveis).
  8. Teste no Telegram: `/usar_planilha` → abra o link → **Escolher planilha no Google
     Drive**. Se a janela não abrir, confira no console do navegador se a API key está
     restrita ao domínio certo e se a Picker API está ativa.

### 9.3 Gerar as chaves de criptografia

Gere uma chave Fernet para cifrar os tokens do Google no banco. `tools/` não entra na
imagem, então gere no próprio servidor com `openssl` (32 bytes em base64 urlsafe é
exatamente o formato Fernet):

```bash
echo "TOKEN_ENCRYPTION_KEYS=$(openssl rand -base64 32 | tr '+/' '-_')" >> .env
```

Ou, numa máquina com o ambiente de desenvolvimento: `python -m tools.gen_encryption_key`.

Cole o valor em `TOKEN_ENCRYPTION_KEYS` no `.env`. Para rotacionar, separe as
chaves por vírgula: a primeira cifra, as seguintes decifram.

### 9.4 Autorizar os usuários do Telegram

Preencha `ALLOWED_USER_IDS` com os IDs do Telegram autorizados, separados por
vírgula:

```dotenv
ALLOWED_USER_IDS=11111111,22222222
```

Se ainda não souber o ID, envie uma mensagem ao bot: quem não estiver autorizado
recebe o próprio ID na resposta.

### 9.5 Subir o container

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f bot
curl -fsS http://127.0.0.1:3030/health
```

O projeto Compose se chama `finance-flow` e o container publica apenas
`127.0.0.1:3030`; o Nginx do domínio faz o proxy. O healthcheck continua batendo
em `http://127.0.0.1:8000/health` **dentro** do container.

### 9.6 Instalar os dois confs do Nginx

O conf principal de `agents.viniciusvl.com` (do my-life-hub) já faz
`include /etc/nginx/agents.viniciusvl.com.d/*.conf;`. Instale os arquivos deste
projeto sem tocar no conf do domínio:

```bash
# Zona de rate limit própria (bloco http).
sudo install -m 644 deploy/nginx/finance-flow-zones.conf \
  /etc/nginx/conf.d/finance-flow-zones.conf

# Locations do subcaminho (incluídos pelo servidor do domínio).
sudo install -D -m 644 deploy/nginx/agents.viniciusvl.com.d/finance-flow.conf \
  /etc/nginx/agents.viniciusvl.com.d/finance-flow.conf
```

O conf incluído só usa `location` de prefixo ou exato, remove `/finance-flow`
antes do `proxy_pass` para `127.0.0.1:3030` e expõe apenas `/health`,
`/telegram/webhook` (somente POST), `/conectar`, `/oauth/callback` e
`/planilha/`; o resto de `/finance-flow/` retorna `404`.

### 9.7 Validar e recarregar o Nginx

```bash
sudo nginx -t
sudo systemctl reload nginx
```

`nginx -t` precisa passar antes do reload. Se falhar, confira se a pasta
`/etc/nginx/agents.viniciusvl.com.d/` existe e se o conf do domínio inclui os
arquivos dela.

Teste pelo domínio:

```bash
curl -I https://agents.viniciusvl.com/finance-flow
curl -fsS https://agents.viniciusvl.com/finance-flow/health
```

O primeiro comando deve responder `301` para `/finance-flow/`.

### 9.8 Registrar o webhook do Telegram

Com o HTTPS ativo, registre o webhook apontando para o subcaminho. O script lê
`PUBLIC_BASE_URL` e `TELEGRAM_WEBHOOK_SECRET` do `.env`:

```bash
sudo docker compose exec -T -w /app bot python -m scripts.set_webhook
```

Confira com `getWebhookInfo` (o token sai do `.env`, sem aparecer no terminal):

```bash
t=$(grep ^TELEGRAM_BOT_TOKEN= .env | cut -d= -f2-)
curl -s "https://api.telegram.org/bot$t/getWebhookInfo"
```

A URL registrada é
`https://agents.viniciusvl.com/finance-flow/telegram/webhook`.

### 9.9 Google Cloud Console

No **Google Cloud Console**, abra o cliente OAuth **Web application** usado por
este bot e adicione o redirect URI autorizado:

```text
https://agents.viniciusvl.com/finance-flow/oauth/callback
```

Cadastre exatamente a mesma URL de `OAUTH_REDIRECT_URI` (prefixo incluído, sem
barra final). Compartilhe a planilha com a conta de serviço conforme a
[seção 5](#5-google-sheets), se aplicável.

### 9.10 Atualizar

Dentro de `/opt/finance-flow`:

```bash
git pull
docker compose up -d --build
docker compose logs -f bot
```

`docker compose` usa o próprio `.env`, volume (`./data`) e rede do projeto
`finance-flow`; não há rebuild nem restart de outros projetos do servidor. Se
apenas `config/planilha.yaml` mudou, `docker compose restart bot` basta.

### 9.11 Desfazer sem afetar outros projetos

Para remover o finance-flow do servidor:

```bash
cd /opt/finance-flow
docker compose -p finance-flow down

# Remove só os confs deste projeto; o conf do domínio (my-life-hub) fica intacto.
sudo rm -f /etc/nginx/conf.d/finance-flow-zones.conf
sudo rm -f /etc/nginx/agents.viniciusvl.com.d/finance-flow.conf

sudo nginx -t
sudo systemctl reload nginx
```

O `down` remove containers e a rede do projeto `finance-flow` (os dados em
`./data` permanecem no disco). Depois de remover os confs, faça também o
`deleteWebhook` do Telegram
(`curl "https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/deleteWebhook"`) para o
bot parar de receber updates.

## Deploy automático (CI/CD)

Não é preciso entrar no servidor: **todo merge na `main` sobe sozinho**.

1. O merge na `main` dispara o **CI** (lint, testes, evals).
2. Se o CI passar, o workflow **Deploy** (`.github/workflows/deploy.yml`):
   - empacota o commit (`git archive`) e copia para o servidor por SSH;
   - roda `deploy/remote_deploy.sh`, que faz **backup** do código atual
     (`/opt/finance-flow-backup-anterior.tgz`), extrai a versão nova **sem tocar** em `.env`,
     `data/` e `secrets/`, refaz o container e espera o `/health`;
   - se o health falhar, faz **rollback** para a versão anterior e o workflow fica vermelho;
   - por fim, confere o health público.
3. A versão no ar fica registrada em `/opt/finance-flow/.deployed` (`commit:<sha>`).

Deploy manual de qualquer branch: **Actions → Deploy → Run workflow** (ou
`gh workflow run Deploy --ref <branch>`).

Configuração (ambiente `producao` do GitHub):

| Nome | Tipo | Conteúdo |
|---|---|---|
| `DEPLOY_SSH_KEY` | secret | chave privada **só de deploy** (ed25519), autorizada em `~ec2-user/.ssh/authorized_keys` com o comentário `github-actions-deploy-finance-flow` |
| `DEPLOY_KNOWN_HOSTS` | secret | `ssh-keyscan agents.viniciusvl.com` (o SSH confere a identidade do servidor) |
| `DEPLOY_HOST` / `DEPLOY_USER` | variável | `agents.viniciusvl.com` / `ec2-user` |
| `PUBLIC_HEALTH_URL` | variável | `https://agents.viniciusvl.com/finance-flow/health` |

Para revogar o acesso do GitHub, apague essa linha do `authorized_keys`.

### Variáveis do app (`.env`) nos GitHub Secrets

O `.env` do servidor é **gerado a cada deploy** a partir dos secrets do ambiente `producao`:
para cada configuração do app (campos de `app/config.py:Settings`), o secret com o mesmo nome
vira uma linha `NOME=valor`. O `.env` anterior entra no backup e volta no rollback.

O workflow lista os nomes um a um, porque o GitHub segura o run (`action_required`) quando ele
despeja todos os secrets de uma vez. O teste `tests/unit/test_deploy_env.py` falha se um campo
novo do `Settings` não estiver no `deploy.yml`, e a task que cria a configuração já ajusta os dois.

- **Adicionar ou mudar uma variável:** `gh secret set NOME --env producao` (ou Settings →
  Environments → producao) e depois rode o deploy (merge na `main` ou Actions → Deploy).
- **Remover:** `gh secret delete NOME --env producao` e rode o deploy.
- Secrets vazios não existem no GitHub: variável sem secret usa o padrão do app.
- O deploy falha se o `TELEGRAM_BOT_TOKEN` não existir ou se algum valor tiver quebra de
  linha; o log lista os nomes (nunca os valores) das variáveis gravadas.
- **Não edite o `.env` direto no servidor:** o próximo deploy sobrescreve.
- **`SHEET_TEMPLATE_ID`:** ID da planilha modelo, aquele trecho da URL
  `docs.google.com/spreadsheets/d/<ID>/edit`. O modelo precisa estar com o link público, porque o
  app baixa o arquivo como `.xlsx` sem login. Cada "criar planilha" faz uma cópia dele com as
  áreas de preenchimento limpas. Sem o secret, o app cria a planilha simples antiga.

