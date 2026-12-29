"""Detectores de defeito da missa montada (catálogo de 22/12/2026).

Cada detector procura UMA classe de defeito em qualquer missa. Rodam:
- nos testes, nas missas de TODOS os folhetos do arquivo (tolerância zero);
- na montagem, junto com a conferência com o PDF (vira pendência);
- no site, depois de cada publicação.
"Pronto" é zero ocorrências em todos os detectores.
"""
from __future__ import annotations

import json
import re

_CREDITO = re.compile(
    r"\b(L\.|M\.)\s*(e\s*M\.)?\s*:|\bIr\.\s+M[ií]ria|Cardeal Tempesta|"
    r"Fr\.\s+Luiz Turra|Pe\.\s+José Weber|Melodia\s+(Francesa|Inglesa)")
_AVISO = re.compile(
    r"\bAv\.\s|\bRua\s[A-Z]|\b\d{1,2}h(\d\d)?\s*(às|-|–)|\(21\)\s?\d|"
    r"Próximo encontro|\bInscriç(ão|ões)\b|\bwww\.")
_TITULO_RITO = {
    "Ritos Iniciais", "Canto de Entrada", "Saudação", "Ato Penitencial",
    "Coleta", "Liturgia da Palavra", "Primeira Leitura", "Salmo Responsorial",
    "Segunda Leitura", "Aclamação ao Evangelho", "Evangelho",
    "Profissão de Fé", "Oração dos Fiéis", "Liturgia Eucarística",
    "Canto das Ofertas", "Convite à Oração", "Sobre as Oferendas",
    "Rito da Comunhão", "Canto de Comunhão", "Depois da Comunhão",
    "Ritos Finais", "Bênção Final e Despedida"}


_POSTURA_ENTRE_PARENTESES = re.compile(r"(?i)\((sentad[oa]s?|de\s+p[ée]|em\s+p[ée]|ajoelhad[oa]s?)\)")
_PONTUACAO_RUIM = re.compile(r"[.,;:]\s+[.,;:](?!\.)|\s[,;:](?!\))|[^.]\s\.(?!\.)|\w {2,}\w")
def _sem_retic(x: str) -> str:
    """Reticências espaçadas (". . .") são legítimas: não contam como pontuação ruim."""
    return re.sub(r"\.(?:\s\.){2,}", "…", x)


_ORDINAL_SEM_SINAL = re.compile(r"\b\d{1,2}o\b(?=\s*(/|Domingo|DOMINGO|-?\s*FEIRA|feira|Semana|SEMANA|Sábado))|\b\d{1,2}a\b(?=\s*-?\s*(FEIRA|feira))")


def _linhas_do_canto(b: dict) -> list[str]:
    return list(b.get("refrao") or []) + [l for e in b.get("estrofes") or []
                                          for l in e]


def _textos(b: dict) -> list[str]:
    out = [b.get(k) for k in ("texto", "versiculo", "subtitulo")]
    out += _linhas_do_canto(b)
    out += [t.get("texto") for t in b.get("turnos") or []]
    out += [v.get("texto") for v in b.get("versiculos") or []]
    return [x for x in out if x]


