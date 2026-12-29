"""Conferência palavra por palavra das 40 missas no ar (29/12/2026) e regra do
produto do Bruno: "o app deve se ater ao conteúdo litúrgico; avisos e
propagandas da arquidiocese não entram".

PONTUAL: cada defeito real achado pela conferência, na data real, com o PDF
real. ESTRUTURAL: as varreduras globais no fim rodam em TODOS os folhetos do
arquivo; qualquer folheto novo que repita um desses defeitos quebra o teste."""
from __future__ import annotations

import json
import re
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from app.pipeline.fase2_montagem import montar_fase2
from app.pipeline import secao

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import conferir_palavras as cp  # noqa: E402

PASTA = Path(__file__).parent / "fixtures" / "folhetos-arquivo"
DATAS = sorted(p.stem for p in PASTA.glob("20*.pdf"))


@lru_cache(maxsize=None)
def _m(data: str) -> dict:
    return montar_fase2((PASTA / f"{data}.pdf").read_bytes(), data)["missa_pydantic"].model_dump()


def _bloco(data, titulo):
    return next(b for b in _m(data)["blocos"] if b["titulo"].startswith(titulo))


def _vers(data, trecho):
    for b in _m(data)["blocos"]:
        for v in b.get("versiculos") or []:
            if trecho in v["texto"]:
                return v
    raise AssertionError(trecho)


# ---------- pontual: texto bíblico ----------
@pytest.mark.parametrize("data, num, inicio", [
    ("2026-12-08", 27, "a uma virgem"), ("2026-12-20", 27, "a uma virgem"),
    ("2026-05-24", 10, "da Frígia"), ("2026-08-09", 3, "a ponto"),
    ("2026-12-06", 5, "a glória do Senhor"), ("2026-12-08", 12, "a sermos"),
    ("2026-07-19", 41, "o Filho do Homem"), ("2026-06-14", 1, "Jesus chamou os doze"),
])
def test_palavra_biblica_nao_e_engolida_pelo_numero(data, num, inicio):
    achou = [v for b in _m(data)["blocos"] for v in b.get("versiculos") or []
             if v["texto"].startswith(inicio)]
    assert any(v["numero"] == num for v in achou), [(v["numero"], v["texto"][:30]) for v in achou]


def test_rodape_de_pagina_nao_entra_na_leitura():
    v = _vers("2026-12-06", "a glória do Senhor")
    assert "LT." not in v["texto"] and "DOMINGO DO ADVENTO" not in v["texto"]


# ---------- pontual: avisos fora, liturgia inteira ----------
@pytest.mark.parametrize("data", ["2026-06-07", "2026-07-26", "2026-08-02", "2026-10-25", "2026-11-22"])
def test_aviso_nao_entra_no_canto_final(data):
    s = json.dumps(_bloco(data, "Canto Final"), ensure_ascii=False)
    assert "Clube Vocacional" not in s and "Rapazes" not in s


@pytest.mark.parametrize("data", ["2026-11-29", "2026-12-13", "2026-12-20", "2026-12-24", "2026-12-27"])
def test_antifona_mariana_so_tem_a_antifona(data):
    t = _bloco(data, "Antífona Mariana")["texto"]
    assert t.rstrip().endswith("com seu Ave!"), t[-80:]


def test_mensagem_e_cartaz_nao_entram():
    s = json.dumps(_m("2026-12-24"), ensure_ascii=False)
    assert "Caríssimos irmãos e irmãs em Cristo" not in s
    for d in ("2026-07-26", "2026-11-08", "2026-12-13"):
        assert not [b for b in _m(d)["blocos"] if b["titulo"] == "Avisos"]


def test_oracoes_do_fim_continuam():
    assert _bloco("2026-12-13", "Oração do dizimista")["texto"].rstrip().endswith("Amém.”")
    t = _bloco("2026-08-29", "Via-sacra")["texto"]
    assert t.rstrip().endswith("o Pai nos acolherá.") and "Música Sacra" not in t
    assert _bloco("2026-06-28", "Oração pelas vocações")["texto"].startswith("Jesus Cristo, Bom Pastor")


# ---------- pontual: resumo, títulos, subtítulos, créditos ----------
@pytest.mark.parametrize("data, inicio", [
    ("2026-05-31", "Irmãos e irmãs, reunimo-nos neste Domingo"),
    ("2026-06-28", "Hoje celebramos a solenidade desses dois grandes"),
    ("2026-10-12", "Celebramos com alegria Nossa Senhora da Conceição"),
    ("2026-11-22", "Neste último domingo do Ano Litúrgico"),
])
def test_resumo_comeca_no_comeco_da_frase(data, inicio):
    assert _m(data)["descricao"].startswith(inicio)


@pytest.mark.parametrize("data, titulo, campo, esperado", [
    ("2026-12-24", "Oração Eucarística", "subtitulo", "Prefácio do Natal do Senhor, I Cristo Luz"),
    ("2026-11-15", "Oração Eucarística", "subtitulo", "Jesus que passa fazendo o bem"),
    ("2026-11-29", "Oração Eucarística", "subtitulo", "As duas vindas de Cristo"),
    ("2026-05-31", "Bênção e Aspersão", "subtitulo", "(MR, p. 1224)"),
])
def test_subtitulo_inteiro_e_sem_repetir_o_titulo(data, titulo, campo, esperado):
    assert _bloco(data, titulo)[campo] == esperado


