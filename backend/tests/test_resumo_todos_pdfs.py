"""Resumo (descricao + palavra_do_dia) para todos os PDFs de folheto.

Para cada PDF real em backend/tests/fixtures/folhetos/ e tmp-pdfs-falha/,
roda montar_fase2(pdf_bytes, data) e exige:
- descricao nao vazia
- palavra_do_dia com texto nao vazio

A data eh extraida do nome do arquivo (AAAA-MM-DD ou DD-MM-YYYY).
Arquivos que nao sejam PDF de verdade (cabecalho %PDF) sao pulados.

Nao chama LLM. Nao altera codigo de producao.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.pipeline.fase2_montagem import montar_fase2  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]  # .../DiaDeMissa/backend
FIXTURES = BACKEND / "tests" / "fixtures" / "folhetos"
TMP_FALHA = Path(__file__).resolve().parents[2] / "tmp-pdfs-falha"  # .../DiaDeMissa/tmp-pdfs-falha

PDF_MAGIC = b"%PDF"

_DATA_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})|(\d{2})-(\d{2})-(\d{4})")


def _eh_pdf_real(caminho: Path) -> bool:
    try:
        with caminho.open("rb") as f:
            return f.read(len(PDF_MAGIC)) == PDF_MAGIC
    except OSError:
        return False


def _data_do_nome(nome: str) -> str | None:
    m = _DATA_RE.search(nome)
    if not m:
        return None
    if m.group(1):
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"  # AAAA-MM-DD
    # DD-MM-YYYY
    return f"{m.group(6)}-{m.group(5)}-{m.group(4)}"


def _lista_pdfs_reais():
    pdfs = []
    for pasta in (FIXTURES, TMP_FALHA):
        if not pasta.is_dir():
            continue
        for caminho in sorted(pasta.glob("*.pdf")):
            if _eh_pdf_real(caminho):
                data = _data_do_nome(caminho.name)
                pdfs.append((caminho.name, caminho, data))
    return pdfs


def test_resumo_todos_pdfs():
    """Cada PDF real deve montar com descricao e palavra_do_dia.texto nao vazios."""
    pdfs = _lista_pdfs_reais()
    assert pdfs, "nenhum PDF real encontrado para testar"

    falhas = []
    for nome, caminho, data in pdfs:
        assert data is not None, f"{nome}: nao foi possivel extrair a data do nome do arquivo"
        pdf_bytes = caminho.read_bytes()
        try:
            resultado = montar_fase2(pdf_bytes, data)
        except Exception as exc:  # noqa: BLE001
            falhas.append(f"{nome}: excecao ao montar_fase2 ({type(exc).__name__}: {exc})")
            continue
        missa = resultado["missa_pydantic"]
        if not missa.descricao:
            falhas.append(f"{nome}: descricao vazia")
        palavra = getattr(missa, "palavra_do_dia", None)
        if palavra is None or not getattr(palavra, "texto", None):
            falhas.append(f"{nome}: palavra_do_dia vazia")

    if falhas:
        pytest.fail("PDFs com falha no resumo:\n- " + "\n- ".join(falhas))
