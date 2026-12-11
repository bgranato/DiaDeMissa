"""TAREFA 57 - passo 1: montar_fase2 do folheto de Sao Paulo (06/12/2026).

Confirma que 06/12 sai concluido com:
- concluido True (0 divergencias)
- titulo_celebracao == "2º Domingo do Advento"
- ano_liturgico == "B"
- Segunda Leitura com referencia "2Pd 3,8-14"
- Salmo com refrao nao vazio

Nao chama LLM. Nao altera verificador_lexical.py nem auditor_missa.py.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.pipeline.fase2_montagem import montar_fase2  # noqa: E402

PDF_06_12_ARQISP = (
    Path(__file__).resolve().parents[1]
    / "tests" / "fixtures" / "folhetos" / "06-12-2026-arquisp.pdf"
)


def test_montar_fase2_06_12_arquisp_concluido_com_campos_corretos():
    """PDF de Sao Paulo (ArqISP) de 06/12/2026: montagem por codigo (FASE 2)
    sem LLM, concluido e com os campos litúrgicos corretos."""
    assert PDF_06_12_ARQISP.exists(), f"fixture não encontrado: {PDF_06_12_ARQISP}"
    pdf_bytes = PDF_06_12_ARQISP.read_bytes()

    resultado = montar_fase2(pdf_bytes, "2026-12-06")

    assert resultado["concluido"] is True
    assert resultado["divergencias"] == 0

    missa = resultado["missa_pydantic"]
    assert missa.titulo_celebracao == "2º Domingo do Advento", missa.titulo_celebracao
    assert missa.ano_liturgico == "B", missa.ano_liturgico

    # Segunda Leitura com referencia "2Pd 3,8-14"
    segundas = [
        b for b in missa.blocos if getattr(b, "categoria", None) == "segunda_leitura"
    ]
    assert segundas, "esperava um bloco de Segunda Leitura na montagem"
    assert segundas[0].referencia == "2Pd 3,8-14", segundas[0].referencia

    # Salmo com refrao nao vazio
    salmos = [b for b in missa.blocos if getattr(b, "tipo", None) == "salmo"]
    assert salmos, "esperava um bloco de Salmo na montagem"
    assert salmos[0].refrao, "refrao do Salmo nao pode estar vazio"
