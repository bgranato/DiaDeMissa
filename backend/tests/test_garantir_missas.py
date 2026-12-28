"""Cron da VPS que garante missas no ar (scripts/garantir_missas.py)."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from app.core.database import Base  # noqa: E402
import app.models  # noqa: E402,F401
from app.models.missa import BlocoLiturgico, Missa  # noqa: E402


@pytest.fixture()
def ambiente(monkeypatch, tmp_path):
    import garantir_missas as gm

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Sessao = sessionmaker(bind=engine)
    monkeypatch.setattr(gm.database_mod, "SessionLocal", Sessao)
    monkeypatch.setattr(gm, "LOCK_FILE", tmp_path / "garantir.lock")
    avisos = []
    monkeypatch.setattr(gm.dp, "_alertar_missa_fora_do_ar", lambda _db, _h, datas: avisos.append(list(datas)))
    return gm, Sessao, avisos


def _missa(Sessao, dia: date, status: str = "concluido"):
    db = Sessao()
    m = Missa(data=dia, celebracao="X", fonte_pdf_url="x", pdf_hash=f"h{dia}",
              status_processamento=status)
    db.add(m); db.flush()
    db.add(BlocoLiturgico(missa_id=m.id, ordem=1, tipo="oracao", titulo="Coleta",
                          conteudo_estruturado={"tipo": "oracao", "titulo": "Coleta", "texto": "x"}))
    db.commit(); db.close()


def test_cron_roda_a_rodada_e_avisa_domingo_sem_missa(ambiente, monkeypatch, capsys):
    gm, Sessao, avisos = ambiente
    chamadas = []
    monkeypatch.setattr(gm.dp, "executar_pipeline_diario", lambda: chamadas.append(1) or {"status": "sem_novidade"})

    class Hoje:
        @staticmethod
        def now(tz=None):
            from datetime import datetime
            return datetime(2026, 12, 26, 5, 0)  # sábado
    monkeypatch.setattr(gm, "datetime", Hoje)
    _missa(Sessao, date(2026, 12, 27), status="erro")  # montada mas fora do ar

    codigo = gm.main([])
    saida = capsys.readouterr().out

    assert chamadas == [1]
    assert codigo == 0  # único domingo da janela (27/12) voltou ao ar
    assert "2026-12-27: no ar" in saida  # o vigia pôs de volta no ar
    assert "2027-01-02: sem missa" in saida
    assert avisos == []  # 03/01 está fora da janela de 7 dias a partir de 26/12
    db = Sessao()
    assert db.query(Missa).filter(Missa.data == date(2026, 12, 27)).one().status_processamento == "pendente_revisao"
    db.close()


def test_cron_nao_morre_se_a_rodada_falhar(ambiente, monkeypatch, capsys):
    gm, Sessao, avisos = ambiente

    def falha():
        raise RuntimeError("fonte fora do ar")
    monkeypatch.setattr(gm.dp, "executar_pipeline_diario", falha)

    class Hoje:
        @staticmethod
        def now(tz=None):
            from datetime import datetime
            return datetime(2026, 12, 27, 5, 0)  # domingo
    monkeypatch.setattr(gm, "datetime", Hoje)

    codigo = gm.main([])
    saida = capsys.readouterr().out
    assert "pipeline=erro: RuntimeError" in saida
    assert codigo == 1
    assert avisos == [["2026-12-27", "2027-01-03"]]


def test_cron_nao_roda_duas_vezes_ao_mesmo_tempo(ambiente, monkeypatch, capsys):
    import fcntl
    gm, _Sessao, _avisos = ambiente
    monkeypatch.setattr(gm.dp, "executar_pipeline_diario", lambda: pytest.fail("não deveria rodar"))
    fp = open(gm.LOCK_FILE, "w")
    fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert gm.main([]) == 0
        assert "outra execução" in capsys.readouterr().out
    finally:
        fp.close()
