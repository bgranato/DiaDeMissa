"""Testes de robustez da correção (TAREFA 31, itens 2-3).

Cenarios:
- caso a: correcao omite campos de cabecalho -> preenchido da versao anterior -> converge
- caso b: validacao falha na 1ª tentativa (ValidationError REAL do _montar_missa),
  converge na 2ª com prompt reforçado
- caso c: invalida 3 vezes -> mantém ultima versao valida, nao quebra o laço
- integracao: montar_com_conferencia converge ate concluido e o gate de
  persistencia/publicacao resulta em status_processamento == "concluido"
- regressao: caso normal sem correcao segue inalterado
"""
from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError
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


# Dicionario invalido: tem cabecalho presente, mas ano_liturgico fora do
# Literal["A","B","C"]. Nao levanta excecao: deixa o _montar_missa
# (structure_llm.py:288) gerar o ValidationError REAL na validacao da Missa.
def _dado_invalido() -> dict:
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


# ---------------------------------------------------------------------------
# Caso a — cabecalho ausente e preenchido e converge
# ---------------------------------------------------------------------------

def test_correcao_preenche_cabecalho_ausente_converge(monkeypatch, caplog):
    """JSON da correcao sem campos de cabecalho -> preenchido da versao anterior -> converge."""
    missa = _missa_valida()
    chamadas = {"n": 0}

    def falso(*_a, **_k):
        chamadas["n"] += 1
        # Dublê devolve dicionario INVALIDO (sem cabecalho); apos o preenchimento
        # do _corrigir (2a), o _montar_missa valida de verdade.
        return {"blocos": [], "descricao": "nova descricao"}

    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", falso)
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    resultado = loop_mod._corrigir(
        b"%PDF", "texto limpo", {"blocos": []}, missa, [], "2026-12-06"
    )

    assert chamadas["n"] == 1
    assert resultado.data == "2026-12-06"
    assert resultado.ano_liturgico == "C"
    assert resultado.titulo_celebracao == "23º Domingo do Tempo Comum"
    assert resultado.categoria == "domingo"
    assert resultado.descricao == "nova descricao"
    assert "caso a" in caplog.text


# ---------------------------------------------------------------------------
# Caso b — validacao falha na 1ª (ValidationError REAL do _montar_missa),
# converge na 2ª com prompt reforçado
# ---------------------------------------------------------------------------

def test_correcao_retry_segunda_tentativa_converge(monkeypatch, caplog):
    """1ª chamada devolve dicionario invalido (_montar_missa levanta ValidationError
    real), 2ª JSON valido completo -> converge (caso b)."""
    missa = _missa_valida()
    chamadas = {"n": 0}

    def falso(*_a, **_k):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            return _dado_invalido()  # _montar_missa rejeita ano_liturgico="X"
        return _dado_valido()

    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", falso)
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    resultado = loop_mod._corrigir(
        b"%PDF", "texto limpo", {"blocos": []}, missa, [], "2026-12-06"
    )

    assert chamadas["n"] == 2
    assert resultado.data == "2026-12-06"
    assert resultado.titulo_celebracao == "23º Domingo do Tempo Comum"
    assert "caso b" in caplog.text


# ---------------------------------------------------------------------------
# Caso c — invalida 3 vezes -> mantém ultima versao valida, nao levanta
# ---------------------------------------------------------------------------

def test_correcao_invalida_tres_vezes_mantem_anterior(monkeypatch, caplog):
    """Sempre dicionario invalido -> 3 tentativas (_montar_missa rejeita todas)
    -> retorna versao anterior, caso c."""
    missa = _missa_valida()
    chamadas = {"n": 0}

    def sempre_invalido(*_a, **_k):
        chamadas["n"] += 1
        return _dado_invalido()  # _montar_missa levanta ValidationError real

    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", sempre_invalido)
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    resultado = loop_mod._corrigir(
        b"%PDF", "texto limpo", {"blocos": []}, missa, [], "2026-12-06"
    )

    assert chamadas["n"] == 3
    assert resultado is missa  # ultima versao valida mantida
    assert "caso c" in caplog.text


# ---------------------------------------------------------------------------
# Integracao com montar_com_conferencia
# ---------------------------------------------------------------------------

