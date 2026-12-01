"""Contratos locais do transporte Gemini, sem chamar a API externa."""
from __future__ import annotations

import asyncio
import base64

import pytest

from app.llm.factory import get_llm_client
from app.llm.gemini_client import GeminiClient
from app.pipeline import montagem_convergente as loop


def test_factory_seleciona_gemini(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")

    assert isinstance(get_llm_client(), GeminiClient)


def test_gemini_direto_tem_precedencia_sobre_chave_openrouter(monkeypatch):
    chamadas: list[str] = []

    class _Direto:
        async def gerar(self, *_args, **_kwargs):
            chamadas.append("gemini-direto")
            return "ok"

    class _OpenRouter:
        async def gerar(self, *_args, **_kwargs):
            chamadas.append("openrouter")
            return "ok"

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.6-flash")
    monkeypatch.setenv("OPENROUTER_API_KEY", "chave-legada")
    monkeypatch.setattr("app.llm.factory.get_llm_client", lambda: _Direto())
    monkeypatch.setattr("app.llm.openrouter_client.OpenRouterClient", lambda: _OpenRouter())

    assert asyncio.run(loop._gerar("mapa", "s", "u", b"%PDF-teste")) == "ok"
    assert chamadas == ["gemini-direto"]


def test_gemini_exige_chave(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY não configurada"):
        asyncio.run(GeminiClient().gerar("sistema", "pedido"))


def test_gemini_envia_pdf_e_retorna_texto(monkeypatch):
    import httpx
    from app.services import custo_llm_service

    capturado: dict = {}

    class _Resposta:
        status_code = 200

        def json(self):
            return {
                "candidates": [{"content": {"parts": [{"text": "{\"ok\": true}"}]}}],
                "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 4},
            }

    class _Cliente:
        def __init__(self, **kwargs):
            capturado["timeout"] = kwargs["timeout"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, **kwargs):
            capturado["url"] = url
            capturado.update(kwargs)
            return _Resposta()

    monkeypatch.setattr(httpx, "AsyncClient", _Cliente)
    monkeypatch.setattr(custo_llm_service, "registrar_custo_llm", lambda **_kwargs: None)
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.6-flash")

    resposta = asyncio.run(GeminiClient().gerar("sistema", "pedido", pdf_bytes=b"%PDF-teste"))

    assert resposta == '{"ok": true}'
    assert capturado["url"].endswith("/gemini-3.6-flash:generateContent")
    assert capturado["params"] == {"key": "chave-de-teste"}
    parte_pdf = capturado["json"]["contents"][0]["parts"][0]["inline_data"]
    assert parte_pdf == {
        "mime_type": "application/pdf",
        "data": base64.standard_b64encode(b"%PDF-teste").decode(),
    }


def _fazer_cliente_mock(monkeypatch, sequencia_status):
    """Mock de httpx.AsyncClient que devolve os status de `sequencia_status`
    em ordem, um por chamada de post. Não dorme de verdade (backoff mockado
    pelo caller)."""
    import asyncio
    import httpx

    async def _no_sleep(*_a, **_k):
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    chamadas: list = []
    fila = list(sequencia_status)
    dados_ok = {
        "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}],
        "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 3},
    }

    class _Resp:
        def __init__(self, status, texto="erro simulado", dados=None):
            self.status_code = status
            self.text = texto
            self._dados = dados
            self.request = httpx.Request("POST", "https://example.com/generateContent")

        def json(self):
            return self._dados

    class _Cliente:
        def __init__(self, **kwargs):
            chamadas.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, url, **kwargs):
            status = fila.pop(0) if fila else 503
            return _Resp(status, dados=dados_ok if status == 200 else None)

    monkeypatch.setattr(httpx, "AsyncClient", _Cliente)
    return chamadas


def test_gemini_retry_503_duas_vezes_entao_200(monkeypatch):
    import httpx
    from app.services import custo_llm_service

    chamadas = _fazer_cliente_mock(monkeypatch, [503, 503, 200])

    custos: list = []
    monkeypatch.setattr(custo_llm_service, "registrar_custo_llm",
                        lambda modelo, *a, **k: custos.append(modelo))
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.6-flash")

    resposta = asyncio.run(GeminiClient().gerar("sistema", "pedido"))

    assert resposta == '{"ok": true}'
    assert len(chamadas) == 3  # 3 chamadas no primário
    assert custos == ["gemini-3.6-flash"]  # modelo primário registrado


def test_gemini_fallback_esgotado_primario_entao_reserva(monkeypatch):
    import httpx
    from app.services import custo_llm_service

    chamadas = _fazer_cliente_mock(monkeypatch, [503, 503, 503, 200])

    custos: list = []
    monkeypatch.setattr(custo_llm_service, "registrar_custo_llm",
                        lambda modelo, *a, **k: custos.append(modelo))
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-principal-teste")
    monkeypatch.setenv("GEMINI_MODEL_FALLBACK", "gemini-reserva-teste")

    resposta = asyncio.run(GeminiClient().gerar("sistema", "pedido"))

    assert resposta == '{"ok": true}'
    assert len(chamadas) == 4  # 3 no primário + 1 na reserva
    assert custos == ["gemini-reserva-teste"]  # modelo reserva realmente usado


def test_gemini_400_nao_repete_nem_fallback(monkeypatch):
    import httpx
    from app.services import custo_llm_service

    chamadas = _fazer_cliente_mock(monkeypatch, [400])

    custos: list = []
    monkeypatch.setattr(custo_llm_service, "registrar_custo_llm",
                        lambda modelo, *a, **k: custos.append(modelo))
    monkeypatch.setenv("GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.6-flash")

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(GeminiClient().gerar("sistema", "pedido"))

    assert len(chamadas) == 1  # sem repetição
    assert custos == []  # não chegou a registrar custo