def detectar(missa: dict) -> list[dict]:
    """Lista de defeitos: {"classe", "bloco", "trecho"}."""
    if hasattr(missa, "model_dump"):
        missa = missa.model_dump(mode="json")
    achados: list[dict] = []

    def a(classe, bloco, trecho=""):
        achados.append({"classe": classe, "bloco": bloco or "(missa)",
                        "trecho": str(trecho)[:120]})

    desc = missa.get("descricao") or ""
    if desc and not re.match(r"[A-ZÀ-ÚÉ“\"‘]", desc):
        a("resumo_comeca_no_meio", None, desc)
    tit = missa.get("titulo_celebracao") or ""
    if re.search(r"[–\-,]\s*$", tit):
        a("titulo_celebracao_cortado", None, tit)

    # Lixo de texto que o leitor vê (28/12, varredura das 39 missas no ar).
    for campo in ("descricao", "titulo_celebracao"):
        x = missa.get(campo) or ""
        if _PONTUACAO_RUIM.search(_sem_retic(x)):
            a("pontuacao_ruim", None, x[max(0, _PONTUACAO_RUIM.search(_sem_retic(x)).start() - 30):][:80])
        if _ORDINAL_SEM_SINAL.search(x):
            a("ordinal_sem_sinal", None, x)

    blocos = missa.get("blocos") or []
    vistos: dict[str, int] = {}
    idx_palavra = next((i for i, b in enumerate(blocos) if b.get("tipo") == "secao"
                        and "Palavra" in (b.get("titulo") or "")), None)
    for i, b in enumerate(blocos):
        t = b.get("titulo") or ""
        tipo = b.get("tipo")
        vistos[t] = vistos.get(t, 0) + 1
        if t in _TITULO_RITO and vistos[t] == 2:
            a("parte_repetida", t)
        if idx_palavra is not None and i < idx_palavra and t in (
                "Bênção Final", "Canto Final", "Bênção Final e Despedida"):
            a("parte_fora_de_ordem", t)
        if t in ("Primeira", "Segunda", "Oração", "Canto", "Leitura") or \
                re.search(r"\b(a|de|do|da|e|ao|à)$", t):
            a("titulo_cortado", t)
        _wt = t.lower().split()
        for canon in _TITULO_RITO:
            _wc = canon.lower().split()
            if _wt and len(_wt) == len(_wc) and _wt[:-1] == _wc[:-1] and \
                    _wc[-1].startswith(_wt[-1]) and _wc[-1] != _wt[-1]:
                a("titulo_cortado", t, canon)
        # Subtítulo não repete o que o bloco já mostra (28/12: "(1Rs 19,9a.11-13a)
        # (Sentados)" aparecia em cima da referência e do selo SENTADO).
        sub = b.get("subtitulo") or ""
        if sub:
            if _POSTURA_ENTRE_PARENTESES.search(sub):
                a("postura_no_subtitulo", t, sub)
            ref = (b.get("referencia") or "").strip()
            if ref and ref in sub:
                a("referencia_repetida_no_subtitulo", t, sub)
            if sub.count("(") != sub.count(")") or sub.count("[") != sub.count("]"):
                a("subtitulo_quebrado", t, sub)
        ref_b = b.get("referencia") or ""
        if _POSTURA_ENTRE_PARENTESES.search(ref_b):
            a("postura_na_referencia", t, ref_b)
        if re.search(r"(?<=[\d,.;\-–])[lIO](?=\d)|(?<=\d)[lIO](?=[\d,.;\-–])", ref_b):
            a("letra_no_lugar_de_numero", t, ref_b)
        tx_b = (b.get("texto") or "").strip()
        if tx_b and tx_b.rstrip(".:") == t.strip().rstrip(".:") and b.get("numero_folheto") is not None:
            a("texto_repete_titulo", t, tx_b)
        textos = _textos(b)
        for x in textos:
            if _PONTUACAO_RUIM.search(_sem_retic(x)):
                a("pontuacao_ruim", t, x[max(0, _PONTUACAO_RUIM.search(_sem_retic(x)).start() - 30):][:80])
            if _ORDINAL_SEM_SINAL.search(x):
                a("ordinal_sem_sinal", t, x[max(0, _ORDINAL_SEM_SINAL.search(x).start() - 20):][:60])
            if "\xa0" in x:
                a("espaco_invisivel", t, x)
            if re.search(r"//:|:/|^\s*/|/\s*$", x):
                a("sinal_de_repeticao_bruto", t, x)
            if re.search(r"(?<![A-Za-zÀ-ú])(CC|[1-4]C|D)\.\s+[A-ZÀ-Ú]", x) and tipo == "dialogo":
                a("sigla_no_meio_da_fala", t, x)
            if re.search(r"\bLT\.\d|\bANO \d{2}\b|\|\s*(BRANCO|VERDE|ROXO|VERMELHO)\b", x):
                a("cabecalho_de_pagina", t, x)
            if re.search(r"(\b\w+ \w+ \w+ \w+)\s+[“\"]?\1", x):
                a("texto_de_duas_colunas", t, x)
            if re.search(r"\s=\s", x):
                a("cruz_como_igual", t, x)
        if tipo == "canto":
            for x in _linhas_do_canto(b):
                if _CREDITO.search(x):
                    a("credito_dentro_do_canto", t, x)
                if _AVISO.search(x):
                    a("aviso_dentro_do_canto", t, x)
            if not b.get("estrofes") and not b.get("refrao"):
                a("canto_vazio", t)
        if tipo == "oracao":
            tx = b.get("texto") or ""
            if t.startswith("Oração Eucarística") or t in _TITULO_RITO:
                a("pedaco_de_parte_virou_bloco", t, tx)
            if _CREDITO.search(tx) and len(tx) < 400:
                a("credito_virou_bloco", t, tx)
            if b.get("secao") == "apendice" or t == "Avisos":
                if re.search(r"Tantas graças|//:|:/", tx):
                    a("estrofe_de_canto_nos_avisos", t, tx)
                if len(tx) < 60:
                    a("aviso_so_com_titulo", t, tx)
            # (apêndice longo como Rosário/Via-Sacra é legítimo; parte do rito não)
            if len(tx) > (15000 if b.get("secao") == "apendice" else 4000):
                a("bloco_gigante", t, len(tx))
            if t == "Leituras da Semana":
                if re.match(r"[a-zà-ú]", tx):  # (PDF que já começa cortado não conta)
                    a("leituras_semana_cortada", t, tx)
                if re.search(r"\b[1-3]?[A-Z]{2,}\s\d+,", tx):
                    a("leituras_semana_em_maiusculas", t, tx)
            for l1, l2 in zip(tx.split("\n"), tx.split("\n")[1:]):
                if l1 and l2 and re.search(r"[a-zà-ú]$", l1) and l2[:1].islower():
                    a("quebra_de_coluna", t, l1[-30:] + " | " + l2[:30])
                    break
        if tipo == "leitura":
            intro = (b.get("introducao") or "").strip()
            vs = b.get("versiculos") or []
            if not b.get("referencia"):
                a("leitura_sem_referencia", t)
            if t == "Evangelho" or b.get("categoria") == "evangelho":
                if not re.search(r"Glória a vós, Senhor\.?$", intro):
                    a("introducao_do_evangelho_cortada", t, intro[-60:])
            elif not intro:
                a("leitura_sem_titulo", t)
            if vs and (re.match(r"^[‘'(]|^\[\s*\[|^\[?[A-Z]{1,2}\.\s|^Leitura\b|^\d", vs[0].get("texto") or "")
                       or re.search(r"(^|\s)[PT]\.\s+(Glória|O Senhor|Ele está)", vs[0].get("texto") or "")):
                a("lixo_no_versiculo_1", t, vs[0].get("texto"))
            for v in vs:
                x = v.get("texto") or ""
                m = re.search(r"[a-zà-ú“\"‘]\d+[A-Za-zÀ-ú]|\b\d+ª|\[\d+[A-ZÀ-Ú]|"
                              r"(?<![\w])[b-d](?=[A-ZÀ-Ú]|se\b)", x)
                if m:
                    a("numero_de_versiculo_grudado", t, x[max(0, m.start() - 15):m.end() + 15])
                    break
        if tipo == "aclamacao":
            vv = b.get("versiculo") or ""
            if re.match(r"\d+\.\s", vv) or "\n" in vv:
                a("aclamacao_com_numero_ou_quebra", t, vv)
            if "aleluia" in vv.lower():
                a("aclamacao_com_aleluia_no_versiculo", t, vv)
            # (aclamação sem referência: alguns folhetos não imprimem; não conta)
        if tipo == "salmo":
            ref = b.get("referencia") or ""
            if not ref or ref.startswith("("):
                a("salmo_sem_referencia", t, ref)
    return achados


def resumo(achados: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in achados:
        out[x["classe"]] = out.get(x["classe"], 0) + 1
    return out


if __name__ == "__main__":  # python -m app.pipeline.detectores missa.json
    import sys
    m = json.load(open(sys.argv[1]))
    for x in detectar(m):
        print(x)
