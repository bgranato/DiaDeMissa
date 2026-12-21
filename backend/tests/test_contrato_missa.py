"""Cada regra do contrato dispara quando o campo sai errado (defeitos reais
que já chegaram ao site)."""
from types import SimpleNamespace as N

from app.pipeline.contrato_missa import conferir_contrato

SECOES = [N(tipo="secao", titulo=t) for t in
          ("Ritos Iniciais", "Liturgia da Palavra", "Liturgia Eucarística", "Ritos Finais")]
LEITURAS = [N(tipo="leitura", titulo="Primeira Leitura"), N(tipo="leitura", titulo="Evangelho")]


def _missa(**kw):
    base = dict(
        titulo_celebracao="4º Domingo do Advento",
        descricao="No último domingo do Advento, a Igreja volta o seu olhar para o mistério da Encarnação.",
        palavra_do_dia=N(texto="Eis aqui a serva do Senhor; faça-se em mim segundo a tua palavra."),
        observacoes=None,
        blocos=SECOES + LEITURAS,
    )
    base.update(kw)
    return N(**base)


def _regras(m):
    return {v["regra"] for v in conferir_contrato(m)}


def test_missa_certa_passa():
    assert conferir_contrato(_missa()) == []


def test_titulo_com_ano_jubilar():  # 01/11
    assert "contrato_titulo" in _regras(_missa(
        titulo_celebracao="Todos os Santos Solenidade – Ano Jubilar Arquidiocesano"))


def test_titulo_com_tema_da_capa():  # 18/10 e 15/11
    assert "contrato_titulo" in _regras(_missa(
        titulo_celebracao="29º Domingo do Tempo Comum Dia Mundial das Missões"))


def test_palavra_do_dia_so_referencia():  # 02/11
    assert "contrato_palavra_do_dia" in _regras(_missa(palavra_do_dia=N(texto="Jo 11,25a.26")))


def test_palavra_do_dia_vazia():  # 04/10
    assert "contrato_palavra_do_dia" in _regras(_missa(palavra_do_dia=None))


def test_observacoes_com_cabecalho():  # subtítulo repetindo o resumo
    assert "contrato_observacoes" in _regras(_missa(observacoes="Natal ... Entrada e Final: Pe. José"))


def test_resumo_com_creditos():
    assert "contrato_descricao" in _regras(_missa(
        descricao="No último domingo do Advento a Igreja contempla a Encarnação. Entrada e Final: Pe. José Weber"))


def test_sem_divisores():  # 13/12 com 0 divisores
    assert "contrato_secoes" in _regras(_missa(blocos=LEITURAS))


# --- Laço de correção: o contrato aponta, a correção ajusta, o contrato confere.
from pathlib import Path

from app.pipeline.fase2_montagem import _laco_do_contrato, montar_fase2

_PDF = Path(__file__).resolve().parent / "fixtures" / "folhetos-arquivo" / "2026-11-15.pdf"


def _missa_real():
    r = montar_fase2(_PDF.read_bytes(), "2026-11-15")
    return r["missa_pydantic"], r["texto_limpo"]


def test_laco_corrige_campos_estragados():
    missa, texto = _missa_real()
    estragada = missa.model_copy(update={
        "titulo_celebracao": "33º Domingo do Tempo Comum X Dia Mundial dos Pobres",
        "observacoes": "cabeçalho do PDF",
        "palavra_do_dia": None,
        "descricao": (missa.descricao or "") + " Entrada e Final: Pe. José Weber",
    })
    assert conferir_contrato(estragada)  # o contrato aponta
    corrigida, pendencias, voltas = _laco_do_contrato(estragada, "2026-11-15", texto)
    assert pendencias == [] and voltas >= 1
    assert corrigida.titulo_celebracao == "33º Domingo do Tempo Comum"
    assert corrigida.observacoes is None
    assert corrigida.palavra_do_dia and len(corrigida.palavra_do_dia.texto) >= 15
    assert "Entrada e Final" not in corrigida.descricao


