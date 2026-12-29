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


def _resto(seg: list[str], outro: list[str], sm_cache: dict) -> list[str]:
    """Palavras de seg que NÃO estão em nenhum trecho de 4+ palavras iguais em
    'outro' (trecho deslocado: avisos, leituras da semana, refrão repetido)."""
    sem = [w for w in seg if not w.startswith("§")]
    if len(sem) < 4:
        return sem
    sm = difflib.SequenceMatcher(a=sem, b=outro, autojunk=False)
    cobertos = set()
    pos = 0
    while pos < len(sem):
        m = sm.find_longest_match(pos, len(sem), 0, len(outro))
        if m.size >= 4 and m.a == pos:
            cobertos.update(range(m.a, m.a + m.size)); pos = m.a + m.size
        else:
            # procura o próximo início coberto a partir de pos
            achou = False
            for k in range(pos + 1, len(sem) - 3):
                mm = sm.find_longest_match(k, min(len(sem), k + 60), 0, len(outro))
                if mm.size >= 4 and mm.a == k:
                    pos = k; achou = True; break
            if not achou:
                break
    resto = [w for i, w in enumerate(sem) if i not in cobertos]
    return [w for w in resto if (w,) not in _ROTULOS_SEQ]


def comparar(site: list[str], pdf: list[str]) -> dict:
    sm = difflib.SequenceMatcher(a=pdf, b=site, autojunk=False)
    def _limpo(ws):
        return " " + " ".join(w for w in ws if not w.startswith("§")) + " "
    txt_pdf, txt_site = _limpo(pdf), _limpo(site)
    pdf_sem = [w for w in pdf if not w.startswith("§")]
    site_sem = [w for w in site if not w.startswith("§")]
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
            if j2 - j1 >= 4 and _limpo(seg_s) in txt_pdf:
                movidos += 1          # trecho do PDF mostrado em outra posição
            else:
                resto = _resto(seg_s, pdf_sem, {}) if j2 - j1 >= 4 else seg_s
                if resto:
                    inventadas.append({"site": _ctx(site, j1, j2), "pdf": _ctx(pdf, i1, i2),
                                       "n": len(resto), "resto": " ".join(resto)})
                else:
                    movidos += 1
        if i2 - i1 >= 4:
            if _limpo(seg_p) in txt_site:
                movidos += 1
            else:
                resto = _resto(seg_p, site_sem, {})
                if len(resto) >= 1:
                    ausentes.append({"pdf": _ctx(pdf, i1, i2, 3), "n": len(resto),
                                     "resto": " ".join(resto)})
                else:
                    movidos += 1
    iguais = sum(bl.size for bl in sm.get_matching_blocks())
    return {"palavras_site": len(site), "palavras_pdf": len(pdf), "movidos": movidos,
            "iguais": iguais, "inventadas": inventadas, "ausentes": ausentes,
            "suspeitas": suspeitas, "curtas": curtas}


# ---------------------------------------------------------------------------
# Texto BÍBLICO exato: cada leitura do site tem de ser IGUAL ao trecho do PDF,
# letra por letra (sem espaços, pontuação e números). Letra de meio-versículo
# só some quando a referência da leitura a confirma ("27a" em "Lc 1,26-27a");
# sem confirmação, é palavra do texto ("27a uma virgem" = 27 + "a uma virgem").
# 29/12/2026: pegou "uma virgem" (Lc 1,27), "41º Filho" (Mt 13,41),
# "10,1Jesus" dentro do v. 38, "17ae" etc.
# ---------------------------------------------------------------------------
def _tokens_pdf_leitura(texto: str, confirmadas: set[str]) -> list[str]:
    t = unicodedata.normalize("NFC", texto).replace("\u00ad", "")
    t = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", t)
    t = re.sub(r"(?:\d+[ºo°]\s+)?(?:[A-ZÁÉÍÓÚÂÊÔÃÕÇ]+\s+){0,6}LT\.\s?\d+\s*\|\s*N[ºo°]\s?\d+"
               r"\s*\|\s*\d{2}/\d{2}/\d{4}(?:\s+\d{1,3})?", " ", t)
    out = []
    for w in re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+", t):
        m = re.match(r"^(\d+)([a-e]{0,2})(.*)$", w)
        if m:
            num, let, rest = m.groups()
            if let and (num + let).lower() in confirmadas:
                let = ""
            elif len(let) == 2 and (num + let[0]).lower() in confirmadas:
                let = let[1:]
            w = let + rest
            if not w:
                continue
        out.append(w.lower())
    return out


