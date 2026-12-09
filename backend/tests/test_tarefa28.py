"""Novos contratos da TAREFA 28: robustez do revisor e regra do produto.

Cenarios (item 4):
- JSON invalido seguido de JSON valido -> converge (retry do revisor).
- JSON invalido 3 vezes -> nao converge na rodada; proxima rodada remonta sem
  bloqueio de cache.
- OpenRouter convergido -> concluido (publicada).
- Nao convergido -> proxima rodada tenta novamente automaticamente.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.pipeline.download as download_mod
import app.services.freios_gasto as freios_mod
import app.services.publicacao_convergente as pc
import app.pipeline.montagem_convergente as loop_mod
from app.core.database import Base
from app.models.missa import BlocoLiturgico, Missa as MissaModel
from app.schema.missa import Missa as MissaSchema, Creditos


class _MissaMinima:
    blocos = []

    def model_dump(self):
        return {"blocos": []}


def _fakes_de_loop(monkeypatch, missa):
    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *_a, **_k: missa)
    monkeypatch.setattr(loop_mod, "checar_estrutural_vs_mapa", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_texto_liturgico_vs_fonte", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_cobertura_palavra_a_palavra", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "_corrigir", lambda *_a, **_k: missa)


def _monta_schema(data_iso="2026-12-06"):
    return MissaSchema(
        data=data_iso,
        titulo_celebracao="23º Domingo do Tempo Comum",
        descricao=None,
        ano_liturgico="C",
        categoria="domingo",
        observacoes=None,
        creditos_cantos=Creditos(),
        palavra_do_dia=None,
        blocos=[],
    )


@pytest.fixture()
def db_session(tmp_path):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__,
                                               BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    return Session


# ---------------------------------------------------------------------------
# Item 4 — robustez do revisor (nivel do loop montar_com_conferencia)
# ---------------------------------------------------------------------------

def test_revisor_json_invalido_depois_valido_converge(monkeypatch):
    """JSON invalido seguido de JSON valido -> o revisor repete e converge."""
    missa = _MissaMinima()
    chamadas = {"n": 0}
    _fakes_de_loop(monkeypatch, missa)
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 1)

    async def gerar_duas_tentativas(*_a, **_k):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            return '{"divergencias": ['  # truncado: JSON invalido
        return '{"divergencias": []}'

    monkeypatch.setattr(loop_mod, "_gerar", gerar_duas_tentativas)

    _resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF-teste", "texto", pdf_celebrante=b"%PDF-celebrante"
    )

    assert meta["conferida"] is True
    assert meta["iteracoes"] == 0
    assert chamadas["n"] == 2  # repetiu a mesma chamada apos JSON invalido


def test_revisor_json_invalido_tres_vezes_esgota_retries(monkeypatch):
    """JSON invalido 3 vezes -> conferente esgota os retries e falha a iteracao."""
    missa = _MissaMinima()
    chamadas = {"n": 0}
    _fakes_de_loop(monkeypatch, missa)
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 1)

    async def gerar_sempre_invalido(*_a, **_k):
        chamadas["n"] += 1
        return '{"divergencias": ['  # sempre truncado

    monkeypatch.setattr(loop_mod, "_gerar", gerar_sempre_invalido)

    with pytest.raises(loop_mod.ConferenciaIndisponivel):
        loop_mod.montar_com_conferencia(
            b"%PDF-teste", "texto", pdf_celebrante=b"%PDF-celebrante"
        )

    assert chamadas["n"] == 3  # original + 2 retries, depois desiste da iteracao


# ---------------------------------------------------------------------------
# Item 4 — regra do produto (nivel de montar_e_publicar)
# ---------------------------------------------------------------------------

def _fixar_freios(monkeypatch):
    monkeypatch.setattr(freios_mod, "pode_montar", lambda data_iso: (True, "ok"))
    monkeypatch.setattr(freios_mod, "registrar_tentativa", lambda data_iso: None)
    monkeypatch.setattr(freios_mod, "liberar_credito", lambda *a, **k: None)
    monkeypatch.setattr(pc, "_custo_no_intervalo", lambda db, inicio: 0.0)
    monkeypatch.setattr(pc, "_alerta", lambda *a, **k: None)


def test_publicacao_openrouter_convergido_concluido(db_session, monkeypatch, tmp_path):
    """Item 3a + item 4: OpenRouter convergido -> publicada (concluido)."""
    import app.services.auditor_missa as auditor_mod
    monkeypatch.setattr(auditor_mod, "auditar_missa",
                        lambda _missa: SimpleNamespace(tem_critica=False))

    pdf_bytes = b"%PDF-1.5 celular fake 2026-12-06"
    celeb_bytes = b"%PDF-1.5 celebrante fake 2026-12-06"
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "2026-12-06.pdf").write_bytes(pdf_bytes)
    (tmp_path / "archive" / "2026-12-06-celebrante.pdf").write_bytes(celeb_bytes)
    monkeypatch.setattr(download_mod, "CACHE_DIR", tmp_path)

    chamadas = {"n": 0}
    meta = {
        "conferida": True, "iteracoes": 1, "divergencias_restantes": [],
        "usou_openrouter_fallback": True,
        "contrato": {
            "referencia": "PDF oficial da mesma edicao",
            "metrica": "zero divergencias liturgicas pendentes",
            "limite_iteracoes": 3,
            "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
            "fora_do_escopo": ["paginacao"],
        },
    }

    def _montar_fake(*a, **k):
        chamadas["n"] += 1
        return (_monta_schema("2026-12-06"), meta)

    monkeypatch.setattr(loop_mod, "montar_com_conferencia", _montar_fake)
    _fixar_freios(monkeypatch)

    sess = db_session()
    try:
        ret = pc.montar_e_publicar(
            sess, "2026-12-06", pdf_bytes, "texto limpo",
            pdf_celebrante_bytes=celeb_bytes,
            fonte_celular_url="https://x/celular.pdf",
            fonte_celebrante_url="https://x/celebrante.pdf",
            fonte_celular_tipo="celular",
            fonte_celebrante_tipo="celebrante",
            fonte_reserva=False,
        )
    finally:
        sess.close()

    assert ret["resultado"] == "publicada", ret
    sess = db_session()
    try:
        m = sess.query(MissaModel).filter(MissaModel.data == date(2026, 12, 6)).first()
        assert m.status_processamento == "concluido", m.status_processamento
    finally:
        sess.close()


def test_publicacao_nao_convergido_proxima_rodada_tenta_sem_cache(db_session, monkeypatch, tmp_path):
    """Nao convergido -> nao publica e a proxima rodada remonta sem bloqueio de cache."""
    pdf_bytes = b"%PDF-1.5 celular fake nao convergido"
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "2026-12-08.pdf").write_bytes(pdf_bytes)
    monkeypatch.setattr(download_mod, "CACHE_DIR", tmp_path)

    chamadas = {"n": 0}
    meta_nao = {
        "conferida": False, "iteracoes": 3,
        "divergencias_restantes": [{"severidade": "critica", "detalhe": "divergencia residual"}],
        "usou_openrouter_fallback": False,
        "contrato": {
            "referencia": "PDF oficial da mesma edicao",
            "metrica": "zero divergencias liturgicas pendentes",
            "limite_iteracoes": 3,
            "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
            "fora_do_escopo": ["paginacao"],
        },
    }

    def _montar_fake(*a, **k):
        chamadas["n"] += 1
        return (_monta_schema("2026-12-08"), meta_nao)

    monkeypatch.setattr(loop_mod, "montar_com_conferencia", _montar_fake)
    _fixar_freios(monkeypatch)

    sess = db_session()
    try:
        ret1 = pc.montar_e_publicar(
            sess, "2026-12-08", pdf_bytes, "texto limpo",
            fonte_celular_url="https://x/celular.pdf",
            fonte_reserva=True,
        )
        assert ret1["resultado"] == "pendente_revisao", ret1
        # Proxima rodada: remonta e chama o LLM de novo (cache nao bloqueia).
        ret2 = pc.montar_e_publicar(
            sess, "2026-12-08", pdf_bytes, "texto limpo",
            fonte_celular_url="https://x/celular.pdf",
            fonte_reserva=True,
        )
        assert ret2["resultado"] == "pendente_revisao", ret2
    finally:
        sess.close()

    assert chamadas["n"] == 2, (
        f"montar_com_conferencia deveria ser chamado nas 2 rodadas, foi {chamadas['n']}"
    )
