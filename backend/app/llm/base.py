from __future__ import annotations

from abc import ABC, abstractmethod


class LLMClient(ABC):
    @abstractmethod
    async def gerar(
        self, system_prompt: str, user_prompt: str,
        pdf_bytes: "bytes | None" = None, model: "str | None" = None,
        contexto: str = "montagem_folheto", referencia: "str | None" = None,
        temperature: "float | None" = None,
    ) -> str:
        """Gera a resposta. Se `pdf_bytes` for dado, envia o PDF ao modelo
        (multimodal) além do texto — a montagem lê o folheto direto da fonte.

        `temperature` (quando não None) é repassada ao provedor para controle
        de aleatoriedade; use 0 para extração/correção determinística.
        """
        ...
