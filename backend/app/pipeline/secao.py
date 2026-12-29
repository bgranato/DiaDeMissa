"""Ancoragem de blocos por seção do folheto (FASE 1, itens 2 e 3).

Divide ``texto_limpo`` em seções pelos CABEÇALHOS do folheto (Canto de Entrada,
1ª Leitura, Salmo, 2ª Leitura, Evangelho, Profissão de Fé, Oração dos Fiéis,
etc.). O texto de cada bloco publicado é o trecho EXATO da seção correspondente,
de um cabeçalho ao próximo (nunca uma janela do tamanho do texto do modelo,
que poderia perder palavras). O modelo apenas identifica qual seção é qual; o
texto vem do PDF. Bloco sem seção correspondente ("fala fora do folheto") é
removido. Canto que no PDF só tem título fica só com o título e não é divergência.

Também extrai referências bíblicas (Sl/Mt/Mc/Lc/Jo/At/Rm/Gn/etc.) do
texto_limpo, presas ao cabeçalho da respectiva leitura — nunca escritas pelo
modelo.

Regras de detecção de cabeçalho:
- Linha NUMERADA ("N. Título"): classifica por palavra-chave do TÍTULO.
- Linha não numerada: só é cabeçalho se for, sozinha, um divisor de seção
  ("Ritos Iniciais", "Liturgia da Palavra", etc.) ou antífona ("Antífona da
  Entrada"). Texto de corpo que contenha uma palavra-chave (ex: "Glória a Deus",
  "Coleta Nacional") NÃO vira cabeçalho — evita seções duplicadas/falsas.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.pipeline.structure import _extrair_turnos


@dataclass
class Sessao:
    secao: str          # id da seção (ex: "primeira_leitura")
    titulo: str         # título canônico da seção
    texto: str          # trecho EXATO do texto_limpo (cabeçalho até o próximo)
    corpo: str          # corpo da seção sem a linha do cabeçalho (sem bordas)
    inicio: int         # índice da linha inicial (inclusive)
    fim: int            # índice da linha final (exclusive)
    titulo_pdf: str = ""  # título como impresso no PDF (cabeçalho completo)


# Cabeçalhos de blocos NUMERADOS: (regex do título, id da seção, título canônico).
# A correspondência é feita no TÍTULO da linha numerada, nunca no número
# impresso (o número varia de edição para edição: Primeira Leitura é "6." em
# 08/12 e "5." em 13/12). "leit[a-z]*" tolera a truncagem da extração do PDF
# ("Primeira Leitura" -> "Primeira Leitu").
_CABEÇALHOS_NUMERADOS: list[tuple[str, str, str]] = [
    (r"salmo\s+responsorial", "salmo", "Salmo Responsorial"),
    # Layout da Arquidiocese de São Paulo (06/12/2026): "6. SALMO",
    # "1. CANTO DE ABERTURA", "8. ACLAMAÇÃO", "13. APRESENTAÇÃO DAS (oferendas)",
    # "14. ORAÇÃO SOBRE AS (oferendas)", "18. ORAÇÃO APÓS A (comunhão)",
    # "10. HOMILIA" (sem corpo; só fecha o Evangelho).
    (r"salmo\b", "salmo", "Salmo Responsorial"),
    (r"canto\s+de\s+abertura", "canto_entrada", "Canto de Entrada"),
    (r"aclamação\s*$|aclamacao\s*$", "aclamacao", "Aclamação ao Evangelho"),
    (r"apresentação\s+das|apresentacao\s+das", "canto_ofertorio", "Canto das Ofertas"),
    (r"oração\s+sobre\s+as|oracao\s+sobre\s+as", "sobre_ofertas", "Sobre as Oferendas"),
    (r"oração\s+após\s+a|oracao\s+apos\s+a", "depois_comunhao", "Depois da Comunhão"),
    (r"homilia\s*$", "homilia", "Homilia"),
    # São Paulo, solenidades (31/05/2026): aspersão no lugar do ato
    # penitencial, Glória sozinho, Cântico de Daniel no lugar do salmo,
    # oração ao padroeiro.
    (r"b[êe]n[çc][ãa]o\s+e\s+aspers", "ato_penitencial", "Bênção e Aspersão da Água"),
    (r"gl[óo]ria\s*$", "hino_louvor", "Hino de Louvor"),
    (r"c[âa]ntico\b", "salmo", "Salmo Responsorial"),
    (r"ora[çc][ãa]o\s+ao\s+nosso", "oracao_patrono", "Oração ao Nosso Padroeiro"),
    # Missas especiais (ex.: Peregrinação a Aparecida, 29/08/2026)
    (r"sobre\s+as\s+oferendas", "sobre_ofertas", "Sobre as Oferendas"),
    (r"ato\s+de\s+(?:entrega|consagra)", "ato_entrega", "Ato de Entrega"),
    (r"ora[çc][ãa]o\s+do\s+jubileu", "oracao_jubileu", "Oração do Jubileu"),
    (r"canto\s+de\s+entrada", "canto_entrada", "Canto de Entrada"),
    (r"saudação|saudacao", "saudacao", "Saudação"),
    (r"ato\s+penitencial", "ato_penitencial", "Ato Penitencial"),
    (r"hino\s+de\s+louvor|gl[oó]ria\s+a\s+deus", "hino_louvor", "Hino de Louvor"),
    (r"\bcoleta\b", "coleta", "Coleta"),
    (r"primeira\s+leit[a-z]*", "primeira_leitura", "Primeira Leitura"),
    (r"segunda\s+leitura", "segunda_leitura", "Segunda Leitura"),
    (r"aclamação\s+ao\s+evangelho|aclamacao\s+ao\s+evangelho", "aclamacao", "Aclamação ao Evangelho"),
    (r"\bevangelho\b", "evangelho", "Evangelho"),
    (r"profissão\s+de\s+fé|profissao\s+de\s+fe", "creio", "Profissão de Fé"),
    (r"oração\s+dos\s+fieis|oracao\s+dos\s+fieis|oração\s+dos\s+fiéis", "preces", "Oração dos Fiéis"),
    (r"canto\s+das\s+ofertas|ofert[oó]rio", "canto_ofertorio", "Canto das Ofertas"),
    (r"convite\s+à\s+oração|convite\s+a\s+oracao", "convite_oracao", "Convite à Oração"),
    (r"sobre\s+as\s+ofertas", "sobre_ofertas", "Sobre as Oferendas"),
    (r"oração\s+eucar[ií]stica", "oracao_eucaristica", "Oração Eucarística"),
    (r"rito\s+da\s+comunh[ãa]o", "rito_comunhao", "Rito da Comunhão"),
    (r"canto\s+de\s+comunh[ãa]o", "canto_comunhao", "Canto de Comunhão"),
    (r"depois\s+da\s+comunh[ãa]o", "depois_comunhao", "Depois da Comunhão"),
    (r"viv[eê]ncia", "vivencia", "Vivência"),
    (r"bênção\s+final|bencao\s+final", "bencao_final", "Bênção Final"),
    (r"canto\s+final", "canto_final", "Canto Final"),
]

# Divisores / antífonas que aparecem como LINHA INTEIRA (não numerados).
_DIVISORES_EXATOS: list[tuple[str, str, str]] = [
    ("ritos iniciais", "divisor_ritos_iniciais", "Ritos Iniciais"),
    ("liturgia da palavra", "divisor_palavra", "Liturgia da Palavra"),
    ("liturgia eucarística", "divisor_eucaristia", "Liturgia Eucarística"),
    ("liturgia eucaristica", "divisor_eucaristia", "Liturgia Eucarística"),
    ("ritos finais", "divisor_ritos_finais", "Ritos Finais"),
    ("antífona da entrada", "antifona_entrada", "Antífona da Entrada"),
    ("antifona da entrada", "antifona_entrada", "Antífona da Entrada"),
    ("antífona da comunhão", "antifona_comunhao", "Antífona da Comunhão"),
    ("antifona da comunhao", "antifona_comunhao", "Antífona da Comunhão"),
    ("antífona de entrada", "antifona_entrada", "Antífona da Entrada"),
    ("antifona de entrada", "antifona_entrada", "Antífona da Entrada"),
    ("antífona de comunhão", "antifona_comunhao", "Antífona da Comunhão"),
    ("antifona de comunhao", "antifona_comunhao", "Antífona da Comunhão"),
    # 21/12: Natal. Proclamação do Natal (Kalenda), sem número no folheto.
    ("anúncio do natal", "anuncio_natal", "Anúncio do Natal"),
    ("anuncio do natal", "anuncio_natal", "Anúncio do Natal"),
    ("antífona mariana", "antifona_mariana", "Antífona Mariana"),
    ("antifona mariana", "antifona_mariana", "Antífona Mariana"),
    ("momento de silêncio para oração pessoal.", "momento_silencio",
     "Momento de silêncio para oração pessoal"),
    ("momento de silêncio para oração pessoal", "momento_silencio",
     "Momento de silêncio para oração pessoal"),
    ("leitura da semana", "leituras_semana", "Leituras da Semana"),
    ("leituras da semana", "leituras_semana", "Leituras da Semana"),
]

_CABEÇALHOS = _CABEÇALHOS_NUMERADOS + _DIVISORES_EXATOS

_LINHA_NUMERADA = re.compile(r"^(\d+)\.\s+(.+)$")
_CONECTOR_FINAL = re.compile(r"\b(?:das|dos|da|do|de|as|os|a|o)\s*$", re.IGNORECASE)
_LINHA_MAIUSCULA = re.compile(r"^[A-ZÁÉÍÓÚÂÊÔÃÕÇ ]{3,30}$")


def _classificar(linha: str) -> str | None:
    """Retorna o id da seção se ``linha`` for um cabeçalho reconhecido."""
    m = _LINHA_NUMERADA.match(linha.strip())
    if m:
        # Só linhas numeradas usam palavra-chave no TÍTULO, ancorada ao início:
        # "4. Pelos missionários ... Evangelho" (uma intercessão) NÃO é o cabeçalho
        # do Evangelho; o título deve começar com a seção.
        baixo = m.group(2).lower()
        for rgx, secao, _canon in _CABEÇALHOS_NUMERADOS:
            if re.search(r"^(?:" + rgx + r")", baixo):
                return secao
        return None
    # Linha não numerada: só vale se for, sozinha, um divisor/antífona exato.
    # Aceita prefixo romano ("II. Antífona da Entrada", layout de São Paulo).
    baixo = re.sub(r"^[ivx]+\.\s+", "", linha.strip().lower())
    # Título com a referência na mesma linha: "Antífona da Comunhão (At 2,4-11)".
    baixo = re.sub(r"\s*\([^()]*\d[^()]*\)\s*$", "", baixo)
    for exato, secao, _canon in _DIVISORES_EXATOS:
        if baixo == exato:
            return secao
    return None


_MOMENTO_SILENCIO = re.compile(r"^momento de sil[êe]ncio\b.{0,60}$", re.I)


def _parece_titulo(t: str) -> bool:
    """Título curto: sem vírgula, ponto e vírgula, barra ou dois-pontos
    (estrofe de canto e intercessão têm), até 6 palavras, inicial maiúscula."""
    t = t.strip()
    return (bool(t) and t[:1].isupper() and len(t.split()) <= 6
            and not re.search(r"[,;/:.!?]", t.rstrip(".")))


def _proximo_numero_conhecido(linhas: list[str], i: int) -> int | None:
    for linha in linhas[i + 1:]:
        m = _LINHA_NUMERADA.match(linha.strip())
        if m and _classificar(linha) is not None:
            return int(m.group(1))
    return None


def _normalizar_linha(linha: str) -> str:
    return " ".join(linha.split()).strip()


def dividir_em_secoes(texto_limpo: str,
                      titulos_extra: set[str] | None = None) -> list[Sessao]:
    """Divide ``texto_limpo`` em seções pelos cabeçalhos do folheto.

    Cada seção vai do seu cabeçalho até (mas não incluindo) o próximo
    cabeçalho. Divisores sem corpo (Ritos Iniciais etc.) geram seção com
    ``corpo`` vazio.

    ESTRUTURAL (21/12): um título que o código não conhece NUNCA é grudado na
    parte anterior. Vira uma seção "generico" quando:
    (a) é a linha numerada seguinte da sequência do folheto ("9. Sequência"
        logo depois do "8.", em Pentecostes), ou
    (b) está em ``titulos_extra``: linhas impressas com o MESMO estilo
        tipográfico dos títulos do folheto (ver ``titulos_pela_tipografia``),
        como "Anúncio do Natal".
    """
    extras = {_normalizar_linha(t) for t in (titulos_extra or set())}
    linhas = texto_limpo.split("\n")
    limites: list[tuple[int, str]] = []  # (índice da linha, id da seção)
    ultimo_num = 0
    for i, linha in enumerate(linhas):
        secao = _classificar(linha)
        m = _LINHA_NUMERADA.match(linha.strip())
        if secao is not None:
            if m:
                ultimo_num = int(m.group(1))
        elif m and int(m.group(1)) == ultimo_num + 1 and ultimo_num > 0 \
                and _parece_titulo(m.group(2)) \
                and _proximo_numero_conhecido(linhas, i) in (None, int(m.group(1)) + 1):
            secao = "generico"
            ultimo_num += 1
        elif _normalizar_linha(linha) in extras and not (
                limites and limites[-1][0] == i - 1):
            # (linha logo depois de um título = continuação do título em 2
            # linhas, como "APRESENTAÇÃO DAS" / "OFERENDAS" em São Paulo)
            secao = ("momento_silencio" if _MOMENTO_SILENCIO.match(linha.strip())
                     else "generico")
        if secao is not None:
            limites.append((i, secao))
    secoes: list[Sessao] = []
    for idx, (inicio, secao) in enumerate(limites):
        fim = limites[idx + 1][0] if idx + 1 < len(limites) else len(linhas)
        trecho = "\n".join(linhas[inicio:fim])
        m = _LINHA_NUMERADA.match(linhas[inicio].strip())
        titulo_exib = m.group(2) if m else linhas[inicio].strip()
        inicio_corpo = inicio + 1
        # Cabeçalho quebrado em 2 linhas (layout de São Paulo):
        # "13. APRESENTAÇÃO DAS" + "OFERENDAS". A 2ª linha é parte do título,
        # não do corpo.
        if (m and inicio_corpo < fim
                and _CONECTOR_FINAL.search(titulo_exib)
                and _LINHA_MAIUSCULA.match(linhas[inicio_corpo].strip())):
            titulo_exib = titulo_exib.strip() + " " + linhas[inicio_corpo].strip()
            inicio_corpo += 1
        corpo = "\n".join(linhas[inicio_corpo:fim]).strip()
        if secao == "generico":
            t = titulo_exib.strip()
            canon = t.capitalize() if t.isupper() else t
        else:
            canon = next((c for _r, _s, c in _CABEÇALHOS if _s == secao), titulo_exib)
        secoes.append(
            Sessao(secao=secao, titulo=canon, texto=trecho, corpo=corpo,
                   inicio=inicio, fim=fim, titulo_pdf=titulo_exib.strip())
        )
    return _separar_avisos(secoes, linhas)


# Partes que fecham o folheto: depois delas o PDF traz expediente (editora,
# endereço, aprovação) e avisos/mensagens da comunidade. Regra GLOBAL: o
# expediente sai; cada aviso (título em maiúsculas + texto) vira uma parte
# própria, para nunca ficar grudado no canto final, na antífona mariana ou
# nas leituras da semana, nem se perder.
_PARTES_FINAIS = {"canto_final", "antifona_mariana", "leituras_semana",
                  "bencao_final", "generico"}
_EXPEDIENTE = re.compile(
    r"(www\.|\.org|\.com\b|\bcep\b|\btel\b|editora|livraria|"
    r"aprova[çc][ãa]o eclesi|publica[çc][ãa]o d[oa]|cantos selecionados|"
    r"portal da arquidiocese|^\s*do rio de janeiro\s*$|rua benjamin|"
    r"imagem gerada|mitra arquidiocesana|folheto .* produzido|"
    r"^\s*(redator|administra[çc][ãa]o|diagrama[çc][ãa]o|impress[ãa]o)\b)",
    re.I)


_LINHA_DE_AVISO = re.compile(
    r"\b\d{1,2}h(\d\d)?\s*(às|-|–)\s*\d|\bAv\.\s|\(21\)\s?\d|"
    r"^(Segunda|Terça|Quarta|Quinta|Sexta|Sábado|Domingo)(-feira)?,\s*\d{1,2}\s+de\s", re.I)


def eh_expediente(linha: str) -> bool:
    return bool(_EXPEDIENTE.search(linha or ""))


def _titulo_de_aviso(linha: str) -> bool:
    t = linha.strip()
    letras = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ]", "", t)
    return (len(letras) >= 6 and t.upper() == t and 1 <= len(t.split()) <= 9
            and not re.search(r"\d|^[A-Z]\.\s", t) and not t.endswith(","))


def _separar_avisos(secoes: list, linhas: list[str]) -> list:
    if not secoes:
        return secoes
    # a partir da primeira parte que fecha o folheto
    ult = min((i for i, s in enumerate(secoes)
               if s.secao in ("canto_final", "bencao_final", "antifona_mariana",
                              "leituras_semana")), default=None)
    if ult is None:
        return secoes
    novas = list(secoes[:ult])
    em_apendice = False
    atual = None
    for s in secoes[ult:]:
        # Depois do primeiro aviso/apêndice (ex.: "ROSÁRIO", "VIA-SACRA"), as
        # partes numeradas que aparecem ("1. Acolhida", "3. Bênção Final") são
        # do apêndice, não do rito: entram no apêndice como linhas.
        absorver = em_apendice and s.secao not in ("leituras_semana", "antifona_mariana")
        ini_corpo = s.fim - len(s.corpo.split("\n")) if s.corpo else s.fim
        so_cartaz = not absorver and s.secao in ("leituras_semana", "antifona_mariana")
        if so_cartaz:
            # Leituras da Semana e Antífona Mariana: o quadro de aviso que vem
            # colado depois delas (fonte de cartaz) sai para os avisos (29/12:
            # "Nosso Natal será diferente!" dentro da Antífona Mariana).
            corte_c = next((i for i in range(max(s.inicio + 1, ini_corpo), s.fim)
                            if _cartaz_aqui(linhas, i, s.fim)), None)
            if corte_c is None:
                novas.append(s)
                atual = None
                continue
        corte = s.inicio if absorver else None
        for i in range(max(s.inicio + 2, ini_corpo + 1), s.fim if corte is None else 0):
            if so_cartaz:
                if _cartaz_aqui(linhas, i, s.fim):
                    corte = i
                    break
                continue
            if eh_expediente(linhas[i]) or _titulo_de_aviso(linhas[i]) or _cartaz_aqui(linhas, i, s.fim):
                corte = i
                break
            if _LINHA_DE_AVISO.search(linhas[i]):
                # aviso com data/hora/endereço: começa no título curto acima
                # ("Próximo encontro" / "Sábado, 8 de agosto – 08h às 16h30")
                corte = i
                ant = linhas[i - 1].strip()
                if i - 1 > ini_corpo and len(ant.split()) <= 4 and \
                        not re.search(r"[.!?:;,/]$", ant):
                    corte = i - 1
                break
        if corte is None:
            novas.append(s)
            atual = None
            continue
        em_apendice = True
        # Título em maiúsculas que FECHA um quadro (é a última linha da parte):
        # o texto do quadro está logo acima dele, sem barras de verso nem
        # número de estrofe ("Círculos / Bíblicos / Escolas de amor...").
        if not absorver and _titulo_de_aviso(linhas[corte]) and not any(
                linhas[j].strip() for j in range(corte + 1, s.fim)):
            k = corte - 1
            while k > ini_corpo + 1 and linhas[k].strip() and "/" not in linhas[k] \
                    and not re.match(r"^\s*(\d+\.|REFR)", linhas[k]):
                k -= 1
            if k < corte - 1:
                corte = k + 1
        if not absorver:
            corpo = "\n".join(linhas[s.inicio + 1:corte]).strip()
            novas.append(Sessao(secao=s.secao, titulo=s.titulo,
                                texto="\n".join(linhas[s.inicio:corte]), corpo=corpo,
                                inicio=s.inicio, fim=corte, titulo_pdf=s.titulo_pdf))
            atual = None
        recentes: list[str] = []
        for i in range(corte, s.fim):
            ln = linhas[i].strip()
            if not ln or eh_expediente(ln):
                continue
            # Cartaz com texto em camadas (sombra): a mesma linha repetida
            # ("OUTUBRO" / "OUTUBRO", "MÊS DAS" / "MISSÕES" duas vezes) e
            # pedaço que é começo da linha seguinte ("UM" + "UM EM CRISTO").
            prox = linhas[i + 1].strip() if i + 1 < s.fim else ""
            if ln.lower() in recentes or (ln.isupper() and len(ln) < 12 and
                                          prox.upper().startswith(ln + " ")):
                if atual is not None:
                    atual.append(i)
                continue
            recentes = (recentes + [ln.lower()])[-4:]
            if _titulo_de_aviso(ln) and atual is not None and not atual[2] \
                    and atual[1] != "Avisos" and len((atual[1] + " " + ln).split()) <= 8:
                # título em 2+ linhas; sem repetir a palavra da junção
                ant_ws, ws_ = atual[1].split(), ln.split()
                if ant_ws and ws_ and ant_ws[-1].strip(",").lower() == ws_[0].strip(",").lower():
                    ws_ = ws_[1:]
                atual[1] = " ".join(ant_ws + ws_)
            elif _titulo_de_aviso(ln):
                atual = [i, ln, []]
                novas.append(atual)
            elif atual is None:
                atual = [i, "Avisos", [ln]]
                novas.append(atual)
            else:
                atual[2].append(ln)
            atual.append(i)  # última linha usada (cobertura da parte)
    out = []
    prefixo: list[str] = []
    prefixo_lin: list[int] = []
    pendente = None  # título sem texto: vai junto com o título seguinte
    for x in novas:
        if isinstance(x, list):
            i, tit, corpo, *usadas = x
            if pendente:
                usadas = usadas + [pendente[2] - 1]
                i, tit = pendente[0], (pendente[1] + " " + tit
                                       if tit != "Avisos" else pendente[1])
                pendente = None
            if not corpo:
                pendente = (i, tit, max([i] + usadas) + 1)
                continue
            # aviso de poucas palavras (anúncio solto: "Volume 1 Livro do
            # Catequizando") vai junto do aviso anterior
            if prefixo and corpo:
                corpo = prefixo + corpo
                usadas = list(usadas) + prefixo_lin
                i = min([i] + prefixo_lin)
                prefixo, prefixo_lin = [], []
            if len(" ".join(corpo)) < 60 and not (out and getattr(out[-1], "secao", "") == "aviso"):
                # primeiro aviso curto: vai para o começo do próximo aviso
                prefixo = ([tit] if tit != "Avisos" else []) + corpo
                prefixo_lin = [i] + list(usadas)
                continue
            if len(" ".join(corpo)) < 60 and out and getattr(out[-1], "secao", "") == "aviso":
                a_ = out[-1]
                extra = ([tit] if tit != "Avisos" else []) + corpo
                out[-1] = Sessao(secao="aviso", titulo=a_.titulo,
                                 texto=a_.texto + "\n" + "\n".join(extra),
                                 corpo=(a_.corpo + "\n" + "\n".join(extra)).strip(),
                                 inicio=a_.inicio, fim=max([a_.fim, i + 1] + [u + 1 for u in usadas]),
                                 titulo_pdf=a_.titulo_pdf)
                continue
            ws = tit.split()
            if len(ws) % 2 == 0 and ws[:len(ws) // 2] == ws[len(ws) // 2:]:
                tit = " ".join(ws[:len(ws) // 2])  # título impresso 2 vezes
            canon = tit.capitalize() if tit.isupper() else tit
            out.append(Sessao(secao="aviso", titulo=canon,
                              texto=tit + "\n" + "\n".join(corpo),
                              corpo="\n".join(corpo), inicio=i,
                              fim=max([i] + usadas) + 1,
                              titulo_pdf=tit))
        else:
            if pendente:
                # título sem texto antes de outra parte: é a frase final do
                # aviso anterior (ex.: "FREQUENTE ESSA ESCOLA!")
                k = next((n for n in range(len(out) - 1, -1, -1)
                          if out[n].secao == "aviso"), None)
                if k is not None:
                    a_ = out[k]
                    out[k] = Sessao(secao=a_.secao, titulo=a_.titulo,
                                    texto=a_.texto + "\n" + pendente[1],
                                    corpo=(a_.corpo + "\n" + pendente[1]).strip(),
                                    inicio=a_.inicio, fim=max(a_.fim, pendente[2]),
                                    titulo_pdf=a_.titulo_pdf)
                    pendente = None
            out.append(x)
    if prefixo:  # aviso curto sem outro aviso depois: fica como está
        out.append(Sessao(secao="aviso", titulo="Avisos", texto="\n".join(prefixo),
                          corpo="\n".join(prefixo), inicio=min(prefixo_lin),
                          fim=max(prefixo_lin) + 1, titulo_pdf=""))
    if pendente and out:  # título solto no fim: vira linha do último aviso
        ult = out[-1]
        out[-1] = Sessao(secao=ult.secao, titulo=ult.titulo,
                         texto=ult.texto + "\n" + pendente[1],
                         corpo=(ult.corpo + "\n" + pendente[1]).strip(),
                         inicio=ult.inicio, fim=max(ult.fim, pendente[2]),
                         titulo_pdf=ult.titulo_pdf)
    return out


def texto_da_secao(texto_limpo: str, secao: str) -> str | None:
    """Trecho EXATO da seção (cabeçalho até o próximo cabeçalho). None se não existir."""
    for s in dividir_em_secoes(texto_limpo):
        if s.secao == secao:
            return s.texto
    return None


def corpo_da_secao(texto_limpo: str, secao: str) -> str | None:
    """Corpo da seção sem a linha do cabeçalho (já sem espaços nas bordas)."""
    for s in dividir_em_secoes(texto_limpo):
        if s.secao == secao:
            return s.corpo or None
    return None


def mapear_bloco(titulo: str | None, tipo: str | None) -> str | None:
    """Mapeia um bloco do modelo para o id da seção do folheto, ou None se não
    houver seção correspondente ("fala fora do folheto").

    A decisão é sempre pelo TÍTULO (palavras-chave); o tipo é só um fallback
    para casos unambíguos. Um canto genérico sem título reconhecível retorna
    None (não inventamos seção).
    """
    baixo_t = (titulo or "").lower()
    for rgx, secao, _canon in _CABEÇALHOS_NUMERADOS:
        if re.search(r"^(?:" + rgx + r")", baixo_t):
            return secao
    # Divisores / antífonas aparecem como linha inteira: correspondência exata.
    for exato, secao, _canon in _DIVISORES_EXATOS:
        if baixo_t == exato:
            return secao
    baixo_tp = (tipo or "").lower()
    tipo_para_secao = {
        "primeira_leitura": "primeira_leitura",
        "segunda_leitura": "segunda_leitura",
        "salmo": "salmo",
        "salmo_responsorial": "salmo",
        "evangelho": "evangelho",
        "aclamacao": "aclamacao",
        "oracao": None,
        "dialogo": None,
        "creio": None,
        "canto": None,  # canto sem título reconhecível: não inventa seção
    }
    return tipo_para_secao.get(baixo_tp)


# ---------------------------------------------------------------------------
# Item 3 — referências bíblicas por regex, presas ao cabeçalho da seção
# ---------------------------------------------------------------------------

# Token de referência: colchetes (sem colchete interno) ou parênteses com até
# um nível de aninhamento (ex: (Lc 1,46-48... (R. Is 61,10b))).
# Sem quantificador aninhado: "(?:[^()]*|...)*" travava (backtracking
# exponencial) quando o folheto tinha "(" sem fechar num texto longo; a missa
# de 27/12/2026 ficou fora do ar com a montagem presa a 99% de CPU.
_REFERENCIA_TOKEN_RE = re.compile(
    r"\[[^\]]*\]|\((?:[^()]|\([^()]*\))*\)"
)
_REFERENCIA_INICIO_RE = re.compile(
    r"(?:Cf\.\s*)?(?:Gn|Ex|Lv|Nm|Dt|Jos|Jz|Rt|1Sm|2Sm|1Rs|2Rs|1Cr|2Cr|Esd|Ne|"
    r"Tb|Jd|Est|1Mc|2Mc|J[oó]|Sl|Prov|Pr|Ecl|Ct|Sab|Sb|Eclo|Is|Jr|Lm|Br|Ez|Dn|Os|Jl|"
    r"Am|Ob|Jn|Mq|Na|Hc|Sof|Sf|Ag|Zc|Ml|Mt|Mc|Lc|Jo|At|Rm|1Cor|2Cor|Gl|Ef|Fl|Cl|"
    r"1Ts|2Ts|1Tm|2Tm|Tt|Fm|Hb|Tg|1Pe|2Pe|1Pd|2Pd|1Jo|2Jo|3Jo|Jd|Ap)\s+\d",
    re.IGNORECASE,
)


def _desencaixa_referencia(tok: str) -> str:
    """Remove APENAS o wrapper externo ([] ou ()) do token, preservando parênteses
    internos (ex: [Sl 97(98),...] -> Sl 97(98),...)."""
    t = tok.strip()
    if t.startswith("[") and t.endswith("]"):
        return t[1:-1]
    if t.startswith("(") and t.endswith(")"):
        return t[1:-1]
    return t


def extrair_referencia_secao(texto_limpo: str, secao: str) -> str | None:
    """Extrai a referência bíblica (Sl/Mt/Mc/Lc/Jo/At/Rm/Gn/etc.) de uma seção.

    A referência é lida DIRETO do texto_limpo (entre parênteses ou colchetes
    que acompanham o cabeçalho da leitura). Nunca aceita a referência enviada
    pelo modelo. Retorna None se não houver referência exata.
    """
    texto = texto_da_secao(texto_limpo, secao) or ""
    for tok in _REFERENCIA_TOKEN_RE.findall(texto):
        t = _desencaixa_referencia(tok).strip()
        # parênteses em volta da referência inteira: "(Sl 102(103),1-2 (R. 8))"
        while t.startswith("(") and t.endswith(")") and t.count("(") == t.count(")"):
            t = t[1:-1].strip()
        if not t:
            continue
        if re.match(r"(?:L\.\s*e\s*M\.|L\.|M\.)\s*:", t):
            continue  # crédito de canto "(L.: ... | M.: ...)", não referência
        if _REFERENCIA_INICIO_RE.search(t):
            return t
    # Salmo com a referência sem o "Sl" ou com "SI" no lugar de "Sl"
    # ("84(85)", "[(114(116A),5.6; SI 115,10-11 (R. 114,9)]"): é salmo.
    # Devolve a referência tal como aparece no folheto: só acrescenta "Sl "
    # quando o próprio impresso já traz o prefixo; caso contrário "84(85)" não
    # bateria com o folheto-fonte na cobertura de referência.
    if secao and "salmo" in secao:
        for linha in texto.split("\n")[1:4]:
            m = re.match(r"^[\[(\s]*(?:S[lI]\s*)?(\d{1,3}\s*\(\d{1,3}[A-Z]?\).*?)[\])\s]*$", linha.strip())
            if m:
                ref = re.sub(r"\bSI\b", "Sl", m.group(1)).strip()
                ref += ")" * max(0, ref.count("(") - ref.count(")"))
                if re.search(r"\bS[lI]\s", linha.strip()):
                    return "Sl " + ref
                return ref
    # Referência impressa sem parênteses numa linha própria logo abaixo do
    # título: "Mt 13,1-23 (mais breve 13,1-9)".
    for linha in texto.split("\n")[1:4]:
        linha = linha.strip().lstrip("‘'’“")
        if _REFERENCIA_INICIO_RE.match(linha) and len(linha) <= 70:
            return linha
        # Parênteses desbalanceados no impresso: "(Sl 127,1-2.3.4-5 (R. cf. 1)"
        # (27/12/2026). Tira o "(" de abertura sobrando e fecha o que faltar.
        sem = linha.lstrip("[(").strip()
        if sem != linha and _REFERENCIA_INICIO_RE.match(sem) and len(sem) <= 90:
            while sem.endswith((")", "]")) and sem.count(")") + sem.count("]") > sem.count("(") + sem.count("["):
                sem = sem[:-1].rstrip()
            sem += ")" * max(0, sem.count("(") - sem.count(")"))
            return sem
    return None


# ---------------------------------------------------------------------------
# Ancoragem de blocos: substitui conteúdo pelo trecho EXATO da seção do PDF
# ---------------------------------------------------------------------------

# Campos de texto preenchidos por tipo de bloco ao ancorar. "texto" é o corpo
# exato da seção; refrao/estrofes são preenchidos por melhor esforço quando o
# corpo traz REFRÃO / estrofes numeradas.
_CAMPOS_POR_TIPO: dict[str, tuple[str, ...]] = {
    "salmo": ("texto", "refrao", "estrofes"),
    "salmo_responsorial": ("texto", "refrao", "estrofes"),
    "canto": ("texto", "refrao", "estrofes"),
    "canto_entrada": ("texto", "refrao", "estrofes"),
    "canto_final": ("texto", "refrao", "estrofes"),
    "canto_comunhao": ("texto", "refrao", "estrofes"),
    "canto_ofertorio": ("texto", "refrao", "estrofes"),
    "canto_de_entrada": ("texto", "refrao", "estrofes"),
    "canto_de_comunhao": ("texto", "refrao", "estrofes"),
    "canto_de_comunhão": ("texto", "refrao", "estrofes"),
    "oracao": ("texto",),
    "preces": ("texto",),
    "creio": ("texto",),
    "dialogo": ("texto",),
    "aclamacao": ("texto",),
    "antifona": ("texto",),
    "antifona_entrada": ("texto",),
    "antifona_comunhao": ("texto",),
}

def _sem_referencia(corpo: str) -> str:
    """Remove a primeira linha do corpo se for referência/postura '(...)' ou '[...]',
    devolvendo só o conteúdo litúrgico da leitura."""
    linhas = [l for l in corpo.split("\n") if l.strip()]
    if linhas and (linhas[0].lstrip().startswith(("(", "[", "Cf."))):
        return "\n".join(linhas[1:]).strip()
    return corpo


_SIGLA_FALANTE_RE = re.compile(r"^[PTLVR]\.\s*")


def _sem_sigla_inicial(texto: str) -> str:
    """Remove marcador de falante no início ("P. ", "T. ", "L. "...) para não
    disparar o validador ``^[PTLVR]\.\s*`` (sigla de falante dentro do texto)."""
    return _SIGLA_FALANTE_RE.sub("", texto or "", count=1)


# Número de intenção numerada ("1. Pelo Papa ..."). Usado para separar as
# preces amassadas num único turno do folheto em turnos próprios (falante L).
_PRECE_NUMERADA = re.compile(r"\s+(?=\d+\.\s)")


def _separar_preces(turnos: list[dict]) -> list[dict]:
    """Oração dos Fiéis: cada intenção numerada ("1. Pelo Papa...") vira um
    turno próprio (falante "L"). Sem isso, o pdf junta todas as intenções no
    turno da resposta do povo e o auditor marca CRÍTICA
    preces_amassadas_em_um_turno."""
    saida: list[dict] = []
    for t in turnos:
        partes = [p.strip() for p in _PRECE_NUMERADA.split(t.get("texto") or "")
                  if p.strip()]
        if len(partes) <= 1:
            saida.append(t)
            continue
        saida.append({"falante": t["falante"], "texto": partes[0]})
        for p in partes[1:]:
            saida.append({"falante": "L", "texto": p})
    return saida


def _corte_aviso_da_paroquia(corpo: str) -> str:
    """Corta do corpo de um canto/salmo o rodapé/aviso da paróquia que vem
    depois da letra (ex.: campanha vocacional, telefone de contato).

    Não é conteúdo litúrgico e, se ficar colado na última estrofe aberta, o
    validador de ``palavras coladas (camelCase)`` rejeita o campo ``estrofes``
    do Canto no banco (persistir_missa -> _ancorar_blocos_da_missa).
    Espelha o corte já feito na montagem (_bloco_dict, tipo canto).
    """
    linhas = corpo.split("\n")
    corte = None
    for i, linha in enumerate(linhas):
        t = linha.strip()
        if i > 0 and 4 <= len(t) <= 40 and t.isupper() and not t.startswith("REFR"):
            corte = i
            break
    if corte is not None:
        linhas = linhas[:corte]
    return "\n".join(linhas)


def _norm_linha_estrofe(s: str) -> str:
    """Remove barras de separador de verso do início/fim de uma linha (são
    artefatos da quebra do PDF) e espaços nas bordas. Barras internas são
    mantidas."""
    s = (s or "").strip()
    while s.startswith("/"):
        s = s[1:].strip()
    while s.endswith("/"):
        s = s[:-1].strip()
    return s


def _parse_refrao_estrofes(corpo: str) -> tuple[list[str], list[list[str]]]:
    """Extrai (refrao, estrofes) do corpo de uma seção de canto/salmo.

    Reconhece "REFRÃO: ..." e estrofes iniciadas por "N. ", agrupando as
    linhas de continuação (sem número) na estrofe em aberto. Barras de
    separador de verso no início/fim de linha são removidas.
    """
    refrao: list[str] = []
    estrofes: list[list[str]] = []
    linhas = corpo.split("\n")
    estrofe_atual: list[str] | None = None
    em_refrao = False
    ref_linhas: list[str] = []
    bruta_anterior = ""
    for linha in linhas:
        m = re.match(r"REFR[ÃA]O\s*:\s*(.+)", linha, re.IGNORECASE)
        if m:
            em_refrao = True
            estrofe_atual = None
            resto = m.group(1).strip()
            if resto:
                ref_linhas.append(_norm_linha_estrofe(resto))
            continue
        if em_refrao:
            if re.match(r"^\s*\d+\.\s+", linha):
                # Uma linha numerada encerra o refrão e INICIA a próxima estrofe:
                # não pode ser descartada (caso real: "2. Mais que a aurora...").
                em_refrao = False
                estrofe_atual = None
                # deixa a linha ser processada pelo bloco de estrofe abaixo (m2)
            elif not linha.strip():
                em_refrao = False
                estrofe_atual = None
                continue
            elif linha.strip():
                ref_linhas.append(_norm_linha_estrofe(linha.strip()))
                continue
        if not linha.strip():
            continue
        m2 = re.match(r"^\s*\d+\.\s+(.+)", linha)
        if m2:
            estrofe_atual = [_norm_linha_estrofe(m2.group(1))]
            estrofes.append(estrofe_atual)
            bruta_anterior = m2.group(1)
            continue
        if linha.strip() and estrofe_atual is not None:
            atual = linha.strip()
            # Regra global: no canto com barras ("verso / verso"), a barra é
            # que separa os versos; quebra de linha SEM barra é só a largura
            # da coluna do PDF ("vinde com eles a" + "Belém!") e a linha
            # continua o mesmo verso.
            if ("/" in bruta_anterior or "/" in atual) \
                    and not re.search(r"[/*]\s*$", bruta_anterior) \
                    and not atual.startswith("/"):
                estrofe_atual[-1] = (estrofe_atual[-1] + " "
                                     + _norm_linha_estrofe(atual)).strip()
            else:
                estrofe_atual.append(_norm_linha_estrofe(atual))
            bruta_anterior = atual
    if ref_linhas:
        refrao = [" ".join(ref_linhas)]
    return refrao, estrofes


def _campos_texto_da_secao(sessao: Sessao, tipo: str | None) -> dict:
    """Campos de texto preenchidos com o trecho EXATO da seção do PDF.

    Usa o ``tipo`` do ESQUEMA Pydantic (leitura, salmo, canto, oracao,
    dialogo, aclamacao, antifona), não o id da seção.
    """
    # Rodapé/aviso da paróquia depois do canto não é conteúdo litúrgico: corta
    # antes de gerar refrão/estrofes/texto, para que o validador de camelCase
    # do Canto não rejeite o campo `estrofes` na re-anconagem da persistência.
    corpo = _corte_aviso_da_paroquia(sessao.corpo)
    tipo_key = (tipo or "").lower()
    if tipo_key == "leitura":
        return {"introducao": _sem_sigla_inicial(_sem_referencia(corpo))}
    if tipo_key == "dialogo":
        return {
            "turnos": [
                {"falante": t["falante"], "texto": t["texto"]}
                for t in _extrair_turnos(corpo.split("\n"))
            ]
        }
    if tipo_key == "aclamacao":
        return {"refrao": ["Aleluia"], "versiculo": _sem_sigla_inicial(corpo)}
    if tipo_key == "antifona":
        return {"texto": _sem_sigla_inicial(corpo)}
    campos_def = _CAMPOS_POR_TIPO.get(tipo_key, ("texto",))
    campos: dict = {}
    if "texto" in campos_def:
        campos["texto"] = _sem_sigla_inicial(corpo)
    if "refrao" in campos_def or "estrofes" in campos_def:
        refrao, estrofes = _parse_refrao_estrofes(corpo)
        if "refrao" in campos_def:
            campos["refrao"] = [_sem_sigla_inicial(r) for r in refrao]
        if "estrofes" in campos_def:
            campos["estrofes"] = [[_sem_sigla_inicial(l) for l in est] for est in estrofes]
    return campos


def ancorar_blocos(texto_limpo: str, blocos: list[dict]) -> list[dict]:
    """Substitui o conteúdo de cada bloco pelo trecho EXATO da seção do PDF.

    Cada bloco de entrada deve trazer ``titulo`` (e/ou ``tipo``) para ser
    mapeado a uma seção. Blocos sem seção correspondente são removidos
    ("fala fora do folheto"). Blocos com seção mas sem corpo no PDF (canto
    só título) são mantidos só com o título. A referência bíblica (leituras e
    salmo) vem do texto_limpo por regex (item 3), nunca do modelo.

    Todos os campos de texto vêm do PDF: campos herdados do modelo (texto,
    introducao, conclusao, resposta, refrao, estrofes, versiculos, turnos)
    são descartados para não deixar palavras fora do fonte.
    """
    secoes = dividir_em_secoes(texto_limpo)
    secao_por_texto = {s.secao: s for s in secoes}
    # Índice por título (exato, normalizado) para ancorar blocos cuja seção não
    # é reconhecível por palavra-chave (ex.: avisos da comunidade). Um bloco cujo
    # título não casa com nenhuma seção do PDF continua sendo removido
    # ("fala fora do folheto"): o índice só aproxima, nunca inventa seção.
    secao_por_titulo = {
        _normalizar_linha(s.titulo_pdf or s.titulo).lower(): s for s in secoes
    }
    out: list[dict] = []
    for bloco in (blocos or []):
        if not isinstance(bloco, dict):
            continue
        secao = mapear_bloco(bloco.get("titulo"), bloco.get("tipo"))
        sessao = secao_por_texto.get(secao) if secao is not None else None
        if sessao is None:
            # Fallback: casar pelo título exato com uma seção do PDF.
            sessao = secao_por_titulo.get(
                _normalizar_linha(bloco.get("titulo") or "").lower()
            )
            if sessao is None:
                continue  # fala fora do folheto: removido
            secao = sessao.secao
        corrigido = {
            "ordem": bloco.get("ordem"),
            "tipo": bloco.get("tipo"),
            "titulo": bloco.get("titulo"),
            "categoria": bloco.get("categoria"),
            "numero_folheto": bloco.get("numero_folheto"),
            "postura": bloco.get("postura"),
            "referencia": bloco.get("referencia"),
            "subtitulo": bloco.get("subtitulo"),
            "texto_exato_pdf": sessao.corpo,
        }
        corrigido["secao"] = secao
        campos = _campos_texto_da_secao(sessao, bloco.get("tipo"))
        if bloco.get("tipo") == "dialogo" and secao == "preces":
            # O folheto imprime todas as intenções numa só linha/turno; o
            # auditor pós-persistência marca CRÍTICA preces_amassadas_em_um_turno.
            # Separa cada intenção num turno próprio (mesmo critério da fase2).
            campos["turnos"] = _separar_preces(campos["turnos"])
        corrigido.update(campos)
        # Referência bíblica vem do PDF (item 3) para leitura/salmo/evangelho/aclamacao.
        if bloco.get("tipo") in ("leitura", "primeira_leitura", "segunda_leitura",
                                 "evangelho", "salmo", "salmo_responsorial", "aclamacao"):
            ref = extrair_referencia_secao(texto_limpo, secao)
            corrigido["referencia"] = ref if ref else ""
        out.append(corrigido)
    return out


# Linhas de CARTAZ/aviso deste folheto (definidas no começo de cada montagem):
# impressas numa família de fonte que o rito não usa. 29/12/2026, conferência
# palavra por palavra: "Clube Vocacional / Rapazes de 10 a 16 anos" (OrandaBT,
# Swiss721) entrava na última estrofe do Canto Final em 14 missas.
_LINHAS_CARTAZ: set[str] = set()
_ESTILO_LINHA: dict[str, tuple] = {}


def _chave_linha(t: str) -> str:
    return re.sub(r"[^0-9a-zà-ÿ]", "", (t or "").lower())[:40]


def definir_linhas_de_cartaz(pdf_bytes: bytes | None) -> set[str]:
    """Família de fonte do rito = as usadas nas páginas 2 até 3/4 do folheto
    (sem a capa). Linha cuja fonte é de outra família é de cartaz/aviso."""
    global _LINHAS_CARTAZ
    _LINHAS_CARTAZ = set()
    _ESTILO_LINHA.clear()
    if not pdf_bytes:
        return _LINHAS_CARTAZ
    try:
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return _LINHAS_CARTAZ
    paginas = []
    for pagina in doc:
        lns = []
        for bloco in pagina.get_text("dict").get("blocks", []):
            for ln in bloco.get("lines", []):
                spans = [sp for sp in ln.get("spans", []) if sp["text"].strip()]
                if not spans:
                    continue
                sp_m = max(spans, key=lambda sp: len(sp["text"]))
                fam = re.split(r"[-,]", sp_m["font"])[0]
                txt = "".join(sp["text"] for sp in spans)
                _ESTILO_LINHA.setdefault(_chave_linha(txt), (sp_m["font"], round(sp_m["size"])))
                lns.append((txt, fam))
        paginas.append(lns)
    doc.close()
    n = len(paginas)
    if n < 4:
        return _LINHAS_CARTAZ
    do_rito = {fam for pg in paginas[1:max(2, (3 * n) // 4)] for _t, fam in pg}
    for pg in paginas:
        for t, fam in pg:
            k = _chave_linha(t)
            if fam not in do_rito and len(k) >= 3:
                _LINHAS_CARTAZ.add(k)
    # linha igual a uma linha do rito nunca é de cartaz
    do_rito_txt = {_chave_linha(t) for pg in paginas[1:max(2, (3 * n) // 4)] for t, f in pg
                   if f in do_rito}
    _LINHAS_CARTAZ -= do_rito_txt
    return _LINHAS_CARTAZ


def estilo_da_linha(linha: str) -> tuple | None:
    """(fonte, tamanho) com que a linha foi impressa, se conhecida."""
    k = _chave_linha(linha)
    if k in _ESTILO_LINHA:
        return _ESTILO_LINHA[k]
    # linha juntada na extração: vale o estilo da linha do PDF que a começa
    melhor = None
    for kk, st in _ESTILO_LINHA.items():
        if len(kk) >= 15 and k.startswith(kk) and (melhor is None or len(kk) > len(melhor[0])):
            melhor = (kk, st)
    return melhor[1] if melhor else None


def _cartaz_aqui(linhas: list[str], i: int, fim: int) -> bool:
    """Começo de quadro de cartaz no FIM do folheto (só é chamado nas partes
    finais: Canto Final, Bênção, Antífona Mariana, Leituras da Semana)."""
    return eh_cartaz(linhas[i])


def eh_cartaz(linha: str) -> bool:
    k = _chave_linha(linha)
    return len(k) >= 3 and k in _LINHAS_CARTAZ


def titulos_pela_tipografia(pdf_bytes: bytes) -> set[str]:
    """Linhas impressas com o estilo dos TÍTULOS do folheto.

    O estilo de título é o (fonte, tamanho, cor) das linhas que o código já
    reconhece como cabeçalho numerado (3 ou mais). Toda outra linha curta no
    mesmo estilo é um título também, mesmo que o nome seja novo. Se esse
    estilo for o mesmo do texto comum (folhetos de São Paulo), não usa nada.
    """
    try:
        import fitz
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return set()
    linhas: list[tuple[str, tuple]] = []
    for pagina in doc:
        for bloco in pagina.get_text("dict").get("blocks", []):
            for ln in bloco.get("lines", []):
                spans = [sp for sp in ln.get("spans", []) if sp["text"].strip()]
                if not spans:
                    continue
                texto = _normalizar_linha("".join(sp["text"] for sp in spans))
                sp0 = spans[0]
                linhas.append((texto, (sp0["font"], round(sp0["size"]), sp0["color"])))
    doc.close()
    from collections import Counter
    estilos = Counter(st for t, st in linhas
                      if _LINHA_NUMERADA.match(t) and _classificar(t))
    titulo = {st for st, n in estilos.items() if n >= 3}
    if not titulo:
        return set()
    comum = Counter(st for _t, st in linhas).most_common(1)[0][0]
    titulo.discard(comum)
    saida = set()
    for t, st in linhas:
        if st in titulo and len(t) <= 70 and not _classificar(t) \
                and not re.match(r"^(\(|\d|[A-Z][a-z]{0,4}\.\s)", t):
            saida.add(t)
    return saida
