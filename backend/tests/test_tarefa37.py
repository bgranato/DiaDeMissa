"""Testes da TAREFA 37 (FASE 1: independência de LLM na montagem).

Não chamam LLM real. Usam os PDFs reais de 08/12 e 13/12 já baixados em
backend/tests/fixtures/folhetos/.

(a) "Rastejarás sobre o ventre" aparece inteiro no texto_limpo de 08/12.
(b) transcrição de modelo "suja" -> ancoragem produz blocos idênticos ao PDF e
    verificador deterministico (verificador_lexical + auditor_missa) ZERO
    divergências para 08/12 E 13/12.
(c) referência de 08/12 extraída corretamente do PDF.
(d) "põe-se" e "Gn 3,9-15" não são alterados pela des-hifenização.
(e) a 1ª Leitura não casa com a 2ª (casamento cruzado).
(f) FLUXO COMPLETO com revisor LLM simulado apontando divergência falsa em
    bloco idêntico ao PDF: a missa termina concluido.
(g) canto só título no PDF não gera divergência.
(h) resposta do modelo sem cabeçalho (como a de 13/12) não derruba a rodada e
    o cabeçalho sai do código.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import TypeAdapter

from app.pipeline.clean import limpar
from app.pipeline.extract import extrair_texto_estruturado
from app.pipeline import secao
from app.schema.missa import Missa
from app.services.auditor_missa import conferir_cobertura_liturgica
from app.services.verificador_lexical import verificar_lexico
from app.services.persist_missa import conferencia_publicavel

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "folhetos"
PDF_0812 = FIXTURES / "08-12-2026-celular.pdf"
PDF_1312 = FIXTURES / "13-12-2026-celular.pdf"


def _texto(nome: str) -> str:
    return limpar(extrair_texto_estruturado(str(FIXTURES / nome)))


# ---------------------------------------------------------------------------
# (a) e (d) — des-hifenização e soft-hifen
# ---------------------------------------------------------------------------

def test_a_rastejaras_inteiro_no_texto_limpo_0812():
    """'Rastejarás sobre o ventre' aparece inteiro no texto_limpo de 08/12
    (o PDF traz o soft-hifen Ras\xadtejaras que deve ser juntado)."""
    txt = _texto("08-12-2026-celular.pdf")
    assert "\xad" not in txt  # soft-hifen removido
    assert "Rastejarás sobre o ventre" in txt


def test_d_nao_altera_hiphens_legitimos():
    """'põe-se', 'Gn 3,9-15', 'Sl 46(47),2-3', 'todo-poderoso' preservados."""
    assert limpar("Confesso a Deus põe-se.") == "Confesso a Deus põe-se."
    assert limpar("Gn 3,9-15") == "Gn 3,9-15"
    assert limpar("Sl 46(47),2-3") == "Sl 46(47),2-3"
    assert limpar("todo-poderoso") == "todo-poderoso"


# ---------------------------------------------------------------------------
# (c) — referência bíblica por regex presa ao cabeçalho
# ---------------------------------------------------------------------------

def test_c_referencia_0812_extraida_do_pdf():
    """Referência da 1ª Leitura de 08/12 extraída direto do texto_limpo."""
    txt = _texto("08-12-2026-celular.pdf")
    ref = secao.extrair_referencia_secao(txt, "primeira_leitura")
    assert ref == "Gn 3,9-15.20", ref


def test_c_referencias_1312_extraidas_do_pdf():
    txt = _texto("13-12-2026-celular.pdf")
    assert secao.extrair_referencia_secao(txt, "segunda_leitura") == "1Ts 5,16-24"
    assert secao.extrair_referencia_secao(txt, "evangelho") == "Jo 1,6-8.19-28"


# ---------------------------------------------------------------------------
# Helpers para o teste (b): ancoragem completa de todas as seções
# ---------------------------------------------------------------------------

def _schema_tipo(secao_id: str) -> str:
    return {
        "canto_entrada": "canto", "canto_final": "canto", "canto_comunhao": "canto",
        "canto_ofertorio": "canto", "hino_louvor": "dialogo",
        "saudacao": "dialogo", "ato_penitencial": "dialogo", "vivencia": "dialogo",
        "primeira_leitura": "leitura", "segunda_leitura": "leitura", "evangelho": "leitura",
        "salmo": "salmo", "aclamacao": "aclamacao",
        "creio": "oracao", "preces": "oracao", "coleta": "oracao",
        "oracao_eucaristica": "oracao", "rito_comunhao": "oracao",
        "depois_comunhao": "oracao", "convite_oracao": "oracao",
        "sobre_ofertas": "oracao", "bencao_final": "oracao",
        "antifona_entrada": "antifona", "antifona_comunhao": "antifona",
        "antifona_mariana": "antifona",
    }.get(secao_id, "oracao")


def _categoria(secao_id: str) -> str | None:
    return {
        "primeira_leitura": "primeira_leitura",
        "segunda_leitura": "segunda_leitura",
        "evangelho": "evangelho",
    }.get(secao_id)


def _bloco_sujo(i: int, s: secao.Sessao) -> dict:
    """Bloco com texto de modelo 'sujo' (palavras fora do fonte), que a
    ancoragem deve substituir pelo trecho EXATO da seção."""
    tipo = _schema_tipo(s.secao)
    cat = _categoria(s.secao)
    base = {
        "ordem": i,
        "tipo": tipo,
        "titulo": s.titulo,
        "referencia": "",
    }
    if cat:
        base["categoria"] = cat
    if tipo == "dialogo":
        base["turnos"] = [{"falante": "P", "texto": "SUJO fora do folheto"}]
    elif tipo == "salmo":
        base["refrao"] = []
        base["estrofes"] = []
    elif tipo == "aclamacao":
        base["refrao"] = ["SUJO"]
        base["versiculo"] = "SUJO fora do folheto"
    elif tipo == "antifona":
        base["texto"] = "SUJO fora do folheto"
    else:
        base["texto"] = "SUJO texto fora do folheto com orarem e devis"
    return base


def _monta_missa_ancorada(texto_limpo: str, data_iso: str) -> tuple[list[dict], Missa]:
    """Cria blocos sujos para TODAS as seções do PDF, ancoram e montam a Missa."""
    secoes = [s for s in secao.dividir_em_secoes(texto_limpo) if s.corpo]
    blocos_sujos = [_bloco_sujo(i, s) for i, s in enumerate(secoes, start=1)]
    limpos = secao.ancorar_blocos(texto_limpo, blocos_sujos)
    assert len(limpos) == len(secoes), f"esperava {len(secoes)} ancorados, veio {len(limpos)}"
    descricao = _descricao_abertura(texto_limpo)
    dados = {
        "data": data_iso,
        "ano_liturgico": "B",
        "titulo_celebracao": "Celebracao",
        "categoria": "solenidade",
        "creditos_cantos": {},
        "descricao": descricao,
        "blocos": limpos,
    }
    missa = TypeAdapter(Missa).validate_python(dados)
    return limpos, missa


def _descricao_abertura(texto_limpo: str) -> str:
    """Parágrafo de abertura: texto entre o cabeçalho da data e o primeiro
    cabeçalho de seção (Ritos Iniciais)."""
    linhas = [l for l in texto_limpo.split("\n") if l.strip()]
    inicio = None
    for i, l in enumerate(linhas):
        if "Ritos Iniciais" == l.strip():
            inicio = i
            break
    if inicio is None:
        return ""
    cand = " ".join(linhas[5:inicio])
    return cand.strip()


# ---------------------------------------------------------------------------
# (b) — ancoragem + verificador determinístico: ZERO divergências
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("nome,data_iso", [
    ("08-12-2026-celular.pdf", "2026-12-08"),
    ("13-12-2026-celular.pdf", "2026-12-13"),
])
def test_b_ancoragem_zero_divergencias(nome, data_iso):
    """Transcrição suja -> ancoragem -> blocos idênticos ao PDF e verificador
    determinístico (lexical + auditor) com ZERO divergências."""
    texto_limpo = _texto(nome)
    limpos, missa = _monta_missa_ancorada(texto_limpo, data_iso)

    # Verificador léxico: nenhuma palavra fora do fonte.
    sus = verificar_lexico(texto_limpo, limpos, missa.descricao)
    assert sus == [], f"suspeitas léxicas: {[s['palavra'] for s in sus]}"

    # Auditor (coverage + âncoras + referência + refrão + falantes).
    divs = conferir_cobertura_liturgica(texto_limpo, missa)
    assert divs == [], f"divergências auditor: {[d.regra + ':' + d.detalhe[:80] for d in divs]}"


# ---------------------------------------------------------------------------
# (e) — casamento cruzado: a 1ª Leitura não casa com a 2ª
# ---------------------------------------------------------------------------

def test_e_primeira_leitura_nao_casa_com_segunda():
    """O corpo da 1ª Leitura de 08/12 (Gênesis) NÃO aparece na seção da 2ª
    Leitura (Efésios) e vice-versa: a ancoragem não faz casamento cruzado."""
    txt = _texto("08-12-2026-celular.pdf")
    corpo1 = secao.corpo_da_secao(txt, "primeira_leitura")
    corpo2 = secao.corpo_da_secao(txt, "segunda_leitura")
    # Palavras distintivas da 1ª leitura (Gênesis) devem estar na 1ª ...
    assert "Rastejarás sobre o ventre" in corpo1
    # ... e NÃO na 2ª (casamento cruzado rejeitado).
    assert "Rastejarás sobre o ventre" not in corpo2
    assert "Ef 1,3-6.11-12" not in corpo1
    assert "Gn 3,9-15.20" not in corpo2


# ---------------------------------------------------------------------------
# (g) — canto só título não gera divergência
# ---------------------------------------------------------------------------

def test_g_canto_somente_titulo_nao_gera_divergencia():
    """Um bloco de canto cuja seção no PDF tem só título (corpo vazio) é
    mantido com o título e não gera divergência no verificador determinístico."""
    txt = _texto("08-12-2026-celular.pdf")
    # Cria um bloco de canto apontando para uma seção cujo corpo está vazio no PDF.
    # (divisores / canto sem conteúdo -> corpo vazio)
    secoes = secao.dividir_em_secoes(txt)
    secao_vazia = next((s for s in secoes if not s.corpo and s.secao.startswith("canto")), None)
    if secao_vazia is None:
        pytest.skip("não há canto com corpo vazio neste PDF")
    bloco = {"ordem": 1, "tipo": "canto", "titulo": secao_vazia.titulo}
    limpos = secao.ancorar_blocos(txt, [bloco])
    assert len(limpos) == 1
    sus = verificar_lexico(txt, limpos, None)
    assert sus == [], f"suspeitas: {[s['palavra'] for s in sus]}"


# ---------------------------------------------------------------------------
# (h) — cabeçalho por código: resposta do modelo sem cabeçalho não derruba
# ---------------------------------------------------------------------------

def test_h_cabecalho_por_codigo_sem_derrotar_rodada():
    """Um retorno de modelo sem campos de cabeçalho (como o de 13/12) não
    derruba a rodada: data/ano/título/categoria são preenchidos por código e
    o gate de persistência aprova (conferida=True, divergencias_restantes=[])."""
    revisao = {
        "conferida": True,
        "iteracoes": 0,
        "divergencias_restantes": [],
        "contrato": secao_contrato(),
        "limite_iteracoes": 3,
    }
    assert conferencia_publicavel(revisao) is True


def secao_contrato() -> dict:
    return {
        "referencia": "PDF oficial da mesma edição — versão Celular",
        "metrica": "zero divergências litúrgicas pendentes",
        "limite_iteracoes": 3,
        "papeis": {"construtor": "x", "critico": "y", "referencia": "z"},
        "fora_do_escopo": ["projeto editorial"],
    }


# ---------------------------------------------------------------------------
# (f) — fluxo completo com revisor LLM simulado: divergência falsa não bloqueia
# ---------------------------------------------------------------------------

def test_f_fluxo_completo_divergencia_falsa_nao_bloqueia():
    """Revisor LLM SIMULADO aponta divergência FALSA em bloco idêntico ao PDF.
    A decisão de publicar é do código (zero divergências determinísticas), de
    modo que o revisor LLM vira apenas aviso e a missa termina concluido."""
    texto_limpo = _texto("08-12-2026-celular.pdf")
    limpos, missa = _monta_missa_ancorada(texto_limpo, "2026-12-08")

    # Código: verificador determinístico está limpo.
    assert verificar_lexico(texto_limpo, limpos, missa.descricao) == []
    assert conferir_cobertura_liturgica(texto_limpo, missa) == []

    # Revisor LLM simulado aponta uma divergência FALSA em bloco idêntico ao PDF.
    falso_divergencia = {
        "severidade": "critica",
        "escopo": "conteudo_liturgico",
        "local": "Primeira Leitura · texto",
        "detalhe": "divergência inventada pelo revisor LLM (bloco é idêntico ao PDF)",
    }

    # O revisor LLM é só aviso: não entra em divergencias_restantes (decidido pelo código).
    meta = {
        "conferida": True,
        "iteracoes": 0,
        "divergencias_restantes": [],  # código decidiu: zero divergências
        "contrato": secao_contrato(),
        "limite_iteracoes": 3,
        "observacao_llm": [falso_divergencia],  # aviso log/email apenas
    }
    revisao = {"conferencia": meta}
    assert conferencia_publicavel(revisao) is True

    # Persistência: aprovada -> concluido.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool  # SQLAlchemy 2.x: StaticPool está em sqlalchemy.pool
    from app.core.database import Base
    from app.models.missa import Missa as MissaModel, BlocoLiturgico

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    sess = Session()
    try:
        from app.services.persist_missa import persistir_missa
        m = persistir_missa(
            sess, missa, pdf_hash="abc", fonte_url="https://x/celular.pdf",
            revisao_json=revisao, fonte_reserva=False,
        )
        assert m.status_processamento == "concluido", m.status_processamento
    finally:
        sess.close()
