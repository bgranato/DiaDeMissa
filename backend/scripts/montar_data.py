"""Monta UMA data sob demanda, usando exatamente a mesma função da rodada automática.

Não reescreve o pipeline: chama ``_processar_edicao``
(backend/app/services/daily_pipeline.py) diretamente, com os mesmos parâmetros
e guarda-costas (freio, ancoragem, ``persistir_missa``, trava de concorrência).

Uso:
    python backend/scripts/montar_data.py AAAA-MM-DD [--pdf CAMINHO]
"""
from __future__ import annotations

import fcntl
import logging
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# Permite rodar como script: backend/scripts/montar_data.py
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

# Referências a objetos de MÓDULO (não cópias), para que testes possem
# monkeypatchar SessionLocal, obter_pagina_folhetos etc. nos módulos de origem.
from app.core import database as database_mod
from app.models.missa import Missa as MissaModel
import app.pipeline.download as download_mod
from app.services.daily_pipeline import _processar_edicao

logger = logging.getLogger("montar_data")

# MESMA trava da rodada automática: scheduler.py usa fcntl.flock neste arquivo.
LOCK_FILE = Path(__file__).resolve().parents[1] / "data" / "scheduler.lock"

HOJE = datetime.now(ZoneInfo("America/Sao_Paulo")).date()

# PDFs já arquivados de cada data (os mesmos que remontar-todas.sh usa).
# Data PASSADA sem --pdf usa o arquivo DESTA data: o endereço fixo da fonte
# serve o folheto da semana, que a regra "a data impressa manda" recusa gravar
# em outra data (28/12/2026: 09/08, 29/08 e 13/12 "remontadas" sem mudar nada).
ARQUIVO_PDFS = Path("/var/lib/diademissa/pdfs/archive")
FOLHETOS_MANUAIS = Path("/var/www/diademissa/data/folhetos-manuais")

# Resultados de _processar_edicao que significam "a montagem nova FOI gravada".
# pendente_fase2 NÃO grava nada (revisão independente 28/12): fica de fora.
GRAVOU = {"publicada_fase2", "ok", "pendente_revisao"}


def pdf_arquivado(data_alvo: date) -> Path | None:
    """PDF desta data no servidor: folheto manual (DD-MM-AAAA-*.pdf) ou arquivo."""
    d = data_alvo
    try:
        manuais = sorted(FOLHETOS_MANUAIS.glob(f"{d:%d-%m-%Y}-*.pdf"))
    except OSError:
        manuais = []
    if manuais:
        return manuais[0]
    arq = ARQUIVO_PDFS / f"{d.isoformat()}.pdf"
    return arq if arq.is_file() else None


def _divergencias(revisao_json) -> int:
    if not isinstance(revisao_json, dict):
        return 0
    conferencia = revisao_json.get("conferencia")
    if not isinstance(conferencia, dict):
        return 0
    restantes = conferencia.get("divergencias_restantes")
    return len(restantes) if isinstance(restantes, list) else 0


def main(argv: list[str]) -> int:
    # argv[0] é o nome do programa. argv[1] é a data; opcionalmente "--pdf CAMINHO"
    # (após a data) fornece um PDF local para montar em vez de baixar da página oficial.
    pdf_caminho = None
    resto = argv[1:]
    if "--pdf" in resto:
        idx = resto.index("--pdf")
        if idx + 1 >= len(resto):
            print("ERRO: --pdf requer um CAMINHO", flush=True)
            return 2
        pdf_caminho = resto[idx + 1]
        resto = resto[:idx] + resto[idx + 2:]
    if len(resto) != 1:
        print("Uso: montar_data.py AAAA-MM-DD [--pdf CAMINHO]", flush=True)
        return 2
    texto = resto[0]

    # Valida formato AAAA-MM-DD (mesma regra do montar-agora.sh) e calendário real.
    import re
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto):
        print("ERRO: data inválida (formato AAAA-MM-DD): %s" % texto, flush=True)
        return 2
    try:
        data_alvo = date.fromisoformat(texto)
    except ValueError:
        print("ERRO: data inválida no calendário: %s" % texto, flush=True)
        return 2
    if texto != data_alvo.isoformat():
        print("ERRO: data inválida (formato AAAA-MM-DD): %s" % texto, flush=True)
        return 2

    conteudo_pdf = None
    if pdf_caminho is not None:
        try:
            conteudo_pdf = Path(pdf_caminho).read_bytes()
        except OSError as e:
            print("ERRO: não foi possível ler o PDF %s (%s)" % (pdf_caminho, e), flush=True)
            return 2

    # Trava compartilhada com a rodada automática (mesmo arquivo, flock não-bloqueante).
    lock_fp = None
    try:
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        lock_fp = open(LOCK_FILE, "w+")
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("OCUPADO", flush=True)
        print("REMONTAGEM: NAO GRAVADA (OCUPADO: outra montagem em andamento)", flush=True)
        if lock_fp is not None:
            lock_fp.close()
        return 1
    except OSError as e:
        print("ERRO: não foi possível abrir a trava %s (%s)" % (LOCK_FILE, e), flush=True)
        print("REMONTAGEM: NAO GRAVADA (erro na trava)", flush=True)
        if lock_fp is not None:
            lock_fp.close()
        return 1

    try:
        return _montar(data_alvo, conteudo_pdf)
    except Exception as e:  # nunca sair sem dizer se gravou
        print("REMONTAGEM: NAO GRAVADA (excecao: %s: %s)" % (type(e).__name__, e), flush=True)
        return 1
    finally:
        if lock_fp is not None:
            try:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            lock_fp.close()


