#!/usr/bin/env bash
# Publica na VPS via rsync (sem Git no servidor), publicando EXATAMENTE o commit do origin/main:
#   1. git fetch origin + git rev-parse origin/main  -> commit exato
#   2. git archive do commit para pasta temporária /tmp/diademissa-deploy-<timestamp>/
#   3. build do site dentro da pasta temporária (npm --prefix <temp>/web run build)
#   4. envio de web/dist e backend/app a PARTIR da pasta temporária (rsync)
#   5. comparar requirements.txt, modelos (backend/app/models) e scripts de migração ANTES de enviar
#   6. dry-run rsync --checksum + checagem de .version (find -newer) para detectar conflito
#   7. backup datado dos arquivos substituídos na VPS (pasta rollback/<data>)
#   8. chown diademissa nos arquivos enviados
#   9. systemctl restart diademissa-api + health check em HEALTH_URL
# Uso: bash deploy/deploy.sh
# Nunca toca no .env, no banco nem em outros serviços (addstock, gogenda, nginx).
source "$(dirname "$0")/_comum.sh"

set -euo pipefail

nl=$'\n'

DIR_PROJETO="$(cd "$(dirname "$0")/.." && pwd)"

# --- exclusões do backend/app (regra 2) ---
EXCLUIR_BACKEND="--exclude=.env --exclude=data/ --exclude=.venv --exclude=__pycache__ --exclude=*.pdf"
DATA="$(date +%Y%m%d_%H%M%S)"
BACKUP_ROOT="$APP_DIR/rollback"
BACKUP_DIR="$BACKUP_ROOT/$DATA"

# ---------- Argumentos ----------
SIMULAR=0
for arg in "$@"; do
  case "$arg" in
    --simular) SIMULAR=1 ;;
    *) echo "Argumento desconhecido: $arg" >&2; exit 1 ;;
  esac
done

# ---------- Correção 1: publicar exatamente o commit do origin/main ----------
echo "== 1. Obter commit exato do origin/main (não a pasta de trabalho local)"
git fetch -q origin
ALVO="$(git rev-parse origin/main)"
echo "Commit alvo: $ALVO: $(git log -1 --format=%s "$ALVO")"

DIR_TEMP="/tmp/diademissa-deploy-${DATA}"
mkdir -p "$DIR_TEMP"
git archive --format=tar "$ALVO" | tar -x -C "$DIR_TEMP"
echo "Exportado para $DIR_TEMP"

trap 'rm -rf "$DIR_TEMP"' EXIT

# ---------- Correção 1: copiar web/.env.production para a pasta temporária ----------
if [ -f "$DIR_PROJETO/web/.env.production" ]; then
  cp "$DIR_PROJETO/web/.env.production" "$DIR_TEMP/web/.env.production"
else
  echo "ERRO: web/.env.production não encontrado na pasta do projeto. Abortando deploy." >&2
  exit 1
fi

# ---------- Correção 2: instalar as dependências do site na pasta temporária ----------
# (link para o node_modules do Dropbox deixava o build travado)
echo "== Instalando dependências do site (npm ci)"
npm --prefix "$DIR_TEMP/web" ci --no-audit --no-fund

echo "== 2. Build do site dentro da pasta temporária"
npm --prefix "$DIR_TEMP/web" run build

# ---------- Correção 3: comparar requirements, modelos e migrações ANTES de enviar ----------
echo "== 3. Comparar dependências, modelos e migrações (antes de enviar)"
MUDANCAS_REQ=""
MUDANCAS_MODELOS=""
MUDANCAS_MIGRACOES=""

# 3a. requirements.txt (só há "mudança" se o arquivo já existe na VPS e difere)
REQ_LOCAL="$DIR_TEMP/backend/requirements.txt"
if [ -f "$REQ_LOCAL" ] && ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "test -f '$APP_DIR/backend/requirements.txt'"; then
  REQ_REMOTO="/tmp/diademissa-requisicoes-remotos-${DATA}.txt"
  ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "cat '$APP_DIR/backend/requirements.txt'" > "$REQ_REMOTO"
  if ! diff -q "$REQ_LOCAL" "$REQ_REMOTO" >/dev/null 2>&1; then
    MUDANCAS_REQ="$(diff -u "$REQ_REMOTO" "$REQ_LOCAL" | sed -n '1,120p' || true)"
  fi
