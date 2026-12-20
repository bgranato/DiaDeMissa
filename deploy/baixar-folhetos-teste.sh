#!/usr/bin/env bash
# Copia por scp os PDFs do servidor para a pasta de fixtures locais de teste.
# Uso: bash deploy/baixar-folhetos-teste.sh
#
# Baixa:
#   - <VPS_HOST>:/var/lib/diademissa/pdfs/archive/<AAAA-MM-DD>.pdf
#     (ignora *-celebrante.pdf e arquivos que nao batem na regex de data)
#   - <APP_DIR>/data/folhetos-manuais/*.pdf (mesmo nome do arquivo)
# Copia tambem tmp-pdfs-falha/*.pdf (local, se existir).
# So baixa arquivos que ainda nao existem em backend/tests/fixtures/folhetos-arquivo/.
source "$(dirname "$0")/_comum.sh"

set -euo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$RAIZ"

FIXTURES_DIR="backend/tests/fixtures/folhetos-arquivo"
REGEX_DATA='^[0-9]{4}-[0-9]{2}-[0-9]{2}\.pdf$'

SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=15"
SCP_OPTS="-q -o BatchMode=yes -o ConnectTimeout=15"

mkdir -p "$FIXTURES_DIR"

echo "== Baixando PDFs do arquivo (archive) para $FIXTURES_DIR/"
remotos_archive="$(ssh $SSH_OPTS "$VPS_HOST" "ls -1 '/var/lib/diademissa/pdfs/archive/' 2>/dev/null || true")"
for nome in $remotos_archive; do
  [ -n "$nome" ] || continue
  # ignora arquivos do celebrante
  case "$nome" in
    *-celebrante.pdf)
      echo "  ignorado (celebrante): $nome"
      continue
      ;;
  esac
  # valida nome no formato AAAA-MM-DD.pdf
  if [[ ! "$nome" =~ $REGEX_DATA ]]; then
    echo "  ignorado (nao eh AAAA-MM-DD.pdf): $nome"
    continue
  fi
  destino="$FIXTURES_DIR/$nome"
  if [ -f "$destino" ]; then
    echo "  ja existe (pulando): $nome"
    continue
  fi
  echo "  baixando: $nome"
  scp $SCP_OPTS "$VPS_HOST:/var/lib/diademissa/pdfs/archive/$nome" "$FIXTURES_DIR/"
done

echo "== Baixando PDFs de folhetos-manuais para $FIXTURES_DIR/"
remotos_manuais="$(ssh $SSH_OPTS "$VPS_HOST" "ls -1 '$APP_DIR/data/folhetos-manuais/' 2>/dev/null || true")"
for nome in $remotos_manuais; do
  [ -n "$nome" ] || continue
  case "$nome" in
    *.pdf) ;;
    *) continue ;;
  esac
  destino="$FIXTURES_DIR/$nome"
  if [ -f "$destino" ]; then
    echo "  ja existe (pulando): $nome"
    continue
  fi
  echo "  baixando: $nome"
  scp $SCP_OPTS "$VPS_HOST:$APP_DIR/data/folhetos-manuais/$nome" "$FIXTURES_DIR/"
done

echo "== Copiando tmp-pdfs-falha/*.pdf para $FIXTURES_DIR/ (se existir)"
shopt -s nullglob
arquivos_falha=(tmp-pdfs-falha/*.pdf)
shopt -u nullglob
if [ "${#arquivos_falha[@]}" -gt 0 ]; then
  for arquivo in "${arquivos_falha[@]}"; do
    [ -f "$arquivo" ] || continue
    nome="$(basename "$arquivo")"
    destino="$FIXTURES_DIR/$nome"
    if [ -f "$destino" ]; then
      echo "  ja existe (pulando): $nome"
      continue
    fi
    echo "  copiando: $nome"
    cp "$arquivo" "$destino/"
  done
else
  echo "  pasta tmp-pdfs-falha nao existe ou esta vazia; ignorando."
fi

echo "== Conferindo a data impressa de cada folheto (regra 11)"
python3 "$(dirname "$0")/../backend/scripts/conferir_datas_fixtures.py" "$FIXTURES_DIR" || echo "AVISO: conferência de datas não rodou"

echo "== Resumo da pasta $FIXTURES_DIR"
ls "$FIXTURES_DIR" | wc -l
du -sh "$FIXTURES_DIR"
