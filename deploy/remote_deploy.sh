#!/usr/bin/env bash
# Deploy no servidor (executado pelo GitHub Actions via SSH).
#
# Uso: bash remote_deploy.sh <commit> <arquivo.tar>
#   <arquivo.tar> = `git archive` do commit, já copiado para o servidor.
#
# Passos: backup do código atual -> extrai a versão nova (sem tocar em .env, data/ e
# secrets/) -> rebuild do container -> health check. Se o health falhar, restaura o
# backup e sobe a versão anterior de novo (rollback) e termina com erro.
set -euo pipefail

COMMIT="$1"
TARBALL="$2"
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
sudo tar xf "$TARBALL" -C "$APP_DIR" --exclude=.env --exclude='data/*' --exclude='secrets/*'
rm -f "$TARBALL"

log "rebuild do container"
cd "$APP_DIR"
sudo docker compose up -d --build

if health_ok; then
  echo "commit:$COMMIT" | sudo tee "$APP_DIR/.deployed" >/dev/null
  sudo docker image prune -f >/dev/null || true
  log "OK: $COMMIT no ar"
  exit 0
fi

log "health check falhou; últimos logs:"
sudo docker compose logs --tail 40 bot || true
log "ROLLBACK para a versão anterior"
sudo tar xzf "$BACKUP" -C "$(dirname "$APP_DIR")"
sudo docker compose up -d --build
if health_ok; then
  log "rollback concluído; a versão anterior continua no ar"
else
  log "ATENÇÃO: rollback também não respondeu ao health check"
fi
exit 1