def _montar(data_alvo, conteudo_pdf) -> int:
    if True:
        eh_passada = data_alvo < HOJE
        if eh_passada and conteudo_pdf is None:
            arq = pdf_arquivado(data_alvo)
            if arq is None:
                # Sem PDF desta data, baixar o folheto da semana só seria recusado
                # pela data impressa. Diz e para.
                print("REMONTAGEM: NAO GRAVADA (sem PDF arquivado desta data; use --pdf)", flush=True)
                return 1
            conteudo_pdf = arq.read_bytes()
            print("PDF: usando o arquivado desta data (%s)" % arq, flush=True)

        db = database_mod.SessionLocal()
        try:
            fonte_url_passada = None
            if eh_passada:
                # Datas passadas usam a fonte_pdf_url já gravada no banco.
                row = (
                    db.query(MissaModel)
                    .filter(MissaModel.data == data_alvo)
                    .first()
                )
                if row is not None:
                    fonte_url_passada = row.fonte_pdf_url or None

            # Com --pdf, monta a partir dos bytes locais e pule o download da página
            # (obter_pagina_folhetos) — o ponto que levantava FonteFolhetoIndisponível.
            if conteudo_pdf is not None:
                html = ""
            else:
                html = download_mod.obter_pagina_folhetos()
            resultado = _processar_edicao(
                db,
                data_alvo,
                html,
                # "Montar agora" é pedido explícito: SEMPRE remonta, mesmo com o
                # mesmo PDF (hash) já publicado. Sem isso, correções na montagem
                # (resumo, estrutura) nunca chegavam às missas já no ar.
                forcar=True,
                verificador=False,
                fonte_reserva=False,
                fonte_reserva_fonte=None,
                fonte_url_passada=fonte_url_passada,
                conteudo_pdf=conteudo_pdf,
            )
            # Re-leitura do status DENTRO/DEPOIS da mesma transação de gravação:
            # expira objetos do sessão e re-lê do banco, nunca confia em valor lido antes.
            db.expire_all()
            missa = (
                db.query(MissaModel)
                .filter(MissaModel.data == data_alvo)
                .first()
            )
        finally:
            db.close()

        status = (
            missa.status_processamento
            if missa is not None
            else (resultado or {}).get("status", "desconhecido")
        )
        revisao_json = missa.revisao_json if missa is not None else None
        n_div = _divergencias(revisao_json)

        st_res = str((resultado or {}).get("status", "desconhecido"))
        gravou = st_res in GRAVOU
        # A primeira linha diz se a remontagem ENTROU. O STATUS abaixo é o que
        # está no banco e pode ser da versão antiga quando a remontagem não entrou.
        if gravou:
            print("REMONTAGEM: GRAVADA (%s)" % st_res, flush=True)
        else:
            print("REMONTAGEM: NAO GRAVADA (%s: %s) - o banco ficou com a versão anterior"
                  % (st_res, (resultado or {}).get("motivo", "")), flush=True)
        if gravou:
            # Pendências da conferência com o PDF desta montagem. DIVERGENCIAS (do
            # banco) fica 0 na FASE 2 e não mede o texto (revisão independente 28/12).
            print("PENDENCIAS: %s" % (resultado or {}).get("divergencias", "desconhecido"), flush=True)
        print("STATUS: %s" % status, flush=True)
        print("DIVERGENCIAS: %d" % n_div, flush=True)
        if status != "concluido":
            motivo = None
            if missa is not None and missa.observacoes:
                motivo = missa.observacoes
            if not motivo:
                motivo = (resultado or {}).get("motivo", "")
            if not motivo:
                motivo = "não concluído"
            print("MOTIVO: %s" % motivo, flush=True)
        return 0 if gravou else 1


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    sys.exit(main(sys.argv))