def test_laco_recoloca_divisor_faltando():
    missa, texto = _missa_real()
    sem_divisor = missa.model_copy(update={"blocos": [
        b for b in missa.blocos
        if not (b.tipo == "secao" and b.titulo == "Liturgia Eucarística")]})
    corrigida, pendencias, _ = _laco_do_contrato(sem_divisor, "2026-11-15", texto)
    assert pendencias == []
    assert "Liturgia Eucarística" in [b.titulo for b in corrigida.blocos if b.tipo == "secao"]


def test_missa_nunca_fica_fora_do_ar():
    """Mesmo com pendência que a correção não resolve (ex.: leituras faltando),
    a FASE 2 devolve a missa publicável, com a pendência registrada."""
    missa, texto = _missa_real()
    sem_leituras = missa.model_copy(update={"blocos": [
        b for b in missa.blocos if b.tipo != "leitura"]})
    corrigida, pendencias, _ = _laco_do_contrato(sem_leituras, "2026-11-15", texto)
    assert corrigida is not None
    assert [p["regra"] for p in pendencias] == ["contrato_leituras"]


# --- Data impressa no folheto (18/12) ---
from datetime import date

from app.pipeline.contrato_missa import conferir_data_do_folheto, data_impressa


def test_data_impressa_formatos():
    assert data_impressa("Ano A – no 35 – 24 de maio de 2026 Domingo") == date(2026, 5, 24)
    assert data_impressa("Ano A – no 60 – 1o de Novembro de 2026") == date(2026, 11, 1)
    assert data_impressa("LT. 1 | Nº 02 | 06/12/2026 2º DOMINGO") == date(2026, 12, 6)


def test_folheto_de_06_12_nao_vale_em_12_06():  # erro real: 12/06/2026
    assert conferir_data_do_folheto("Nº 02 | 06/12/2026", date(2026, 6, 12))


def test_folheto_de_domingo_nao_vale_em_dia_de_semana():  # erro real: 08 a 12/09
    assert conferir_data_do_folheto("13 de setembro de 2026", date(2026, 9, 8))
    assert conferir_data_do_folheto("2º Domingo do Advento", date(2026, 6, 12))


def test_folheto_da_data_certa_passa():
    assert conferir_data_do_folheto("13 de setembro de 2026", date(2026, 9, 13)) is None


# --- 21/12: Natal e frase do leitor ---
import json as _json

_DIR = Path(__file__).resolve().parent / "fixtures" / "folhetos-arquivo"


def test_frase_do_leitor_cortada_e_apontada():  # 12 missas saíam assim
    m = _missa(blocos=[N(tipo="secao", titulo="Liturgia da Palavra",
                         descricao="Na fragilidade do Menino de Belém, a Palavra de")]
               + SECOES[0:1] + SECOES[2:] + LEITURAS)
    assert "contrato_secoes" in _regras(m)


def test_natal_tem_anuncio_antifona_e_frase_inteira():
    r = montar_fase2((_DIR / "2026-12-24.pdf").read_bytes(), "2026-12-24")
    blocos = r["missa_pydantic"].blocos
    titulos = [b.titulo for b in blocos]
    assert "Anúncio do Natal" in titulos and "Antífona da Entrada" in titulos
    saud = next(b for b in blocos if b.titulo == "Saudação")
    assert "Anúncio" not in saud.turnos[-1].texto
    pal = next(b for b in blocos if b.tipo == "secao" and b.titulo == "Liturgia da Palavra")
    assert pal.descricao.endswith("para nos salvar.")


def test_salmo_igual_ao_gabarito_29_11():
    gab = _json.loads((Path(__file__).resolve().parents[2] / "tmp-publicadas-producao"
                       / "2026-11-29.json").read_text())
    gab = gab.get("missa", gab)
    esperado = next(b for b in gab["blocos"] if b["tipo"] == "salmo")
    esperado = esperado.get("conteudo_estruturado", esperado)["estrofes"]
    r = montar_fase2((_DIR / "2026-11-29.pdf").read_bytes(), "2026-11-29")
    salmo = next(b for b in r["missa_pydantic"].blocos if b.tipo == "salmo")
    assert salmo.model_dump()["estrofes"][:2] == esperado[:2]
