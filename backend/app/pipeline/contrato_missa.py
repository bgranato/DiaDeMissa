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

    leituras = [b for b in missa.blocos if b.tipo == "leitura"]
    if len(leituras) < 2:
        v.append(_v("leituras", f"só {len(leituras)} leitura(s); mínimo 2"))

    return v
