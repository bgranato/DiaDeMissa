#!/usr/bin/env python3
"""Prova local da TAREFA 31, item 3b: montagem COMPLETA de 06/12/2026.

Executa montar_com_conferencia SEM persistir no banco nem publicar.

- Se GEMINI_API_KEY / OPENROUTER_API_KEY estiverem no ambiente: baixa o PDF
  Celular oficial de 06/12/2026 (Loreto/Arquidiocese, somente leitura),
  extrai o texto, roda a montagem com modelos reais e reporta iteracoes,
  convergencia e quais casos a/b/c ocorreram.
- Se nao: registra "chaves nao disponíveis no ambiente" e o que faltaria.

Nunca grava no banco de producao nem acessa a VPS.
"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
from datetime import date

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend")
)

import httpx  # noqa: E402  (apenas usado quando há chaves)

from app.pipeline.clean import limpar  # noqa: E402
from app.pipeline.download import CACHE_DIR  # noqa: E402
from app.pipeline.extract import extrair_texto_estruturado  # noqa: E402
import app.pipeline.montagem_convergente as loop_mod  # noqa: E402

DATA = date(2026, 12, 6)
CELULAR_06_12_URL = (
    "https://www.loreto.org.br/wp-content/uploads/2026/11/"
    "A-Missa-Ano-B-no-02-2o-Domingo-do-Advento_CELULAR-06.12.26.pdf"
)


def _tem_chaves() -> bool:
    """Só verifica a PRESENÇA do nome da variável, nunca imprime o valor."""
    return bool(os.getenv("GEMINI_API_KEY")) or bool(os.getenv("OPENROUTER_API_KEY"))


class _CapturaLogs(logging.Handler):
    """Captura mensagens de log para contabilizar casos a/b/c."""

    def __init__(self):
        super().__init__()
        self.registros: list[str] = []

    def emit(self, record):  # noqa: D401
        self.registros.append(record.getMessage())


def _casos_ocorridos(mensagens: list[str]) -> list[str]:
    casos: list[str] = []
    for m in mensagens:
        for caso in ("caso a", "caso b", "caso c"):
            if caso in m:
                casos.append(caso)
    return casos


def _baixa_pdf_celular() -> bytes:
    """Baixa (somente leitura) o PDF Celular de 06/12/2026. Não grava na produção."""
    with httpx.Client(timeout=60) as client:
        resp = client.get(CELULAR_06_12_URL)
        resp.raise_for_status()
        return resp.content


def _extrair_texto_limpo(pdf_bytes: bytes) -> str:
    """Escreve o PDF num arquivo temporário e extrai/limpa o texto (sem LLM)."""
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(pdf_bytes)
        tmp_path = tmp.name
    try:
        bruto = extrair_texto_estruturado(tmp_path)
    finally:
        os.unlink(tmp_path)
    return limpar(bruto)


def main() -> int:
    print(f"Prova local TAREFA 31 — montagem completa de {DATA.isoformat()}")
    print("=" * 60)

    if not _tem_chaves():
        print("chaves não disponíveis no ambiente")
        print("(GEMINI_API_KEY / OPENROUTER_API_KEY não definidas.)")
        print()
        print("O que faltaria para rodar a prova com modelos reais:")
        print("  1. Definir GEMINI_API_KEY (ou OPENROUTER_API_KEY) no ambiente — somente")
        print("     o nome da variável é necessário; o valor nunca vai para o código.")
        print("  2. Baixar, somente leitura, o PDF Celular oficial de 06/12/2026")
        print("     (Loreto ou Arquidiocese do Rio), sem gravar na produção.")
        print("  3. Extrair texto_limpo do PDF (extrair_texto_estruturado + limpar).")
        print("  4. Executar montar_com_conferencia(pdf_bytes, texto_limpo, ...)")
        print("     sem persistir no banco nem publicar")
        print("     (sem fonte_reserva se houver também o PDF Celebrante).")
        print("  5. Capturar os logs de app.pipeline.montagem_convergente e reportar:")
        print("     - número de iterações e se convergiu (conferida True/False);")
        print("     - quais casos a/b/c ocorreram (caso c = correção esgotada,")
        print("       mantém a última versão válida e o laço segue).")
        print()
        print("Resultado desta execução: não foi possível rodar a montagem com")
        print("modelos reais (chaves ausentes).")
        return 0

    # --- Caminho com modelos reais (alcançado apenas se houver chaves) ---
    try:
        pdf_bytes = _baixa_pdf_celular()
        print(f"PDF Celular de {DATA.isoformat()} baixado ({len(pdf_bytes)} bytes).")
    except Exception as e:
        print(f"Falha ao baixar o PDF Celular de {DATA.isoformat()}: {e}")
        print("Sem o PDF não é possível rodar montar_com_conferencia.")
        return 1

    try:
        texto_limpo = _extrair_texto_limpo(pdf_bytes)
        print(f"Texto extraído: {len(texto_limpo)} caracteres.")
    except Exception as e:
        print(f"Falha ao extrair texto do PDF: {e}")
        return 1

    captura = _CapturaLogs()
    captura.setLevel(logging.INFO)
    loop_mod.logger.addHandler(captura)
    try:
        missa, meta = loop_mod.montar_com_conferencia(
            pdf_bytes,
            texto_limpo,
            pdf_celebrante=None,
            fonte_reserva=True,  # só Celular; não exige Celebrante
        )
    except Exception as e:
        print(f"montar_com_conferencia levantou exceção: {e}")
        return 1
    finally:
        loop_mod.logger.removeHandler(captura)

    casos = _casos_ocorridos(captura.registros)
    print()
    print("=== Resultado da prova local ===")
    print(f"Iterações: {meta.get('iteracoes')}")
    print(f"Convergiu (conferida): {meta.get('conferida')}")
    print(f"Casos a/b/c registrados: {casos if casos else 'nenhum'}")
    print(f"Fontes: {meta.get('fontes')}")
    print(f"Divergências restantes: {len(meta.get('divergencias_restantes') or [])}")
    print()
    if meta.get("conferida"):
        print("Missa de 06/12 montada e aprovada na conferência (sem persistir nem publicar).")
    else:
        print("Missa de 06/12 NÃO convergiu dentro do limite; ficaria retida para revisão humana.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
