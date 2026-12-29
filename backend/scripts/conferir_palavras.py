#!/usr/bin/env python3
"""Conferência PALAVRA POR PALAVRA: missa gravada no banco x PDF da data.

Pedido do Bruno (28/12/2026): conferir o conteúdo de TODAS as missas no ar,
palavra por palavra, contra o PDF de cada uma, por um caminho independente da
conferência interna da montagem (que deixou passar "17a e, na justiça").

Independência: o PDF é lido como texto corrido (PyMuPDF, page.get_text()), SEM
nenhuma regra de limpeza, seção ou montagem do sistema; a comparação é um diff
de sequência de palavras (difflib). (O pdfplumber foi testado e descartado:
mistura números e marcas de margem dentro das palavras e não lê alguns folhetos.) Somente leitura: não grava no banco.

Uso (na pasta backend):
  python scripts/conferir_palavras.py                 todas as missas do banco com PDF
  python scripts/conferir_palavras.py 2026-08-09 ...  só estas datas
Saída: um bloco por data e, no fim, a linha
  CONFERENCIA_PALAVRAS: N missas | com palavra inventada: X | sem PDF: Y
Limitação conhecida: se o PDF separar o número da letra numa linha ("13" e
"aouvindo") e o site mostrar a mesma forma colada, a diferença não aparece.
"Palavra inventada" = sequência de palavras que está no site e NÃO está no PDF
naquele ponto (é o tipo de erro de "ao profeta Elias"). "Trecho ausente" =
sequência do PDF que não aparece no site (pode ser cabeçalho, rodapé, expediente
ou conteúdo perdido; precisa de leitura humana).
"""
from __future__ import annotations

import difflib
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path

ARQUIVO_PDFS = Path("/var/lib/diademissa/pdfs/archive")
FOLHETOS_MANUAIS = Path("/var/www/diademissa/data/folhetos-manuais")

# Campos do bloco que não são texto mostrado ao leitor (metadados).
_CAMPOS_FORA = {"tipo", "categoria", "secao", "postura", "ordem", "numero", "falante",
                "numero_folheto", "id", "estilo", "papel", "voz", "formato",
                "fonte", "chave", "slug", "cor", "icone"}

# Letras de quem fala (P = presidente, T = todos, L = leitor) e marcas de
# margem do folheto: não são palavras do texto litúrgico.
_MARCAS = {"p", "t", "l", "r", "s", "d"}

_ORD = {"º": "o", "ª": "a", "°": "o"}


def _norm_palavra(p: str) -> str:
    p = unicodedata.normalize("NFC", p).lower()
    for a, b in _ORD.items():
        p = p.replace(a, b)
    return p


def palavras(texto: str) -> list[str]:
    """Palavras comparáveis: sem pontuação e sem números soltos (números de
    versículo, página e referência variam de lugar entre PDF e site)."""
    t = unicodedata.normalize("NFC", texto or "")
    for a, b in _ORD.items():                           # 2ª-feira -> 2a-feira
        t = t.replace(a, b)
    t = t.replace("\u00ad", "")                       # hífen invisível
    t = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", t)       # pala-\nvra -> palavra
    t = re.sub(r"[“”\"«»‘’']", " ", t)
    out = []
    for w in re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+(?:-[A-Za-zÀ-ÖØ-öø-ÿ]+)*", t):
        if w.isdigit():
            continue
        if re.fullmatch(r"\d+x", w, re.I):                 # "(2x)" = repetir 2 vezes
            continue
        # Número de versículo colado. No PDF vem "9ao profeta" (9a + "o"),
        # "2apara" (2a + "para"), "17ae," (17a + "e"), "5e também" (5 + "e"?).
        # A letra logo depois do número vira o MARCADOR "§a": a comparação
        # decide (benigna se o site a tirou; SUSPEITA se o site a colou na
        # palavra, que é exatamente o erro "ao profeta Elias").
        m = re.match(r"^\d+([a-e])(?=[a-zà-öø-ÿA-ZÀ-ÖØ-Þ]|$)", w)
        if m:
            out.append("§" + m.group(1))
            w = w[m.end():]
            if not w:
                continue
        w = re.sub(r"^\d+(?=[A-Za-zÀ-ÖØ-öø-ÿ])", "", w)
        w = _norm_palavra(w)
        if w in _MARCAS:
            continue
        out.append(w)
    return out


