"""TAREFA 58 - passo 2: estrutura da montagem por código (FASE 2) para 13/12/2026.

Critérios a serem atendidos, todos juntos, para o PDF de 13/12/2026:
a) há 4 blocos tipo == "secao" com os títulos do gabarito
   ("Ritos Iniciais", "Liturgia da Palavra", "Liturgia Eucarística", "Ritos Finais");
b) Primeira Leitura tem versiculos não vazio e conclusao == "Palavra do Senhor.";
c) existe bloco "Antífona da Entrada" com secao == "Ritos Iniciais";
d) existe "Leituras da Semana" com secao == "apendice";
e) montar_fase2(...)["concluido"] is True.

Usa backend/app/pipeline/fase2_montagem.py (montar_fase2) com os bytes do PDF de 13/12.
Não chama LLM. Não altera verificador_lexical.py nem auditor_missa.py.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.pipeline.fase2_montagem import montar_fase2  # noqa: E402

PDF_13_12 = (
    Path(__file__).resolve().parents[1]
    / "tests" / "fixtures" / "folhetos" / "13-12-2026-celular.pdf"
)

TITULOS_SECAO_GABARITO = [
    "Ritos Iniciais",
    "Liturgia da Palavra",
    "Liturgia Eucarística",
    "Ritos Finais",
]


def _montagem_13_12():
    assert PDF_13_12.exists(), f"fixture não encontrado: {PDF_13_12}"
    return montar_fase2(PDF_13_12.read_bytes(), "2026-12-13")


def test_tarefa58_estrutura_13_12():
    """Montagem por código do PDF de 13/12/2026 atende a todos os 5 critérios."""
    resultado = _montagem_13_12()

    # (e) concluiu com zero divergências
    assert resultado["concluido"] is True

    missa = resultado["missa_pydantic"]
    blocos = missa.blocos

    # (a) 4 blocos secao com os títulos do gabarito
    secoes = [b for b in blocos if getattr(b, "tipo", None) == "secao"]
    titulos_sec = [b.titulo for b in secoes]
    assert len(secoes) == 4, (
        f"esperavam-se 4 secoes, encontradas {len(secoes)}: {titulos_sec}"
    )
    for esperado in TITULOS_SECAO_GABARITO:
        assert esperado in titulos_sec, (
            f"falta a secao '{esperado}' em {titulos_sec}"
        )

    # (b) Primeira Leitura: versiculos não vazio e conclusao == "Palavra do Senhor."
    primeiras = [b for b in blocos if getattr(b, "categoria", None) == "primeira_leitura"]
    assert primeiras, "esperava um bloco de Primeira Leitura na montagem"
    primeira = primeiras[0]
    assert primeira.versiculos, "versiculos da Primeira Leitura nao pode estar vazio"
    assert primeira.conclusao == "Palavra do Senhor.", primeira.conclusao

    # (c) bloco "Antífona da Entrada" com secao == "Ritos Iniciais"
    ant_entrada = [
        b for b in blocos
        if getattr(b, "tipo", None) == "antifona"
        and getattr(b, "titulo", None) == "Antífona da Entrada"
    ]
    assert ant_entrada, "esperava o bloco 'Antífona da Entrada'"
    assert ant_entrada[0].secao == "Ritos Iniciais", ant_entrada[0].secao

    # (d) "Leituras da Semana" com secao == "apendice"
    leituras_semana = [b for b in blocos if getattr(b, "titulo", None) == "Leituras da Semana"]
    assert leituras_semana, "esperava o bloco 'Leituras da Semana'"
    assert leituras_semana[0].secao == "apendice", leituras_semana[0].secao
