"""Cliente Google Gemini (Google AI Studio / Generative Language API).

Sem custo no free tier do AI Studio — usado como substituto do Anthropic/OpenRouter
para a montagem multimodal de folhetos litúrgicos em PT-BR. O Gauntlet Loop fica
intacto: o cliente só troca o transporte HTTP; o resto do pipeline (mapa, montagem,
conferente Celular, conferente Celebrante, cobertura palavra-a-palavra) continua
idêntico.

Config via env:
  GEMINI_API_KEY            — obrigatória (https://aistudio.google.com/app/apikey, free)
  GEMINI_MODEL              — opcional (default: gemini-3.6-flash)
  GEMINI_MAX_TOKENS         — opcional (default: 8192)
  GEMINI_HTTP_TIMEOUT       — opcional (default: 900s)

Endpoint: ``https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent``
Multimodal PDF: passa como ``inline_data`` com mime_type ``application/pdf`` (≤ 50 MB).
Limites do free tier (2026-09): 5-15 RPM, 20-1500 RPD por modelo. Folheto Arqrio
inteiro (~30 páginas, ~1 MB) cabe de sobra.

Trade-offs assumidos:
- Google pode treinar com inputs fora de UE/Reino Unido. O folheto é público
  (Arquidiocese do Rio), então o risco é baixo — vale registrar.
- Catálogo gratuito pode rotacionar: em 2026-09 o snapshot estável do free tier
  é ``gemini-3.6-flash`` (``gemini-2.0-flash`` foi aposentado — ver validação
  no relatório ``2026-09-20_22-15_cliente-gemini-implementado.md``). Manter
  ``ANTHROPIC_API_KEY`` configurada como fallback pago (desligar quando não
  quiser gastar).
"""
from __future__ import annotations

import asyncio
import base64
import httpx
import os
from typing import Optional, Callable, Awaitable

from app.llm.base import LLMClient

# Status HTTP que disparam retry com backoff exponencial (apenas estes).
# Outros erros >= 400 (ex.: 400) não repetem nem acionam o modelo de reserva.
_RETRYABLE_STATUS = frozenset({503, 429, 529})

# Exceções de rede/timeout do httpx que também contam como falha retentiva:
# repetem no primário e, ao esgotar, acionam o modelo de reserva / callback OpenRouter.
_RETRYABLE_EXCEPTIONS = (
    httpx.ReadTimeout,
    httpx.ConnectError,
    httpx.TimeoutException,
    httpx.RemoteProtocolError,
    httpx.PoolTimeout,
)


