"""Cada etapa da montagem é conferida com o PDF e corrigida na mesma rodada
(regra do produto, 21/12): 1. raspar; 2. hierarquizar; 3. ortografia e
espaços; 4. montar; 5. publicar. Vale para TODOS os folhetos do arquivo."""
import json
import re
from pathlib import Path

import pytest

from app.pipeline.conferencia_pdf import (
    comparar_publicada, corrigir_pelo_pdf, palavras_do_pdf,
)
from app.pipeline.fase2_montagem import montar_fase2

PASTA = Path(__file__).parent / "fixtures" / "folhetos-arquivo"
PDFS = sorted(PASTA.glob("20*.pdf"))


@pytest.fixture(scope="module", params=PDFS, ids=lambda p: p.stem[:10])
def montada(request):
    pdf = request.param.read_bytes()
    return montar_fase2(pdf, request.param.stem[:10])


def _etapas(r):
    return {e["etapa"]: e for e in r["revisao_json"]["conferencia"]["etapas_pdf"]}


def test_raspar_hierarquizar_ortografia_conferem_com_o_pdf(montada):
    et = _etapas(montada)
    for nome in ("raspar", "hierarquizar", "ortografia"):
        assert et[nome]["ok"], (nome, et[nome]["final"])


def test_montagem_nao_inventa_palavra_e_nao_perde_conteudo(montada):
    final = _etapas(montada)["montar"]["final"]
    assert final["inventadas"] == 0, final["inventadas_amostra"]
    # Toda linha do folheto chega à missa: o que faltava foi recolocado no
    # lugar pela correção da própria etapa (reinserir_faltantes).
    assert final["perda"] == 0, final["perdidas_amostra"]


def test_nenhuma_palavra_partida_pela_fonte_chega_ao_leitor(montada):
    s = json.dumps(montada["missa_pydantic"].model_dump(), ensure_ascii=False)
    assert not re.findall(r"\w*[çÇ][ãõ] (?:o|os|es)\b", s)


def test_publicada_igual_a_montada_e_adulteracao_e_apontada(montada):
    m = montada["missa_pydantic"]
    blocos = [b.model_dump() for b in m.blocos]
    ok = comparar_publicada({"blocos": blocos}, m, montada["palavras_pdf"])
    assert ok["ok"], ok
    blocos[0] = {**blocos[0], "titulo": blocos[0].get("titulo"),
                 "texto": "palavra estranha xyzw"}
    ruim = comparar_publicada({"blocos": blocos}, m, montada["palavras_pdf"])
    assert not ruim["ok"]


def test_ortografia_pelo_pdf_regras_globais():
    ref = ["oração", "coração", "senhor", "jesus", "evangelho", "leituras"]
    txt, cor = corrigir_pelo_pdf("a oraçã o do coraçõ es. SenhorJesus !", ref)
    assert "oração" in txt and "corações" in txt
    assert "Senhor Jesus" in txt and "Jesus!" in txt
    # palavra correta não é partida só porque o PDF tem pedaços dela
    txt2, _ = corrigir_pelo_pdf("exemplo", ["exem", "plo"])
    assert txt2 == "exemplo"


def test_palavras_do_pdf_unem_hifen_de_fim_de_linha():
    pdf = PDFS[0].read_bytes()
    assert len(palavras_do_pdf(pdf)) > 1000


def test_natal_24_12_aclamacao_cruz_e_canto_sem_quebra_de_coluna():
    pdf = (PASTA / "2026-12-24.pdf").read_bytes()
    m = montar_fase2(pdf, "2026-12-24")["missa_pydantic"].model_dump()
    s = json.dumps(m, ensure_ascii=False)
    ac = next(b for b in m["blocos"] if b["tipo"] == "aclamacao")
    assert ac["refrao"] == ["Aleluia, Aleluia, Aleluia."]
    assert ac["versiculo"].startswith("Eu vos trago a boa nova")
    assert "REFR" not in ac["versiculo"] and "(" not in ac["versiculo"]
    assert "abençoeis ✠ estes dons" in s and " = " not in s
    assert "homem. Também" in s
    entrada = next(b for b in m["blocos"] if b["titulo"] == "Canto de Entrada")
    assert any("vinde com eles a Belém!" in l for e in entrada["estrofes"] for l in e)


def test_nenhuma_estrofe_ou_aclamacao_com_rotulo_grudado(montada):
    for b in montada["missa_pydantic"].model_dump()["blocos"]:
        assert not re.search(r"REFR[ÃA]O\s*:", json.dumps(b.get("estrofes") or [],
                                                         ensure_ascii=False)), b["titulo"]
        if b["tipo"] == "aclamacao":
            assert "REFR" not in (b.get("versiculo") or "")
