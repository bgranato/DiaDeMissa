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
    for exato, secao, _canon in _DIVISORES_EXATOS:
        if baixo == exato:
            return secao
    return None


def dividir_em_secoes(texto_limpo: str) -> list[Sessao]:
    """Divide ``texto_limpo`` em seções pelos cabeçalhos do folheto.

    Cada seção vai do seu cabeçalho até (mas não incluindo) o próximo
    cabeçalho. Divisores sem corpo (Ritos Iniciais etc.) geram seção com
    ``corpo`` vazio.
    """
    linhas = texto_limpo.split("\n")
    limites: list[tuple[int, str]] = []  # (índice da linha, id da seção)
    for i, linha in enumerate(linhas):
        secao = _classificar(linha)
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
        canon = next((c for _r, _s, c in _CABEÇALHOS if _s == secao), titulo_exib)
        secoes.append(
            Sessao(secao=secao, titulo=canon, texto=trecho, corpo=corpo,
                   inicio=inicio, fim=fim, titulo_pdf=titulo_exib.strip())
        )
    return secoes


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
_REFERENCIA_TOKEN_RE = re.compile(
    r"\[[^\]]*\]|\((?:[^()]*|\([^()]*\))*\)"
)
_REFERENCIA_INICIO_RE = re.compile(
    r"(?:Cf\.\s*)?(?:Gn|Ex|Lv|Nm|Dt|Jos|Jz|Rt|1Sm|2Sm|1Rs|2Rs|1Cr|2Cr|Esd|Ne|"
    r"Tb|Jd|Est|1Mc|2Mc|J[oó]|Sl|Prov|Ecl|Ct|Sab|Eclo|Is|Jr|Lm|Ez|Dn|Os|Jl|"
    r"Am|Ob|Jn|Mq|Na|Hc|Sof|Ag|Zc|Ml|Mt|Mc|Lc|Jo|At|Rm|1Cor|2Cor|Gl|Ef|Fl|Cl|"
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
        if not t:
            continue
        if re.match(r"(?:L\.\s*e\s*M\.|L\.|M\.)\s*:", t):
            continue  # crédito de canto "(L.: ... | M.: ...)", não referência
        if _REFERENCIA_INICIO_RE.search(t):
            return t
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
            continue
        if linha.strip() and estrofe_atual is not None:
            estrofe_atual.append(_norm_linha_estrofe(linha.strip()))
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
    secao_por_texto = {s.secao: s for s in dividir_em_secoes(texto_limpo)}
    out: list[dict] = []
    for bloco in (blocos or []):
        if not isinstance(bloco, dict):
            continue
        secao = mapear_bloco(bloco.get("titulo"), bloco.get("tipo"))
        if secao is None:
            continue  # fala fora do folheto: removido
        sessao = secao_por_texto.get(secao)
        if sessao is None:
            continue  # seção declarada mas ausente no PDF: removido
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
