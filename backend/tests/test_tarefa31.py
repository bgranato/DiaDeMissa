"""Testes da TAREFA 31: robustez de JSON na montagem e na correção convergente.

Cenarios independentes (nao tocam test_fonte_reserva.py):
- Teste 1 (caso a -> concluido): correcao omite campos de cabecalho; sao
  preenchidos com a versao anterior; validacao Pydantic OK; converge; gate de
  publicacao resulta em status_processamento == "concluido".
- Teste 2 (caso c, laco segue): correcao invalida 3 vezes; mantem ultima_valida;
  o laco de conferencia nao encerra (conferida=False apos MAX_ITER_CONFERENCIA).
- Teste 3 (sem regressao): montagem valida de primeira -> convergida ->
  concluido.
"""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.pipeline.montagem_convergente as loop_mod
from app.core.database import Base
from app.models.missa import BlocoLiturgico, Missa as MissaModel
from app.schema.missa import Creditos, Missa
from app.services.persist_missa import persistir_missa


def _missa_valida() -> Missa:
    return Missa(
        data="2026-12-06",
        ano_liturgico="C",
        titulo_celebracao="23º Domingo do Tempo Comum",
        categoria="domingo",
        descricao=None,
        observacoes=None,
        creditos_cantos=Creditos(),
        palavra_do_dia=None,
        blocos=[],
    )


def _dado_invalido() -> dict:
    # ano_liturgico fora do Literal["A","B","C"] -> _montar_missa levanta
    # ValidationError REAL na validacao da Missa.
    return {
        "data": "2026-12-06",
        "ano_liturgico": "X",
        "titulo_celebracao": "23º Domingo do Tempo Comum",
        "categoria": "domingo",
        "creditos_cantos": {},
        "blocos": [],
    }


def _dado_valido() -> dict:
    return {
        "data": "2026-12-06",
        "ano_liturgico": "C",
        "titulo_celebracao": "23º Domingo do Tempo Comum",
        "categoria": "domingo",
        "creditos_cantos": {},
        "blocos": [],
    }


def _dado_sem_cabecalho() -> dict:
    return {"blocos": [], "descricao": "descricao corrigida"}


@pytest.fixture()
def db_session(tmp_path):
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__]
    )
    Session = sessionmaker(bind=eng)
    return Session


def _fakes_loop(monkeypatch, missa, max_iter=3):
    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *a, **k: missa)
    monkeypatch.setattr(
        loop_mod, "checar_estrutural_vs_mapa", lambda *a, **k: []
    )
    monkeypatch.setattr(
        loop_mod, "checar_texto_liturgico_vs_fonte", lambda *a, **k: []
    )
    monkeypatch.setattr(
        loop_mod, "checar_cobertura_palavra_a_palavra", lambda *a, **k: []
    )
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", max_iter)


# --------------------------------------------------------------- Teste 1
def test_tarefa31_caso_a_cabecalho_preenchido_converge_concluido(
    monkeypatch, caplog, db_session
):
    """JSON da correcao sem cabecalho -> preenchido da versao anterior ->
    valida Pydantic -> converge -> concluido."""
    missa = _missa_valida()
    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry",
                        lambda *a, **k: _dado_sem_cabecalho())
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    resultado = loop_mod._corrigir(
        b"%PDF", "texto limpo", {"blocos": []}, missa, [], "2026-12-06"
    )
    assert resultado.data == "2026-12-06"
    assert resultado.ano_liturgico == "C"
    assert resultado.titulo_celebracao == "23º Domingo do Tempo Comum"
    assert resultado.categoria == "domingo"
    assert resultado.descricao == "descricao corrigida"
    assert "caso a" in caplog.text

    # gate de publicacao: aprovada -> concluido
    revisao_json = {"conferencia": {"conferida": True, "iteracoes": 0,
                                    "divergencias_restantes": [],
                                    "contrato": {
                                        "referencia": "PDF oficial da mesma edição",
                                        "metrica": "zero divergências litúrgicas pendentes",
                                        "limite_iteracoes": 3,
                                        "papeis": {"construtor": "m", "critico": "c",
                                                   "referencia": "PDF"},
                                        "fora_do_escopo": ["paginação"],
                                    }}}
    sess = db_session()
    try:
        m = persistir_missa(
            sess, resultado, pdf_hash="abc123",
            fonte_url="https://x/celular.pdf",
            revisao_json=revisao_json, fonte_reserva=False,
        )
        assert m.status_processamento == "concluido", (
            f"esperava concluido, veio {m.status_processamento}"
        )
    finally:
        sess.close()


# --------------------------------------------------------------- Teste 2
def test_tarefa31_caso_c_mantem_anterior_laco_segue(monkeypatch, caplog):
    """Correcao invalida 3 vezes -> mantem ultima_valida e o laco segue
    (nao encerra)."""
    missa = _missa_valida()
    chamadas = {"n": 0}

    def sempre_invalido(*_a, **_k):
        chamadas["n"] += 1
        return _dado_invalido()

    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", sempre_invalido)
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    resultado = loop_mod._corrigir(
        b"%PDF", "texto limpo", {"blocos": []}, missa, [], "2026-12-06"
    )
    assert chamadas["n"] == 3
    assert resultado is missa  # ultima versao valida mantida
    assert "caso c" in caplog.text

    # o laco de conferencia nao encerra: correcao invalida segue ate o limite
    _fakes_loop(monkeypatch, missa, max_iter=2)
    monkeypatch.setattr(
        loop_mod, "conferir",
        lambda *a, **k: [{"severidade": "critica", "detalhe": "residual"}],
    )
    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", sempre_invalido)

    _resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", "texto limpo", pdf_celebrante=b"%PDF-celebrante"
    )
    assert meta["conferida"] is False
    assert meta["iteracoes"] == 2


# --------------------------------------------------------------- Teste 3
def test_tarefa31_caso_normal_sem_regressao_concluido(
    monkeypatch, caplog, db_session
):
    """Montagem valida de primeira -> convergida na 1ª iteracao -> concluido."""
    missa = _missa_valida()
    _fakes_loop(monkeypatch, missa, max_iter=3)
    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry",
                        lambda *a, **k: _dado_valido())
    monkeypatch.setattr(loop_mod, "conferir", lambda *a, **k: [])
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    _resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", "texto limpo", pdf_celebrante=b"%PDF-celebrante"
    )
    assert meta["conferida"] is True
    assert meta["iteracoes"] == 0

    revisao_json = {"conferencia": {"conferida": True, "iteracoes": 0,
                                    "divergencias_restantes": [],
                                    "contrato": {
                                        "referencia": "PDF oficial da mesma edição",
                                        "metrica": "zero divergências litúrgicas pendentes",
                                        "limite_iteracoes": 3,
                                        "papeis": {"construtor": "m", "critico": "c",
                                                   "referencia": "PDF"},
                                        "fora_do_escopo": ["paginação"],
                                    }}}
    sess = db_session()
    try:
        m = persistir_missa(
            sess, missa, pdf_hash="abc123",
            fonte_url="https://x/celular.pdf",
            revisao_json=revisao_json, fonte_reserva=False,
        )
        assert m.status_processamento == "concluido", (
            f"esperava concluido, veio {m.status_processamento}"
        )
    finally:
        sess.close()
