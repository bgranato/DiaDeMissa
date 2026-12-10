"""TAREFA 54 - passo 1, item 3: prova de que cada prece numerada da Oração dos
Fiéis fica num turno separado (falante "L") no PDF 13/12/2026.

Nenhum turno da seção "preces" pode conter 2 ou mais marcadores "N." (ex.: "1.",
"2."), pois isso significaria intenções amassadas num mesmo turno — o que o
auditor marca como CRÍTICA preces_amassadas_em_um_turno e deixaria a missa
pendente_revisao.

Também confirma montar_fase2(...)["concluido"] is True.

Não chama LLM. Não altera verificador_lexical.py nem auditor_missa.py.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

TEST_BACKEND = Path(__file__).resolve().parents[1]  # .../DiaDeMissa/backend
if str(TEST_BACKEND) not in sys.path:
    sys.path.insert(0, str(TEST_BACKEND))

from app.pipeline.fase2_montagem import montar_fase2  # noqa: E402

PDF_13_12 = (
    TEST_BACKEND / "tests" / "fixtures" / "folhetos" / "13-12-2026-celular.pdf"
)
# Um marcador "N." é um número seguido de ponto (ex.: "1.", "2."), exatamente o
# que _separar_preces usa para partir cada intenção num próprio turno.
MARCADOR_NUMERADO = re.compile(r"\d+\.")


def _turnos_preces(missa) -> list:
    """Devolve os turnos da seção 'preces' (Oração dos Fiéis), tipo dialogo."""
    for bloco in missa.blocos:
        if getattr(bloco, "tipo", None) == "dialogo" and getattr(
            bloco, "secao", None
        ) == "preces":
            return list(bloco.turnos)
    raise AssertionError("seção 'preces' (tipo dialogo) não encontrada na montagem")


def test_preces_numeradas_em_turnos_separados_13_12():
    pdf_bytes = PDF_13_12.read_bytes()
    assert PDF_13_12.exists(), f"fixture não encontrado: {PDF_13_12}"

    resultado = montar_fase2(pdf_bytes, "2026-12-13")

    # Critério 1: a montagem concluiu sem divergências.
    assert resultado["concluido"] is True
    assert resultado["divergencias"] == 0

    # Critério 2: nenhum turno da Oração dos Fiéis tem 2 ou mais "N.".
    turnos = _turnos_preces(resultado["missa_pydantic"])
    assert turnos, "esperava turnos na seção preces"

    com_multiplas_numeracoes = []
    for turno in turnos:
        n_marcadores = len(MARCADOR_NUMERADO.findall(turno.texto or ""))
        if n_marcadores >= 2:
            com_multiplas_numeracoes.append(
                (turno.falante, n_marcadores, turno.texto)
            )
    assert not com_multiplas_numeracoes, (
        "turnos com 2+ 'N.' (preces amassadas num mesmo turno): "
        f"{com_multiplas_numeracoes}"
    )
