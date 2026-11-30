"""Testes da TAREFA 8: fonte reserva (PDF fixo), pendente_revisao, WARNING + alerta."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.pipeline.download as download_mod
import app.services.daily_pipeline as dp
import app.services.publicacao_convergente as pc
import app.pipeline.montagem_convergente as loop_mod
from app.core.database import Base
from app.pipeline.download import (
    datas_disponiveis,
    datas_disponiveis_ou_reserva,
    _data_da_reserva_pdf,
    _mes_por_nome,
    _validar_pdf,
)
from app.services.persist_missa import persistir_missa, conferencia_publicavel
from app.models.missa import BlocoLiturgico, Missa as MissaModel
from app.core.pipeline_version import pipeline_version
from app.schema.missa import Missa as MissaSchema, Creditos

PDF_RESERVA = Path(__file__).parent / "fixtures" / "amissa_reserva_01_12_2026.pdf"
HOJE = date.today()
D_FUTURA = HOJE + timedelta(days=5)


# =====================================================================
# Item 1 — Fonte reserva: data extraída da capa do PDF fixo
# =====================================================================

def test_mes_por_nome_reconhece_portugues():
    assert _mes_por_nome("janeiro") == 1
    assert _mes_por_nome("novembro") == 11
    assert _mes_por_nome("dezembro") == 12
    assert _mes_por_nome("Março") == 3
    with pytest.raises(ValueError):
        _mes_por_nome("not-a-month")


def test_validar_pdf_aceita_assinatura_valida():
    _validar_pdf(b"%PDF-1.5 conteudo", "Celular")
    _validar_pdf(b"   \r\n%PDF-1.4 conteudo", "Celular")
    with pytest.raises(Exception):
        _validar_pdf(b"<html>erro</html>", "Celular")


def test_data_da_reserva_pdf_extrai_data_da_capa(monkeypatch):
    """Extrai a data da capa do PDF fixo via regex '(\\d{1,2}) de (...) de (\\d{4})'."""
    conteudo = PDF_RESERVA.read_bytes()

    def _baixar(*args, **kwargs):
        class _Resp:
            content = conteudo

            def raise_for_status(self):
                pass

        class _Client:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return _Resp()

        return _Client()

    monkeypatch.setattr(download_mod.httpx, "Client", _baixar)
    data = _data_da_reserva_pdf()
    assert data == date(2026, 12, 1), f"esperava 2026-12-01, veio {data}"


def test_data_da_reserva_pdf_recusa_data_passada(monkeypatch):
    """Data antes de hoje é rejeitada (só datas >= hoje)."""
    conteudo = Path(__file__).parent / "fixtures" / "amissa_ascensao_2026.pdf"
    conteudo_bytes = conteudo.read_bytes()

    def _baixar(*args, **kwargs):
        class _Resp:
            content = conteudo_bytes

            def raise_for_status(self):
                pass

        class _Client:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return _Resp()

        return _Client()

    monkeypatch.setattr(download_mod.httpx, "Client", _baixar)
    data = _data_da_reserva_pdf()
    assert data is None, f"esperava None (data passada), veio {data}"


def test_datas_disponiveis_ou_reserva_html_vazio_retorna_pdf(monkeypatch):
    """HTML vazio -> datas_disponiveis vazio -> fonte reserva do PDF fixo."""
    conteudo = PDF_RESERVA.read_bytes()

    def _baixar(*args, **kwargs):
        class _Resp:
            content = conteudo

            def raise_for_status(self):
                pass

        class _Client:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return _Resp()

        return _Client()

    monkeypatch.setattr(download_mod.httpx, "Client", _baixar)

    # HTML sem nenhum link de folheto
    html = "<html><body>sem folheto aqui</body></html>"
    datas = datas_disponiveis_ou_reserva(html)
    assert datas == [date(2026, 12, 1)], f"esperava [2026-12-01], veio {datas}"


def test_datas_disponiveis_ou_reserva_html_com_datas_nao_usa_reserva():
    """HTML com datas completas -> usa a página, não o PDF de reserva."""
    html = (
        '<a href="/c.pdf" data-folheto-id="01-12-2026-celular" '
        'data-folheto-titulo="01/12/2026 (Celular)">Celular</a>'
        '<a href="/ce.pdf" data-folheto-id="01-12-2026-celebrante" '
        'data-folheto-titulo="01/12/2026 (Celebrante)">Celebrante</a>'
    )
    datas = datas_disponiveis_ou_reserva(html)
    assert datas == [date(2026, 12, 1)]


# =====================================================================
# Item 2 — Montagem com só Celular (fonte_reserva) -> pendente_revisao
# =====================================================================

class _MissaMinima:
    def model_dump(self):
        return {"blocos": []}


def test_montar_com_conferencia_fonte_reserva_sem_celebrante(monkeypatch):
    """fonte_reserva=True permite pdf_celebrante=None; não levanta ConferenciaIndisponivel."""
    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(
        loop_mod, "montar_com_mapa", lambda *a, **k: _MissaMinima()
    )
    monkeypatch.setattr(loop_mod, "checar_estrutural_vs_mapa", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "checar_texto_liturgico_vs_fonte", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "checar_cobertura_palavra_a_palavra", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "conferir", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 1)

    missa, meta = loop_mod.montar_com_conferencia(
        b"%PDF-teste", "texto limpo", pdf_celebrante=None, fonte_reserva=True
    )

    assert meta["conferida"] is True
    assert meta["fontes"]["secundaria"] == "ausente_fonte_reserva"
    assert meta["divergencias_restantes"] == []


def test_montar_com_conferencia_sem_fonte_reserva_e_sem_celebrante_bloqueia():
    """sem fonte_reserva e sem pdf_celebrante -> levanta ConferenciaIndisponivel."""
    with pytest.raises(loop_mod.ConferenciaIndisponivel):
        loop_mod.montar_com_conferencia(b"%PDF-teste", "texto", pdf_celebrante=None)


# --- persistir_missa: fonte_reserva sempre pendente_revisao ---

@pytest.fixture()
def db_session(monkeypatch, tmp_path):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    return Session


def _monta_schema():
    return MissaSchema(
        data="2026-12-01",
        titulo_celebracao="1º Domingo do Advento",
        descricao=None,
        ano_liturgico="C",
        categoria="domingo",
        observacoes=None,
        creditos_cantos=Creditos(),
        palavra_do_dia=None,
        blocos=[],
    )


def test_persistir_missa_fonte_reserva_sempre_pendente_revisao(db_session):
    """fonte_reserva=True -> status_processamento='pendente_revisao' mesmo com conferencia aprovada."""
    revisao = {
        "conferencia": {
            "conferida": True,
            "iteracoes": 0,
            "divergencias_restantes": [],
            "contrato": {
                "referencia": "PDF oficial da mesma edição",
                "metrica": "zero divergências litúrgicas pendentes",
                "limite_iteracoes": 3,
                "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
                "fora_do_escopo": ["paginação"],
            },
        }
    }

    sess = db_session()
    try:
        m = persistir_missa(
            sess, _monta_schema(),
            pdf_hash="abc123", fonte_url="https://x/celular.pdf",
            revisao_json=revisao,
            fonte_reserva=True,
        )
        assert m.status_processamento == "pendente_revisao", (
            f"esperava pendente_revisao, veio {m.status_processamento}"
        )
    finally:
        sess.close()


def test_persistir_missa_sem_fonte_reserva_e_conferida_via_concluido(db_session):
    """sem fonte_reserva e conferencia aprovada -> concluido (comportamento existente preservado)."""
    revisao = {
        "conferencia": {
            "conferida": True,
            "iteracoes": 0,
            "divergencias_restantes": [],
            "contrato": {
                "referencia": "PDF oficial da mesma edição",
                "metrica": "zero divergências litúrgicas pendentes",
                "limite_iteracoes": 3,
                "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
                "fora_do_escopo": ["paginação"],
            },
        }
    }

    sess = db_session()
    try:
        m = persistir_missa(
            sess, _monta_schema(),
            pdf_hash="abc123", fonte_url="https://x/celular.pdf",
            revisao_json=revisao,
            fonte_reserva=False,
        )
        assert m.status_processamento == "concluido", (
            f"esperava concluido, veio {m.status_processamento}"
        )
    finally:
        sess.close()


def test_conferencia_publicavel_fonte_reserva_pode_ser_aprovada():
    """conferencia_publicavel retorna True para fonte_reserva sem divergencias — admin pode aprovar."""
    revisao = {
        "conferencia": {
            "conferida": True,
            "iteracoes": 0,
            "divergencias_restantes": [],
            "contrato": {
                "referencia": "PDF oficial da mesma edição",
                "metrica": "zero divergências litúrgicas pendentes",
                "limite_iteracoes": 3,
                "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
                "fora_do_escopo": ["paginação"],
                "fontes": {"principal": "celular", "secundaria": "ausente_fonte_reserva"},
            },
        }
    }
    assert conferencia_publicavel(revisao) is True


# =====================================================================
# Item 3 — WARNING + alerta quando a pagina nao trouxer datas
# =====================================================================

def test_executar_pipeline_diario_pagina_sem_datas_warning_e_alerta(monkeypatch, tmp_path):
    """Pagina sem datas -> WARNING + alertar_folheto_faltando + fonte reserva."""
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("AUTO_ATUALIZAR_MISSAS", "0")

    conteudo_pdf = b"%PDF-1.5 conteudo oficial fake"
    chamadas = {"alerta": 0, "warning": []}

    def _pagina():
        return "<html><body>sem datas</body></html>"

    def _alerta_folheto_faltando():
        chamadas["alerta"] += 1
        return {"status": "alertado", "domingo": D_FUTURA.isoformat()}

    def _datas_reserva(html):
        return [D_FUTURA]

    def _baixar_fontes(data_edicao, *, html=None):
        cel = SimpleNamespace(data=data_edicao, tipo="celular", url="https://x/c.pdf", titulo="Celular")
        cele = SimpleNamespace(data=data_edicao, tipo="celebrante", url="https://x/ce.pdf", titulo="Celebrante")
        return cel, conteudo_pdf, cele, conteudo_pdf

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        m = MissaModel(
            data=date.fromisoformat(data_iso),
            celebracao="Teste",
            fonte_pdf_url="https://x/celular.pdf",
            pdf_hash=dp.hash_pdf(pdf_bytes),
            pipeline_version=pipeline_version(),
            status_processamento="pendente_revisao",
            revisao_json={"conferencia": {"conferida": True, "divergencias_restantes": []}},
        )
        db.add(m)
        db.commit()
        return {"data": data_iso, "resultado": "pendente_revisao", "conferida": True}

    class _Resp:
        content = conteudo_pdf

        def raise_for_status(self):
            pass

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return _Resp()

    import logging
    logger_original = dp.logger

    class _CapturingHandler(logging.Handler):
        def emit(self, record):
            chamadas["warning"].append(record.getMessage())

    handler = _CapturingHandler()
    dp.logger.addHandler(handler)

    monkeypatch.setattr(dp, "obter_pagina_folhetos", _pagina)
    monkeypatch.setattr(dp, "alertar_folheto_faltando", _alerta_folheto_faltando)
    monkeypatch.setattr(dp, "datas_disponiveis_ou_reserva", _datas_reserva)
    monkeypatch.setattr(dp, "baixar_fontes_oficiais", _baixar_fontes)
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    monkeypatch.setattr(dp.httpx, "Client", _Client)

    try:
        ret = dp.executar_pipeline_diario()
    finally:
        dp.logger.removeHandler(handler)

    assert chamadas["alerta"] == 1, f"alerta_folheto_faltando deveria ter sido chamado 1x, foi {chamadas['alerta']}"
    assert any("não trouxe datas" in w for w in chamadas["warning"]), (
        f"WARNING sobre pagina sem datas esperado, veio: {chamadas['warning']}"
    )
    assert len(ret["resultados"]) >= 1, f"esperava resultados, veio: {ret}"
    assert ret["resultados"][0]["data"] == D_FUTURA.isoformat()
