#!/usr/bin/env bash
# Conferência PALAVRA POR PALAVRA de todas as missas do banco da VPS contra o
# PDF de cada data (backend/scripts/conferir_palavras.py). Somente leitura:
# não grava no banco, não manda e-mail, não lê nem imprime o .env.
#
# Uso (na raiz do projeto):
#   bash deploy/conferir-palavras.sh            todas as missas
#   bash deploy/conferir-palavras.sh DATA ...   só estas datas
# Resultado: relatorios/conferencia-palavras.txt (relatório completo) e, na
# tela, a linha final CONFERENCIA_PALAVRAS e o resumo de cada data.
# shellcheck disable=SC1091
source "$(dirname "$0")/_comum.sh"

DATAS="$*"
LOG_REL="backend/data/logs/conferencia-palavras.txt"
remoto "cd backend && mkdir -p data/logs && timeout 1500 .venv/bin/python scripts/conferir_palavras.py $DATAS > '$APP_DIR/$LOG_REL' 2>&1; echo \"saida=\$?\" >> '$APP_DIR/$LOG_REL'" \
  || { echo "ERRO: não consegui rodar a conferência na VPS (ssh)"; exit 1; }
mkdir -p relatorios
remoto "cat '$LOG_REL'" > relatorios/conferencia-palavras.txt \
  || { echo "ERRO: não consegui copiar o relatório da VPS"; exit 1; }
grep -E '^(===|CONFERENCIA_PALAVRAS|saida=|Traceback|[A-Za-z]*Error)' relatorios/conferencia-palavras.txt || true
echo "Relatório completo: relatorios/conferencia-palavras.txt ($(wc -l < relatorios/conferencia-palavras.txt) linhas)"
