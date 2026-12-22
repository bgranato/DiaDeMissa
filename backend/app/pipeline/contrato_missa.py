"""Contrato da missa montada por código (FASE 2).

Por que existe: cada defeito que chegou ao site (título com "Ano Jubilar",
resumo repetido no subtítulo, Palavra do Dia vazia, missa sem divisores) era
um CAMPO saindo diferente do que as missas publicadas têm (gabarito
`tmp-publicadas-producao/2026-11-29.json`). Antes, cada um foi corrigido no
ponto em que apareceu; uma variação nova de folheto fazia o defeito voltar por
outro caminho.

Aqui fica, num lugar só, o que cada campo da missa TEM que ser. A montagem
chama `conferir_contrato` antes de publicar: qualquer violação conta como
divergência, a missa não é publicada e o motivo vai para o log. O teste
`test_todos_folhetos.py` roda o mesmo contrato em todos os folhetos.
Regra nova de campo entra AQUI, nunca espalhada pela montagem.
"""
from __future__ import annotations

import re

SECOES_OBRIGATORIAS = ("Ritos Iniciais", "Liturgia da Palavra",
                       "Liturgia Eucarística", "Ritos Finais")
_SUFIXO_GRAU = re.compile(r"\s(Solenidade|Festa|Mem[óo]ria)$", re.I)
_CREDITO = re.compile(r"\b(Entrada( e \w+)?|Comunh[ãa]o|Canto Final|Ofertas)\s*:", re.I)


def _v(regra: str, detalhe: str) -> dict:
    return {"regra": f"contrato_{regra}", "detalhe": detalhe}


def conferir_contrato(missa) -> list[dict]:
    """Devolve a lista de violações (vazia = missa conforme o gabarito)."""
    v: list[dict] = []

    titulo = (missa.titulo_celebracao or "").strip()
    if not titulo or titulo == "Missa do Dia":
        v.append(_v("titulo", "título ausente"))
    else:
        if re.search(r"ano jubilar", titulo, re.I):
            v.append(_v("titulo", f"lema do ano no título: {titulo}"))
        if _SUFIXO_GRAU.search(titulo):
            v.append(_v("titulo", f"grau no fim do título: {titulo}"))
        m = re.match(r"^\d+º Domingo d[oa] (Tempo Comum|Advento|Quaresma|P[áa]scoa)",
                     titulo)
        if m and titulo != m.group(0):
            v.append(_v("titulo", f"tema da capa grudado no título: {titulo}"))
        if len(titulo) > 120:
            v.append(_v("titulo", f"título longo demais ({len(titulo)})"))

    desc = (missa.descricao or "").strip()
    if len(desc) < 60:
        v.append(_v("descricao", "resumo ausente ou curto demais"))
    elif len(desc) > 1500:
        v.append(_v("descricao", f"resumo longo demais ({len(desc)})"))
    elif _CREDITO.search(desc):
        v.append(_v("descricao", "créditos dos cantos dentro do resumo"))

    pal = missa.palavra_do_dia
    texto_pal = (getattr(pal, "texto", None) or "").strip() if pal else ""
    if len(texto_pal) < 15:
        v.append(_v("palavra_do_dia", "Palavra do Dia ausente"))
    elif len(texto_pal) > 500 or re.search(r"aleluia", texto_pal, re.I):
        v.append(_v("palavra_do_dia", f"Palavra do Dia fora do formato: {texto_pal[:60]}"))

    if (missa.observacoes or "").strip():
        v.append(_v("observacoes", "observações preenchidas (o gabarito não tem)"))

    secoes = [b.titulo for b in missa.blocos if b.tipo == "secao"]
    faltam = [s for s in SECOES_OBRIGATORIAS if s not in secoes]
    if faltam:
        v.append(_v("secoes", "faltam divisores: " + ", ".join(faltam)))

    for b in missa.blocos:
        if b.tipo == "secao" and getattr(b, "descricao", None) and \
                not re.search(r"[.!?…”\")]$", b.descricao.strip()):
            v.append(_v("secoes", f"frase do leitor cortada em {b.titulo}: "
                                  f"...{b.descricao.strip()[-40:]}"))

    # Comparar: nenhum bloco pode carregar dentro do texto o título de outra
    # parte do rito (sinal de que a hierarquia não separou as partes).
    from app.pipeline.secao import _classificar
    for b in missa.blocos:
        if b.tipo in ("secao", "canto", "leitura", "salmo") or \
                getattr(b, "secao", None) == "apendice":
            continue
        for campo in ("texto", "subtitulo"):
            for linha in str(getattr(b, campo, None) or "").split("\n"):
                linha = linha.strip()
                if 3 <= len(linha) <= 60 and re.match(r"^\d{1,2}\.\s", linha) \
                        and _classificar(linha) is not None:
                    v.append(_v("secoes", f"título '{linha}' grudado no bloco "
                                          f"'{b.titulo}'"))

    leituras = [b for b in missa.blocos if b.tipo == "leitura"]
    if len(leituras) < 2:
        v.append(_v("leituras", f"só {len(leituras)} leitura(s); mínimo 2"))

    return v


# --- Data do folheto -------------------------------------------------------
# Por que existe (18/12): havia missas publicadas em data errada. 12/06/2026
# tinha o folheto de 06/12 (o nome "06-12-2026" lido como mês-dia) e 07 a
# 12/09 tinham cópias dos folhetos de 06/09 e 13/09 (a rodada antiga gravava o
# folheto vigente com a data do DIA EM QUE RODOU). A causa comum: a data vinha
# de fora (dia da rodada, nome do arquivo, pedido) e não do que está IMPRESSO no
# PDF. Agora a data impressa manda: folheto de outra data não é gravado.

_MESES = {"janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4,
          "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9,
          "outubro": 10, "novembro": 11, "dezembro": 12}
_DATA_EXTENSO = re.compile(
    r"\b(\d{1,2})\s*[oº°]?\s+de\s+(" + "|".join(_MESES) + r")\s+de\s+(\d{4})\b", re.I)
_DATA_BARRA = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")


def data_impressa(texto: str):
    """Primeira data completa impressa no começo do folheto (capa/cabeçalho).

    Aceita "24 de maio de 2026", "1º de novembro de 2026" e "31/05/2026"
    (dia/mês/ano, padrão brasileiro). Devolve `date` ou None.
    """
    from datetime import date as _date
    trecho = (texto or "")[:6000]
    achados = []
    for m in _DATA_EXTENSO.finditer(trecho):
        achados.append((m.start(), int(m.group(1)), _MESES[m.group(2).lower()], int(m.group(3))))
    for m in _DATA_BARRA.finditer(trecho):
        achados.append((m.start(), int(m.group(1)), int(m.group(2)), int(m.group(3))))
    for _pos, d, mth, a in sorted(achados):
        try:
            return _date(a, mth, d)
        except ValueError:
            continue
    return None


def conferir_data_do_folheto(texto: str, data_pedida) -> str | None:
    """None se o folheto é da data pedida; senão, o motivo (para o log)."""
    impressa = data_impressa(texto)
    if impressa is not None:
        if impressa != data_pedida:
            return (f"folheto impresso para {impressa.isoformat()}, "
                    f"pedido para {data_pedida.isoformat()}")
        return None
    # Sem data impressa: folheto de domingo só vale para um domingo.
    if re.search(r"\d+\s*º\s*domingo\s+d[oa]\s", (texto or "")[:6000], re.I) \
            and data_pedida.weekday() != 6:
        return (f"folheto de domingo pedido para {data_pedida.isoformat()}, "
                f"que não é domingo")
    return None
