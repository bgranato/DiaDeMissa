#!/usr/bin/env bash
# Montagem sob demanda de UMA data na VPS, pelo mesmo código da rodada automática
# (backend/scripts/montar_data.py). Não reescreve o pipeline, não usa LLM real.
#
# Uso:
#   montar-agora.sh AAAA-MM-DD          dispara montagem em segundo plano na VPS e sai
#   montar-agora.sh --status AAAA-MM-DD imprime STATUS / DIVERGENCIAS / MOTIVO
set -u

RAIZ="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
CONF="$RAIZ/deploy/deploy.env"
[ -f "$CONF" ] || { echo "ERRO: não encontrei $CONF (rode na raiz do projeto)."; exit 2; }
VPS_HOST="$(grep -E '^VPS_HOST=' "$CONF" | head -1 | cut -d= -f2- | tr -d '"')"
APP_DIR="$(grep -E '^APP_DIR=' "$CONF" | head -1 | cut -d= -f2- | tr -d '"')"
ENV_FILE="$(grep -E '^ENV_FILE=' "$CONF" | head -1 | cut -d= -f2- | tr -d '"')"
[ -z "$ENV_FILE" ] && ENV_FILE="$APP_DIR/backend/.env"
[ -n "$VPS_HOST" ] && [ -n "$APP_DIR" ] || { echo "ERRO: VPS_HOST ou APP_DIR vazio em $CONF."; exit 2; }

