"""Testes de contrato do fallback OpenRouter (TAREFA 26).

Todos os testes usam mock — nenhuma chamada à API externa (Gemini/OpenRouter).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.llm.gemini_client import GeminiClient
from app.llm import openrouter_client as or_mod


def _mock_httpx_sempre(status: int, monkeypatch, gravador: list):
    """Mock de httpx.AsyncClient que devolve sempre `status` e registra cada chamada."""
    import httpx as _httpx

    class _Resp:
        def __init__(self, _status, dados=None):
            self.status_code = _status
            self.text = "erro simulado"
            self._dados = dados
            self.request = _httpx.Request("POST", "https://example.com/generateContent")

        def json(self):
            return self._dados

    class _Cliente:
        def __init__(self, **_kwargs):
            gravador.append(status)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, _url, **_kwargs):
            return _Resp(status)

    monkeypatch.setattr(httpx, "AsyncClient", _Cliente)
    # Desliga o backoff real (1s, 2s, 4s ...) entre tentativas.
    async def _no_sleep(*_a, **_k):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)


def _mock_openrouter(monkeypatch, retorno="TEXTO_OPENROUTER", excecao=None):
    """Mock de OpenRouterClient. Retorna registros das chamadas a gerar."""
    chamadas: list = []

    class _OpenRouter:
        def __init__(self, api_key=None, model=None):
            self.model_construct = model

        async def gerar(self, system_prompt, user_prompt, pdf_bytes=None,
                        model=None, contexto="montagem_folheto", referencia=None):
            chamadas.append({
                "model_construct": self.model_construct,
                "model": model,
                "contexto": contexto,
                "referencia": referencia,
                "pdf": bool(pdf_bytes),
            })
            if excecao is not None:
                raise excecao
            return retorno

    monkeypatch.setattr(or_mod, "OpenRouterClient", _OpenRouter)
    return chamadas


def _custo_noop(monkeypatch):
    from app.services import custo_llm_service
    monkeypatch.setattr(custo_llm_service, "registrar_custo_llm", lambda **_kwargs: None)


# ---------------------------------------------------------------------------
# 1) Gemini 503 em tudo  →  OpenRouter chamado e sucesso
# ---------------------------------------------------------------------------
def test_gemini_503_tudo_chama_openrouter_e_sucesso(monkeypatch):
    gravador: list = []
    _mock_httpx_sempre(503, monkeypatch, gravador)
    or_chamadas = _mock_openrouter(monkeypatch)
    _custo_noop(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-principal-teste")

    sistema, pedido, pdf = "sistema", "pedido", b"%PDF-teste"

    async def callback():
        return await or_mod.OpenRouterClient(
            model="nvidia/nemotron-3.5-super-vl:free",
        ).gerar(sistema, pedido, pdf_bytes=pdf, model=None,
                contexto="conv:mapa_openrouter_fallback", referencia=None)

    resposta = asyncio.run(GeminiClient(
        api_key="chave-de-teste", model="gemini-principal-teste",
    ).gerar(sistema, pedido, pdf_bytes=pdf, on_retryable_fallback=callback))

    assert resposta == "TEXTO_OPENROUTER"
    # 3 tentativas no primario + 1 na reserva, todas 503.
    assert gravador == [503, 503, 503, 503]
    # OpenRouter foi acionado exatamente uma vez, pelo callback de fallback.
    assert len(or_chamadas) == 1
    assert or_chamadas[0]["model_construct"] == "nvidia/nemotron-3.5-super-vl:free"
    assert or_chamadas[0]["model"] is None
    assert or_chamadas[0]["contexto"] == "conv:mapa_openrouter_fallback"
    assert or_chamadas[0]["referencia"] is None
    assert or_chamadas[0]["pdf"] is True


# ---------------------------------------------------------------------------
# 2) OpenRouter tambem falha  →  erro claro propagado, sem publicar
# ---------------------------------------------------------------------------
def test_openrouter_tambem_falha_propaga_erro(monkeypatch):
    gravador: list = []
    _mock_httpx_sempre(503, monkeypatch, gravador)
    or_chamadas = _mock_openrouter(
        monkeypatch, excecao=RuntimeError("openrouter: servico indisponível"),
    )
    _custo_noop(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-principal-teste")

    sistema, pedido, pdf = "sistema", "pedido", b"%PDF-teste"

    async def callback():
        return await or_mod.OpenRouterClient().gerar(sistema, pedido, pdf_bytes=pdf)

    with pytest.raises(RuntimeError, match="openrouter: servico indisponível"):
        asyncio.run(GeminiClient(
            api_key="chave-de-teste", model="gemini-principal-teste",
        ).gerar(sistema, pedido, pdf_bytes=pdf, on_retryable_fallback=callback))

    # Gemini esgotado (3 + 1) e OpenRouter chamado uma vez antes de propagar.
    assert gravador == [503, 503, 503, 503]
    assert len(or_chamadas) == 1


# ---------------------------------------------------------------------------
# 3) Erro 400 do Gemini  →  nao troca de provedor (sem reserva, sem callback)
# ---------------------------------------------------------------------------
def test_gemini_400_nao_troca_de_provedor(monkeypatch):
    gravador: list = []
    _mock_httpx_sempre(400, monkeypatch, gravador)
    or_chamadas = _mock_openrouter(monkeypatch)
    _custo_noop(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-principal-teste")

    sistema, pedido, pdf = "sistema", "pedido", b"%PDF-teste"
    chamado = {"callback": False}

    async def callback():
        chamado["callback"] = True
        return "nao deveria ser chamado"

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(GeminiClient(
            api_key="chave-de-teste", model="gemini-principal-teste",
        ).gerar(sistema, pedido, pdf_bytes=pdf, on_retryable_fallback=callback))

    # Sem repeticao, sem reserva, sem callback: 400 propaga imediatamente.
    assert gravador == [400]
    assert len(or_chamadas) == 0
    assert chamado["callback"] is False


# ---------------------------------------------------------------------------
# 4) Misa via OpenRouter convergido  →  concluido (sem trava de publicacao)
# ---------------------------------------------------------------------------
def _monta_db_sessao(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.core.database import Base
    from app.models.missa import Missa as MissaModel, BlocoLiturgico
    import app.core.database as dbmod

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__,
                                               BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dbmod, "SessionLocal", Session)
    return Session


def test_missa_via_openrouter_convergido_entra_concluido(monkeypatch):
    from app.services.persist_missa import persistir_missa

    Session = _monta_db_sessao(monkeypatch)

    # Conferencia aprovada (gate do Gauntlet) — sem o mock, nao passaria.
    monkeypatch.setattr("app.services.persist_missa.conferencia_publicavel",
                        lambda _revisao: True)
    # Auditoria sem critica critica (nao muda o status).
    monkeypatch.setattr("app.services.auditor_missa.auditar_missa",
                        lambda _missa: SimpleNamespace(tem_critica=False))

    revisao_json = {
        "conferencia": {
            "conferida": True,
            "divergencias_restantes": [],
            "contrato": {"referencia": "PDF oficial", "metrica": "zero divergencias",
                         "limite_iteracoes": 3, "papeis": {
                             "construtor": "x", "critico": "y", "referencia": "z"},
                         "fora_do_escopo": []},
        }
    }

    missa_pyd = SimpleNamespace(
        data="2026-12-06",
        titulo_celebracao="23º Domingo do Tempo Comum",
        descricao="descricao",
        ano_liturgico="C",
        categoria="domingo",
        observacoes=None,
        creditos_cantos=None,
        palavra_do_dia=None,
        blocos=[],
    )

    db = Session()
    try:
        missa = persistir_missa(db, missa_pyd, pdf_hash="abc123",
                                fonte_url="https://exemplo/folheto.pdf",
                                revisao_json=revisao_json,
                                fonte_reserva=False,
                                usou_openrouter_fallback=True)
        # Ler o status enquanto a sessao ainda esta aberta: persistir_missa chama
        # notificar_missa_disponivel, que faz commit() e expira os atributos;
        # apos db.close() a leitura lancaria DetachedInstanceError.
        assert missa.status_processamento == "concluido"
    finally:
        db.close()


def test_missa_sem_openrouter_aprovada_entra_concluido(monkeypatch):
    """Contra-prova: sem OpenRouter e conferencia aprovada -> concluido."""
    from app.services.persist_missa import persistir_missa

    Session = _monta_db_sessao(monkeypatch)
    monkeypatch.setattr("app.services.persist_missa.conferencia_publicavel",
                        lambda _revisao: True)
    monkeypatch.setattr("app.services.auditor_missa.auditar_missa",
                        lambda _missa: SimpleNamespace(tem_critica=False))

    revisao_json = {
        "conferencia": {
            "conferida": True, "divergencias_restantes": [],
            "contrato": {"referencia": "PDF oficial", "metrica": "zero divergencias",
                         "limite_iteracoes": 3, "papeis": {
                             "construtor": "x", "critico": "y", "referencia": "z"},
                         "fora_do_escopo": []},
        }
    }

    missa_pyd = SimpleNamespace(
        data="2026-12-07", titulo_celebracao="24º Domingo do Tempo Comum",
        descricao="descricao", ano_liturgico="C", categoria="domingo",
        observacoes=None, creditos_cantos=None, palavra_do_dia=None, blocos=[],
    )

    db = Session()
    try:
        missa = persistir_missa(db, missa_pyd, pdf_hash="def456",
                                fonte_url="https://exemplo/folheto.pdf",
                                revisao_json=revisao_json,
                                fonte_reserva=False,
                                usou_openrouter_fallback=False)
        assert missa.status_processamento == "concluido"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 5) OpenRouter também com timeout  →  não publica e próxima rodada tenta
# ---------------------------------------------------------------------------
def test_openrouter_timeout_nao_publica_tenta_proxima_rodada(monkeypatch):
    """Gemini esgotado (503) → OpenRouter também estoura timeout → erro propaga,
    não publica; a rodada seguinte retry."""
    import httpx

    gravador: list = []
    _mock_httpx_sempre(503, monkeypatch, gravador)
    or_chamadas = _mock_openrouter(
        monkeypatch,
        excecao=httpx.ReadTimeout(
            "openrouter timeout",
            request=httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions"),
        ),
    )
    _custo_noop(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-principal-teste")

    sistema, pedido, pdf = "sistema", "pedido", b"%PDF-teste"

    async def callback():
        return await or_mod.OpenRouterClient().gerar(sistema, pedido, pdf_bytes=pdf)

    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(GeminiClient(
            api_key="chave-de-teste", model="gemini-principal-teste",
        ).gerar(sistema, pedido, pdf_bytes=pdf, on_retryable_fallback=callback))

    # Gemini esgotado (3 + 1) e OpenRouter chamado uma vez antes de propagar.
    assert gravador == [503, 503, 503, 503]
    assert len(or_chamadas) == 1
