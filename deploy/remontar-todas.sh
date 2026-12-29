#!/usr/bin/env bash
# Remonta TODAS as missas do arquivo na VPS, em sequência e sem espera fixa,
# pelo mesmo código da rodada automática (backend/scripts/montar_data.py).
#
# Por que existe (17/12): remontar 44 datas com montar-agora.sh + "sleep 100"
# por data levou 1h40, e o "--status" lia o banco, que mostra "concluido" mesmo
# quando a remontagem não entrou (ex.: trava OCUPADO). Aqui cada data roda em
# primeiro plano, uma depois da outra (a trava nunca colide), e o resultado de
# cada uma vem da LINHA DO LOG daquela execução.
#
# Uso:
#   remontar-todas.sh                  dispara em segundo plano na VPS e sai
#   remontar-todas.sh AAAA-MM-DD ...   só as datas informadas
#   remontar-todas.sh --resultado      mostra o andamento ou o resultado final
#
# PDF de cada data: /var/lib/diademissa/pdfs/archive/AAAA-MM-DD.pdf; se houver
# em /var/www/diademissa/data/folhetos-manuais/ um arquivo DD-MM-AAAA-*.pdf,
# ele tem preferência (folhetos de SP e edição Celular).
set -u

RAIZ="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
CONF="$RAIZ/deploy/deploy.env"
[ -f "$CONF" ] || { echo "ERRO: não encontrei $CONF (rode na raiz do projeto)."; exit 2; }
VPS_HOST="$(grep -E '^VPS_HOST=' "$CONF" | head -1 | cut -d= -f2- | tr -d '"')"
APP_DIR="$(grep -E '^APP_DIR=' "$CONF" | head -1 | cut -d= -f2- | tr -d '"')"
[ -n "$VPS_HOST" ] && [ -n "$APP_DIR" ] || { echo "ERRO: VPS_HOST ou APP_DIR vazio em $CONF."; exit 2; }
RES="$APP_DIR/backend/data/logs/remontar-todas.txt"

if [ "${1:-}" = "--resultado" ]; then
    ssh -o BatchMode=yes "$VPS_HOST" "cat '$RES' 2>/dev/null || echo 'Nenhuma remontagem registrada.'"
    exit $?
fi

for d in "$@"; do
    [[ "$d" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "ERRO: data inválida: $d"; exit 2; }
done
DATAS="$*"

# 1) grava o roteiro na VPS; 2) roda em segundo plano (stdin de processo em
# segundo plano é /dev/null, por isso o roteiro vai para um arquivo antes).
RUN="$APP_DIR/backend/data/logs/remontar-todas.run.sh"
ssh -o BatchMode=yes "$VPS_HOST" "mkdir -p '$APP_DIR/backend/data/logs' && cat > '$RUN'" <<'REMOTO' || { echo "ERRO: não consegui gravar o roteiro na VPS (ssh)"; exit 1; }
set -u
ARQ=/var/lib/diademissa/pdfs/archive
MAN=/var/www/diademissa/data/folhetos-manuais
LOGS="$APP_DIR/backend/data/logs"
mkdir -p "$LOGS"
if [ -n "$DATAS" ]; then
    lista="$DATAS"
else
    # TODAS as datas com PDF: arquivo (AAAA-MM-DD.pdf) e folhetos manuais
    # (DD-MM-AAAA-*.pdf). 28/12: data só com folheto manual ficava de fora.
    lista="$( { ls "$ARQ" 2>/dev/null | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}\.pdf$' | sed 's/\.pdf$//'; \
               ls "$MAN" 2>/dev/null | grep -E '^[0-9]{2}-[0-9]{2}-[0-9]{4}-.*\.pdf$' | sed -E 's/^([0-9]{2})-([0-9]{2})-([0-9]{4}).*/\3-\2-\1/'; } | sort -u | awk -v h="$(TZ=America/Sao_Paulo date +%F)" '$0 < h')"
    # (só datas PASSADAS: remontar missa de hoje em diante poderia mandar aos
    #  usuários o aviso de "missa disponível"; essas a rodada automática cuida)
fi
total=$(echo $lista | wc -w)
{ echo "INICIO $(date '+%F %T') | $total data(s)"; echo "EM ANDAMENTO"; } > "$RES.tmp"; mv "$RES.tmp" "$RES"
ok=0; falhas=0; n=0
for d in $lista; do
    n=$((n+1))
    a=${d:0:4}; m=${d:5:2}; dia=${d:8:2}
    pdf="$(ls "$MAN"/"$dia-$m-$a"-*.pdf 2>/dev/null | head -1)"
    [ -n "$pdf" ] || pdf="$ARQ/$d.pdf"
    log="$LOGS/montar-$d.log"
    if [ ! -f "$pdf" ]; then
        linha="$d: FALHOU (PDF não encontrado)"
    else
        ( cd "$APP_DIR/backend" && timeout 600 .venv/bin/python scripts/montar_data.py "$d" --pdf "$pdf" ) > "$log" 2>&1
        # Resultado pela linha da PRÓPRIA execução (montar_data.py, 28/12):
        # "REMONTAGEM: GRAVADA (...)" + "PENDENCIAS: N"; nunca pelo banco.
        g="$(grep -o '^REMONTAGEM: GRAVADA.*' "$log" | tail -1)"
        if [ -n "$g" ]; then
            pen="$(grep -o '^PENDENCIAS: .*' "$log" | tail -1 | sed 's/PENDENCIAS: //')"
            linha="$d: gravada (divergencias=${pen:-?}) $(basename "$pdf")"
        elif grep -q '^REMONTAGEM: NAO GRAVADA' "$log"; then
            linha="$d: FALHOU ($(grep -o '^REMONTAGEM: NAO GRAVADA.*' "$log" | tail -1 | cut -c1-160))"
        else
            motivo="$(grep -E 'OCUPADO|não publicou|falhou|Traceback|ERRO|MOTIVO' "$log" | tail -1 | cut -c1-160)"
            linha="$d: FALHOU (${motivo:-sem linha 'gravada pela FASE 2' no log})"
        fi
    fi
    case "$linha" in *": gravada (divergencias=0)"*) ok=$((ok+1));; *) falhas=$((falhas+1));; esac
    sed -i '/^EM ANDAMENTO/d' "$RES"
    echo "$linha" >> "$RES"
    echo "EM ANDAMENTO $n/$total" >> "$RES"
done
sed -i '/^EM ANDAMENTO/d' "$RES"
echo "FIM $(date '+%F %T') | gravadas sem pendência: $ok | com falha ou pendência: $falhas" >> "$RES"
REMOTO
ssh -o BatchMode=yes "$VPS_HOST" "APP_DIR='$APP_DIR' RES='$RES' DATAS='$DATAS' setsid nohup bash '$RUN' > /dev/null 2>&1 < /dev/null &" \
    || { echo "ERRO: disparo falhou (ssh); nada foi remontado"; exit 1; }
echo "Remontagem disparada na VPS. Acompanhe com: bash deploy/remontar-todas.sh --resultado"
