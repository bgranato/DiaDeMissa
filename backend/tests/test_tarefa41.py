"""Testes de integracao TAREFA 41 item 3.

Chamam montar_com_conferencia (a mesma funcao da producao) com o LLM simulado
(mock). O mock substitui SÓ a chamada ao LLM (_gerar); secao.py, o verificador
lexical e o auditor rodam de verdade.

PDFs reais em backend/tests/fixtures/folhetos/.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.pipeline.clean import limpar
from app.pipeline.extract import extrair_texto_estruturado
from app.pipeline import secao
from app.pipeline import montagem_convergente as loop
from app.services.persist_missa import conferencia_publicavel

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "folhetos"
PDF_0812 = FIXTURES / "08-12-2026-celular.pdf"
PDF_1312 = FIXTURES / "13-12-2026-celular.pdf"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _texto(nome: str) -> str:
    return limpar(extrair_texto_estruturado(str(FIXTURES / nome)))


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


def _categoria(secao_id: str):
    return {
        "primeira_leitura": "primeira_leitura",
        "segunda_leitura": "segunda_leitura",
        "evangelho": "evangelho",
    }.get(secao_id)


def _bloco_simples(s: secao.Sessao, texto_sujo: str | None = None) -> dict:
    """Bloco com valores simples e validos para o schema Pydantic.

    Os textos aqui sao placeholders: a ancoragem (secao.py) substitui tudo pelo
    trecho EXATO da secao do PDF antes de qualquer checagem de divergencia.
    """
    tipo = _schema_tipo(s.secao)
    cat = _categoria(s.secao)
    base = {
        "ordem": 0,
        "tipo": tipo,
        "titulo": s.titulo,
        "referencia": "",
    }
    if cat:
        base["categoria"] = cat
    if tipo == "dialogo":
        base["turnos"] = [{"falante": "P", "texto": texto_sujo or "texto do modelo"}]
    elif tipo == "salmo":
        base["refrao"] = [texto_sujo or "refrao"]
        base["estrofes"] = [[texto_sujo or "estrofe"]]
    elif tipo == "aclamacao":
        base["refrao"] = [texto_sujo or "refrao"]
        base["versiculo"] = texto_sujo or "versiculo"
    elif tipo == "antifona":
        base["texto"] = texto_sujo or "texto do modelo"
    elif tipo == "leitura":
        base["introducao"] = texto_sujo or "introducao do modelo"
        base["versiculos"] = [{"numero": 1, "texto": texto_sujo or "texto do modelo"}]
        base["conclusao"] = "Palavra do Senhor."
    elif tipo == "oracao":
        base["texto"] = texto_sujo or "texto do modelo"
    else:  # canto
        base["refrao"] = [texto_sujo or "refrao"]
        base["estrofes"] = [[texto_sujo or "estrofe"]]
    return base


def _mock_gerar(mapa_json: str, montagem_json: str):
    """Mock de _gerar: substitui SÓ a chamada ao LLM.

    Devolve strings JSON prontas para cada papel, sem tocar na rede.
    secao.py, verificador_lexical e auditor_missa rodam de verdade.
    """
    async def _gerar_mock(papel, system, user, pdf_bytes, temperature=0):
        if papel == "mapa":
            return mapa_json
        if papel == "montagem":
            return montagem_json
        if papel == "conferente":
            return '{"divergencias": []}'
        if papel == "conferente_celebrante":
            return '{"divergencias": []}'
        raise ValueError(f"papel inesperado: {papel}")
    return _gerar_mock


def _mapa_json(secoes: list[secao.Sessao]) -> str:
    blocos = [
        {"ordem": i + 1, "titulo": s.titulo, "secao": s.secao, "numero_impresso": None}
        for i, s in enumerate(secoes)
    ]
    return json.dumps({
        "blocos": blocos,
        "repeticoes": [],
        "silencios": [],
        "colchetes_forma_breve": {"presente": False},
    })


def _montagem_json(data_iso: str, blocos: list[dict]) -> str:
    return json.dumps({
        "data": data_iso,
        "ano_liturgico": "B",
        "titulo_celebracao": "Celebracao",
        "categoria": "solenidade",
        "creditos_cantos": {},
        "descricao": "",
        "blocos": blocos,
    })


# ---------------------------------------------------------------------------
# 13/12 — montagem suja (todo/tudo, refrao sem (2x))
# ---------------------------------------------------------------------------

def _blocos_1312_suja():
    texto_limpo = _texto("13-12-2026-celular.pdf")
    secoes = [s for s in secao.dividir_em_secoes(texto_limpo) if s.corpo]
    blocos = []
    for i, s in enumerate(secoes, start=1):
        if s.secao == "segunda_leitura":
            # "todo" no lugar de "tudo" (v.21: "examinai tudo")
            ts = "mas examinai todo e guardai o que for bom."
        elif s.secao == "canto_entrada":
            # refrao sem "(2x)" (o PDF tem "(2x)")
            ts = "Vem, Senhor, vem nos salvar."
        else:
            ts = None
        b = _bloco_simples(s, ts)
        b["ordem"] = i
        blocos.append(b)
    return blocos


_TEXTO_1312 = _texto("13-12-2026-celular.pdf")
_SECOES_1312 = [s for s in secao.dividir_em_secoes(_TEXTO_1312) if s.corpo]
MAPA_1312 = _mapa_json(_SECOES_1312)
MONTAGEM_1312_SUJA = _montagem_json("2026-12-13", _blocos_1312_suja())


def test_integracao_1312_zero_divergencias_publicavel():
    """13/12: LLM devolve texto sujo ("todo" em vez de "tudo", refrao sem
    "(2x)"). A ancoracao substitui pelo texto exato do PDF -> zero
    divergencias, status publicavel."""
    mock = _mock_gerar(MAPA_1312, MONTAGEM_1312_SUJA)
    with patch.object(loop, "_gerar", mock):
        missa, meta = loop.montar_com_conferencia(
            b"%PDF-1.5 celular 13-12-2026", _TEXTO_1312,
            pdf_celebrante=b"%PDF-1.5 celebrante",
            data_hint="2026-12-13",
        )
    assert meta["conferida"] is True, f"nao convergiu: {meta['divergencias_restantes']}"
    assert meta["divergencias_restantes"] == []
    assert conferencia_publicavel(meta) is True


# ---------------------------------------------------------------------------
# 08/12 — montagem com valores simples (sem sujidade proposital)
# ---------------------------------------------------------------------------

def _blocos_0812():
    texto_limpo = _texto("08-12-2026-celular.pdf")
    secoes = [s for s in secao.dividir_em_secoes(texto_limpo) if s.corpo]
    blocos = []
    for i, s in enumerate(secoes, start=1):
        b = _bloco_simples(s)
        b["ordem"] = i
        blocos.append(b)
    return blocos


_TEXTO_0812 = _texto("08-12-2026-celular.pdf")
_SECOES_0812 = [s for s in secao.dividir_em_secoes(_TEXTO_0812) if s.corpo]
MAPA_0812 = _mapa_json(_SECOES_0812)
MONTAGEM_0812 = _montagem_json("2026-12-08", _blocos_0812())


def test_integracao_0812_zero_divergencias_publicavel():
    """08/12: valores simples do LLM, ancoracao mantem texto do PDF, zero
    divergencias, status publicavel."""
    mock = _mock_gerar(MAPA_0812, MONTAGEM_0812)
    with patch.object(loop, "_gerar", mock):
        missa, meta = loop.montar_com_conferencia(
            b"%PDF-1.5 celular 08-12-2026", _TEXTO_0812,
            pdf_celebrante=b"%PDF-1.5 celebrante",
            data_hint="2026-12-08",
        )
    assert meta["conferida"] is True, f"nao convergiu: {meta['divergencias_restantes']}"
    assert meta["divergencias_restantes"] == []
    assert conferencia_publicavel(meta) is True


# ---------------------------------------------------------------------------
# NEGATIVO: versículo inteiro omitido de uma leitura -> corrigido pela ancoracao
# ---------------------------------------------------------------------------

def _blocos_1312_omissao():
    """Montagem da 2ª Leitura omitindo o versículo 22 (existe no PDF)."""
    texto_limpo = _texto("13-12-2026-celular.pdf")
    secoes = [s for s in secao.dividir_em_secoes(texto_limpo) if s.corpo]
    blocos = []
    for i, s in enumerate(secoes, start=1):
        if s.secao == "segunda_leitura":
            # Versiculos sem o v.22 ("Afastai-vos de toda especie de maldade!")
            ts = ("Estai sempre alegres! Rezai sem cessar. Dai gracas em todas as "
                  "circunstancias. Nao apagueis o espirito! Nao desprezeis as "
                  "profecias. mas examinai tudo e guardai o que for bom. "
                  "Que o proprio Deus da paz vos santifique totalmente...")
        else:
            ts = None
        b = _bloco_simples(s, ts)
        b["ordem"] = i
        blocos.append(b)
    return blocos


MONTAGEM_1312_OMISSAO = _montagem_json("2026-12-13", _blocos_1312_omissao())


def test_negativo_versiculo_omitido_e_corrigido_pela_ancoracao():
    """NEGATIVO: o LLM omite um versículo inteiro da 2ª Leitura (o versículo
    22 está no PDF). A ancoracao substitui o bloco pelo texto exato da secao
    do PDF, restaurando o versículo omitido -> zero divergencias, publicavel."""
    mock = _mock_gerar(MAPA_1312, MONTAGEM_1312_OMISSAO)
    with patch.object(loop, "_gerar", mock):
        missa, meta = loop.montar_com_conferencia(
            b"%PDF-1.5 celular 13-12-2026", _TEXTO_1312,
            pdf_celebrante=b"%PDF-1.5 celebrante",
            data_hint="2026-12-13",
        )
    assert meta["conferida"] is True, f"nao convergiu: {meta['divergencias_restantes']}"
    assert meta["divergencias_restantes"] == []
    assert conferencia_publicavel(meta) is True


# ---------------------------------------------------------------------------
# NEGATIVO: seção da 2ª Leitura não existe no PDF simulado -> não publicável
# ---------------------------------------------------------------------------

_TEXTO_LIMPO_SEM_SEGUNDA = (
    "1. Canto de Entrada\n"
    "(De pé)\n"
    "REFRÃO: Vem, Senhor, vem nos salvar. (2x)\n"
    "1. Senhor, vem salvar teu povo das trevas da escravidão.\n"
    "\n"
    "2. Primeira Leitura\n"
    "(Is 61,1-2a.10-11)\n"
    "Leitura do Livro do Profeta Isaías\n"
    "O espirito do Senhor Deus esta sobre mim...\n"
    "Palavra do Senhor.\n"
    "\n"
    "3. Salmo Responsorial\n"
    "REFRAO: A minh'alma se alegra no meu Deus.\n"
    "\n"
    "4. Evangelho\n"
    "(Jo 1,6-8.19-28)\n"
    "Joao foi enviado por Deus...\n"
    "\n"
    "5. Profissao de Fe\n"
    "Creio em Deus Pai todo-poderoso.\n"
    "\n"
    "6. Oracao dos Fieis\n"
    "Irmãos e irmaos, oremos.\n"
)

_SECOES_SEM_SEGUNDA = secao.dividir_em_secoes(_TEXTO_LIMPO_SEM_SEGUNDA)
MAPA_SEM_SEGUNDA = _mapa_json(_SECOES_SEM_SEGUNDA)


def _blocos_com_segunda_inexistente():
    """Montagem que declara uma 2ª Leitura cuja secao NAO existe no PDF."""
    blocos = []
    for i, s in enumerate(_SECOES_SEM_SEGUNDA, start=1):
        b = _bloco_simples(s)
        b["ordem"] = i
        blocos.append(b)
    # Adiciona um bloco de Segunda Leitura cuja secao nao existe no texto_limpo.
    blocos.append({
        "ordem": len(blocos) + 1,
        "tipo": "leitura",
        "titulo": "Segunda Leitura",
        "categoria": "segunda_leitura",
        "referencia": "1Ts 5,16-24",
        "versiculos": [{"numero": 16, "texto": "Estai sempre alegres!"}],
        "introducao": "Leitura da Carta de Sao Paulo aos Tessalonicenses",
        "conclusao": "Palavra do Senhor.",
    })
    return blocos


MONTAGEM_COM_SEGUNDA_INEXISTENTE = _montagem_json(
    "2026-12-13", _blocos_com_segunda_inexistente()
)


def test_negativo_secao_segunda_leitura_inexistente_nao_publicavel():
    """NEGATIVO: o LLM declara uma 2ª Leitura cuja secao nao existe no PDF
    simulado. A ancoracao detecta a secao ausente (bloco obrigatorio) e
    adiciona divergencia crítica → NAO publicavel (conferida=False)."""
    mock = _mock_gerar(MAPA_SEM_SEGUNDA, MONTAGEM_COM_SEGUNDA_INEXISTENTE)
    with patch.object(loop, "_gerar", mock):
        missa, meta = loop.montar_com_conferencia(
            b"%PDF-1.5 simulado", _TEXTO_LIMPO_SEM_SEGUNDA,
            pdf_celebrante=b"%PDF-1.5 celebrante",
            data_hint="2026-12-13",
        )
    assert meta["conferida"] is False, f"esperava nao publicavel, meta={meta}"
    assert len(meta["divergencias_restantes"]) > 0
    assert conferencia_publicavel(meta) is False