def _strings(o, chave: str = ""):
    if o is None:
        return
    if isinstance(o, str):
        if chave not in _CAMPOS_FORA:
            yield o
    elif isinstance(o, list):
        for x in o:
            yield from _strings(x, chave)
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from _strings(v, k)


def palavras_do_site(missa: dict) -> list[str]:
    """missa = {"titulo_celebracao", "descricao", "blocos": [dict, ...]} (como a API)."""
    partes = [missa.get("titulo_celebracao") or "", missa.get("descricao") or ""]
    for b in missa.get("blocos") or []:
        b = dict(b)
        # o app mostra uma vez só quando o texto repete o título (rubrica)
        if (b.get("texto") or "").strip().rstrip(".") == (b.get("titulo") or "").strip():
            b.pop("texto", None)
        partes.extend(_strings(b))
    return palavras("\n".join(partes))


def texto_do_pdf(pdf: Path) -> str:
    import fitz
    with fitz.open(str(pdf)) as doc:
        return "\n".join(p.get_text() for p in doc)


def _ctx(ws: list[str], i: int, j: int, n: int = 5) -> str:
    return (" ".join(ws[max(0, i - n):i]) + " [[" + " ".join(ws[i:j]) + "]] "
            + " ".join(ws[j:j + n])).strip()


# Rótulos do folheto que o app mostra como selo/ícone, não como texto:
# postura ("De pé", "Sentados"), "Refrão", "Cp", "(ou Anim.)".
# (sequências inteiras: "de" ou "ou" sozinhos são palavras do texto e contam)
_ROTULOS_SEQ = {("de", "pé"), ("sentados",), ("sentadas",), ("ajoelhados",),
                ("ajoelhadas",), ("refrão",), ("cp",), ("ou", "anim"), ("anim",),
                ("bis",), ("de", "pé", "refrão"), ("sentados", "refrão")}

_LETRA_VERSICULO = re.compile(r"^[a-e]{1,2}$")


def _sem_marca(ws: list[str]) -> str:
    return "".join(w for w in ws if not w.startswith("§")).replace("-", "")


def _com_marca(ws: list[str]) -> str:
    return "".join(w.lstrip("§") for w in ws).replace("-", "")


def _suspeita_versiculo(seg_site: list[str], seg_pdf: list[str]) -> bool:
    """O site tem a letra do versículo COLADA na palavra ("ao" = 9a + "o")."""
    return (any(w.startswith("§") for w in seg_pdf) and bool(seg_site)
            and "".join(seg_site).replace("-", "") == _com_marca(seg_pdf)
            and _com_marca(seg_pdf) != _sem_marca(seg_pdf))


def _benigna(seg_site: list[str], seg_pdf: list[str]) -> bool:
    """Diferença que não muda o texto lido: palavra partida pelo PDF
    ("salvaçã o"), hífen ("louvar vos"), letra de versículo colada
    ("aouvindo" = 13a + "ouvindo"; "a" sozinho = letra do versículo)."""
    js = "".join(seg_site).replace("-", "")
    if js == _sem_marca(seg_pdf):          # site tirou a letra do versículo (certo)
        return True
    jp = _com_marca(seg_pdf)
    if js == jp and not any(w.startswith("§") for w in seg_pdf):
        return True
    # PDF tem letra(s) de versículo a mais, soltas ou coladas na palavra seguinte
    for corte in range(1, 3):
        if js and jp[corte:] == js and _LETRA_VERSICULO.match(jp[:corte]):
            return True
    if not seg_site and all(w.startswith("§") for w in seg_pdf):
        return True
    return False


