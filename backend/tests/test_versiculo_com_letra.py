"""Erro real de 27/12/2026: o folheto imprime "17ae, na justiça" (versículo 17a
+ "e") e o site mostrava "ae, na justiça". Mesma causa em 09/08, 29/08 e 13/12.

PONTUAL: estas datas saem com o texto certo.
ESTRUTURAL: a letra do versículo só é separada quando a REFERÊNCIA do próprio
folheto confirma o versículo com letra ("Eclo 3,3-7.14-17a"); "16de modo" nunca
é tocado. Se a regra sumir, este teste falha."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.pipeline.fase2_montagem import montar_fase2

PASTA = Path(__file__).parent / "fixtures" / "folhetos-arquivo"

CASOS = [
    ("2026-12-27", "Primeira Leitura", "17a", "e, na justiça"),
    ("2026-12-13", None, "2a", "para proclamar"),
    ("2026-08-29", None, "4a", "e ele mesmo"),
]


def _missa(data: str):
    pdf = PASTA / f"{data}.pdf"
    if not pdf.exists():
        pytest.skip(f"fixture {pdf.name} ausente")
    return montar_fase2(pdf.read_bytes(), data)["missa_pydantic"].model_dump(mode="json")


@pytest.mark.parametrize("data,titulo,numero,comeco", CASOS)
def test_letra_do_versiculo_nao_gruda_no_texto(data, titulo, numero, comeco):
    m = _missa(data)
    achados = [v for b in m["blocos"] if b.get("tipo") == "leitura"
               and (titulo is None or b.get("titulo") == titulo)
               for v in b.get("versiculos") or [] if str(v["numero"]) == numero]
    assert achados, f"versículo {numero} não encontrado em {data}"
    assert achados[0]["texto"].startswith(comeco), achados[0]["texto"][:60]


def test_profeta_elias_sem_letra_grudada():
    m = _missa("2026-08-09")
    s = json.dumps(m, ensure_ascii=False)
    assert "o profeta Elias" in s and "ao profeta Elias" not in s


def test_nenhuma_missa_com_letra_de_versiculo_grudada():
    """Varre TODOS os folhetos: versículo que começa com a/b/c/d grudado numa
    palavra que existe sem a letra ("ae", "apara") é o defeito de volta."""
    ruins = []
    for pdf in sorted(PASTA.glob("20*.pdf")):
        m = montar_fase2(pdf.read_bytes(), pdf.name[:10])["missa_pydantic"].model_dump(mode="json")
        for b in m["blocos"]:
            for v in b.get("versiculos") or []:
                if re.match(r"^(ae|ao|apara|ase|be|bse|ce|de)[\s,;:.]", v["texto"]) and re.match(r"^\d+[a-d]$", str(v["numero"])) is None:
                    ruins.append((pdf.name[:10], v["numero"], v["texto"][:30]))
                if re.match(r"^(ae|apara)[\s,;:.]", v["texto"]):
                    ruins.append((pdf.name[:10], v["numero"], v["texto"][:30]))
    assert not ruins, ruins


def test_ordinal_antes_da_barra_nas_leituras_da_semana():
    m = _missa("2026-12-27")
    sem = next(b for b in m["blocos"] if b.get("titulo") == "Leituras da Semana")
    assert "1º/6ª-FEIRA" in sem["texto"] and "1o/" not in sem["texto"]