def diferencas_nas_leituras(missa: dict, texto_pdf: str) -> list[str]:
    """Lista de diferenças (vazia = todas as leituras iguais ao PDF)."""
    difs = []
    for b in missa.get("blocos") or []:
        vs = b.get("versiculos")
        if not vs:
            continue
        conf = {x.lower() for x in re.findall(r"(?<!\d)(\d{1,3}[a-e]{1,2})(?![\w])",
                                              b.get("referencia") or "")}
        pdf = _tokens_pdf_leitura(texto_pdf, conf)
        site = [w.lower() for w in re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+",
                                              unicodedata.normalize("NFC", " ".join(
                                                  v.get("texto") or "" for v in vs)))
                if not w.isdigit()]
        sm = difflib.SequenceMatcher(a=pdf, b=site, autojunk=False)
        mb = [x for x in sm.get_matching_blocks() if x.size >= 3]
        if not mb:
            difs.append(f"{b.get('referencia')}: leitura não encontrada no PDF")
            continue
        a_ = "".join(pdf[mb[0].a: mb[-1].a + mb[-1].size])
        b_ = "".join(site[mb[0].b: mb[-1].b + mb[-1].size])
        if a_ != b_:
            # trecho do PDF que é capa/resumo intercalado pela diagramação: o
            # site está certo quando TODA palavra dele está no PDF em ordem
            s2 = difflib.SequenceMatcher(a=a_, b=b_, autojunk=False)
            for op, i1, i2, j1, j2 in s2.get_opcodes():
                if op == "equal" or (op == "delete" and i2 - i1 > 60):
                    continue
                difs.append(f"{b.get('referencia')}: pdf …{a_[max(0, i1 - 20):i2 + 20]}… "
                            f"| site …{b_[max(0, j1 - 20):j2 + 20]}…")
    return difs


def pdf_da_data(d: date) -> Path | None:
    try:
        manuais = sorted(FOLHETOS_MANUAIS.glob(f"{d:%d-%m-%Y}-*.pdf"))
    except OSError:
        manuais = []
    if manuais:
        return manuais[0]
    arq = ARQUIVO_PDFS / f"{d.isoformat()}.pdf"
    return arq if arq.is_file() else None


# Palavras típicas de capa, expediente e créditos dos cantos: o app não mostra
# essas partes como texto litúrgico (créditos ficam em campo próprio). Trecho
# ausente com alguma delas vai para EXPEDIENTE (listado, mas não é erro).
_EXPEDIENTE = {"editora", "livraria", "rua", "cep", "tel", "fax", "arqrio", "nspaz",
               "aprovação", "eclesiástica", "vicariato", "impressão", "gráfica",
               "folheto", "versão", "celular", "tempesta", "maestro", "svd", "icm",
               "ofm", "jubilar", "arquidiocesano", "mitra", "diagramação", "redator",
               "assinaturas", "ilustrador", "arquisp", "www", "e-mail", "site",
               "publicação", "produção", "comunicação", "infolink", "livrarianspaz",
               "kolling", "weber", "navarro", "farias", "wozniack", "turra",
               "baronto", "postma", "fabreti", "toolan", "acácio", "josmar"}


def _eh_expediente(resto: str) -> bool:
    return bool(set(resto.split()) & _EXPEDIENTE)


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
        linhas.append(f"  INVENTADA ({x['n']}): site: {x['site']}  ||  pdf: {x['pdf']}"
                      + (f"  ||  só no site: {x['resto']}" if x.get('resto') and x['n'] >= 4 else ""))
    for x in r["ausentes"][:60]:
        cat = "AUSENTE_EXPEDIENTE" if _eh_expediente(x.get("resto") or "") else "AUSENTE"
        linhas.append(f"  {cat} ({x['n']}): {x.get('resto') or x['pdf']}")
    return linhas


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app.core.database as database_mod
    from app.models.missa import BlocoLiturgico, Missa

    datas = {date.fromisoformat(a) for a in argv[1:]}
    db = database_mod.SessionLocal()
    total = com_inventada = sem_pdf = leituras_diferentes = 0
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
            txt_pdf = texto_do_pdf(pdf)
            r = comparar(site, palavras(txt_pdf))
            if r["inventadas"] or r["suspeitas"]:
                com_inventada += 1
            for ln in relatorio(m.data.isoformat(), r):
                print(ln, flush=True)
            difs = diferencas_nas_leituras(
                {"blocos": [b.conteudo_estruturado or {} for b in blocos]}, txt_pdf)
            leituras_diferentes += bool(difs)
            for x in difs[:20]:
                print(f"  LEITURA_DIFERENTE_DO_PDF: {x}", flush=True)
    finally:
        db.close()
    print(f"CONFERENCIA_PALAVRAS: {total} missas | com palavra inventada: {com_inventada} "
          f"| sem PDF: {sem_pdf} | leituras diferentes do PDF: {leituras_diferentes}", flush=True)
    return 0 if (com_inventada == 0 and sem_pdf == 0 and leituras_diferentes == 0) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