fi

# 3b. modelos do banco (backend/app/models) - apenas se o diretório já existe na VPS
MODELOS_LOCAL="$DIR_TEMP/backend/app/models"
if [ -d "$MODELOS_LOCAL" ] && ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "test -d '$APP_DIR/backend/app/models'"; then
  MUDANCAS_MODELOS="$(rsync -n -r --checksum --itemize-changes "$MODELOS_LOCAL/" "$VPS_HOST:$APP_DIR/backend/app/models/" | awk '$1 ~ /^[<>]f/ {print $NF}')"
fi

# 3c. scripts de migração (backend/migrations/, backend/app/migrations/, nomes com "migrat")
MIGRACOES_LOCAL="$(find "$DIR_TEMP/backend" \( -path '*/migrations/*' -o -iname '*migrat*' \) -type f 2>/dev/null | sort)"
if [ -n "$MIGRACOES_LOCAL" ]; then
  while IFS= read -r mig; do
    [ -z "$mig" ] && continue
    rel="${mig#"$DIR_TEMP"/}"
    if ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "test -f '$APP_DIR/$rel'"; then
      if ! ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "cat '$APP_DIR/$rel'" | diff -q "$mig" - >/dev/null 2>&1; then
        MUDANCAS_MIGRACOES="${MUDANCAS_MIGRACOES}${nl}(alterado vs VPS) $rel"
      fi
    else
      MUDANCAS_MIGRACOES="${MUDANCAS_MIGRACOES}${nl}(ausente na VPS) $rel"
    fi
  done <<< "$MIGRACOES_LOCAL"
fi

if [ -n "$MUDANCAS_REQ" ] || [ -n "$MUDANCAS_MODELOS" ] || [ -n "$MUDANCAS_MIGRACOES" ]; then
  echo "ERRO: há mudanças em dependências, modelos do banco ou scripts de migração." >&2
  echo "Deploy interrompido antes de enviar qualquer arquivo." >&2
  [ -n "$MUDANCAS_REQ" ] && { echo "--- requirements.txt ---"; echo "$MUDANCAS_REQ"; } >&2
  [ -n "$MUDANCAS_MODELOS" ] && { echo "--- modelos do banco (backend/app/models) ---"; echo "$MUDANCAS_MODELOS"; } >&2
  [ -n "$MUDANCAS_MIGRACOES" ] && { echo "--- scripts de migração ---"; echo "$MUDANCAS_MIGRACOES"; } >&2
  exit 1
fi
echo "Sem mudanças em requirements.txt, modelos ou migrações. Prosseguindo."

# ---------- Correção 2: detecção de conflito por .version + find -newer ----------
echo "== 4. Pré-checagens na VPS (conexão + dry-run rsync --checksum)"
ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "test -d '$APP_DIR'" || {
  echo "ERRO: '$APP_DIR' não existe ou não é acessível em $VPS_HOST." >&2; exit 1
}

WEB_MUDANCAS="$(rsync -n -r --checksum --itemize-changes --delete "$DIR_TEMP/web/dist/" "$VPS_HOST:$APP_DIR/web/dist/")"
APP_MUDANCAS="$(rsync -n -r --checksum --itemize-changes $EXCLUIR_BACKEND "$DIR_TEMP/backend/app/" "$VPS_HOST:$APP_DIR/backend/app/")"
SCRIPTS_MUDANCAS="$(rsync -n -r --checksum --itemize-changes $EXCLUIR_BACKEND "$DIR_TEMP/backend/scripts/" "$VPS_HOST:$APP_DIR/backend/scripts/")"

echo "--- dry-run: web/dist/ -> $APP_DIR/web/dist/ ---"
echo "$WEB_MUDANCAS"
echo "--- dry-run: backend/app/ -> $APP_DIR/backend/app/ ---"
echo "$APP_MUDANCAS"
echo "--- dry-run: backend/scripts/ -> $APP_DIR/backend/scripts/ ---"
echo "$SCRIPTS_MUDANCAS"