# Valida a data com regex E com python3 datetime.strptime (calendário real).
# date -d é GNU date (não existe no BSD date do macOS); usa-se python3 para ser multiplataforma.
validar_data() {
    local d="$1"
    [[ "$d" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "ERRO: data inválida (formato AAAA-MM-DD): $d" >&2; exit 2; }
    python3 -c "from datetime import datetime; datetime.strptime('$d', '%Y-%m-%d')" >/dev/null 2>&1 || { echo "ERRO: data inválida no calendário: $d" >&2; exit 2; }
}

acao="${1:-}"
if [ "$acao" = "--status" ]; then
    data="${2:-}"
    [ -n "$data" ] || { echo "Uso: montar-agora.sh --status AAAA-MM-DD"; exit 2; }
    validar_data "$data"
    DATA_B64="$(printf '%s' "$data" | base64 | tr -d '\n')"
    ENV_B64="$(printf '%s' "$ENV_FILE" | base64 | tr -d '\n')"
    APP_DIR_B64="$(printf '%s' "$APP_DIR" | base64 | tr -d '\n')"
    # Somente leitura: banco (read-only) + fim do log. Nada de deploy.env impresso.
    ssh -o BatchMode=yes "$VPS_HOST" "python3 - '$DATA_B64' '$ENV_B64' '$APP_DIR_B64'" <<'PY'
import base64, json, os, re, sqlite3, sys
data_iso, env_file, app_dir = (base64.b64decode(s).decode() for s in sys.argv[1:4])


def ler_env():
    env = {}
    try:
        for linha in open(env_file, encoding="utf-8"):
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            k, v = linha.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


env = ler_env()
url = env.get("DATABASE_URL", "")
m = re.match(r"^sqlite(?:\+\w+)?:///(.+)$", url)
if not m:
    print("ERRO: DATABASE_URL não é SQLite."); sys.exit(1)
caminho = m.group(1)
if not caminho.startswith("/"):
    caminho = os.path.join(os.path.dirname(env_file), caminho)
con = sqlite3.connect(f"file:{caminho}?mode=ro", uri=True)
con.execute("PRAGMA query_only = ON")

cur = con.execute(
    "SELECT status_processamento, revisao_json, observacoes FROM missas WHERE data=?",
    (data_iso,),
)
row = cur.fetchone()
log_path = app_dir + "/backend/data/logs/montar-" + data_iso + ".log"


def ultimas_linhas(caminho, n=60):
    try:
        with open(caminho, "r", encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()[-n:]
    except OSError:
        return []


def divergencias(revisao):
    try:
        rj = json.loads(revisao) if revisao else {}
        conf = rj.get("conferencia") if isinstance(rj, dict) else {}
        rem = conf.get("divergencias_restantes") if isinstance(conf, dict) else []
        return len(rem) if isinstance(rem, list) else 0
    except Exception:
        return 0


def motivo_do_log():
    for l in reversed(ultimas_linhas(log_path)):
        if l.startswith("MOTIVO: "):
            return l[len("MOTIVO: "):]
    return ""


# Primeiro: a remontagem ENTROU? (linha do log desta execução). O STATUS do
# banco pode ser da versão antiga quando ela não entrou (28/12/2026).
_rem = [l for l in ultimas_linhas(log_path) if l.startswith("REMONTAGEM: ")]
print(_rem[-1] if _rem else "REMONTAGEM: sem resultado no log ainda (em andamento?)")
_pen = [l for l in ultimas_linhas(log_path) if l.startswith("PENDENCIAS: ")]
if _pen:
    print(_pen[-1])

if row is not None:
    status, revisao, observacoes = row
    print("STATUS: %s" % status)
    print("DIVERGENCIAS: %d" % divergencias(revisao))
    if status != "concluido":
        print("MOTIVO: %s" % (motivo_do_log() or observacoes or "não concluído"))
else:
    linhas = ultimas_linhas(log_path)
    idx = None
    for i in range(len(linhas) - 1, -1, -1):
        if linhas[i].startswith("STATUS: "):
            idx = i
            break
    if idx is not None:
        for l in linhas[idx:idx + 3]:
            if l:
                print(l)
    else:
        print("STATUS: em andamento")
PY
    exit $?
fi

[ -n "$acao" ] || { echo "Uso: montar-agora.sh AAAA-MM-DD [--pdf CAMINHO]  |  montar-agora.sh --status AAAA-MM-DD"; exit 2; }
data="$acao"
validar_data "$data"

# --pdf CAMINHO (opcional): repassa um PDF local ao montar_data.py na VPS,
# pulando o download da página oficial.
pdf_caminho=""
if [ "${2:-}" = "--pdf" ]; then
    pdf_caminho="${3:-}"
    [ -n "$pdf_caminho" ] || { echo "ERRO: --pdf requer um CAMINHO" >&2; exit 2; }
fi

# Passe a data (e o PDF, quando informado) ao ssh com printf %q
# (sem set -x, sem imprimir deploy.env).
DATA_Q="$(printf '%q' "$data")"
PDF_Q=""
[ -n "$pdf_caminho" ] && PDF_Q="$(printf '%q' "$pdf_caminho")"
LOCK="$APP_DIR/backend/data/scheduler.lock"
LOG_DIR="$APP_DIR/backend/data/logs"
LOG="$LOG_DIR/montar-$data.log"

# Dispara montar_data.py em segundo plano na VPS (mesma trava do scheduler) e sai.
if [ -n "$PDF_Q" ]; then
    ssh -o BatchMode=yes "$VPS_HOST" "mkdir -p '$LOG_DIR' && setsid nohup bash -c 'cd $APP_DIR/backend && .venv/bin/python scripts/montar_data.py $DATA_Q --pdf $PDF_Q' > '$LOG' 2>&1 &" \
        || { echo "ERRO: disparo falhou (ssh); nada foi montado"; exit 1; }
else
    ssh -o BatchMode=yes "$VPS_HOST" "mkdir -p '$LOG_DIR' && setsid nohup bash -c 'cd $APP_DIR/backend && .venv/bin/python scripts/montar_data.py $DATA_Q' > '$LOG' 2>&1 &" \
        || { echo "ERRO: disparo falhou (ssh); nada foi montado"; exit 1; }
fi
echo "Montagem disparada em segundo plano: $LOG"
