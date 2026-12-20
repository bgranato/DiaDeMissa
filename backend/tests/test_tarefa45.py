"""Testes de integracao TAREFA 45 passo 3 — remonta de datas pendentes.

Chamam ``_processar_edicao`` (caminho de remonta de passadas) e
``executar_pipeline_diario`` (ordem futura antes da passada) com banco de
dados SQLite em memoria. ``persistir_missa``, a ancoragem, a extracao/limpeza
de PDF e as checagens do Gauntlet rodam DE VERDADE.

Mockam SOMENTE:
- o download (``httpx.Client`` e, no teste de ordem, ``obter_pagina_folhetos``);
- a chamada ao LLM (``_gerar`` em ``app.pipeline.montagem_convergente``).

Nao se mockeia ``persistir_missa`` nem a ancoragem.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.core.database as dbmod
import app.services.daily_pipeline as dp_mod
from app.pipeline import download as download_mod
from app.core.database import Base
from app.models.missa import Missa as MissaModel
from app.services import freios_gasto as fg
from app.pipeline.clean import limpar
from app.pipeline.extract import extrair_texto_estruturado
from app.pipeline import secao
from app.pipeline import montagem_convergente as loop_mod

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "folhetos"
PDF_0812 = FIXTURES / "08-12-2026-celular.pdf"
PDF_1312 = FIXTURES / "13-12-2026-celular.pdf"
PDF_BYTES = PDF_0812.read_bytes()
PDF_1312_BYTES = PDF_1312.read_bytes()

# Data fixa para determinismo: 2026-12-06 e 2026-12-05 sao passadas,
# 2026-12-13 e futura.
HOJE = date(2026, 12, 9)
# URL colhida em producao para a missa de 2026-12-06 (status pendente_revisao).
URL_0612 = (
    "https://arqrio.com.br/app/painel/amissa.php?"
    "$=97c6063f1658da1fd3|24cddaR33eb|4|2dcf1e"
)
URL_404 = "https://arqrio.com.br/app/painel/amissa.php?$=inexistente"


# ---------------------------------------------------------------------------
# Banco de teste (SQLite em memoria, compartilhado por StaticPool)
# ---------------------------------------------------------------------------

@pytest.fixture
def db_engine(monkeypatch, tmp_path):
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=eng)
    Session = sessionmaker(bind=eng)

    monkeypatch.setattr(dbmod, "SessionLocal", Session)
    monkeypatch.setattr(dp_mod, "SessionLocal", Session)

    monkeypatch.setenv("FREIOS_STATE_FILE", str(tmp_path / "freios.json"))
    monkeypatch.setenv("MONITOR_MAX_TENTATIVAS_MISSA_DIA", "10")
    monkeypatch.setenv("MONITOR_TETO_DIARIO", "999")

    tmp_cache = tmp_path / "cache"
    tmp_cache.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(download_mod, "CACHE_DIR", tmp_cache)
    monkeypatch.setattr(dp_mod, "CACHE_DIR", tmp_cache)

    class _HojeFixo:
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 9, 12, 0, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

    monkeypatch.setattr(dp_mod, "datetime", _HojeFixo)
    return Session


def _nova_missa(data, status, fonte_pdf_url, pdf_hash=None):
    return MissaModel(
        data=data,
        celebracao="Missa",
        categoria="solenidade",
        fonte_pdf_url=fonte_pdf_url,
        pdf_hash=pdf_hash,
        status_processamento=status,
        revisao_json={"conferencia": {"conferida": status == "concluido"}},
    )


# ---------------------------------------------------------------------------
# Duplo do download (httpx.Client)
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status_code, content, url=""):
        self.status_code = status_code
        self.content = content
        self.headers = {}
        self.url = url
        self.request = httpx.Request("GET", url)

    def raise_for_status(self):
        if 400 <= self.status_code < 600:
            raise httpx.HTTPStatusError("HTTP error", request=self.request, response=self)


class _FakeClient:
    responses = {}  # url -> _FakeResponse ; default 200 com o PDF real

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url):
        return self.responses.get(url, _FakeResponse(200, PDF_BYTES, url))


# ---------------------------------------------------------------------------
# Duplo do LLM (_gerar): mapa, montagem e conferente limpos -> convergencia
# ---------------------------------------------------------------------------

def _schema_tipo(secao_id: str) -> str:
    return {
        "canto_entrada": "canto", "canto_final": "canto", "canto_comunhao": "canto",
        "canto_ofertorio": "canto", "hino_louvor": "dialogo", "saudacao": "dialogo",
        "ato_penitencial": "dialogo", "vivencia": "dialogo",
        "primeira_leitura": "leitura", "segunda_leitura": "leitura", "evangelho": "leitura",
        "salmo": "salmo", "aclamacao": "aclamacao",
        "creio": "oracao", "preces": "oracao", "coleta": "oracao",
        "oracao_eucaristica": "oracao", "rito_comunhao": "oracao",
        "depois_comunhao": "oracao", "convite_oracao": "oracao",
        "sobre_ofertas": "oracao", "bencao_final": "oracao",
        "antifona_entrada": "antifona", "antifona_comunhao": "antifona",
        "antifona_mariana": "antifona",
    }.get(secao_id, "oracao")


def _categoria(secao_id: str):
    return {
        "primeira_leitura": "primeira_leitura",
        "segunda_leitura": "segunda_leitura",
        "evangelho": "evangelho",
    }.get(secao_id)


def _bloco_simples(s, texto_sujo=None):
    tipo = _schema_tipo(s.secao)
    cat = _categoria(s.secao)
    base = {"ordem": 0, "tipo": tipo, "titulo": s.titulo, "referencia": ""}
    if cat:
        base["categoria"] = cat
    if tipo == "dialogo":
        base["turnos"] = [{"falante": "P", "texto": texto_sujo or "texto do modelo"}]
    elif tipo == "salmo":
        base["refrao"] = [texto_sujo or "refrao"]
        base["estrofes"] = [[texto_sujo or "estrofe"]]
    elif tipo == "aclamacao":
        base["refrao"] = [texto_sujo or "refrao"]
        base["versiculo"] = texto_sujo or "versiculo"
    elif tipo == "antifona":
        base["texto"] = texto_sujo or "texto do modelo"
    elif tipo == "leitura":
        base["introducao"] = texto_sujo or "introducao do modelo"
        base["versiculos"] = [{"numero": 1, "texto": texto_sujo or "texto do modelo"}]
        base["conclusao"] = "Palavra do Senhor."
    elif tipo == "oracao":
        base["texto"] = texto_sujo or "texto do modelo"
    else:  # canto
        base["refrao"] = [texto_sujo or "refrao"]
        base["estrofes"] = [[texto_sujo or "estrofe"]]
    return base


def _mapa_json(secoes):
    return json.dumps({
        "blocos": [
            {"ordem": i + 1, "titulo": s.titulo, "secao": s.secao, "numero_impresso": None}
            for i, s in enumerate(secoes)
        ],
        "repeticoes": [], "silencios": [],
        "colchetes_forma_breve": {"presente": False},
    })


def _montagem_json(blocos):
    # Sem "data": _montar_mm preenche com data_hint (a data realmente processada),
    # de modo que a linha persistida bate com a data alvo de cada rodada.
    return json.dumps({
        "ano_liturgico": "B", "titulo_celebracao": "Celebracao",
        "categoria": "solenidade", "creditos_cantos": {}, "descricao": "", "blocos": blocos,
    })


_TEXTO = limpar(extrair_texto_estruturado(str(PDF_0812)))
_SECOES = [s for s in secao.dividir_em_secoes(_TEXTO) if s.corpo]
_MAPA = _mapa_json(_SECOES)
_BLOCOS = []
for _i, _s in enumerate(_SECOES, start=1):
    _b = _bloco_simples(_s)
    _b["ordem"] = _i
    _BLOCOS.append(_b)
_MONTAGEM = _montagem_json(_BLOCOS)


@pytest.fixture
def llm_mock():
    calls = {"n": 0}

    async def mock(papel, system, user, pdf_bytes, temperature=0):
        calls["n"] += 1
        if papel == "mapa":
            return _MAPA
        if papel == "montagem":
            return _MONTAGEM
        if papel in ("conferente", "conferente_celebrante"):
            return '{"divergencias": []}'
        raise ValueError(f"papel inesperado: {papel}")

    return mock, calls


# ---------------------------------------------------------------------------
# (a) pendente_revisao do passado, baixada da fonte_pdf_url -> concluido
# ---------------------------------------------------------------------------

def test_remonta_pendente_passada_vira_concluido(db_engine, llm_mock):
    mock, calls = llm_mock
    Session = db_engine
    s = Session()
    s.add(_nova_missa(date(2026, 12, 8), "pendente_revisao", URL_0612))
    s.commit()

    _FakeClient.responses = {URL_0612: _FakeResponse(200, PDF_BYTES, URL_0612)}
    with patch.object(httpx, "Client", _FakeClient), patch.object(loop_mod, "_gerar", mock):
        resultado = dp_mod._processar_edicao(
            s, date(2026, 12, 8), "", forcar=False, verificador=False,
            fonte_url_passada=URL_0612,
        )

    assert resultado["status"] == "publicada_fase2", resultado
    assert calls["n"] == 0, "FASE 2 publica sem chamar o LLM"
    m = s.query(MissaModel).filter(MissaModel.data == date(2026, 12, 8)).first()
    # Sem texto_limpo na persistência da FASE 2, não há ancoragem de preces nem
    # crítica do auditor síncrono: a missa fica concluido.
    assert m.status_processamento == "concluido", m.status_processamento
    s.close()


# ---------------------------------------------------------------------------
# (b) concluido do passado NAO e remontado
# ---------------------------------------------------------------------------

def test_concluido_passado_nao_e_remontado(db_engine, llm_mock):
    mock, calls = llm_mock
    Session = db_engine
    s = Session()
    s.add(_nova_missa(date(2026, 12, 8), "concluido", URL_0612))
    s.commit()

    _FakeClient.responses = {URL_0612: _FakeResponse(200, PDF_BYTES, URL_0612)}
    with patch.object(httpx, "Client", _FakeClient), patch.object(loop_mod, "_gerar", mock):
        resultado = dp_mod._processar_edicao(
            s, date(2026, 12, 8), "", forcar=False, verificador=False,
            fonte_url_passada=URL_0612,
        )

    assert resultado["status"] == "ja_publicada", resultado
    assert calls["n"] == 0, "LLM nao deve ser chamado: missa nao remontada"
    m = s.query(MissaModel).filter(MissaModel.data == date(2026, 12, 8)).first()
    assert m.status_processamento == "concluido", m.status_processamento
    s.close()


# ---------------------------------------------------------------------------
# (c) fonte_pdf_url com 404 e pulada sem gastar tentativa do freio
# ---------------------------------------------------------------------------

def test_fonte_404_pulado_sem_tentativa(db_engine, llm_mock):
    mock, calls = llm_mock
    Session = db_engine
    s = Session()
    s.add(_nova_missa(date(2026, 12, 6), "pendente_revisao", URL_404))
    s.commit()

    _FakeClient.responses = {URL_404: _FakeResponse(404, b"not found", URL_404)}
    with patch.object(httpx, "Client", _FakeClient), patch.object(loop_mod, "_gerar", mock):
        resultado = dp_mod._processar_edicao(
            s, date(2026, 12, 6), "", forcar=False, verificador=False,
            fonte_url_passada=URL_404,
        )

    assert resultado["status"] == "erro_download", resultado
    assert calls["n"] == 0, "montar_e_publicar nao deve ser alcançado"
    # O freio de tentativas nao pode incrementar quando o download falha com 404.
    assert fg.tentativas_hoje("2026-12-06") == 0
    m = s.query(MissaModel).filter(MissaModel.data == date(2026, 12, 6)).first()
    assert m.status_processamento == "pendente_revisao", m.status_processamento
    s.close()


# ---------------------------------------------------------------------------
# (d) data futura roda antes das passadas (executar_pipeline_diario)
# ---------------------------------------------------------------------------

def test_data_futura_roda_antes_das_passadas(db_engine, llm_mock):
    mock, calls = llm_mock
    Session = db_engine
    s = Session()
    s.add(_nova_missa(date(2026, 12, 8), "pendente_revisao", URL_0612))
    s.commit()
    s.close()  # libera a conexao antes de executar_pipeline_diario abrir sessoes propria

    html = (
        '<a href="https://arqrio.org.br/folhetos/celular-13-12-2026.pdf"'
        ' data-folheto-id="Celular 13-12-2026" data-folheto-titulo="Celular 13/12/2026"></a>'
        '<a href="https://arqrio.org.br/folhetos/celebrante-13-12-2026.pdf"'
        ' data-folheto-id="Celebrante 13-12-2026" data-folheto-titulo="Celebrante 13/12/2026"></a>'
    )
    _FakeClient.responses = {
        URL_0612: _FakeResponse(200, PDF_BYTES, URL_0612),
        "https://arqrio.org.br/folhetos/celular-13-12-2026.pdf": _FakeResponse(
            200, PDF_1312_BYTES, "celular"
        ),
        "https://arqrio.org.br/folhetos/celebrante-13-12-2026.pdf": _FakeResponse(
            200, PDF_1312_BYTES, "celebrante"
        ),
    }
    with patch.object(httpx, "Client", _FakeClient), patch.object(loop_mod, "_gerar", mock), patch.object(
        dp_mod, "obter_pagina_folhetos", lambda: html
    ):
        resumo = dp_mod.executar_pipeline_diario()

    dados = [r["data"] for r in resumo["resultados"]]
    assert dados == ["2026-12-13", "2026-12-08"], f"ordem esperada futura antes da passada: {dados}"
    assert resumo["resultados"][0]["status"] == "publicada_fase2", resumo["resultados"][0]
    # Nenhuma rodada pode falhar; a passada pode ficar 'ignorado' por hash
    # idempotente (mesmos bytes do PDF ja publicados como futura), o que e o
    # comportamento correto de producao.
    assert all(not str(r.get("status", "")).startswith("erro") for r in resumo["resultados"])
