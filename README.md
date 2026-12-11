# ai-agent-financas

Agente de IA no Telegram que **lê e grava seus gastos numa planilha específica do Google
Sheets**: registre pagamentos por texto ou áudio e consulte totais, categorias e parcelas.
O modelo da planilha é seu — o agente segue o formato descrito em `config/planilha.yaml`.

```
mensagem (texto/áudio) → Telegram → webhook (EC2 + Nginx + HTTPS) → FastAPI
   → áudio? Whisper (STT)
   → ROTEADOR (Jev; fallback DeepSeek): escrita | leitura | outro
      ├─ escrita → DeepSeek extrai {valor, moeda, método, parcelas, categoria, ...}
      │            → aplicação calcula as parcelas → [✅ Confirmar] [❌ Cancelar]
      │            → linha nova na planilha, no formato de config/planilha.yaml
      ├─ leitura → DeepSeek escolhe a consulta → aplicação calcula → resposta
      └─ outro   → ajuda
```

Exemplos: *"comprei um tênis de 600 reais em 3x no crédito"*, *"paguei 80 reais no mercado com
pix"*, *"quanto gastei esta semana?"*, *"quais parcelas ainda faltam?"*.

## Princípios

- **O LLM não faz contas:** parcelas, totais e datas padrão são calculados pela aplicação.
- **Escrita determinística:** a gravação na planilha é código (sem agente/MCP), idempotente e
  com proteção contra fórmulas.
- **Formato da planilha é configuração:** `config/planilha.yaml` alimenta os prompts e o escritor.
- **Confirmação humana** antes de gravar.

## Stack

- Python 3.12, FastAPI, httpx, pydantic-settings, pyyaml
- [Jev](https://docs.typesafe.ai) (TypeSafe) para roteamento; DeepSeek (`deepseek-flash`)
  para extração, consultas e fallback do roteador
- Whisper (API compatível com a OpenAI) para áudio
- Google: login OAuth 2.0 com PKCE e escopo `drive.file`; Sheets API para criar a planilha
  de cada pessoa; gspread para gravar e ler (service account no modo dono)
- SQLite para pendentes, usuários e tokens (cifrados com Fernet)
- Docker Compose + Nginx + Let's Encrypt numa EC2

## Estrutura

| Caminho | Conteúdo |
|---|---|
| `app/` | aplicação (um módulo por responsabilidade — ver `specs/000-produto.md`) |
| `config/planilha.yaml` | formato da **sua** planilha (ajuste ao seu modelo) |
| `specs/` | especificações (produto + uma spec por task) |
| `tests/acceptance/` | critérios de aceite executáveis das tasks |
| `tests/unit/` | testes unitários |
| `evals/` + `tools/run_evals.py` | avaliação do roteador/extrator com frases reais |
| `tools/agent_loop/` | runner dos agentes executores (opencode + DeepSeek) |
| `deploy/`, `docs/` | deploy e documentação |

## Primeiro acesso: conecte sua conta Google

Cada pessoa usa **a própria planilha, no próprio Google Drive**. Ninguém precisa criar a
planilha nem compartilhá-la por e-mail: o bot faz isso no primeiro acesso.

1. No Telegram, envie **`/conectar`** para o bot.
2. O bot responde com o botão **Conectar com Google**. Ao tocar, abre o navegador.
3. Entre com a sua conta Google e autorize. O bot pede só a permissão **`drive.file`**: ver e
   editar **apenas os arquivos que ele mesmo criar**. O resto do seu Drive fica invisível
   para ele.
4. De volta ao site do bot, toque em **Criar planilha**. A planilha *Controle de gastos* é
   criada no **seu** Drive, já com cabeçalho, listas suspensas e formatos.
5. O bot avisa no Telegram que deu certo, com o link da planilha. A partir daí é só mandar os
   gastos por texto ou áudio.

```
/conectar → botão "Conectar com Google" → login e permissão (drive.file)
   → tela "Criar sua planilha agora?" → [Criar planilha]
   → planilha criada no SEU Drive → mensagem no Telegram com o link
```

**Como fica a segurança:**
- A planilha é **sua** (você é o dono); o dono do bot não tem acesso a ela.
- O bot guarda só o token de acesso do Google, **cifrado** no banco, e o ID da planilha.
- O login é feito **uma vez**. O acesso continua até você removê-lo em
  [myaccount.google.com/permissions](https://myaccount.google.com/permissions) ou enviar
  `/desconectar`. Se o acesso cair, o bot pede `/conectar` de novo e reaproveita a mesma
  planilha.

> **Situação:** já estão prontos o banco de usuários e tokens (T21), o login com Google
> (T22), as páginas do login e da criação da planilha (T23), o criador da planilha (T24) e a
> gravação/leitura na planilha de cada pessoa (T25). Falta ligar tudo ao bot: os comandos
> `/conectar`, `/desconectar` e `/planilha` chegam na T26. Até lá, o bot funciona no
> **modo dono** descrito abaixo.

## Modo dono: uma planilha única

Enquanto o modo multiusuário não está ligado, o bot grava numa planilha só, a do dono. Crie a planilha com o seu modelo e descreva-o em `config/planilha.yaml` (nome da aba,
colunas na ordem, tipo e formato de cada uma). O agente usa esse arquivo para entender a
planilha ao responder perguntas e para gravar novas linhas; ao iniciar, ele confere se o
cabeçalho da aba bate com o arquivo e não grava nada se houver divergência.

## Desenvolvimento

```bash
python -m pip install -r requirements-dev.txt
cp .env.example .env              # preencha as chaves
python -m pytest                  # testes
python -m ruff check . && python -m ruff format --check .
python -m tools.run_evals --check # casos de avaliação (sem rede)
python -m tools.run_evals --live  # avaliação real (usa as chaves do .env)
```

- Deploy: [docs/deploy.md](docs/deploy.md)
- Fluxo de trabalho (spec-driven + agent loops + gitflow): [docs/workflow.md](docs/workflow.md)
