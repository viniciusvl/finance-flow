#!/usr/bin/env bash
# Deploy no servidor (executado pelo GitHub Actions via SSH).
#
# Uso: bash remote_deploy.sh <commit> <arquivo.tar> [arquivo.env]
#   <arquivo.tar> = `git archive` do commit, já copiado para o servidor.
#   [arquivo.env] = .env gerado dos GitHub Secrets (ambiente `producao`); substitui o atual.
#
# Passos: backup do código e do .env atuais -> extrai a versão nova (sem tocar em data/ e
# secrets/) -> instala o .env novo -> rebuild do container -> health check. Se o health falhar, restaura o
# backup e sobe a versão anterior de novo (rollback) e termina com erro. O mesmo vale
# quando o build/subida da versão nova falha.
set -euo pipefail

COMMIT="$1"
TARBALL="$2"
ENV_FILE="${3:-}"
APP_DIR="${APP_DIR:-/opt/finance-flow}"
BACKUP="${APP_DIR}-backup-anterior.tgz"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:3030/health}"

log() { echo "[deploy $(date +%H:%M:%S)] $*"; }

health_ok() {
  for _ in $(seq 1 45); do
    if [ "$(curl -s -o /dev/null -w '%{http_code}' "$HEALTH_URL" || true)" = "200" ]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

log "versão atual: $(cat "$APP_DIR/.deployed" 2>/dev/null || echo desconhecida) -> nova: $COMMIT"

log "backup do código atual em $BACKUP"
sudo tar czf "$BACKUP" --exclude="$(basename "$APP_DIR")/data" -C "$(dirname "$APP_DIR")" "$(basename "$APP_DIR")"

log "extraindo a versão nova"
# data/ e secrets/ ficam de fora por inteiro (o banco e as credenciais são do servidor) e os
# arquivos não herdam o dono do pacote (root): extrair data/ como root deixava o banco
# somente leitura para o container (usuário app, uid 1000).
sudo tar xf "$TARBALL" -C "$APP_DIR" --no-same-owner --anchored \
  --exclude=.env --exclude=data --exclude=secrets
rm -f "$TARBALL"

if [ -n "$ENV_FILE" ]; then
  log "instalando o .env gerado dos GitHub Secrets"
  sudo install -m 600 -o "$(id -un)" -g "$(id -gn)" "$ENV_FILE" "$APP_DIR/.env"
  rm -f "$ENV_FILE"
fi

# O container roda como `app` (uid 1000) e precisa escrever no banco.
sudo mkdir -p "$APP_DIR/data"
sudo chown -R 1000:1000 "$APP_DIR/data"

# Restaura o backup, sobe a versão anterior de novo e termina com erro.
rollback() {
  log "ROLLBACK para a versão anterior"
  sudo tar xzf "$BACKUP" -C "$(dirname "$APP_DIR")"
  cd "$APP_DIR"
  if ! sudo docker compose up -d --build; then
    log "ATENÇÃO: o rollback também falhou ao subir o container"
    exit 1
  fi
  if health_ok; then
    log "rollback concluído; a versão anterior continua no ar"
  else
    log "ATENÇÃO: rollback também não respondeu ao health check"
  fi
  exit 1
}

log "rebuild do container"
cd "$APP_DIR"
if ! sudo docker compose up -d --build; then
  log "build/subida da versão nova falhou"
  rollback
fi

if health_ok; then
  echo "commit:$COMMIT" | sudo tee "$APP_DIR/.deployed" >/dev/null
  sudo docker image prune -f >/dev/null || true
  log "OK: $COMMIT no ar"
  exit 0
fi

log "health check falhou; últimos logs:"
sudo docker compose logs --tail 40 bot || true
rollback
