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
from datetime import date as _date
from pathlib import Path
from types import SimpleNamespace

import pytest

TEST_BACKEND = Path(__file__).resolve().parents[1]  # .../DiaDeMissa/backend
if str(TEST_BACKEND) not in sys.path:
    sys.path.insert(0, str(TEST_BACKEND))

from app.pipeline.fase2_montagem import montar_fase2  # noqa: E402
from app.services.auditor_missa import auditar_missa, SEV_CRITICA  # noqa: E402

PDF_13_12 = (
    TEST_BACKEND / "tests" / "fixtures" / "folhetos" / "13-12-2026-celular.pdf"
)
# Um marcador "N." é um número seguido de ponto (ex.: "1.", "2."), exatamente o
# que _separar_preces usa para partir cada intenção num próprio turno.
MARCADOR_NUMERADO = re.compile(r"\d+\.")


def _turnos_preces(missa) -> list:
    """Devolve os turnos da Oração dos Fiéis (bloco tipo dialogo).

    Na estrutura do gabarito 29/11, secao é o nome do divisor litúrgico
    (ex.: "Liturgia da Palavra"), não mais um id simplificado como "preces".
    Por isso o bloco é localizado por tipo + título.
    """
    for bloco in missa.blocos:
        if getattr(bloco, "tipo", None) == "dialogo" and getattr(
            bloco, "titulo", None
        ) == "Oração dos Fiéis":
            return list(bloco.turnos)
    raise AssertionError(
        'bloco "Oração dos Fiéis" (tipo dialogo) não encontrado na montagem'
    )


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


def _missa_em_memoria(missa_pydantic, data: str) -> SimpleNamespace:
    """Reconstroi um objeto Missa em memoria (sem banco) a partir da montagem
    pydantic, espelhando _criticas_do_auditor em fase2_montagem.py:185-212.
    Cada bloco expoe conteudo_estruturado (dict do model_dump) para que o
    auditor nao precise de conteudo_estruturado persistido no banco.
    """
    blocos = []
    for b in missa_pydantic.blocos:
        d = b.model_dump()
        blocos.append(
            SimpleNamespace(
                ordem=b.ordem,
                titulo=b.titulo,
                tipo=d.get("tipo"),
                referencia=d.get("referencia"),
                conteudo=None,
                conteudo_formatado=None,
                conteudo_estruturado=d,
                visivel=True,
            )
        )
    return SimpleNamespace(
        id=None,
        data=_date.fromisoformat(data),
        blocos=blocos,
        celebracao=missa_pydantic.titulo_celebracao,
        categoria=missa_pydantic.categoria,
        descricao=missa_pydantic.descricao,
        observacoes=missa_pydantic.observacoes,
        ano_liturgico=missa_pydantic.ano_liturgico,
        status_processamento="concluido",
        revisao_json=None,
        fonte_pdf_url=None,
        pdf_hash=None,
        creditos_cantos={},
        palavra_do_dia=None,
    )


def test_auditor_sem_ancoragem_zero_critica_13_12():
    """FASE 2 do PDF 13/12, auditada SEM ancoragem, deve ter 0 CRÍTICA.

    texto_fonte="" (falsy, nao None) faz auditar_missa pular o cross-check de
    âncoras/cobertura contra o folheto-fonte (_carregar_texto_fonte), rodando
    apenas as checagens internas aos blocos (preces nao separadas, artefatos,
    tamanho minimo, etc.).
    """
    pdf_bytes = PDF_13_12.read_bytes()
    assert PDF_13_12.exists(), f"fixture não encontrado: {PDF_13_12}"

    resultado = montar_fase2(pdf_bytes, "2026-12-13")
    assert resultado["concluido"] is True
    assert resultado["divergencias"] == 0

    missa_mem = _missa_em_memoria(resultado["missa_pydantic"], "2026-12-13")

    rel = auditar_missa(missa_mem, texto_fonte="")

    criticas = [a for a in rel.achados if a.severidade == SEV_CRITICA]
    assert len(criticas) == 0, (
        f"CRÍTICAs encontradas sem ancoragem: "
        f"{[(a.regra, a.detalhe) for a in criticas]}"
    )