class GeminiClient(LLMClient):
    """Cliente Gemini direto (Google AI Studio) — multimodal, sem custo no free tier."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "")
        # gemini-3.6-flash é o snapshot estável do free tier em 2026-09 (gemini-2.0-flash
        # foi aposentado — verificado em validação 2026-09-20). Suporta multimodal
        # nativo (PDF inline), 1M tokens de contexto, output 8k.
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-3.6-flash")

    async def gerar(self, system_prompt: str, user_prompt: str,
                    pdf_bytes: "bytes | None" = None, model: "str | None" = None,
                    contexto: str = "montagem_folheto", referencia: "str | None" = None,
                    on_retryable_fallback: "Optional[Callable[[], Awaitable[str]]]" = None,
                    temperature: "float | None" = None) -> str:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY não configurada (https://aistudio.google.com/app/apikey)")
        import httpx

        modelo_primario = model or self.model
        # Modelo de reserva: default no código (não depende do .env de produção).
        modelo_fallback = os.getenv("GEMINI_MODEL_FALLBACK", "gemini-3.6-flash")
        max_tentativas = max(1, int(os.getenv("GEMINI_MAX_RETRIES", "3")))

        def _partes():
            partes: list[dict] = []
            if pdf_bytes:
                partes.append({
                    "inline_data": {
                        "mime_type": "application/pdf",
                        "data": base64.standard_b64encode(pdf_bytes).decode(),
                    }
                })
            partes.append({"text": user_prompt})
            return partes

        def _payload(modelo_atual):
            return {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": _partes()}],
                "generationConfig": {
                    "maxOutputTokens": int(os.getenv("GEMINI_MAX_TOKENS", "65536")),
                    "temperature": 0.0 if temperature is None else temperature,
                },
            }

        async def _post(modelo_atual):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo_atual}:generateContent"
            _timeout = float(os.getenv("GEMINI_HTTP_TIMEOUT", "900"))
            async with httpx.AsyncClient(timeout=_timeout) as client:
                resp = await client.post(
                    url,
                    params={"key": self.api_key},
                    headers={"content-type": "application/json"},
                    json=_payload(modelo_atual),
                )
            if resp.status_code >= 400:
                corpo = resp.text[:600]
                raise httpx.HTTPStatusError(
                    f"{resp.status_code} — {corpo}", request=resp.request, response=resp,
                )
            return resp

        modelo_usado = modelo_primario
        sucesso = False
        resp = None

        # 1) Modelo principal: até max_tentativas, repetindo somente 503/429/529
        #    com backoff exponencial (1s, 2s, 4s ...) e erros de rede/timeout
        #    (ReadTimeout, ConnectError, etc.) que também contam como retentivos.
        #    Outros erros >= 400 (ex.: 400) não repetem nem acionam a reserva.
        for tentativa in range(1, max_tentativas + 1):
            try:
                resp = await _post(modelo_primario)
            except (*_RETRYABLE_EXCEPTIONS, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError):
                    status = exc.response.status_code
                    if status not in _RETRYABLE_STATUS:
                        # 400, 401, 403, 500 etc.: propaga imediatamente, sem fallback.
                        raise
                    # 503/429/529: repete enquanto houver tentativa.
                if tentativa < max_tentativas:
                    await asyncio.sleep(2 ** (tentativa - 1))
                    continue
                # Esgotou tentativas do primário com erro retentivo
                # (rede/timeout ou 503/429/529) → tenta o modelo de reserva.
                break
            else:
                modelo_usado = modelo_primario
                sucesso = True
                break

        # 2) Modelo de reserva: exatamente uma tentativa, somente se o primário
        #    esgotou as tentativas com erro retentivo (503/429/529 ou rede/timeout).
        #    Se a reserva também falhar com erro retentivo E existir callback de
        #    fallback (OpenRouter), chama o callback em vez de propagar. Erros
        #    400/401/403/500 (e qualquer erro sem callback) propagam — não publica.
        if not sucesso:
            try:
                resp = await _post(modelo_fallback)
                modelo_usado = modelo_fallback
                sucesso = True
            except (*_RETRYABLE_EXCEPTIONS, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError):
                    status = exc.response.status_code
                    if status not in _RETRYABLE_STATUS:
                        # 400, 401, 403, 500 etc.: propaga imediatamente, sem fallback.
                        raise
                    # 503/429/529: troca para OpenRouter se houver callback.
                if on_retryable_fallback is not None:
                    return await on_retryable_fallback()
                # Erro retentivo na reserva sem callback: propaga, não publica.
                raise

        data = resp.json()

        # Extrai texto de candidates[0].content.parts[*].text
        try:
            candidato = data["candidates"][0]
            partes = candidato["content"]["parts"]
            texto = "".join(p.get("text", "") for p in partes if "text" in p)
        except (KeyError, IndexError, TypeError) as e:
            raise RuntimeError(f"Resposta Gemini em formato inesperado: {data!r}") from e

        # Registra uso (free tier = custo $0; mantém histórico para auditoria).
        u = data.get("usageMetadata") or {}
        ent = int(u.get("promptTokenCount", 0))
        sai = int(u.get("candidatesTokenCount", 0))
        try:
            from app.services.custo_llm_service import registrar_custo_llm
            custo = 0.0  # free tier
            print(f"[LLM] {modelo_usado} (free) · entrada={ent} tok · saída={sai} tok · US$ 0.0000")
            registrar_custo_llm(modelo_usado, ent, sai, custo, contexto=contexto, referencia=referencia)
        except Exception:
            pass

        return texto.strip()
