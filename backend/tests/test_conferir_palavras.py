"""Conferência palavra por palavra (28/12/2026): o comparador independente
pega palavra inventada (o erro real "ao profeta Elias" / "apara proclamar")
e trecho perdido (resumo de 31/05 sem "Irmãos e irmãs, reunimo-nos neste
Domingo, dia do"), e não acusa diferença que o leitor não vê."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import conferir_palavras as cp  # noqa: E402

PDF = ("9aNaqueles dias, ao chegar a Horeb, 9bo profeta Elias entrou numa gruta. "
       "12Passado o terremoto, veio um fogo. Implorando a sua salvaçã o. "
       "Louvar-\nvos sempre. Obrigado, Senhor (2x).")


def _r(site_txt):
    return cp.comparar(cp.palavras(site_txt), cp.palavras(PDF))


def test_texto_igual_nao_acusa_nada():
    r = _r("Naqueles dias, ao chegar a Horeb, o profeta Elias entrou numa gruta. "
           "Passado o terremoto, veio um fogo. Implorando a sua salvação. "
           "Louvar-vos sempre. Obrigado, Senhor (2x).")
    assert r["inventadas"] == [] and r["ausentes"] == []


def test_palavra_inventada_e_acusada():
    r = _r("Naqueles dias, ao chegar a Horeb, ao profeta Elias entrou numa gruta. "
           "Passado o terremoto, veio um fogo. Implorando a sua salvação. "
           "Louvar-vos sempre. Obrigado, Senhor (2x).")
    assert len(r["inventadas"]) == 1 and "ao" in r["inventadas"][0]["site"]


def test_trecho_perdido_e_acusado():
    r = _r("Naqueles dias, ao chegar a Horeb, o profeta Elias entrou numa gruta. "
           "Implorando a sua salvação. Louvar-vos sempre. Obrigado, Senhor (2x).")
    assert r["ausentes"] and "terremoto" in r["ausentes"][0]["pdf"]


def test_resumo_entra_na_conferencia():
    m = {"titulo_celebracao": "X", "descricao": "Senhor, para professarmos", "blocos": []}
    assert "professarmos" in cp.palavras_do_site(m)


import pytest  # noqa: E402


@pytest.mark.parametrize("pdf, certo, errado", [
    ("Naqueles dias, 9ao profeta Elias entrou numa gruta.", "o profeta Elias entrou numa gruta.", "ao profeta Elias entrou numa gruta."),
    ("me enviou 2apara proclamar o tempo da graça.", "me enviou para proclamar o tempo da graça.", "me enviou apara proclamar o tempo da graça."),
    ("teus pecados 17ae, na justiça, será para tua edificação.", "teus pecados e, na justiça, será para tua edificação.", "teus pecados a e, na justiça, será para tua edificação."),
])
def test_formato_real_do_pdf_letra_colada(pdf, certo, errado):
    # formato REAL dos folhetos (revisão independente 28/12): número+letra+palavra colados
    ok = cp.comparar(cp.palavras(certo), cp.palavras(pdf))
    assert ok["inventadas"] == [] and ok["suspeitas"] == []
    ruim = cp.comparar(cp.palavras(errado), cp.palavras(pdf))
    assert ruim["suspeitas"] or ruim["inventadas"]


def test_perda_de_uma_palavra_aparece():
    pdf = "Senhor, eu não sou digno de que entreis em minha morada."
    r = cp.comparar(cp.palavras("Senhor, eu sou digno de que entreis em minha morada."), cp.palavras(pdf))
    assert r["curtas"] and "não" in r["curtas"][0]["pdf"]


def test_perda_de_palavra_comum_aparece():
    r = cp.comparar(cp.palavras("na casa Davi, seu servo"), cp.palavras("na casa de Davi, seu servo"))
    assert r["curtas"]
    r = cp.comparar(cp.palavras("Naqueles dias"), cp.palavras("9aNaqueles dias"))
    assert r["inventadas"] == [] and r["suspeitas"] == []