def test_titulo_e_texto_sem_eco_nem_referencia():
    assert _bloco("2026-05-31", "Oração ao nosso").get("texto", "").startswith("T. Ó São Paulo")
    assert _bloco("2026-05-24", "Salmo")["titulo"] == "Salmo Responsorial"
    assert _bloco("2026-05-31", "Oração eucarística")["titulo"].endswith("III")


def test_rubrica_cp_ou_cc_nao_vira_fala():
    for d in ("2026-05-31", "2026-12-06"):
        for t in _bloco(d, "Oração eucarística")["turnos"]:
            assert t["texto"] != "ou" and not t["texto"].endswith(" CP ou")


def test_artigo_colado_na_resposta_sai():
    turnos = _bloco("2026-12-06", "Oração após a comunhão")["turnos"]
    assert turnos[-1]["texto"] == "Amém."


@pytest.mark.parametrize("data, final, canto", [
    ("2026-11-22", "Fr. Luiz Turra.", "Luiz Turra"),
    ("2026-09-13", "Orani João Cardeal Tempesta, O.Cist. e Maestro Marcos Paulo Mendes.", "Cist."),
])
def test_credito_quebrado_volta_para_os_creditos(data, final, canto):
    m = _m(data)
    assert m["creditos_cantos"]["final"] == final
    assert canto not in json.dumps(m["blocos"], ensure_ascii=False)


def test_nome_composto_mantem_hifen():
    assert "Dung-Lac" in json.dumps(_m("2026-11-22"), ensure_ascii=False)


# ---------- estrutural: todos os folhetos ----------
@pytest.mark.parametrize("data", DATAS)
def test_leituras_iguais_ao_pdf_em_todos_os_folhetos(data):
    texto = cp.texto_do_pdf(PASTA / f"{data}.pdf")
    assert cp.diferencas_nas_leituras(_m(data), texto) == []


@pytest.mark.parametrize("data", DATAS)
def test_nenhuma_linha_de_cartaz_dentro_da_missa(data):
    m = _m(data)  # define as linhas de cartaz deste folheto
    montar_fase2((PASTA / f"{data}.pdf").read_bytes(), data)

    def linhas(o):
        if isinstance(o, str):
            yield from re.split(r"\n| / ", o)
        elif isinstance(o, list):
            for x in o:
                yield from linhas(x)
        elif isinstance(o, dict):
            for k, v in o.items():
                if k not in ("tipo", "secao", "categoria"):
                    yield from linhas(v)
    ruins = [(b["titulo"], l) for b in m["blocos"] if b.get("tipo") != "secao"
             for l in linhas(b) if secao.eh_cartaz(l)]
    assert ruins == []


def test_oracao_fica_aviso_com_titulo_de_devocao_sai():
    assert _bloco("2026-08-09", "Rezemos pelos pais")["texto"].rstrip().endswith("Amém.")
    assert _bloco("2026-11-02", "Rezemos pelos mortos")
    for d in ("2026-11-29", "2026-12-08"):
        assert not [b for b in _m(d)["blocos"] if b["titulo"].startswith("Novena do natal")]
    t = _bloco("2026-11-08", "Oração do dizimista")["texto"]
    assert t.rstrip().endswith("Amém.”") and "FESTA DA UNIDADE" not in t


@pytest.mark.parametrize("data", DATAS)
def test_texto_em_maiusculas_sem_hifen_de_fim_de_linha(data):
    # revisão 29/12: "ISTO É O MEU COR-PO" (consagração) em 39 missas
    s = json.dumps(_m(data), ensure_ascii=False)
    ruins = set(re.findall(r"\b[A-ZÀ-Ú]{2,}-[A-ZÀ-Ú]{2,}\b", s)) - {"VIA-SACRA", "BEM-AVENTURADA", "BEM-AVENTURADO"}
    assert not ruins, ruins


@pytest.mark.parametrize("data, sub", [
    ("2026-11-02", "Prefácio dos Defuntos I: A Esperança da Ressurreição em Cristo"),
    ("2026-12-08", "Prefácio da Imaculada Conceição: Do mistério de Maria e da Igreja"),
    ("2026-12-13", "Prefácio do Advento I: As duas vindas de Cristo"),
    ("2026-12-27", "Prefácio do Natal do Senhor III: Intercâmbio no mistério da Encarnação do Verbo"),
])
def test_subtitulo_do_prefacio_fica_inteiro(data, sub):
    assert _bloco(data, "Oração Eucarística")["subtitulo"] == sub


def test_oracao_no_quadro_de_aviso_fica():
    t = _bloco("2026-08-23", "Oração pelas vocações")["texto"]
    assert t.startswith("Jesus Cristo, Bom Pastor") and "Participe" not in t