def comparar(site: list[str], pdf: list[str]) -> dict:
    sm = difflib.SequenceMatcher(a=pdf, b=site, autojunk=False)
    txt_pdf, txt_site = " " + " ".join(pdf) + " ", " " + " ".join(site) + " "
    inventadas, ausentes, suspeitas, curtas, movidos = [], [], [], [], 0
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        seg_s, seg_p = site[j1:j2], pdf[i1:i2]
        if _suspeita_versiculo(seg_s, seg_p):
            suspeitas.append({"site": _ctx(site, j1, j2), "pdf": _ctx(pdf, i1, i2)})
            continue
        if _benigna(seg_s, seg_p):
            continue
        reais_p = [w for w in seg_p if not w.startswith("§")]
        if op == "delete" and 1 <= len(reais_p) <= 3 and i1 > 0 and i2 < len(pdf) \
                and tuple(reais_p) not in _ROTULOS_SEQ:
            curtas.append({"pdf": _ctx(pdf, i1, i2, 4), "site": _ctx(site, j1, j2, 4)})
        if j2 > j1:
            if j2 - j1 >= 4 and (" " + " ".join(seg_s) + " ") in txt_pdf:
                movidos += 1          # trecho do PDF mostrado em outra posição
            else:
                inventadas.append({"site": _ctx(site, j1, j2), "pdf": _ctx(pdf, i1, i2),
                                   "n": j2 - j1})
        if i2 - i1 >= 4:
            if (" " + " ".join(seg_p) + " ") in txt_site:
                movidos += 1
            else:
                ausentes.append({"pdf": _ctx(pdf, i1, i2, 3), "n": i2 - i1})
    iguais = sum(bl.size for bl in sm.get_matching_blocks())
    return {"palavras_site": len(site), "palavras_pdf": len(pdf), "movidos": movidos,
            "iguais": iguais, "inventadas": inventadas, "ausentes": ausentes,
            "suspeitas": suspeitas, "curtas": curtas}


def pdf_da_data(d: date) -> Path | None:
    try:
        manuais = sorted(FOLHETOS_MANUAIS.glob(f"{d:%d-%m-%Y}-*.pdf"))
    except OSError:
        manuais = []
    if manuais:
        return manuais[0]
    arq = ARQUIVO_PDFS / f"{d.isoformat()}.pdf"
    return arq if arq.is_file() else None


def relatorio(d: str, r: dict) -> list[str]:
    cobertura = 100.0 * r["iguais"] / max(1, r["palavras_site"])
    linhas = [f"=== {d} | site {r['palavras_site']} palavras | iguais ao PDF {r['iguais']} "
              f"({cobertura:.2f}%) | inventadas {len(r['inventadas'])} | suspeitas_versiculo "
              f"{len(r.get('suspeitas', []))} | ausentes {len(r['ausentes'])} | ausentes_curtas "
              f"{len(r.get('curtas', []))} | trechos em outra posição {r.get('movidos', 0)}"]
    for x in r.get("suspeitas", [])[:40]:
        linhas.append(f"  SUSPEITA_VERSICULO: site: {x['site']}  ||  pdf: {x['pdf']}")
    for x in r.get("curtas", [])[:40]:
        linhas.append(f"  AUSENTE_CURTA: pdf: {x['pdf']}  ||  site: {x['site']}")
    for x in r["inventadas"][:40]:
        linhas.append(f"  INVENTADA ({x['n']}): site: {x['site']}  ||  pdf: {x['pdf']}")
    for x in r["ausentes"][:40]:
        linhas.append(f"  AUSENTE ({x['n']}): {x['pdf']}")
    return linhas


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app.core.database as database_mod
    from app.models.missa import BlocoLiturgico, Missa

    datas = {date.fromisoformat(a) for a in argv[1:]}
    db = database_mod.SessionLocal()
    total = com_inventada = sem_pdf = 0
    try:
        q = db.query(Missa).order_by(Missa.data)
        for m in q:
            if datas and m.data not in datas:
                continue
            blocos = (db.query(BlocoLiturgico).filter(BlocoLiturgico.missa_id == m.id)
                      .order_by(BlocoLiturgico.ordem).all())
            if not blocos:
                continue
            total += 1
            pdf = pdf_da_data(m.data)
            if pdf is None:
                sem_pdf += 1
                print(f"=== {m.data} | SEM PDF no servidor", flush=True)
                continue
            site = palavras_do_site({"titulo_celebracao": m.celebracao, "descricao": m.descricao,
                                     "blocos": [b.conteudo_estruturado or {} for b in blocos]})
            r = comparar(site, palavras(texto_do_pdf(pdf)))
            if r["inventadas"] or r["suspeitas"]:
                com_inventada += 1
            for ln in relatorio(m.data.isoformat(), r):
                print(ln, flush=True)
    finally:
        db.close()
    print(f"CONFERENCIA_PALAVRAS: {total} missas | com palavra inventada: {com_inventada} "
          f"| sem PDF: {sem_pdf}", flush=True)
    return 0 if (com_inventada == 0 and sem_pdf == 0) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