def _fakes_loop(monkeypatch, missa, max_iter=3):
    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *_a, **_k: missa)
    monkeypatch.setattr(
        loop_mod, "checar_estrutural_vs_mapa", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        loop_mod, "checar_texto_liturgico_vs_fonte", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        loop_mod, "checar_cobertura_palavra_a_palavra", lambda *_a, **_k: []
    )
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *_a, **_k: [])
    # _corrigir NAO e dublê aqui: exercita o caminho real de correcao.
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", max_iter)


def test_laco_conferencia_nao_quebra_em_correcao_invalida(monkeypatch, caplog):
    """Correcao nunca resolve divergencias -> laco roda ate MAX_ITER_CONFERENCIA
    -> conferida=False."""
    missa = _missa_valida()
    div = [{"severidade": "critica", "detalhe": "residual"}]
    _fakes_loop(monkeypatch, missa, max_iter=2)
    monkeypatch.setattr(
        loop_mod, "conferir", lambda *_a, **_k: div
    )
    monkeypatch.setattr(
        loop_mod, "_gerar_json_com_retry",
        lambda *_a, **_k: _dado_invalido(),  # sempre invalido -> caso c
    )
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    _resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", "texto limpo", pdf_celebrante=b"%PDF-celebrante"
    )

    assert meta["conferida"] is False
    assert meta["iteracoes"] == 2  # bateu o limite, nao quebrou antes


def test_integracao_convergencia_concluido_e_gate_publicacao(
    monkeypatch, caplog, db_session
):
    """Primeira conferencia produz divergencia -> correcao devolve JSON sem
    cabecalho (caso a: preenchido e converge) -> conferencia seguinte fica limpa
    -> conferida=True -> gate de persistencia/publicacao: concluido."""
    missa = _missa_valida()
    chamadas = {"conferir": 0, "gerar_json": 0}
    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *_a, **_k: missa)
    monkeypatch.setattr(
        loop_mod, "checar_estrutural_vs_mapa", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        loop_mod, "checar_texto_liturgico_vs_fonte", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        loop_mod, "checar_cobertura_palavra_a_palavra", lambda *_a, **_k: []
    )
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 3)
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    def conferir_uma_divergencia_entao_limpo(*_a, **_k):
        chamadas["conferir"] += 1
        if chamadas["conferir"] == 1:
            return [
                {"severidade": "critica", "escopo": "conteudo_liturgico",
                 "detalhe": "divergencia que a correcao resolve"}
            ]
        return []

    monkeypatch.setattr(loop_mod, "conferir", conferir_uma_divergencia_entao_limpo)

    def falso_gerar_json(*_a, **_k):
        chamadas["gerar_json"] += 1
        # Correcao devolve JSON SEM cabecalho -> _montar_missa recebe dicionario
        # invalido; o _corrigir (2a) preenche o cabecalho da versao anterior e valida.
        return {"blocos": [], "descricao": "descricao corrigida"}

    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", falso_gerar_json)

    resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", "texto limpo", pdf_celebrante=b"%PDF-celebrante"
    )

    assert chamadas["conferir"] == 2  # revalidou o estado apos a correcao
    assert chamadas["gerar_json"] == 1  # corrigiu na primeira tentativa
    assert meta["conferida"] is True
    assert meta["iteracoes"] == 1
    assert meta["divergencias_restantes"] == []
    assert "caso a" in caplog.text
    assert resultado.descricao == "descricao corrigida"

    # --- gate de persistencia/publicacao: aprovada -> status_processamento == "concluido" ---
    revisao_json = {"conferencia": meta}
    sess = db_session()
    try:
        m = persistir_missa(
            sess,
            resultado,
            pdf_hash="abc123",
            fonte_url="https://x/celular.pdf",
            revisao_json=revisao_json,
            fonte_reserva=False,
        )
        assert m.status_processamento == "concluido", (
            f"esperava concluido, veio {m.status_processamento}"
        )
    finally:
        sess.close()


def test_regressao_caso_normal_sem_correcao(monkeypatch):
    """Sem divergencias -> converge na 1ª iteracao, fluxo inalterado."""
    missa = _missa_valida()
    _fakes_loop(monkeypatch, missa, max_iter=3)
    monkeypatch.setattr(loop_mod, "conferir", lambda *_a, **_k: [])

    _resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", "texto limpo", pdf_celebrante=b"%PDF-celebrante"
    )

    assert meta["conferida"] is True
    assert meta["iteracoes"] == 0
