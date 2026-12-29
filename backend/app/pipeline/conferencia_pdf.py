"""Conferência com o PDF em cada etapa da montagem.

Fluxo (regra do produto): 1. raspar e comparar com o PDF; 2. hierarquizar e
comparar; 3. corrigir ortografia e espaços pelo PDF; 4. montar e comparar;
5. publicar e comparar. O PDF é sempre a referência: cada etapa devolve o que
sumiu (palavra do PDF que não chegou) e o que apareceu (palavra que não existe
no PDF). Nada disso bloqueia a publicação; vira pendência registrada.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

_PALAVRA = re.compile(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+(?:[-'’][0-9A-Za-zÀ-ÖØ-öø-ÿ]+)*")

# Tolerâncias: o rodapé/cabeçalho de página e os créditos saem de propósito.
LIMITE_PERDA = 0.03      # fração de palavras do PDF que pode faltar
LIMITE_INVENTADAS = 0    # palavras que não existem no PDF


def _norm(p: str) -> str:
    p = unicodedata.normalize("NFC", p).lower().replace("’", "'")
    return p


_MARCA_REPETICAO = re.compile(r"\(\s*(\d+\s*x|bis)\s*\)", re.I)


def palavras(texto: str) -> list[str]:
    texto = unicodedata.normalize("NFC", texto or "")
    texto = _MARCA_REPETICAO.sub(" ", texto)
    return [_norm(m.group(0)) for m in _PALAVRA.finditer(texto)]


def palavras_do_pdf(pdf_bytes: bytes) -> list[str]:
    """Palavras do PDF na ordem das páginas, com hífen de fim de linha unido."""
    import fitz
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    partes = []
    for pg in doc:
        partes.append(pg.get_text("text"))
    texto = "\n".join(partes)
    texto = texto.replace("\xad", "")
    texto = re.sub(r"(\w)-[ \t]*\n\s*(\w)", r"\1\2", texto)
    return palavras(texto)


def _vocab(ref: list[str]) -> set[str]:
    v = set(ref)
    # palavra com hífen também vale por partes ("disse-lhe" / "disse" "lhe")
    for p in list(v):
        if "-" in p:
            v.update(p.split("-"))
            v.add(p.replace("-", ""))
    return v


def _so_letras(p: str) -> str:
    return re.sub(r"[^0-9a-zà-öø-ÿ]", "", p)


_CACHE_LETRAS: dict[int, str] = {}


def _letras_do_pdf(ref: list[str]) -> str:
    """O PDF como uma tira de letras sem espaços: uma palavra que o PDF
    quebrou ("oraçã o") ainda é encontrada nela."""
    k = id(ref)
    if k not in _CACHE_LETRAS:
        _CACHE_LETRAS.clear()
        _CACHE_LETRAS[k] = "".join(_so_letras(p) for p in ref)
    return _CACHE_LETRAS[k]


def comparar(etapa: str, texto: str, ref: list[str], *,
             conferir_perda: bool = True) -> dict:
    """Compara o texto de uma etapa com as palavras do PDF."""
    obtidas = palavras(texto)
    vocab = _vocab(ref)
    letras = _letras_do_pdf(ref)
    inventadas = [p for p in obtidas if p not in vocab
                  and p.replace("-", "") not in vocab
                  and not all(x in vocab for x in p.split("-"))
                  and _so_letras(p) not in letras]
    perdidas = []
    if conferir_perda:
        falta = Counter(ref) - Counter(obtidas)
        # palavra com hífen pode ter chegado partida
        perdidas = [p for p, n in falta.items() for _ in range(n)
                    if not ("-" in p and all(x in obtidas for x in p.split("-")))]
    perda = len(perdidas) / max(1, len(ref))
    ok = (not conferir_perda or perda <= LIMITE_PERDA) and \
        len(inventadas) <= LIMITE_INVENTADAS
    return {"etapa": etapa, "ok": ok,
            "palavras_pdf": len(ref), "palavras_etapa": len(obtidas),
            "perda": round(perda, 4),
            "perdidas_amostra": perdidas[:15],
            "inventadas_amostra": sorted(set(inventadas))[:15],
            "inventadas": len(inventadas)}


def corrigir_pelo_pdf(texto: str, ref: list[str]) -> tuple[str, list[str]]:
    """Etapa 3: ortografia e espaços conferidos palavra a palavra com o PDF.

    - palavra que não existe no PDF mas é a junção de duas que existem
      ("SenhorJesus") ganha o espaço;
    - duas palavras seguidas que não existem no PDF, mas cuja junção existe
      ("Se nhor"), são unidas;
    - espaços duplos e espaço antes de pontuação saem.
    """
    vocab = _vocab(ref)
    correcoes: list[str] = []

    def _separar(m: re.Match) -> str:
        # duas palavras coladas na extração: minúscula seguida de maiúscula
        # ("EvanLEITURAS", "SenhorJesus"), cada parte existente no PDF.
        w = m.group(0)
        c = re.match(r"^(.*[a-zà-öø-ÿ])([A-ZÀ-ÖØ-Þ].*)$", w)
        if c and _norm(c.group(1)) in vocab and _norm(c.group(2)) in vocab:
            correcoes.append(f"{w} -> {c.group(1)} {c.group(2)}")
            return c.group(1) + " " + c.group(2)
        return w

    def _unir(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        junta = _norm(a + b)
        # palavra partida pela fonte do PDF ("oraçã o", "coraçõ es"):
        # o pedaço termina em ã/õ/ç e a palavra inteira existe no PDF.
        if (re.search(r"[ãõçÃÕÇ]$", a) and junta in vocab) or (
                re.search(r"[çÇ][ãõÃÕ]$", a) and b in ("o", "os", "es")):
            correcoes.append(f"{a} {b} -> {a}{b}")
            return a + b
        return m.group(0)

    novo = _PALAVRA.sub(_separar, texto)
    novo = re.sub(r"\b([A-Za-zÀ-ÖØ-öø-ÿ]*[ãõçÃÕÇ]) ([a-zà-öø-ÿ]+)\b", _unir, novo)
    # sinal da cruz que a fonte do PDF entrega como "=" ("abençoeis = estes")
    cruz = re.sub(r"(?<=\S)[ \t]+=(?=[ \t]*\n|[ \t]+\S)|^=(?=[ \t])|(?<=\. )=(?=[ \t])",
                  lambda m: m.group(0).replace("=", "✠"), novo, flags=re.M)
    cruz = re.sub(r"(P\.\s)=\s", r"\1✠ ", cruz)
    if cruz != novo:
        correcoes.append("sinal da cruz")
        novo = cruz
    # espaço que falta depois do ponto final ("homem.Também")
    esp = re.sub(r"([a-zà-öø-ÿ]{2})([.!?;])([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ])", r"\1\2 \3", novo)
    if esp != novo:
        correcoes.append("espaço depois da pontuação")
        novo = esp
    antes = novo
    novo = re.sub(r"[ \t]{2,}", " ", novo)
    novo = re.sub(r"[ \t]+([,.;:!?])", r"\1", novo)
    if novo != antes:
        correcoes.append("espaços normalizados")
    return novo, correcoes


def texto_da_missa(missa) -> str:
    """Todo o texto que a missa mostra ao leitor (blocos e campos)."""
    partes: list[str] = []

    def _coletar(x):
        if isinstance(x, str):
            partes.append(x)
        elif isinstance(x, dict):
            for k, val in x.items():
                if k in ("tipo", "secao", "categoria", "ordem",
                         "numero_folheto", "id", "data", "falante", "titulo"):
                    continue
                _coletar(val)
        elif isinstance(x, (list, tuple)):
            for i in x:
                _coletar(i)

    dados = missa.model_dump() if hasattr(missa, "model_dump") else missa
    _coletar(dados.get("blocos") if isinstance(dados, dict) else dados)
    return "\n".join(partes)


# ---------------------------------------------------------------------------
# Etapas com laço: conferir com o PDF -> corrigir -> conferir de novo.
# ---------------------------------------------------------------------------
VOLTAS = 3


def _registro(etapa: str, voltas: list[dict], correcoes: list[str]) -> dict:
    final = voltas[-1] if voltas else {"ok": True}
    return {"etapa": etapa, "ok": final.get("ok", True),
            "voltas": len(voltas), "correcoes": correcoes[:30],
            "final": final}


def reordenar_continuacoes(texto: str) -> tuple[str, list[str]]:
    """Ordem de leitura (correção da etapa 1, GLOBAL): em página de colunas a
    extração às vezes põe a continuação de uma frase DEPOIS de outro bloco
    (ex.: fim da última estrofe do Canto Final depois do expediente). Uma
    linha que começa com minúscula logo após um título, expediente ou linha
    fechada é uma continuação órfã: volta para depois da última linha
    inacabada que ficou antes desse bloco intruso."""
    from app.pipeline.secao import eh_expediente, _titulo_de_aviso
    linhas = texto.split("\n")
    correcoes: list[str] = []
    i = 1
    while i < len(linhas):
        l = linhas[i].strip()
        ant = linhas[i - 1].strip()
        intruso = eh_expediente(ant) or _titulo_de_aviso(ant)
        # (o próprio expediente, como "www.arqrio.org.br", nunca é
        # continuação: grudado numa frase, a limpeza apagaria a frase junto)
        if l[:1].islower() and intruso and not eh_expediente(l):
            # fim da continuação: até o próximo título/expediente
            fim = i + 1
            while fim < len(linhas) and linhas[fim].strip() and not (
                    eh_expediente(linhas[fim]) or _titulo_de_aviso(linhas[fim])
                    or re.match(r"^\d+\.\s+[A-ZÀ-Ú]", linhas[fim])):
                fim += 1
            alvo = None
            for k in range(i - 1, max(0, i - 80), -1):
                lk = linhas[k].strip()
                if lk and not re.search(r"[.!?:;”\")\]]$", lk) and \
                        not eh_expediente(lk) and not _titulo_de_aviso(lk) and \
                        not re.match(r"^\d\d/", lk) and k < i - 1:
                    # a linha seguinte ao alvo tem de ser título/expediente/calendário
                    prox = linhas[k + 1].strip()
                    if _titulo_de_aviso(prox) or eh_expediente(prox):
                        alvo = k
                        break
            if alvo is not None:
                bloco = [x.strip() for x in linhas[i:fim]]
                linhas[alvo] = linhas[alvo].rstrip() + " " + bloco[0]
                linhas[alvo + 1:alvo + 1] = bloco[1:]
                del linhas[i + len(bloco) - 1 + 0: fim + len(bloco) - 1]
                correcoes.append(f"continuação recolocada: {bloco[0][:40]}")
                continue
        i += 1
    return "\n".join(linhas), correcoes


def etapa_raspar(texto: str, pdf_bytes: bytes, ref: list[str],
                 limpar) -> tuple[str, dict]:
    """1. Raspar e comparar. Correção: se faltar texto, raspa de novo pela
    ordem de leitura do PDF e fica com a raspagem que mais se aproxima dele."""
    texto, correcoes = reordenar_continuacoes(texto)
    voltas = [comparar("raspar", texto, ref)]
    if not voltas[-1]["ok"]:
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        alt = limpar("\f".join(pg.get_text("text", sort=True) for pg in doc))
        r = comparar("raspar", alt, ref)
        voltas.append(r)
        if r["perda"] < voltas[0]["perda"] and r["inventadas"] <= voltas[0]["inventadas"]:
            texto = alt
            correcoes.append("raspagem refeita pela ordem de leitura do PDF")
    return texto, _registro("raspar", voltas, correcoes)


def conferir_hierarquia(secoes, texto: str) -> dict:
    """2. Toda linha do texto pertence a uma parte, e nenhuma parte carrega
    o título de outra dentro do corpo."""
    from app.pipeline.secao import _classificar
    linhas = texto.split("\n")
    cobertas = set()
    grudados: list[str] = []
    for s in secoes:
        cobertas.update(range(s.inicio, s.fim))
        if s.secao == "aviso":
            continue  # apêndice (Rosário, Via-Sacra) tem a numeração própria
        for ln in (s.corpo or "").split("\n")[0:]:
            ln = ln.strip()
            if re.match(r"^\d{1,2}\.\s", ln) and len(ln) <= 60 \
                    and _classificar(ln) is not None:
                grudados.append(ln)
    primeira = min((s.inicio for s in secoes), default=len(linhas))
    # o que vem antes da primeira parte é a capa (título, data, créditos)
    from app.pipeline.secao import eh_expediente
    soltas = [linhas[i].strip() for i in range(primeira, len(linhas))
              if i not in cobertas and linhas[i].strip()
              and not eh_expediente(linhas[i])]
    return {"etapa": "hierarquizar", "ok": not grudados and not soltas,
            "titulos_grudados": grudados[:15], "linhas_sem_parte": soltas[:15]}


def etapa_hierarquizar(texto: str, extras: set[str], dividir) -> tuple[list, dict]:
    """2. Hierarquizar e comparar. Correção: título achado grudado no corpo
    de outra parte vira título e o texto é dividido de novo."""
    extras = extras if isinstance(extras, set) else set(extras or ())
    secoes = dividir(texto, extras)
    voltas = [conferir_hierarquia(secoes, texto)]
    correcoes: list[str] = []
    while not voltas[-1]["ok"] and len(voltas) <= VOLTAS:
        novos = [t for t in voltas[-1]["titulos_grudados"] if t not in extras]
        if not novos:
            break
        extras.update(novos)
        correcoes += [f"título separado: {t}" for t in novos]
        secoes = dividir(texto, extras)
        voltas.append(conferir_hierarquia(secoes, texto))
    return secoes, _registro("hierarquizar", voltas, correcoes)


def etapa_ortografia(texto: str, ref: list[str]) -> tuple[str, dict]:
    """3. Ortografia e espaços conferidos com o PDF, até não haver mais o que
    corrigir (máx. VOLTAS)."""
    voltas = [comparar("ortografia", texto, ref)]
    correcoes: list[str] = []
    for _ in range(VOLTAS):
        novo, cor = corrigir_pelo_pdf(texto, ref)
        cor = [c for c in cor if c != "espaços normalizados"] + \
            (["espaços normalizados"] if novo != texto and not cor else [])
        if novo == texto:
            break
        texto = novo
        correcoes += cor
        voltas.append(comparar("ortografia", texto, ref))
    return texto, _registro("ortografia", voltas, correcoes)


def _corrigir_strings(x, ref, correcoes):
    if isinstance(x, str):
        novo, cor = corrigir_pelo_pdf(x, ref)
        correcoes += [c for c in cor if c != "espaços normalizados"]
        return novo
    if isinstance(x, dict):
        return {k: (_corrigir_strings(v, ref, correcoes)
                    if k not in ("tipo", "secao", "postura", "categoria") else v)
                for k, v in x.items()}
    if isinstance(x, list):
        return [_corrigir_strings(i, ref, correcoes) for i in x]
    return x


_MARCACAO = re.compile(
    r"^\s*(?:[A-Z][a-z]{0,3}\.\s+|(?:CP|CC|[1-4]C)\.\s+|[PTL]\s+(?=[A-ZÀ-Ú])|"
    r"\d+\s*[.)]\s+|refr[ãa]o\s*:?\s*)", re.I)
# linhas que a montagem tira de propósito: crédito de canto, só aleluias/amém
_NAO_E_CONTEUDO = re.compile(
    r"^[\s(\[]*(L\.|M\.)\s*(e\s*M\.)?\s*:|^[(\[]?\s*L\.?\s*:|"
    r"[(\[]\s*(L\.|M\.)\s*(e\s*M\.)?\s*:[^)\]]*[)\]]|"
    r"^[\s,.!]*((am[ée]m|aleluia)[\s,.!]*)+$|"
    r"\b(ANO \d+|LT\.\s?\d+)\b.*\|.*\b(BRANCO|VERDE|ROXO|VERMELHO|ROSA)\b", re.I)
_POSTURA = re.compile(r"\((?:de p[ée]|sentad[oa]s?|de joelhos|em p[ée]|ajoelhad[oa]s?)[^)]*\)", re.I)


_SO_PALAVRA = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:[-'’][A-Za-zÀ-ÖØ-öø-ÿ]+)*")


# Letras de versículo confirmadas pelas referências do folheto em conferência
# ("Eclo 3,3-7.14-17a" -> {"17a"}). Definidas pela montagem do folheto atual.
_LETRAS_DO_FOLHETO: set[str] = set()


def definir_letras_do_folheto(texto: str) -> None:
    """Registra as letras de versículo que as referências do folheto confirmam."""
    global _LETRAS_DO_FOLHETO
    _LETRAS_DO_FOLHETO = set(re.findall(r"(?<=[,.\-])(\d{1,3}[a-d])(?![\w])", texto or ""))


def palavras_sem_numero(texto: str) -> list[str]:
    """Palavras sem números (número de versículo vem grudado no PDF)."""
    texto = unicodedata.normalize("NFC", texto or "")
    texto = _MARCA_REPETICAO.sub(" ", texto)
    # versículo com letra ("4b Moisés", "20c Cristo") e número de versículo
    texto = re.sub(r"\d+[a-d](?=[\s:,.;]+[A-ZÀ-ÖØ-Þ])", " ", texto)
    texto = re.sub(r"\d+[b-d](?=(se|seu|sua|sobre)\b)", " ", texto)
    # Mesma regra da montagem: letra de versículo que a referência do próprio
    # texto confirma ("Eclo 3,3-7.14-17a") colada na palavra: "17ae, na" -> "e, na".
    for _v in set(re.findall(r"(?<=[,.\-])(\d{1,3}[a-d])(?![\w])", texto)) | _LETRAS_DO_FOLHETO:
        texto = re.sub(r"(?<![\w,.\-])" + _v + r"(?=\s*[a-zà-ú])", " ", texto)
    # Letra de versículo DENTRO da referência ("19,9a.11-13a", "9ab-10") não é
    # palavra, em qualquer contexto (28/12: "13a" contava ou não conforme a
    # linha seguinte começasse com maiúscula, e a linha da referência parecia
    # perdida e virava subtítulo repetido).
    texto = re.sub(r"(?<=[,.\-–])(\d{1,3})[a-d]{1,2}(?![\w])", " ", texto)
    texto = re.sub(r"\d+", " ", texto)
    return [_norm(m.group(0)) for m in _SO_PALAVRA.finditer(texto)
            if m.group(0) not in ("b", "c", "d")]


# Expediente do folheto (editora, endereço, aprovação, site): não é conteúdo
# da missa e não entra na comparação de conteúdo.
EXPEDIENTE = re.compile(
    r"(www\.|\.org|\.com|\bcep\b|\btel\b|whatsapp|editora|livraria|"
    r"aprova[çc][ãa]o eclesi|publica[çc][ãa]o d[oa]|cantos selecionados|"
    r"portal da arquidiocese|^\s*do rio de janeiro\s*$|rua benjamin|"
    r"av\. higien|imagem gerada|mitra arquidiocesana|folheto .* produzido)",
    re.I)


def _linha_so_referencia(ln: str) -> bool:
    """Linha que é só referência bíblica: "(1Rs 19,9a.11-13a)",
    "[(114(116A),5.6; SI 115,10-11 (R. 114,9)]", "(Lc 2,22-40) mais breve: (Lc 2,22.39-40)"."""
    x = ln.strip()
    if not re.search(r"\d\)?\s*,\s*\d", x):
        return False
    x = re.sub(r"(?i)\bmais\s+breve:?|\bou\b|\b(?:R|cf)\.", " ", x)
    x = re.sub(r"(?<=\d)[a-dA-D]{1,2}\b|(?<=[\d\-.,])[lI](?=\d)", " ", x)       # 9ab, 116A, l0
    x = re.sub(r"(?<![\w])[1-3]?\s?[A-ZÀ-Ú][A-Za-zà-ú]{0,4}\.?(?=\s*\d)", " ", x)  # Sl, 1Rs, SI, Eclo
    return not re.search(r"[A-Za-zÀ-ú]", x)


def linhas_de_conteudo(corpo: str) -> list[list[str]]:
    """Linhas do folheto sem as marcações que viram estrutura na missa
    (sigla de quem fala, número, "Refrão", postura). Linhas de menos de 3
    palavras (rubricas curtas, rodapé) não entram na conta."""
    out = []
    for ln in (corpo or "").split("\n"):
        if EXPEDIENTE.search(ln) or _NAO_E_CONTEUDO.search(ln.strip()):
            continue
        # o que a limpeza tira de propósito sai também da comparação
        ln = re.sub(r"\s*LT\.\s?\d+\s*\|.*?\b(BRANCO|VERDE|ROXO|VERMELHO|ROSA|ROSÁCEO)\b", " ", ln)
        ln = re.sub(r"(?<![\w])(CP|CC|[1-4]C|D|Pres)\.\s+", " ", ln)
        ln = _POSTURA.sub(" ", ln)
        if _linha_so_referencia(ln):
            # linha que é só a referência bíblica (vai para o campo referência,
            # conferido à parte); 28/12: "[(114(116A),5.6; SI 115,..." (02/11)
            continue
        ln = _MARCACAO.sub("", ln)
        ln = re.sub(r"(\s*(Am[ée]m[.!]?\s*)?(Aleluia[\s,!.]*)+)$", "", ln, flags=re.I)
        ws = palavras_sem_numero(ln)
        if len(ws) >= 3:
            out.append(ws)
    return out


def _perda_montagem(r: dict, missa, corpo: list[list[str]] | None) -> dict:
    """Linhas do folheto (partes, sem capa) que não chegaram à missa."""
    if corpo is None:
        return r
    montada = " " + " ".join(palavras_sem_numero(texto_da_missa(missa))) + " "
    faltam = [ws for ws in corpo if (" " + " ".join(ws) + " ") not in montada]
    total = sum(len(ws) for ws in corpo)
    r["perda"] = round(sum(len(ws) for ws in faltam) / max(1, total), 4)
    r["perdidas_amostra"] = [" ".join(ws)[:80] for ws in faltam[:20]]
    r["linhas_faltando"] = len(faltam)
    r["ok"] = r["ok"] and r["perda"] <= LIMITE_PERDA_MONTAGEM
    return r


LIMITE_PERDA_MONTAGEM = 0.05


def etapa_montar(missa, ref: list[str], corpo: list[str] | None = None
                 ) -> tuple[object, dict]:
    """4. Montar e comparar: nenhuma palavra da missa pode deixar de existir
    no PDF, e o texto das partes do folheto tem de chegar à missa.
    Correção: ortografia e espaços de cada bloco pelo PDF."""
    voltas = [_perda_montagem(comparar("montar", texto_da_missa(missa), ref,
                                       conferir_perda=False), missa, corpo)]
    correcoes: list[str] = []
    if voltas[-1]["inventadas"]:
        dados = missa.model_dump()
        dados["blocos"] = _corrigir_strings(dados["blocos"], ref, correcoes)
        try:
            missa = type(missa).model_validate(dados)
        except Exception as exc:  # correção que quebraria o schema não entra
            correcoes.append(f"correção descartada: {str(exc)[:80]}")
        voltas.append(_perda_montagem(comparar("montar", texto_da_missa(missa),
                                               ref, conferir_perda=False),
                                      missa, corpo))
    return missa, _registro("montar", voltas, correcoes)


def comparar_publicada(publicada: dict, montada, ref: list[str]) -> dict:
    """5. Publicar e comparar: o que ficou gravado é a missa montada,
    palavra por palavra, e continua conferindo com o PDF."""
    a = Counter(palavras(texto_da_missa(publicada)))
    b = Counter(palavras(texto_da_missa(montada)))
    dif = list(((a - b) + (b - a)).elements())
    r = comparar("publicar", texto_da_missa(publicada), ref, conferir_perda=False)
    r["diferente_da_montada"] = dif[:15]
    r["ok"] = r["ok"] and not dif
    return r


# ---------------------------------------------------------------------------
# Etapa 4, correção: o que o folheto tem e a missa não tem volta para o lugar.
# ---------------------------------------------------------------------------
_PARECE_CANTO = re.compile(r"(^\s*\d+\.\s)|(\s/\s)|refr[ãa]o", re.I)


def _ref_norm(x: str) -> str:
    """Referência bíblica comparável: sem parênteses, espaços, "cf." e postura."""
    x = _POSTURA.sub(" ", x or "").lower()
    # "SI" é o "Sl" (Salmo) mal impresso em alguns folhetos (02/11).
    x = re.sub(r"\b(cf|sl|si)\b\.?", "", x)
    return re.sub(r"[^0-9a-zà-ú]", "", x)


def _sem_referencia_nem_postura(txt: str, referencia: str | None) -> str:
    """Tira do subtítulo a referência do próprio bloco e a postura, que o app já
    mostra em campos próprios. "(Lc 2,22-40) mais breve: (Lc 2,22.39-40)" vira
    "Mais breve: (Lc 2,22.39-40)"; "(Ap 12,1.5)" vira "" (sem subtítulo)."""
    x = _POSTURA.sub(" ", txt or "")
    ref = (referencia or "").strip()
    if ref and _ref_norm(x) == _ref_norm(ref):
        return ""  # é a própria referência (mesmo mal impressa, ex. 02/11)
    if ref:
        x = re.sub(r"\(\s*(?:cf\.\s*)?" + re.escape(ref) + r"\s*\)", " ", x, flags=re.I)
        x = x.replace(ref, " ")
    x = re.sub(r"\(\s*\)", " ", x)
    x = re.sub(r"\s+", " ", x).strip(" -–—;,")
    return x[:1].upper() + x[1:] if x else ""


def limpar_referencia(ref: str | None) -> str | None:
    """Referência como o leitor deve ver (28/12, varredura de todas as missas):
    sem a postura que o folheto imprime junto ("Jo 11,25a.26 (De pé)") e com o
    "l" que o PDF põe no lugar do 1 no meio dos números ("9ab-l0" -> "9ab-10")."""
    if not ref:
        return ref
    x = _POSTURA.sub(" ", ref)
    x = re.sub(r"(?<=[\d,.;\-–])[lI](?=\d)|(?<=\d)[lI](?=[\d,.;\-–])", "1", x)
    x = re.sub(r"(?<=[\d,.;\-–])O(?=\d)|(?<=\d)O(?=[\d,.;\-–])", "0", x)
    x = re.sub(r"\s+", " ", x).strip()
    return x or ref


def _referencias_dos_blocos(blocos: list[dict]) -> set[str]:
    return {_ref_norm(b.get("referencia")) for b in blocos
            if isinstance(b, dict) and (b.get("referencia") or "").strip()}


def _faltam(linhas: list[str], montada: str, refs: set[str] | None = None) -> list[bool]:
    out = []
    for ln in linhas:
        ln2 = _MARCACAO.sub("", _POSTURA.sub(" ", ln))
        ws = palavras_sem_numero(ln2)
        # Linha que é só a referência do bloco (+ postura) já está na montagem
        # (campos referencia e postura). 28/12: virava subtítulo e o leitor via
        # "(1Rs 19,9a.11-13a) (Sentados)" repetido em cima da referência.
        if refs and _ref_norm(ln) in refs:
            out.append(False)
            continue
        out.append(len(ws) >= 3 and not EXPEDIENTE.search(ln)
                   and not _NAO_E_CONTEUDO.search(ln.strip())
                   and (" " + " ".join(ws) + " ") not in montada)
    # Linha curta (1-2 palavras) que CONTINUA uma linha faltando também falta
    # (29/12: subtítulo do Prefácio "Prefácio do Natal do Senhor, I" + "Cristo
    # Luz" perdia "Cristo Luz"; "Amém." no fim de uma oração recolocada).
    for i in range(1, len(linhas)):
        if out[i] or not out[i - 1]:
            continue
        ln = linhas[i].strip()
        ws = palavras_sem_numero(_MARCACAO.sub("", _POSTURA.sub(" ", ln)))
        if (1 <= len(ws) <= 2 and not re.match(r"^[PTLD]\.\s", ln)
                and not EXPEDIENTE.search(ln) and not _NAO_E_CONTEUDO.search(ln)
                and not re.fullmatch(r"(?i)refr[ãa]o:?|bis|\(bis\)", ln)):
            out[i] = True
    return out


def _texto_de(blocos: list[dict]) -> str:
    return " " + " ".join(palavras_sem_numero(texto_da_missa({"blocos": blocos}))) + " "


def reinserir_faltantes(blocos: list[dict], secoes, ordem_rito) -> tuple[list[dict], list[str]]:
    """Regra GLOBAL de correção da montagem. Para cada parte do folheto, as
    linhas que não chegaram à missa (em sequência) voltam:
    - para o bloco da própria parte: texto corrido entra no texto, no lugar
      certo; canto ganha a estrofe; texto antes do 1º trecho usado vira o
      subtítulo (ex.: o nome do Prefácio na Oração Eucarística);
    - parte sem bloco (ex.: estrofes de canto logo depois do divisor, sem o
      título "Canto de Entrada" no PDF): vira bloco próprio; se parece canto,
      recebe o nome do canto do rito que falta naquela posição.
    Blocos trazem "_sid" (id da parte) só durante a montagem."""
    from app.pipeline.secao import _parse_refrao_estrofes
    correcoes: list[str] = []
    cantos_rito = [sid for sid, tp, _c in ordem_rito if tp == "canto"]
    presentes = {getattr(b.get("_sid"), "secao", None) for b in blocos}
    for s in secoes:
        linhas = [ln for ln in (s.corpo or "").split("\n") if ln.strip()]
        if not linhas:
            continue
        falta = _faltam(linhas, _texto_de(blocos), _referencias_dos_blocos(blocos))
        if not any(falta):
            continue
        # grupos de linhas faltando em sequência (com o índice de início)
        grupos, atual = [], None
        for i, (ln, f) in enumerate(zip(linhas, falta)):
            if f:
                if atual is None:
                    atual = [i, []]
                    grupos.append(atual)
                limpa = re.sub(r"^\s*/+:?\s*|\s*/+:?\s*$", "", ln).strip()
                if limpa:
                    atual[1].append(limpa)
            else:
                atual = None
        # divisor de seção não recebe texto: o que sobra nele é parte sem bloco
        dela = [k for k, b in enumerate(blocos) if b.get("_sid") is s
                and b.get("tipo") != "secao"]
        for ini, grupo in grupos:
            txt = "\n".join(grupo)
            if dela:
                k = dela[-1]
                b = blocos[k]
                # nenhuma linha de conteúdo (3+ palavras) já usada antes
                antes_de_tudo = not any(
                    (not f) and len(palavras_sem_numero(linhas[j])) >= 3
                    for j, f in enumerate(falta[:ini]))
                if b.get("tipo") == "canto":
                    refrao, estrofes = _parse_refrao_estrofes(txt)
                    b["estrofes"] = list(b.get("estrofes") or []) + (
                        estrofes or [[g for g in grupo if not re.match(r"REFR[ÃA]O", g, re.I)] or grupo])
                    if refrao and not b.get("refrao"):
                        b["refrao"] = refrao
                    correcoes.append(f"{b.get('titulo')}: estrofe recolocada")
                elif isinstance(b.get("texto"), str):
                    partes = b["texto"].split("\n")
                    # entra depois da última linha anterior que já está no bloco
                    pos = len(partes)
                    anteriores = [linhas[j] for j in range(ini) if not falta[j]]
                    if anteriores:
                        ult = " ".join(palavras_sem_numero(anteriores[-1]))
                        for j in range(len(partes) - 1, -1, -1):
                            if ult and ult in " ".join(palavras_sem_numero(partes[j])):
                                pos = j + 1
                                break
                    else:
                        pos = 0
                    b["texto"] = "\n".join(partes[:pos] + grupo + partes[pos:])
                    correcoes.append(f"{b.get('titulo')}: {len(grupo)} linha(s) recolocada(s)")
                elif antes_de_tudo and not b.get("subtitulo") and len(txt) <= 200 \
                        and not re.search(r"[.!?]$", txt.strip()) \
                        and not re.fullmatch(r"(?i)[\s,.!]*(am[ée]m|aleluia)[\s,.!aleluiam]*", txt):
                    # título impresso antes do texto (ex.: nome do Prefácio)
                    sub = _sem_referencia_nem_postura(" ".join(grupo), b.get("referencia"))
                    if sub:
                        b["subtitulo"] = sub
                        correcoes.append(f"{b.get('titulo')}: subtítulo recolocado")
                # Nos outros casos NÃO cria bloco novo: um pedaço solto virando
                # bloco foi a causa de defeitos (22/12). Fica como pendência.
                continue
            # parte sem bloco
            pos = 0
            for k, b in enumerate(blocos):
                if b.get("_ordem_pdf", -1) <= s.inicio:
                    pos = k + 1
            secao_nome = next((b.get("secao") or b.get("titulo") for b in
                               reversed(blocos[:pos]) if b.get("tipo") == "secao"
                               or b.get("secao")), None)
            if _PARECE_CANTO.search(txt):
                livre = next((c for c in cantos_rito if c not in presentes), None)
                titulo = s.titulo if s.secao in cantos_rito else {
                          "canto_entrada": "Canto de Entrada",
                          "canto_ofertorio": "Canto das Ofertas",
                          "canto_comunhao": "Canto de Comunhão",
                          "canto_final": "Canto Final"}.get(livre, s.titulo)
                refrao, estrofes = _parse_refrao_estrofes(txt)
                novo = {"tipo": "canto", "ordem": 0, "numero_folheto": None,
                        "secao": secao_nome, "titulo": titulo, "postura": None,
                        "subtitulo": None, "refrao": refrao,
                        "estrofes": estrofes or [[g for g in grupo if not re.match(r"REFR[ÃA]O", g, re.I)] or grupo], "_sid": s,
                        "_ordem_pdf": s.inicio}
            else:
                novo = {"tipo": "oracao", "ordem": 0, "numero_folheto": None,
                        "secao": secao_nome, "titulo": s.titulo, "postura": None,
                        "subtitulo": None, "texto": txt, "resposta": None,
                        "referencia": None, "_sid": s, "_ordem_pdf": s.inicio}
            blocos.insert(pos, novo)
            presentes.add(s.secao if not _PARECE_CANTO.search(txt) else livre)
            correcoes.append(f"{novo['titulo']}: parte sem bloco recolocada")
    for i, b in enumerate(blocos, 1):
        b["ordem"] = i
    return blocos, correcoes


# ---------------------------------------------------------------------------
# Limpeza final GLOBAL dos textos da missa (todos os blocos, todos os campos)
# ---------------------------------------------------------------------------
_CAMPOS_FIXOS = {"tipo", "secao", "postura", "categoria", "falante",
                 "referencia", "_sid", "_ordem_pdf"}


def _limpar_texto(x: str) -> str:
    # espaço invisível (NBSP) e espaços finos viram espaço comum
    x = re.sub(r"[\xa0\u2009\u202f]", " ", x)
    # sinal de repetição do folheto: "//: refrão ://" -> "refrão (2x)"
    x = re.sub(r"//:\s*(.+?)\s*:?//+", r"\1 (2x)", x)
    x = re.sub(r"\s*//:\s*", " ", x)
    x = re.sub(r"\s*:?//+\s*", " ", x)
    # verso que termina em barra e continua na linha de baixo: fica " / "
    x = re.sub(r"\s*/\s*\n\s*(?=\S)", " / ", x)
    # barra solta no começo ou no fim da linha (separador de verso sem verso)
    x = re.sub(r"(?m)^\s*/\s*|\s*/\s*$", "", x)
    # cabeçalho/rodapé de página do folheto de São Paulo no meio do texto
    x = re.sub(r"\s*LT\.\s?\d+\s*\|.*?\b(BRANCO|VERDE|ROXO|VERMELHO|ROSA|ROSÁCEO)\b", "", x)
    # sigla de livro bíblico impressa em maiúsculas ("1RS 21,1-16; SL 5; MT 5")
    x = re.sub(r"\b([1-3]?)(RS|SM|CR|SL|MT|MC|LC|JO|AT|RM|COR|GL|EF|FL|CL|TS|TM|TT|HB|TG|PD|PE|AP|GN|EX|LV|NM|DT|JS|JZ|RT|NE|TB|JT|EST|MQ|IS|JR|LM|BR|EZ|DN|OS|JL|AM|AB|JN|NA|HC|SF|AG|ZC|ML|SB|PR|ECLO|ECL|CT|JÓ)(?=\s\d)",
               lambda m: m.group(1) + m.group(2)[0] + m.group(2)[1:].lower(), x)
    # rodapé de página no meio do texto (06/12: "e todos 2º DOMINGO DO ADVENTO
    # LT. 1 | Nº 02 | 06/12/2026 2 os homens verão")
    x = re.sub(r"\s*(?:\d+[ºo°]\s+)?(?:[A-ZÁÉÍÓÚÂÊÔÃÕÇ]+\s+){0,6}LT\.\s?\d+\s*\|\s*N[ºo°]\s?\d+"
               r"\s*\|\s*\d{2}/\d{2}/\d{4}(?:\s+\d{1,3}(?=\s))?", " ", x)
    # ponto solto do folheto na linha de baixo: "Ressuscitado.\n." -> "Ressuscitado."
    # (reticências espaçadas ". . ." ficam como estão)
    x = re.sub(r"(?<=[^\s.])([.!?…])\s+\.(?![\s.]*\.)", r"\1", x)
    # espaço antes de vírgula, ponto e vírgula, dois-pontos e ponto ("Senhor , ")
    x = re.sub(r"(?<=\w) +([,;:])", r"\1", x)
    x = re.sub(r"(?<=\w) +\.(?![.\s]*\.)", ".", x)
    x = re.sub(r"[ \t]{2,}", " ", x)
    return x.strip()


def limpar_textos(obj):
    if isinstance(obj, str):
        return _limpar_texto(obj)
    if isinstance(obj, list):
        out = [limpar_textos(i) for i in obj]
        return [i for i in out if i != ""] if all(isinstance(i, str) for i in obj) else out
    if isinstance(obj, dict):
        return {k: (v if k in _CAMPOS_FIXOS else limpar_textos(v)) for k, v in obj.items()}
    return obj