if [ "$SIMULAR" -eq 1 ]; then
  echo "== MODO SIMULAR: encerrado após dry-run e comparações (nada enviado para a VPS)"
  exit 0
fi

ANTERIOR="$(ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "test -f '$APP_DIR/.version' && cat '$APP_DIR/.version' || echo NAO_EXISTE")"

if [ "$ANTERIOR" != "NAO_EXISTE" ]; then
  echo "Versão anterior publicada em produção: $ANTERIOR"
  NOVOS_NO_SERVIDOR="$(ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "find '$APP_DIR/web/dist' '$APP_DIR/backend/app' -type f -newer '$APP_DIR/.version' -not -path '*__pycache__*' -not -name '*.pdf'")"
  if [ -n "$NOVOS_NO_SERVIDOR" ]; then
    echo "ERRO: os seguintes arquivos estão mais NOVOS que o marcador .version no servidor e seriam sobrescritos:" >&2
    echo "$NOVOS_NO_SERVIDOR" >&2
    echo "Abortando para preservar correções feitas direto na VPS." >&2
    exit 1
  fi
  echo "Nenhum arquivo no servidor é mais novo que .version. Sem conflito."
else
  # primeiro deploy: só continua com CONFIRMO_PRIMEIRO_DEPLOY=SIM
  echo "PRIMEIRO DEPLOY: não existe marcador .version na VPS."
  if [ "${CONFIRMO_PRIMEIRO_DEPLOY:-}" != "SIM" ]; then
    echo "ERRO: primeiro deploy requer a variável de ambiente CONFIRMO_PRIMEIRO_DEPLOY=SIM." >&2
    exit 1
  fi
  echo "Os seguintes arquivos seriam enviados/alterados:"
  echo "$WEB_MUDANCAS"
  echo "$APP_MUDANCAS"
fi

# ---------- Backup ----------
echo "== 5. Backup datado dos arquivos a serem substituídos (rollback)"
ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" "
  mkdir -p '$BACKUP_DIR'
  if [ -d '$APP_DIR/web/dist' ]; then cp -rp '$APP_DIR/web/dist' '$BACKUP_DIR/web.dist'; fi
  if [ -d '$APP_DIR/backend/app' ]; then cp -rp '$APP_DIR/backend/app' '$BACKUP_DIR/backend.app'; fi
"
registrar "DEPLOY iniciado | anterior=$ANTERIOR | novo=$ALVO | backup=$BACKUP_DIR"

# ---------- Publicação ----------
echo "== 6. Publicação (rsync a partir da pasta temporária)"
rsync -avz --delete "$DIR_TEMP/web/dist/" "$VPS_HOST:$APP_DIR/web/dist/"
rsync -avz $EXCLUIR_BACKEND "$DIR_TEMP/backend/app/" "$VPS_HOST:$APP_DIR/backend/app/"
rsync -avz $EXCLUIR_BACKEND "$DIR_TEMP/backend/scripts/" "$VPS_HOST:$APP_DIR/backend/scripts/"
ssh -o BatchMode=yes -o ConnectTimeout=15 "$VPS_HOST" \
  "chown -R diademissa:diademissa '$APP_DIR/web/dist' '$APP_DIR/backend/app' && echo '$ALVO' > '$APP_DIR/.version' && chown diademissa:diademissa '$APP_DIR/.version'"
echo "Arquivos enviados e chown diademissa concluído."

# ---------- Reinício ----------
echo "== 7. Reinício"
if ! reiniciar; then
  registrar "DEPLOY FALHOU no reinício | anterior=$ANTERIOR | novo=$ALVO"
  echo "ERRO: reinício falhou. Rode: bash deploy/rollback.sh" >&2
  exit 1
fi

# ---------- Health check ----------
echo "== 8. Health check"
if saude; then
  registrar "DEPLOY OK | anterior=$ANTERIOR | novo=$ALVO"
  echo "DEPLOY CONCLUÍDO: $ANTERIOR -> $ALVO"
else
  registrar "DEPLOY FALHOU no health check | anterior=$ANTERIOR | novo=$ALVO"
  echo "ERRO: a aplicação não respondeu em $HEALTH_URL. Recomendado: bash deploy/rollback.sh" >&2
  exit 1
fi
