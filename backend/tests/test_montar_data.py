"""Teste de backend/scripts/montar_data.py com o LLM simulado (nunca o LLM real).

Apenas a montagem (montar_e_publicar) é mockada; página de folhetos, download
e persistência são controlados com fixtures. Não há chamada de LLM nem de rede.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

TEST_BACKEND = Path(__file__).resolve().parents[1]  # .../DiaDeMissa/backend
SCRIPTS_DIR = TEST_BACKEND / "scripts"  # .../DiaDeMissa/backend/scripts
for _d in (str(TEST_BACKEND), str(SCRIPTS_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import app.core.database as database_mod  # noqa: E402
import app.services.daily_pipeline as dp  # noqa: E402
import app.services.publicacao_convergente as pc  # noqa: E402
import app.pipeline.download as download_mod  # noqa: E402
import app.pipeline.extract as extract_mod  # noqa: E402
import app.pipeline.clean as clean_mod  # noqa: E402
from app.core.database import Base  # noqa: E402
from app.models.missa import BlocoLiturgico, Missa as MissaModel  # noqa: E402
from app.core.pipeline_version import pipeline_version  # noqa: E402

# Carrega montar_data pelo caminho explícito (scripts/ não é pacote).
_spec = importlib.util.spec_from_file_location("montar_data", SCRIPTS_DIR / "montar_data.py")
montar_data = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(montar_data)  # noqa: E402

PDF_FAKE = b"%PDF-1.5 conteudo oficial fake"
HOJE = date.today()
D_FUTURA = HOJE + timedelta(days=5)


def _html_completa(d):
    dia = d.strftime("%d-%m-%Y")
    ext = d.strftime("%d/%m/%Y")
    return (
        f'<a href="/celular-{dia}.pdf" data-folheto-id="{dia}-celular" '
        f'data-folheto-titulo="{ext} (Celular)">Celular</a>'
        f'<a href="/celebrante-{dia}.pdf" data-folheto-id="{dia}-celebrante" '
        f'data-folheto-titulo="{ext} (Celebrante)">Celebrante</a>'
    )


def _conferencia_reprovada():
    return {
        "conferencia": {
            "conferida": False,
            "iteracoes": 3,
            "divergencias_restantes": ["Salmo diferente", "Canto final ausente"],
            "contrato": {
                "referencia": "PDF oficial da mesma edição",
                "metrica": "zero divergências litúrgicas pendentes",
                "limite_iteracoes": 3,
                "papeis": {
                    "construtor": "montagem",
                    "critico": "conferente",
                    "referencia": "PDF",
                },
                "fora_do_escopo": ["paginação"],
            },
        }
    }


@pytest.fixture
def env(monkeypatch, tmp_path):
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__]
    )
    Session = sessionmaker(bind=eng)
    # montar_data lê SessionLocal do módulo app.core.database (referência de módulo).
    monkeypatch.setattr(database_mod, "SessionLocal", Session)
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("AUTO_ATUALIZAR_MISSAS", "0")
    # O teste simula o LLM: o fallback precisa estar ligado, senão o resultado é
    # pendente_fase2 (nada gravado) e o teste só passava pelo sucesso falso.
    monkeypatch.setenv("DIADEMISSA_LLM_FALLBACK", "1")

    def _pagina():
        return _html_completa(D_FUTURA)

    def _baixar(data_edicao, *, html=None):
        assert html, "HTML deve ser reaproveitado, não refeito"
        cel = SimpleNamespace(
            data=data_edicao, tipo="celular", url="https://x/celular.pdf", titulo="Celular"
        )
        cele = SimpleNamespace(
            data=data_edicao,
            tipo="celebrante",
            url="https://x/celebrante.pdf",
            titulo="Celebrante",
        )
        return cel, PDF_FAKE, cele, PDF_FAKE

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        # MOCK do LLM: não chama provedor de IA, apenas registra o veredito.
        revisao = _conferencia_reprovada()
        m = MissaModel(
            data=date.fromisoformat(data_iso),
            celebracao="Teste",
            fonte_pdf_url="https://x/celular.pdf",
            pdf_hash=dp.hash_pdf(pdf_bytes),
            pipeline_version=pipeline_version(),
            status_processamento="pendente_revisao",
            revisao_json=revisao,
            observacoes="não convergiu na conferência",
        )
        db.add(m)
        db.commit()
        return {
            "data": data_iso,
            "resultado": "pendente_revisao",
            "divergencias": revisao["conferencia"]["divergencias_restantes"],
            "motivo": "não convergiu na conferência",
        }

    monkeypatch.setattr(download_mod, "obter_pagina_folhetos", _pagina)
    monkeypatch.setattr(dp, "baixar_fontes_oficiais", _baixar)
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    monkeypatch.setattr(
        extract_mod, "extrair_texto_estruturado", lambda path: "texto bruto"
    )
    monkeypatch.setattr(clean_mod, "limpar", lambda texto: texto)
    return SimpleNamespace(Session=Session, tmp_path=tmp_path)


def test_montar_data_imprime_tres_linhas_llm_simulado(env, capsys):
    rc = montar_data.main(["montar_data.py", D_FUTURA.isoformat()])
    saida = capsys.readouterr().out
    assert rc == 0
    assert "STATUS: pendente_revisao" in saida
    assert "DIVERGENCIAS: 2" in saida
    assert "MOTIVO: não convergiu na conferência" in saida


def test_montar_data_data_invalida(env, capsys):
    rc = montar_data.main(["montar_data.py", "2026-13-01"])
    saida = capsys.readouterr().out
    assert rc == 2
    assert "ERRO: data inválida" in saida
