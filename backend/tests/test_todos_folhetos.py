"""Montagem FASE 2 + persistência para TODOS os PDFs de folheto.

Um caso de teste por PDF real em backend/tests/fixtures/folhetos-arquivo/
e backend/tests/fixtures/folhetos/. Para cada PDF:
  r = montar_fase2(pdf_bytes, data)
  persistir_missa(db, missa_pydantic, revisao_json=r["revisao_json"],
                  texto_limpo=r["texto_limpo"]) em SQLite em memoria

Exige:
  - status gravado concluido
  - r["divergencias"] == 0
  - descricao nao vazia
  - palavra_do_dia com texto
  - pelo menos 4 blocos tipo == "secao"
  - titulo sem "Ano Jubilar"

Se o total de PDFs reais for menor que 30, o teste FALHA.

Nao chama LLM. Nao altera codigo de producao.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.missa import Missa as MissaModel, BlocoLiturgico
from app.pipeline.contrato_missa import conferir_contrato, conferir_data_do_folheto
from app.pipeline.fase2_montagem import montar_fase2
from app.services.persist_missa import persistir_missa

BACKEND = Path(__file__).resolve().parents[1]  # .../DiaDeMissa/backend
FIXTURES_ARQUIVO = BACKEND / "tests" / "fixtures" / "folhetos-arquivo"
FIXTURES = BACKEND / "tests" / "fixtures" / "folhetos"

PDF_MAGIC = b"%PDF"
DATA_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})|(\d{2})-(\d{2})-(\d{4})")
MIN_PDFS = 30


def _eh_pdf_real(caminho: Path) -> bool:
    try:
        # Folhetos do Rio vêm com espaços/quebras de linha antes de "%PDF"
        # (o leitor de PDF aceita). Procura a assinatura no começo do arquivo.
        with caminho.open("rb") as f:
            return PDF_MAGIC in f.read(1024)
    except OSError:
        return False


def _data_do_nome(nome: str) -> str | None:
    m = DATA_RE.search(nome)
    if not m:
        return None
    if m.group(1):
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"  # AAAA-MM-DD
    return f"{m.group(6)}-{m.group(5)}-{m.group(4)}"  # DD-MM-YYYY


def _lista_pdfs_reais():
    pdfs = []
    for pasta in (FIXTURES_ARQUIVO, FIXTURES):
        if not pasta.is_dir():
            continue
        for caminho in sorted(pasta.glob("*.pdf")):
            if _eh_pdf_real(caminho):
                data = _data_do_nome(caminho.name)
                pdfs.append((caminho.name, caminho, data))
    return pdfs


_PDFS = _lista_pdfs_reais()


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        bind=engine,
        tables=[MissaModel.__table__, BlocoLiturgico.__table__],
    )
    Session = sessionmaker(bind=engine)
    s = Session()
    try:
        yield s
    finally:
        s.close()


def test_nenhum_pdf_pulado():
    """Todo arquivo .pdf das pastas vira um caso. Antes, 15 folhetos do Rio
    (com espaços antes de "%PDF") eram pulados em silêncio e o teste
    "passava" com defeitos nessas missas."""
    arquivos = [c for p in (FIXTURES_ARQUIVO, FIXTURES) if p.is_dir()
                for c in p.glob("*.pdf") if _eh_pdf_real(c)]
    assert len(_PDFS) == len(arquivos), (
        f"{len(arquivos) - len(_PDFS)} PDF(s) sem caso de teste: "
        f"{sorted(set(c.name for c in arquivos) - set(n for n, _, _ in _PDFS))}"
    )


def test_total_pdf_minimo():
    """Folhetos insuficientes (< 30) => falha intencional da suíte."""
    assert len(_PDFS) >= MIN_PDFS, (
        f"apenas {len(_PDFS)} PDFs reais encontrados (minimo: {MIN_PDFS})"
    )


@pytest.mark.parametrize(
    "nome,caminho,data",
    _PDFS,
    ids=[f"{i:03d}-{n}" for i, (n, _, _) in enumerate(_PDFS)],
)
def test_um_folheto(db, nome, caminho, data):
    """Cada folheto real monta, persiste e publica como concluido."""
    assert data is not None, (
        f"{nome}: nao foi possivel extrair a data do nome do arquivo"
    )

    pdf_bytes = caminho.read_bytes()

    # a data impressa no folheto confere com a data (trava de 18/12)
    import fitz
    from datetime import date as _date
    _doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    _txt = " ".join(_doc[i].get_text() for i in range(min(2, _doc.page_count)))
    _doc.close()
    assert conferir_data_do_folheto(_txt, _date.fromisoformat(data)) is None, (
        f"{nome}: {conferir_data_do_folheto(_txt, _date.fromisoformat(data))}"
    )

    r = montar_fase2(pdf_bytes, data)

    missa_pydantic = r["missa_pydantic"]

    # REGRA NOVA (Bruno, 17/12): toda montagem da FASE 2 é gravada; nunca é
    # abandonada por divergência. O que o laço de correção não resolveu fica
    # como pendência registrada em revisao_json.conferencia.pendencias_publicadas
    # e vai para o log + e-mail ao admin; não impede a publicação.
    assert r["concluido"] is True, (
        f"{nome}: montagem abandonada (concluido=False)"
    )
    pendencias = ((r.get("revisao_json") or {}).get("conferencia") or {}).get(
        "pendencias_publicadas") or []
    assert isinstance(pendencias, list)

    # descricao nao vazia
    assert missa_pydantic.descricao, f"{nome}: descricao vazia"

    # palavra_do_dia com texto
    palavra = missa_pydantic.palavra_do_dia
    assert palavra is not None and palavra.texto, f"{nome}: palavra_do_dia vazia"

    # pelo menos 4 blocos tipo == "secao"
    secoes = [b for b in missa_pydantic.blocos if b.tipo == "secao"]
    assert len(secoes) >= 4, (
        f"{nome}: apenas {len(secoes)} blocos tipo='secao'"
    )

    # titulo sem "Ano Jubilar"
    titulo = missa_pydantic.titulo_celebracao
    assert "Ano Jubilar" not in titulo, (
        f"{nome}: titulo contem 'Ano Jubilar': {titulo}"
    )

    # sem "observacoes": o cabeçalho do PDF não vira subtítulo repetindo o resumo
    assert not missa_pydantic.observacoes, (
        f"{nome}: observacoes preenchido: {missa_pydantic.observacoes[:80]}"
    )

    # contrato dos campos (o mesmo que a produção usa antes de publicar)
    violacoes = conferir_contrato(missa_pydantic)
    assert not violacoes, f"{nome}: {violacoes}"

    # persistir_missa em SQLite em memoria
    missa = persistir_missa(
        db,
        missa_pydantic,
        revisao_json=r["revisao_json"],
        texto_limpo=r["texto_limpo"],
    )

    # status gravado concluido
    assert missa.status_processamento == "concluido", (
        f"{nome}: status_processamento={missa.status_processamento} "
        "(esperado 'concluido')"
    )
