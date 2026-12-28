#!/usr/bin/env bash
# Instala (ou confere) na VPS o cron que GARANTE as missas no ar
# (backend/scripts/garantir_missas.py). Roda fora do processo do site:
# se o site ou o agendador interno travarem, o cron continua.
#
# Uso (na raiz do projeto):
#   bash deploy/instalar-cron.sh          instala/atualiza (idempotente) e mostra
#   bash deploy/instalar-cron.sh --ver    só mostra a linha instalada e o fim do log
#   bash deploy/instalar-cron.sh --agora  roda uma vez agora (com limite de tempo) e mostra a saída
#
# Horário: a cada 3 horas, aos 20 minutos (8 vezes por dia, todos os dias).
# Não lê nem imprime o .env. Não mexe em nenhuma outra linha do crontab.
# shellcheck disable=SC1091
source "$(dirname "$0")/_comum.sh"

MARCA="# diademissa-garantir-missas"
LOG_REL="backend/data/logs/garantir_missas.log"
CMD="cd '$APP_DIR/backend' && mkdir -p data/logs && timeout 1500 .venv/bin/python scripts/garantir_missas.py >> '$APP_DIR/$LOG_REL' 2>&1"
LINHA="20 */3 * * * $CMD $MARCA"

case "${1:-}" in
  --ver)
    remoto "crontab -l 2>/dev/null | grep -F '$MARCA' || echo 'CRON NÃO INSTALADO'; echo '--- fim do log ---'; tail -20 '$LOG_REL' 2>/dev/null || echo '(sem log ainda)'"
    exit 0 ;;
  --agora)
    remoto "cd backend && mkdir -p data/logs && timeout 1500 .venv/bin/python scripts/garantir_missas.py 2>&1 | tee -a '$APP_DIR/$LOG_REL' | tail -40"
    exit $? ;;
esac

LINHA_B64="$(printf '%s' "$LINHA" | base64 | tr -d '\n')"
remoto "test -f backend/scripts/garantir_missas.py || { echo 'ERRO: backend/scripts/garantir_missas.py não está na VPS (faça o deploy antes).'; exit 1; }
NOVA=\$(printf '%s' '$LINHA_B64' | base64 -d)
( crontab -l 2>/dev/null | grep -vF '$MARCA'; echo \"\$NOVA\" ) | crontab -
echo 'Fuso do servidor:' \$(date +%Z)
echo 'Linha instalada:'; crontab -l | grep -F '$MARCA'"
registrar "CRON garantir-missas instalado/atualizado"
