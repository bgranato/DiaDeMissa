"""CRON DA VPS: garante que as missas de hoje e dos próximos 7 dias estão no ar.

Roda FORA do processo do site (crontab do servidor, instalado por
deploy/instalar-cron.sh). Se o site ou o agendador interno travarem, este
cron continua rodando. Regra do produto: NÃO EXISTE MISSA FORA DO AR.

O que faz, a cada execução:
1. Roda a rodada automática completa (``executar_pipeline_diario``): lê a
   fonte oficial, baixa o folheto novo e monta pela FASE 2 (sem LLM, sem custo).
2. Roda o vigia (``vigiar_missas_no_ar``): domingo até +7 dias com missa
   montada fora do ar volta ao ar; domingo sem missa vira e-mail SÓ ao admin.
3. Imprime uma linha de resumo e sai com código 1 se faltar missa.

Proteções: trava própria (não roda duas vezes ao mesmo tempo) e limite de
tempo (não fica preso: o domingo 27/12/2026 caiu por um laço de 99% de CPU).

Uso: cd backend && .venv/bin/python scripts/garantir_missas.py
"""
from __future__ import annotations

import fcntl
import logging
import signal
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from app.core import database as database_mod  # noqa: E402
from app.models.missa import Missa as MissaModel  # noqa: E402
import app.services.daily_pipeline as dp  # noqa: E402

logger = logging.getLogger("garantir_missas")

LOCK_FILE = Path(__file__).resolve().parents[1] / "data" / "garantir_missas.lock"
LIMITE_SEGUNDOS = 1200
STATUS_NO_AR = ("concluido", "pendente_revisao")


class _TempoEsgotado(Exception):
    pass


def _estourou(_sig, _frm):
    raise _TempoEsgotado()


def situacao(db, hoje, dias: int = 7) -> dict[str, str]:
    """Para hoje e os próximos ``dias``: 'no ar', 'fora do ar' ou 'sem missa'."""
    out = {}
    for k in range(dias + 1):
        dia = hoje + timedelta(days=k)
        m = db.query(MissaModel).filter(MissaModel.data == dia).first()
        if m is None or not m.blocos:
            out[dia.isoformat()] = "sem missa"
        elif m.status_processamento in STATUS_NO_AR:
            out[dia.isoformat()] = "no ar"
        else:
            out[dia.isoformat()] = "fora do ar"
    return out


def leituras_diferentes_do_pdf(db) -> dict:
    """Texto bíblico de cada missa no banco IGUAL ao PDF arquivado da data
    (comparador independente, scripts/conferir_palavras.py). Só leitura."""
    import conferir_palavras as cp
    from app.models.missa import BlocoLiturgico, Missa
    out: dict[str, list[str]] = {}
    for m in db.query(Missa).order_by(Missa.data):
        pdf = cp.pdf_da_data(m.data)
        if pdf is None:
            continue
        blocos = (db.query(BlocoLiturgico).filter(BlocoLiturgico.missa_id == m.id)
                  .order_by(BlocoLiturgico.ordem).all())
        difs = cp.diferencas_nas_leituras(
            {"blocos": [b.conteudo_estruturado or {} for b in blocos]}, cp.texto_do_pdf(pdf))
        if difs:
            out[m.data.isoformat()] = difs
    return out


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    fp = open(LOCK_FILE, "w")
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("GARANTIR_MISSAS: outra execução ainda está rodando; saindo.", flush=True)
        return 0

    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    status_pipeline = "nao_rodou"
    signal.signal(signal.SIGALRM, _estourou)
    signal.alarm(LIMITE_SEGUNDOS)
    try:
        resumo = dp.executar_pipeline_diario()
        status_pipeline = str((resumo or {}).get("status"))
    except _TempoEsgotado:
        status_pipeline = f"tempo_esgotado_{LIMITE_SEGUNDOS}s"
        logger.error("GARANTIR_MISSAS: rodada automática passou de %ss e foi interrompida", LIMITE_SEGUNDOS)
    except Exception as e:  # nunca deixa o cron morrer sem resumo
        status_pipeline = f"erro: {type(e).__name__}: {str(e)[:200]}"
        logger.exception("GARANTIR_MISSAS: rodada automática falhou")
    finally:
        signal.alarm(0)

    db = database_mod.SessionLocal()
    try:
        faltando = dp.vigiar_missas_no_ar(db, hoje, dias=7, alertar=True)
        sit = situacao(db, hoje, dias=7)
        try:
            leituras = leituras_diferentes_do_pdf(db)
        except Exception as e:
            leituras = {"erro": [f"{type(e).__name__}: {str(e)[:120]}"]}
        try:
            defeitos = dp.varrer_todas_publicadas(db, hoje, alertar=True, extras=leituras)
        except Exception as e:  # a varredura nunca derruba o vigia
            defeitos = {"erro": [f"{type(e).__name__}: {str(e)[:120]}"]}
    finally:
        db.close()

    print(f"GARANTIR_MISSAS hoje={hoje.isoformat()} pipeline={status_pipeline} "
          f"domingos_sem_missa={faltando or '-'}", flush=True)
    for dia, estado in sit.items():
        print(f"  {dia}: {estado}", flush=True)
    print(f"LEITURAS_DIFERENTES_DO_PDF: {len(leituras)} missa(s)", flush=True)
    for dia, difs in sorted(leituras.items()):
        print(f"  {dia}: {difs[0][:160]}", flush=True)
    print(f"DEFEITOS_NO_AR: {len(defeitos)} missa(s)", flush=True)
    for dia, classes in sorted(defeitos.items()):
        print(f"  {dia}: {', '.join(classes)}", flush=True)
    return 1 if faltando else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
