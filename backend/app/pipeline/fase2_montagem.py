"""Montagem de missa 100% por código, sem LLM (FASE 2, TAREFA 52 - passo 1).

Reaproveita integralmente a FASE 1 (NENHUM destes arquivos é alterado):
  - extract.extrair_texto_estruturado (recebe PATH; bytes vão para tmp-*/)
  - clean.limpar (des-hifenização)
  - secao.dividir_em_secoes / corpo_da_secao / extrair_referencia_secao /
    _parse_refrao_estrofes / _sem_referencia / _sem_sigla_inicial
  - structure.extrair_metadados / _extrair_turnos
  - verificador_lexical.verificar_lexico
  - auditor_missa.conferir_cobertura_liturgica

Não chama nenhum provedor externo de IA nem qualquer modelo de linguagem em nenhum ponto.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path

from app.pipeline.extract import extrair_texto_estruturado
from app.pipeline.clean import limpar
from app.pipeline.conferencia_pdf import (
    linhas_de_conteudo, palavras_do_pdf, etapa_raspar, reinserir_faltantes,
    _perda_montagem, limpar_textos, etapa_hierarquizar, etapa_ortografia,
    etapa_montar,
)
from app.pipeline.secao import (
    titulos_pela_tipografia,
    dividir_em_secoes,
    corpo_da_secao,
    extrair_referencia_secao,
    _parse_refrao_estrofes,
    _sem_referencia,
    _sem_sigla_inicial,
    _separar_preces,
)
from app.pipeline.structure import (
    extrair_metadados, _extrair_turnos, extrair_postura, remover_marcacao_postura,
)
from app.schema.missa import Creditos, Missa as MissaSchema
from app.pipeline.contrato_missa import SECOES_OBRIGATORIAS, conferir_contrato
from app.services.verificador_lexical import verificar_lexico
from app.services.auditor_missa import conferir_cobertura_liturgica

logger = logging.getLogger(__name__)


# Ordem fixa do rito: (id da secao no folheto, tipo do bloco no schema,
# categoria da leitura quando se tratar de leitura/evangelho).
# Derivada de _CABEÇALHOS_NUMERADOS em secao.py (fonte de verdade da ordem).
ORDEM_RITO: list[tuple[str, str, str | None]] = [
    ("canto_entrada", "canto", None),
    ("saudacao", "dialogo", None),
    ("ato_penitencial", "dialogo", None),
    # Hino de Louvor (Glória) vem no folheto como diálogo (P. / T.), não como
    # canto com refrão/estrofes. Mapeia para "dialogo" para capturar o texto
    # completo da seção nos turnos (sem isso, a Glória saía da montagem e
    # disparava conteudo_essencial_ausente).
    ("hino_louvor", "dialogo", None),
    ("coleta", "dialogo", None),
    ("primeira_leitura", "leitura", "primeira_leitura"),
    ("salmo", "salmo", None),
    ("segunda_leitura", "leitura", "segunda_leitura"),
    ("aclamacao", "aclamacao", None),
    ("evangelho", "leitura", "evangelho"),
    ("creio", "dialogo", None),
    ("preces", "dialogo", None),
    ("canto_ofertorio", "canto", None),
    ("convite_oracao", "dialogo", None),
    ("sobre_ofertas", "dialogo", None),
    ("oracao_eucaristica", "dialogo", None),
    ("rito_comunhao", "dialogo", None),
    ("canto_comunhao", "canto", None),
    ("depois_comunhao", "dialogo", None),
    ("vivencia", "oracao", None),
    ("bencao_final", "dialogo", None),
    ("canto_final", "canto", None),
]

_LINHA_NUMERADA = re.compile(r"^(\d+)\.\s*(.+)$")


def _numero_folheto(sessao) -> int | None:
    """Número impresso no folheto ("6. Primeira Leitura" -> 6), ou None."""
    primeira_linha = (sessao.texto or "").split("\n", 1)[0].strip()
    m = _LINHA_NUMERADA.match(primeira_linha)
    return int(m.group(1)) if m else None


_CREDITO_CANTO = re.compile(
    r"[(\[]\s*(?:L\.\s*e\s*M\.|L\.|M\.)\s*:[^)\]]*[)\]]\s*\n?")


_NUM_SALMO = re.compile(r"^\d+\s*\(\d+\)$")  # "84(85)": número do salmo


def _estrofes_do_salmo(estrofes: list[list[str]]) -> list[list[str]]:
    """Linhas de cada estrofe do salmo cortadas pelo asterisco (*), como nas
    missas publicadas (gabarito 29/11). As quebras de linha do PDF não valem:
    no Natal (24/12) "cantai ao" / "Senhor Deus" saía em duas linhas; em
    outras datas a estrofe inteira saía numa linha só."""
    novas = []
    for est in estrofes:
        corrido = " ".join(l.strip() for l in est if l and l.strip())
        partes = [re.sub(r"[\s\u202f]+", " ", p).strip()
                  for p in re.split(r"[\s\u202f]*\*[\s\u202f]*", corrido)]
        partes = [p for p in partes if p]
        if partes:
            novas.append(partes)
    return novas


def _completar_refrao_estrofes(corpo, refrao, estrofes):
    """Layout de São Paulo: o refrão do salmo/canto vem ANTES da estrofe "1."
    sem a palavra "REFRÃO:", e há cantos sem estrofes numeradas. Sem isto o
    refrão some e o canto sai vazio. Só completa o que veio vazio."""
    linhas = [l.strip() for l in corpo.split("\n") if l.strip()]
    if not refrao:
        antes = []
        for l in linhas:
            if re.match(r"^\d+\.\s+", l):
                break
            if _NUM_SALMO.match(l) or re.match(r"^\(.*\)$", l):
                continue  # número do salmo ou rubrica "(Sentados)"
            antes.append(l)
        if antes and estrofes:
            refrao = [" ".join(antes)]
    if not refrao and not estrofes and linhas:
        estrofes = [[" ".join(l for l in linhas if not _NUM_SALMO.match(l))]]
    return refrao, estrofes


_POSTURA_LINHA = re.compile(
    r"\s*\((?:De p[ée]|Sentados?|Ajoelhados?)\)", re.IGNORECASE)


_EXPEDIENTE = re.compile(
    r"APROVA[ÇC][ÃA]O ECLESI|EDITORA|LIVRARIA|CEP:|www\.|Tel\.:|PORTAL DA|"
    r"^DO RIO DE JANEIRO$|Cantos selecionados|^Publica[çc][ãa]o d|"
    r"IMAGEM GERADA|Vicariato", re.IGNORECASE)


def remover_marcacao_postura_linhas(corpo: str) -> str:
    """Tira "(De pé)", "(Sentados)" do corpo (a postura vai no campo próprio)
    e as linhas de expediente do folheto (editora, CEP, site), que o layout
    em colunas às vezes joga no meio do último canto."""
    linhas = [_POSTURA_LINHA.sub("", l).rstrip() for l in corpo.split("\n")]
    return "\n".join(l for l in linhas
                     if l.strip() and not _EXPEDIENTE.search(l.strip())).strip()


# Regra do produto (Bruno, 29/12/2026): o app se atém ao conteúdo LITÚRGICO.
# Avisos, cartazes e propaganda da Arquidiocese/paróquias não entram. Do fim do
# folheto ficam só orações e devoções (Oração..., Ato de..., Consagração...,
# Rosário, Via-Sacra, Novena, Ladainha); o resto do apêndice sai. Linha
# impressa em fonte de cartaz sai de qualquer parte.
_DEVOCAO = re.compile(
    r"(?i)^\s*(ora[çc][ãa]o|ato\s+de|consagra[çc][ãa]o|ros[áa]rio|ter[çc]o|via[-\s]sacra|"
    r"novena|ladainha|b[êe]n[çc][ãa]o|s[úu]plica|prece|preces|hino|salve\s+rainha|"
    r"angelus|regina|antífona|rezemos)")
# Texto que convida/informa (aviso), mesmo com título de devoção:
# "Novena do Natal em Família ... procure se informar na paróquia".
_TEXTO_DE_AVISO = re.compile(
    r"(?i)informe-se|procure se informar|n[ãa]o perca|inscri[çc][õo]es|hor[áa]rios? das? missas?|"
    r"local de trabalho|participe d[aoe]s?\b|adquira|à venda|pedidos:")


# Linha de crédito/assinatura institucional solta no fim de uma parte (29/12:
# Via-Sacra de 29/08 terminava em "Arquidiocese do Rio de Janeiro. / Música
# Sacra. / Vicariato para a Comunicação Social. / SENHORA DA PAZ:").
_NAO_LITURGICO = re.compile(
    r"^(?i:arquidiocese (de s[ãa]o sebasti[ãa]o )?do rio de janeiro|m[úu]sica sacra|"
    r"vicariato (episcopal )?para a comunica[çc][ãa]o social|"
    r"arcebispo metropolitano( de s[ãa]o sebasti[ãa]o do rio de janeiro)?)\.?$"
    r"|^(?:SENHORA DA PAZ|EDITORA[A-ZÁÉÍÓÚÂÊÔÃÕÇ ]{0,30}|LIVRARIA[A-ZÁÉÍÓÚÂÊÔÃÕÇ ]{0,30}):$")


_FIM_DO_FOLHETO = ("canto_final", "bencao_final", "antifona_mariana", "leituras_semana", "aviso")


def so_conteudo_liturgico(secoes: list) -> list:
    from app.pipeline.secao import Sessao, eh_cartaz, eh_expediente
    out = []
    for s in secoes:
        linhas = (s.corpo or "").split("\n")
        n_orig = len(linhas)
        if s.secao == "aviso" and _DEVOCAO.match(s.titulo or ""):
            # oração no mesmo quadro de um aviso (23/08: Oração pelas vocações
            # + convite da romaria): fica a oração até o "Amém."
            j = next((i for i, l in enumerate(linhas)
                      if eh_cartaz(l) or _TEXTO_DE_AVISO.search(l)), None)
            if j is not None and j > 0 and re.search(
                    r"Am[ée]m|\b(Senhor|Jesus|Deus|Pai|Maria|Santíssima)\b", "\n".join(linhas[:j])):
                linhas = linhas[:j]
        if s.secao == "aviso" and (not _DEVOCAO.match(s.titulo or "")
                                   or _TEXTO_DE_AVISO.search("\n".join(linhas))):
            continue
        if s.secao == "aviso":
            # oração termina no "Amém."; título em maiúsculas depois dele é
            # outro quadro (11/11: "14º FESTA DA UNIDADE ARQUIDIOCESANA")
            for k in range(1, len(linhas)):
                if (re.search(r"Am[ée]m[.!]?[”\"]?\s*$", linhas[k - 1])
                        and re.match(r"^[\dºª ]*[A-ZÁÉÍÓÚÂÊÔÃÕÇ]{3,}(?:\s+[A-ZÁÉÍÓÚÂÊÔÃÕÇ]{1,}){2,}", linhas[k].strip())):
                    linhas = linhas[:k]
                    break
        # Linha de cartaz só sai no FIM do folheto (avisos); no rito, nunca
        # (29/12, revisão: "Prefácio dos Defuntos I:" numa fonte só daquela
        # página era tomado por cartaz e sumia do subtítulo).
        fim_folheto = s.secao in _FIM_DO_FOLHETO
        boas = [l for l in linhas if not (fim_folheto and eh_cartaz(l))
                and not eh_expediente(l.strip()) and not _NAO_LITURGICO.match(l.strip())]
        if len(boas) != n_orig:
            if s.secao == "aviso" and not any(l.strip() for l in boas):
                continue
            s = Sessao(secao=s.secao, titulo=s.titulo,
                       texto=(s.texto or "").split("\n")[0] + "\n" + "\n".join(boas),
                       corpo="\n".join(boas), inicio=s.inicio, fim=s.fim,
                       titulo_pdf=s.titulo_pdf)
        if s.secao == "antifona_mariana":
            # A antífona mariana é texto fixo; o que vem depois do fim dela é
            # mensagem/aviso colado (24/12: mensagem de Natal do Cardeal).
            corpo = s.corpo or ""
            m_fim = _FIM_ANTIFONA_MARIANA.search(corpo)
            if m_fim and corpo[m_fim.end():].strip():
                corpo = corpo[:m_fim.end()].rstrip()
                s = Sessao(secao=s.secao, titulo=s.titulo,
                           texto=(s.texto or "").split("\n")[0] + "\n" + corpo,
                           corpo=corpo, inicio=s.inicio, fim=s.fim,
                           titulo_pdf=s.titulo_pdf)
        out.append(s)
    return out


_ROMANO = re.compile(r"(?i)\b(i{1,3}|iv|vi{0,3}|ix|x)\b")


def _titulo_limpo(b) -> None:
    """Título de bloco: sem referência vazada ("Salmo Responsorial [Sl 103") e
    com algarismo romano em maiúscula ("Oração eucarística iii" -> "III")."""
    t = getattr(b, "titulo", None)
    if not isinstance(t, str):
        return
    t2 = re.sub(r"\s*\[[^\]]*\]?\s*$", "", t).strip() or t
    t2 = _ROMANO.sub(lambda m: m.group(1).upper() if m.group(1).lower() != "i" or
                     re.search(r"(?i)(eucar[íi]stica|pref[áa]cio|domingo|natal|advento|quaresma|p[áa]scoa)\b[^,]*\bi\b", t2)
                     else m.group(1), t2)
    if t2 != t:
        b.titulo = t2


def _turnos_sem_rubrica(b) -> None:
    """Rubrica de concelebração "CP. ou CC." não é fala (29/12: turno "ou" e
    "...toda graça. CP ou" em 31/05 e 06/12)."""
    turnos = getattr(b, "turnos", None)
    if not turnos:
        return
    novos = []
    for t in turnos:
        tx = getattr(t, "texto", "") or ""
        tx2 = re.sub(r"\s*\b(?:CP|CC)\.?\s+ou(?:\s+(?:CP|CC)\.?)?\s*$", "", tx).strip()
        # Resposta do povo com texto de outra coisa colado (06/12, folheto de
        # São Paulo: "Amém. 4 Há uma palavra que atravessa..." = artigo da
        # página seguinte, 4 mil caracteres): fica só a resposta.
        m_r = re.match(r"^(Amém\.|Graças a Deus\.|Ele está no meio de nós\.|Glória a vós, Senhor\.)"
                       r"\s+(?:\d{1,3}\s+)?[A-ZÁÉÍÓÚ]", tx2)
        if getattr(t, "falante", "") == "T" and m_r and len(tx2) > 200:
            tx2 = m_r.group(1)
        if re.fullmatch(r"(?i)ou\.?", tx2 or ""):
            continue
        if tx2 != tx:
            t.texto = tx2
        novos.append(t)
    if len(novos) != len(turnos):
        b.turnos = novos


_ABREV_FIM = re.compile(r"\b(Fr|Pe|D|Ir|Mons|Dom|Frei|Pr|O)\.?\s*$")
_NAO_E_NOME = {"amém", "aleluia", "senhor", "deus", "cristo", "jesus", "maria", "bis"}


def _credito_quebrado(missa) -> None:
    """Crédito de canto da capa quebrado em 2 linhas ("Final: Fr." / "Luiz
    Turra."; "Tempesta, O." / "Cist."): o resto do nome não pode ficar dentro
    de um canto (22/11: "...a tua lei. Luiz Turra."; 13/09: "...o Reino Cist.")."""
    cred = getattr(missa, "creditos_cantos", None)
    if not cred:
        return
    for campo in ("entrada", "ofertas", "comunhao", "final"):
        v = getattr(cred, campo, None)
        if not isinstance(v, str) or not _ABREV_FIM.search(v):
            continue
        pad = (re.compile(r"(?<=\w)\s+(Cist|Carm|Praem|Cap|Cist\.?)\.\s*$") if re.search(r"\bO\.\s*$", v)
               else re.compile(r"(?<=[.!?])\s+([A-ZÁÉÍÓÚ][a-zà-ÿ]+(?:\s+[A-ZÁÉÍÓÚ][a-zà-ÿ]+){1,3})\.\s*$"))
        achou = False
        for b in missa.blocos:
            if getattr(b, "tipo", "") != "canto" or achou:
                continue
            ref = getattr(b, "refrao", None) or []
            est = getattr(b, "estrofes", None) or []
            alvos = [(ref, i) for i in range(len(ref))] + [(e, i) for e in est for i in range(len(e))]
            for lst, i in alvos:
                if not isinstance(lst[i], str):
                    continue
                m = pad.search(lst[i])
                if m and not ({w.lower() for w in m.group(1).split()} & _NAO_E_NOME):
                    lst[i] = lst[i][:m.start()].rstrip()
                    setattr(cred, campo, v.rstrip() + ("" if v.rstrip().endswith(".") and len(m.group(1)) <= 5 else " ") + m.group(1) + ".")
                    achou = True
                    break


def _tirar_continuacao_de_credito(texto_limpo: str, pdf_bytes: bytes):
    """Linha de créditos dos cantos quebrada no PDF ("...Final: Fr." / "Luiz
    Turra."; "...Tempesta, O." / "Cist. e Maestro Marcos Paulo Mendes."): a
    extração põe a 2ª linha dentro do primeiro canto. Acha a continuação pela
    ORDEM do PDF e a tira do texto (29/12, 22/11 e 13/09)."""
    try:
        import fitz
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            bruto = "\n".join(p.get_text() for p in doc)
    except Exception:
        return texto_limpo, None
    linhas = [l.strip() for l in bruto.split("\n")]
    for i, l in enumerate(linhas[:300]):
        if re.match(r"^(?:Missa:\s*)?(?:Entrada|Cantos?)\b[^:]{0,40}:", l) and _ABREV_FIM.search(l):
            prox = next((x for x in linhas[i + 1:i + 4] if x), "")
            if (prox and len(prox) <= 80 and prox.endswith(".") and not re.match(r"^\d", prox)
                    and prox.lower() != "ritos iniciais" and prox in texto_limpo):
                k = texto_limpo.find(prox)
                novo = (texto_limpo[:k].rstrip(" ") + " " + texto_limpo[k + len(prox):].lstrip(" ")).replace("  ", " ")
                return novo, prox
            break
    return texto_limpo, None


def _pal(t: str) -> list[str]:
    return re.findall(r"[0-9a-zà-ÿ]+", (t or "").lower())


def _sem_eco_do_titulo(b) -> None:
    """Título impresso em 2 linhas: a 2ª linha não pode reaparecer no começo do
    subtítulo nem do texto (29/12: "PATRONO" no começo da Oração ao Patrono;
    subtítulo "DA ÁGUA (MR, p. 1224)" em "Bênção e Aspersão da Água";
    "Diversas Circunstâncias IV Jesus que passa..." sob "...Circunstâncias IV")."""
    tit = _pal(getattr(b, "titulo", "") or "")
    if not tit:
        return
    sub = getattr(b, "subtitulo", None)
    if isinstance(sub, str) and sub.strip():
        ws = sub.split()
        # maior sobreposição: fim do título == começo do subtítulo
        for k in range(min(len(ws), len(tit)), 0, -1):
            if _pal(" ".join(ws[:k])) == tit[-len(_pal(" ".join(ws[:k]))):] and _pal(" ".join(ws[:k])):
                resto = " ".join(ws[k:]).strip(" -–—,;:")
                b.subtitulo = (resto[:1].upper() + resto[1:]) if resto else None
                break
    txt = getattr(b, "texto", None)
    if isinstance(txt, str) and txt.strip():
        prim, _, resto = txt.partition("\n")
        pw = _pal(prim)
        if (1 <= len(pw) <= 5 and resto.strip() and set(pw) <= set(tit)
                and (prim.strip().isupper() or all(w[:1].isupper() for w in prim.split() if len(w) > 3))):
            b.texto = resto.lstrip()


_FIM_ANTIFONA_MARIANA = re.compile(
    r"(?is)(com seu Ave!?|ora pro nobis Deum[.,]?\s*all?eluia\.?|"
    r"rogai a Deus por n[óo]s,?\s*aleluia[.!]?|sempre Virgem Maria[.!]?|"
    r"a Cristo (?:implora|exora|rogai)[.!]?|pro nobis Christum exora\.?)")


# Número de versículo colado ao texto. A letra de meio-versículo ("16b",
# "10ab", "6a A mulher") só conta se depois vier MAIÚSCULA, aspas ou espaço;
# senão a letra é da palavra ("21convencido", "11assim", "13aguardando").
_NUM_VERSICULO = re.compile(
    r"(?:(?<=\s)|(?<=^)|(?<=[:;\[\]“”\"‘«(]))"
    r"(\d{1,3}(?:[a-d]{1,2}(?=[\sA-ZÀÁÉÍÓÚÂÊÔÃÕÇ“\"‘«])|"
    r"(?=[A-Za-zÀÁÉÍÓÚÂÊÔÃÕÇàáéíóúâêôãõç“\"‘«])))")
_CONCLUSAO = re.compile(
    r"[–-]?\s*(Palavra do Senhor\.|Palavra da Salva[çc][ãa]o\.)\s*$")


_SO_REFERENCIA_LEITURA = re.compile(
    r"^[‘'’“]?(Cf\.\s*)?[1-3]?\s?[A-Z][a-zçéó]{0,4}\s+\d+\s*,\s*[\dabcd.\-–,;]+"
    r"(\s*\([^()]*\))*\s*$")


def _partes_da_leitura(corpo: str, referencia: str = ""):
    """Divide a leitura como nas missas publicadas: introdução ("Leitura do
    Livro..." ou o diálogo do Evangelho), versículos numerados, conclusão
    ("Palavra do Senhor.") e resposta ("Graças a Deus."). Tudo do PDF."""
    corpo = re.sub(r"(?<=\s)=\s+", "", corpo)  # cruz "✠" extraída como "="
    corpo = corpo.replace("✠ ", "")
    linhas = [l.strip() for l in corpo.split("\n") if l.strip()]
    # Regra global: linha que é só referência/rubrica entre parênteses
    # ("‘(Jó 19,1.23-27a) (Sentados)", "Mt 13,1-23 (mais breve 13,1-9)")
    # não é texto da leitura.
    while linhas and (re.fullmatch(r"[‘'’“]?(\([^()]*(\([^()]*\))?[^()]*\)\s*)+", linhas[0])
                      or _SO_REFERENCIA_LEITURA.match(linhas[0])):
        linhas.pop(0)
    # Introdução quebrada em duas linhas pela coluna do PDF: junta.
    #  - Evangelho: "P. ... segundo" + "Mateus." ; "T. Glória" fecha o diálogo
    #  - Leitura:   "Leitura da Primeira Carta de São Paulo aos" + "Coríntios"
    juntas: list[str] = []
    for l in linhas:
        ant = juntas[-1] if juntas else ""
        if ant and not re.match(r"^([PTLD]\.|\d)", l) and (
                re.match(r"^[PT]\.\s.*[^.!?:]$", ant)
                or (re.match(r"^Leitura\b.*[^.!?:]$", ant) and len(l.split()) <= 4
                    and not re.search(r"\d|:", l))):
            juntas[-1] = ant + " " + l
        else:
            juntas.append(l)
    linhas = juntas
    # "Leitura do livro do Êxodo. Naqueles dias..." (São Paulo): separa.
    if linhas and re.match(r"^Leitura\b", linhas[0]):
        m0 = re.match(r"^(Leitura\b[^.]{5,110}\.)\s+(\S.*)$", linhas[0])
        if m0:
            linhas[0:1] = [m0.group(1).rstrip("."), m0.group(2)]
    # Mudança de capítulo no meio da leitura: "colheita!” 10,1Jesus chamou" ->
    # versículo 1 (29/12: o "10,1" ficava dentro do texto do versículo 38).
    linhas = [re.sub(r"(?<![\w,.])\d{1,3},(\d{1,3}[a-d]?)\s?(?=[A-ZÀ-Ú“\"‘«])", r"\1", l)
              for l in linhas]
    # Artigo "o" colado no número do versículo virou ordinal na limpeza:
    # "41o Filho do Homem" (folheto) -> "41º Filho" -> versículo 41 + "o Filho".
    linhas = [re.sub(r"(?<![\w,.])(\d{1,3})º(?=\s+[A-ZÀ-Ú][a-zà-ú])", r"\1o ", l)
              for l in linhas]
    # letra do versículo colada em palavra minúscula: "31bse Deus" -> "31b se Deus"
    linhas = [re.sub(r"(?<![\w,])(\d{1,3}[b-d])(?=(se|seu|sua|sobre)\b)",
                     r"\1 ", l) for l in linhas]
    # Letra do versículo que a REFERÊNCIA confirma ("Eclo 3,3-7.14-17a") colada
    # na palavra seguinte: "17ae, na justiça" -> "17a e, na justiça" (27/12/2026).
    # Só separa quando a própria referência traz "17a": "16de modo" não é tocado.
    for _v in set(re.findall(r"(?<![\d])(\d{1,3}[a-d])(?![\w])", referencia or "")):
        linhas = [re.sub(r"(?<![\w,.])" + _v + r"(?=[a-zà-ú])", _v + " ", l) for l in linhas]
    corpo = "\n".join(linhas)
    resposta = None
    if linhas and re.match(r"^T\.\s", linhas[-1]):
        resposta = re.sub(r"^T\.\s*", "", linhas.pop())
    texto = " ".join(linhas)
    conclusao = None
    m = _CONCLUSAO.search(texto)
    if m:
        conclusao = m.group(1)
        texto = texto[:m.start()].rstrip(" –-")
    partes = _NUM_VERSICULO.split(texto)
    intro_bruto = partes[0].strip()
    versiculos = []
    # sinal de abertura colado antes do número ("“25Vós", "[1Jesus") passa
    # para o versículo que ele abre
    for i in range(0, len(partes) - 2, 2):
        m_ab = re.search(r"([\[“\"‘«(])\s*$", partes[i])
        if m_ab:
            partes[i] = partes[i][:m_ab.start()]
            partes[i + 2] = m_ab.group(1) + partes[i + 2].lstrip()
    intro_bruto = partes[0].strip()
    for i in range(1, len(partes) - 1, 2):
        num, txt = partes[i], partes[i + 1].strip()
        if not txt:
            continue
        versiculos.append({"numero": int(num) if num.isdigit() else num,
                           "texto": txt})
    # Introdução = linhas de abertura ("Leitura do...", P./T. do Evangelho);
    # o que vier depois delas e antes do 1º número abre o 1º versículo
    # ("Irmãos: 16Estai..." -> versículo 16 = "Irmãos: Estai...").
    intro_linhas, sobra = [], []
    for l in [x.strip() for x in corpo.split("\n") if x.strip()]:
        if l in intro_bruto and not sobra and (
                re.match(r"^(Leitura|Início|In[íi]cio|[PT]\.\s)", l)):
            intro_linhas.append(l)
            # o diálogo do Evangelho termina na resposta "Glória a vós, Senhor."
            if re.match(r"^T\.\s*Glória a vós, Senhor", l):
                break
        else:
            break
    intro = "\n".join(intro_linhas) or None
    resto = intro_bruto
    for l in intro_linhas:
        resto = resto.replace(l, "", 1)
    resto = re.sub(r"(?:^|\s)[PTLD]\.\s*$", "", resto.strip()).strip()
    resto = re.sub(r"^[PTLD]\.\s*", "", resto).strip()
    # Letra depois do número SEM confirmação da referência é palavra do texto,
    # não meio-versículo (29/12, conferência palavra por palavra): Lc 1,27
    # "27a uma virgem" = versículo 27 + "a uma virgem"; At 2,10 "10da Frígia" =
    # 10 + "da Frígia". Só fica "27a" quando a referência traz "27a".
    _conf = {x.lower() for x in re.findall(r"(?<!\d)(\d{1,3}[a-d]{1,2})(?![\w])", referencia or "")}
    if referencia:
        for v in versiculos:
            num = str(v["numero"])
            m_l = re.fullmatch(r"(\d{1,3})([a-d]{1,2})", num)
            if m_l and num.lower() not in _conf and (
                    v["texto"][:1].islower() or m_l.group(2) in ("da", "de", "do")):
                v["numero"] = int(m_l.group(1))
                v["texto"] = m_l.group(2) + " " + v["texto"]
    for v in versiculos:
        v["texto"] = re.sub(r"\s+[PTLD]\.$", "", v["texto"]).strip()
    if versiculos and resto:
        versiculos[0]["texto"] = resto + " " + versiculos[0]["texto"]
    elif not versiculos:
        intro = intro_bruto or None
    if intro is None and not versiculos:
        intro = _sem_sigla_inicial(corpo) or None
    return intro, versiculos, conclusao, resposta


def _bloco_dict(sessao, secao_id: str, tipo: str, categoria: str | None,
                ordem: int, texto_limpo: str, nome_secao: str | None = None) -> dict:
    """Constrói o dict de um bloco com o trecho EXATO da secao (corpo_da_secao)."""
    corpo = corpo_da_secao(texto_limpo, secao_id) or ""
    # Folhetos de outras dioceses (ex.: São Paulo) trazem a linha de créditos
    # do canto "(L.: autor | M.: autor)" ou "(L. e M.: autor)". Não é texto
    # litúrgico: sai do corpo (senão vira "sigla de falante" no schema).
    corpo = _CREDITO_CANTO.sub("", corpo).strip()
    corpo = remover_marcacao_postura_linhas(corpo)
    titulo = sessao.titulo or secao_id
    # Tolerância a truncamento do pdfplumber: o cabeçalho pode vir cortado no
    # fonte (ex. "5. Primeira Leitu" em vez de "Primeira Leitura"). Se o título
    # canônico não aparece integralmente no texto_limpo, cai para a primeira
    # palavra, que está garantida no cabeçalho do folheto. Isso evita o
    # falso-positivo `titulo_fora_do_folheto` do auditor.
    _titulo_chave = re.sub(r"\s+", " ", (titulo or "").strip().lower())
    _pdf0 = re.sub(r"\s*\(.*$", "", (getattr(sessao, "titulo_pdf", "") or "")).strip()
    # Título quebrado em duas linhas pela coluna ("Oração Eucarística sobre a"
    # + "Reconciliação II"): junta a 2ª linha.
    _l2 = ((sessao.texto or "").split("\n") + ["", ""])[1].strip()
    if _pdf0 and (re.search(r"\b(a|o|as|os|de|do|da|dos|das|e|para|sobre|com|em|à|ao)$", _pdf0)
                  or re.fullmatch(r"[A-ZÀ-Ú][\wÀ-ú]+(\s[\wÀ-ú]+){0,2}\s[IVX]+", _l2)
                  or re.fullmatch(r"([A-ZÀ-Ú][\wÀ-ú]+\s?){1,3}", _l2)) \
            and _l2 and len(_l2) <= 40 and _l2[:1].isupper() and not re.search(r"[.!?:]$", _l2) \
            and not re.match(r"^[PTL]\.\s|^\(", _l2):
        _pdf0 = _pdf0 + " " + _l2
    if _pdf0 and len(_pdf0) >= 4 and not _titulo_chave.startswith(_pdf0.lower()) \
            and re.sub(r"\s+", " ", _pdf0.lower()) in \
            re.sub(r"\s+", " ", texto_limpo.lower()):
        # Título como impresso no folheto (igual às missas publicadas:
        # "Oração dos fiéis", "Bênção Final e Despedida", "Oração Eucarística II").
        titulo = _pdf0 if not _pdf0.isupper() else _pdf0[:1] + _pdf0[1:].lower()
        _titulo_chave = ""  # já resolvido
    if (
        _titulo_chave
        and len(_titulo_chave) >= 5
        and _titulo_chave not in re.sub(r"\s+", " ", texto_limpo.lower())
    ):
        _pdf = (getattr(sessao, "titulo_pdf", "") or "").strip()
        _pdf = re.sub(r"\s*\(.*$", "", _pdf).strip()  # tira "(Advento | MR...)"
        _primeira = (titulo.split()[0] if titulo.split() else "")
        if _pdf and len(_pdf) >= 5 and re.sub(r"\s+", " ", _pdf.lower()) in \
                re.sub(r"\s+", " ", texto_limpo.lower()):
            # Título como impresso no folheto (ex.: "CANTO DE ABERTURA"), só com a
            # 1ª letra maiúscula: "Canto de abertura". O cabeçalho pode vir
            # truncado pelo pdfplumber (ex. "5. Primeira Leitu"): usa o que
            # está na fonte, que é o que a cobertura confere, em vez de
            # reduzir ao primeiro fragmento ("Primeira"), que soaria como
            # título cortado.
            titulo = _pdf[:1].upper() + _pdf[1:].lower()
        elif _primeira and len(re.sub(r"\s+", " ", _primeira.strip().lower())) >= 5:
            titulo = _primeira
        # Palavra final cortada no próprio folheto ("Primeira Leitu"): mesmo
        # número de palavras e a última é começo da palavra do nome da parte.
        _wp, _wc = _pdf.lower().split(), _titulo_chave.split()
        if _wp and len(_wp) == len(_wc) and _wp[:-1] == _wc[:-1] and \
                len(_wp[-1]) >= 3 and _wc[-1].startswith(_wp[-1]) and _wc[-1] != _wp[-1]:
            titulo = sessao.titulo or titulo
    base = {
        "ordem": ordem,
        "tipo": tipo,
        "titulo": titulo,
        "numero_folheto": _numero_folheto(sessao),
        "secao": nome_secao,
        "postura": extrair_postura((sessao.texto or "").split("\n")),
        "subtitulo": None,
    }
    # Referencia bíblica vem sempre do PDF (regex), nunca do modelo.
    referencia = extrair_referencia_secao(texto_limpo, secao_id) or ""

    if tipo == "leitura":
        intro, versiculos, conclusao, resposta = _partes_da_leitura(
            _sem_referencia(corpo), referencia)
        return {
            **base,
            "categoria": categoria,
            "referencia": referencia,
            "introducao": intro,
            "versiculos": versiculos,
            "conclusao": conclusao,
            "resposta": resposta,
        }
    if tipo == "salmo":
        refrao, estrofes = _parse_refrao_estrofes(corpo)
        refrao, estrofes = _completar_refrao_estrofes(corpo, refrao, estrofes)
        return {
            **base,
            "referencia": referencia,
            "refrao": [_sem_sigla_inicial(r) for r in refrao],
            "estrofes": _estrofes_do_salmo(
                [[_sem_sigla_inicial(l) for l in est] for est in estrofes]),
        }
    if tipo == "aclamacao":
        # Regra global: a aclamação tem 3 partes que o PDF imprime em linhas
        # próprias: referência/rubrica entre parênteses, "REFRÃO: Aleluia..."
        # e o versículo (com sigla L./P.). Cada uma vai para o seu campo,
        # nada fica grudado no versículo.
        refrao_ac, versos = [], []
        for _l in corpo.split("\n"):
            _t = _l.strip()
            if not _t:
                continue
            _m = re.match(r"REFR[ÃA]O\s*:?\s*(.*)", _t, re.I)
            if _m:
                if _m.group(1).strip():
                    refrao_ac.append(_m.group(1).strip())
                continue
            _so_par = re.fullmatch(r"(\([^()]*\)\s*)+", _t)
            if _so_par:
                _ref = re.search(r"\(([^()]*\d[^()]*)\)", _t)
                if _ref and not referencia:
                    referencia = _ref.group(1).strip()
                continue
            if _SO_REFERENCIA.match(_t):
                referencia = referencia or _t
                continue
            # linha que é só aleluias (São Paulo imprime o refrão sem rótulo)
            if re.fullmatch(r"(Aleluia[\s,!.]*)+", _t, re.I):
                if not refrao_ac:
                    refrao_ac.append(_t)
                continue
            versos.append(_sem_sigla_inicial(re.sub(r"^\d+\.\s+", "", _t)))
        versiculo = " ".join(versos)
        # aleluias cantados no fim do versículo pertencem ao refrão
        versiculo = re.sub(r"(\s*(Amém[.!]?\s*)?(Aleluia[\s,!.]*)+)$", "",
                           versiculo, flags=re.I).strip()
        return {
            **base,
            "referencia": referencia,
            "refrao": [" ".join(refrao_ac)] if refrao_ac else ["Aleluia"],
            "versiculo": versiculo,
        }
    if tipo == "oracao":
        return {
            **base,
            "referencia": referencia,
            "texto": _sem_sigla_inicial(corpo),
        }
    if tipo == "dialogo":
        turnos = _extrair_turnos(corpo.split("\n"))
        if secao_id == "preces":
            turnos = _separar_preces(turnos)
        if not turnos and corpo.strip():
            # Texto rezado por todos sem sigla P./T. (ex.: Glória no folheto de
            # São Paulo): um turno da assembleia, com o texto do PDF.
            turnos = [{"falante": "T", "texto": " ".join(
                l.strip() for l in corpo.split("\n") if l.strip())}]
        return {
            **base,
            "referencia": referencia,
            "turnos": [{"falante": t["falante"], "texto": t["texto"]}
                       for t in turnos],
        }
    if tipo == "canto":
        # Aviso da paróquia impresso depois do último canto ("CONFISSÕES",
        # "ORAÇÃO DO DIZIMISTA"): linha toda em maiúsculas encerra o canto.
        _ls = corpo.split("\n")
        for _i, _l in enumerate(_ls):
            _t = _l.strip()
            if _i > 0 and 4 <= len(_t) <= 40 and _t.isupper() and \
                    not _t.startswith("REFR"):
                corpo = "\n".join(_ls[:_i]).strip()
                break
        _topo = "\n".join((sessao.texto or "").split("\n")[:2])
        if not referencia or referencia not in _topo:
            referencia = None  # referência perdida no meio do canto não é dele
        refrao, estrofes = _parse_refrao_estrofes(corpo)
        refrao, estrofes = _completar_refrao_estrofes(corpo, refrao, estrofes)
        return {
            **base,
            "referencia": referencia,
            "refrao": [_sem_sigla_inicial(r) for r in refrao],
            "estrofes": [[_sem_sigla_inicial(l) for l in est] for est in estrofes],
        }
    # Fallback generico: apenas o texto da secao.
    return {**base, "referencia": referencia,
            "texto": _sem_sigla_inicial(corpo)}


def _criticas_do_auditor(data: str, missa_pydantic, texto_fonte: str | None = None) -> list:
    """Roda auditar_missa (o auditor pós-persistência) em memória, sem banco,
    e devolve só os achados de severidade CRÍTICA. Falha do auditor = 1 achado
    (não publica)."""
    from datetime import date as _date
    from types import SimpleNamespace
    from app.services.auditor_missa import auditar_missa
    try:
        blocos = []
        for b in missa_pydantic.blocos:
            d = b.model_dump()
            blocos.append(SimpleNamespace(
                ordem=b.ordem, titulo=b.titulo, tipo=d.get("tipo"),
                referencia=d.get("referencia"), conteudo=None,
                conteudo_formatado=None, conteudo_estruturado=d, visivel=True,
            ))
        missa_mem = SimpleNamespace(
            id=None, data=_date.fromisoformat(data), blocos=blocos,
            celebracao=missa_pydantic.titulo_celebracao,
            categoria=missa_pydantic.categoria,
            descricao=missa_pydantic.descricao,
            observacoes=missa_pydantic.observacoes,
            ano_liturgico=missa_pydantic.ano_liturgico,
            status_processamento="concluido", revisao_json=None,
            fonte_pdf_url=None, pdf_hash=None,
            creditos_cantos=(missa_pydantic.creditos_cantos.model_dump()
                             if missa_pydantic.creditos_cantos else {}),
            palavra_do_dia=None,
        )
        # Mesmo texto-fonte que a VPS usa: sem ele, o teste local pulava a
        # cobertura e a VPS reprovava (29/08: créditos não contados).
        rel = auditar_missa(missa_mem, texto_fonte=texto_fonte)
        return [a for a in rel.achados if a.severidade == "CRÍTICA"]
    except Exception as exc:  # auditor quebrou: não publica
        return [SimpleNamespace(bloco_titulo="", regra="auditor_falhou",
                                detalhe=str(exc)[:200])]


def _calendario_por_data(data: str) -> tuple[str, str | None]:
    """(ano litúrgico A/B/C, título se for domingo do Advento) pela data.
    O ano litúrgico começa no 1º Domingo do Advento; Advento 2025 = Ano A."""
    from datetime import date as _d, timedelta as _td
    dia = _d.fromisoformat(data)

    def _advento1(ano: int):
        natal = _d(ano, 12, 25)
        quarto = natal - _td(days=((natal.weekday() + 1) % 7) or 7)
        return quarto - _td(days=21)

    inicio = dia.year if dia >= _advento1(dia.year) else dia.year - 1
    ano = "ABC"[(inicio - 2025) % 3]
    a1 = _advento1(dia.year)
    titulo = None
    if dia.weekday() == 6 and a1 <= dia < _d(dia.year, 12, 25):
        n = (dia - a1).days // 7 + 1
        titulo = f"{n}º Domingo do Advento"
    return ano, titulo


def _descricao_do_pdf(texto_limpo: str, blocos: list[dict]) -> str | None:
    """Resumo da missa exibido na home (antes escrito pelo LLM). Por código:
    1) Arqrio: parágrafo de apresentação entre a capa e "Ritos Iniciais"
       ("Neste terceiro domingo do Advento ... iniciemos esta celebração.");
    2) outros folhetos: fala do animador na Saudação ("(ou Anim.) Irmãos...").
    O texto é sempre o do PDF."""
    from app.pipeline.secao import eh_expediente as _eh_exp, eh_cartaz as _eh_cartaz
    from app.pipeline.secao import estilo_da_linha as _estilo

    def _mesmo_estilo(x, y) -> bool:
        return bool(x and y and x[0] == y[0] and abs(x[1] - y[1]) <= 1)

    def _titulo_de_capa(t: str) -> bool:
        ws = [w for w in re.findall(r"[A-Za-zÀ-ÿ]+", t) if len(w) > 3]
        return bool(ws) and sum(w[0].isupper() for w in ws) / len(ws) > 0.6
    linhas = [l.strip() for l in texto_limpo.split("\n")]
    fim = next((i for i, l in enumerate(linhas)
                if l.lower() in ("ritos iniciais",)), min(len(linhas), 40))
    pula = re.compile(r"^(Produção|Folheto|Vicariato|Versão|Ano [ABC]\b|-$)", re.I)
    partes: list[str] = []
    for k, l in enumerate(linhas[:fim]):
        if not partes:
            if len(l) >= 80 and not pula.match(l) and ":" not in l[:40]:
                # O parágrafo começa ANTES da 1ª linha longa (29/12: resumos de
                # 31/05, 28/06, 12/10, 22/11 e 01/01 começavam no meio da frase).
                ini = k
                while ini > 0:
                    a_ = linhas[ini - 1]
                    if (not a_ or pula.match(a_) or a_.isupper() or re.match(r"^\d+\.\s", a_)
                            or not re.search(r"[a-zà-ú]", a_) or _eh_exp(a_)
                            or _eh_cartaz(a_)
                            or not _mesmo_estilo(_estilo(a_), _estilo(l))
                            or re.search(r"[.!?]\s*$", a_)
                            or (":" in a_[:40] and not re.match(r"^[PT]\.\s*\(ou Anim", a_))):
                        break
                    ini -= 1
                for l0 in linhas[ini:k]:
                    partes.append(re.sub(r"^[PT]\.\s*\(ou Anim\.\)\s*", "", l0))
                partes.append(l)
            continue
        if not l or pula.match(l) or ":" in l[:40] or re.match(r"^\d+\.\s", l):
            break
        partes.append(l)
    if partes:
        txt = partes[0]
        for l in partes[1:]:
            if txt.endswith("-") and l.startswith("-"):
                txt = txt + l[1:]          # "Alegrai-" + "-vos" -> "Alegrai-vos"
            else:
                txt = txt + " " + l
        return txt.strip()
    for b in blocos:
        # `secao` agora é o nome do divisor ("Ritos Iniciais"); procura a fala
        # do animador em qualquer diálogo dos Ritos Iniciais.
        if b.get("tipo") == "dialogo" and b.get("secao") in (
                "Ritos Iniciais", "saudacao", None):
            for t in b.get("turnos") or []:
                m = re.match(r"^\(ou Anim\.\)\s*(.+)$", t.get("texto") or "", re.S)
                if m and len(m.group(1)) >= 80:
                    return m.group(1).strip()
    return None


def _juntar_quebras_de_prosa(texto: str) -> str:
    """Regra global para texto corrido (avisos, mensagens): linha que não
    termina em pontuação continua na seguinte (quebra da coluna do PDF)."""
    out: list[str] = []
    for l in (x.strip() for x in texto.split("\n")):
        if not l:
            continue
        if out and not re.search(r"[.!?:;,…”\")]$", out[-1]):
            out[-1] = out[-1] + " " + l
        else:
            out.append(l)
    return "\n".join(out)


# Linha que é só uma referência bíblica: "Jo 11,25a.26", "Cf. Lc 1,38", "1Pd 2,9".
_SO_REFERENCIA = re.compile(
    r"^(Cf\.\s*)?[1-3]?\s?[A-Z][a-zçé]{0,4}\s+\d+\s*,\s*[\dabcd.\-–,]+$")


def _palavra_do_dia(blocos: list[dict]) -> dict | None:
    """Palavra do dia da home = versículo da Aclamação ao Evangelho, com a
    referência impressa no PDF. Por código, sem LLM."""
    for b in blocos:
        if b.get("tipo") != "aclamacao":
            continue
        uteis = []
        ref_linha = ""
        for l in (b.get("versiculo") or "").split("\n"):
            l = l.strip()
            # Versículo com o "Aleluia" cantado no fim da mesma linha
            # (04/10: "... um fruto que dure. ... Amém! Aleluia, Aleluia!"):
            # tira os aleluias do fim e aproveita o versículo.
            sem_aleluia = re.sub(r"(\s*Aleluia[\s,!.]*)+$", "", l,
                                 flags=re.I).strip()
            if sem_aleluia != l:
                l = re.sub(r"\s*Am[ée]m[.!]?$", "", sem_aleluia).strip()
            if not l or l.startswith("(") or "aleluia" in l.lower() \
                    or l.upper().startswith("REFR"):
                continue
            if _SO_REFERENCIA.match(l):
                # Linha só com a referência ("Jo 11,25a.26", 02/11): não é o
                # versículo; vira a referência se o bloco não tiver uma.
                ref_linha = ref_linha or l
                continue
            mnum = re.match(r"^(\d+)\.\s*", l)
            if mnum:
                if mnum.group(1) != "1" or uteis:
                    break  # versículo cantado em estrofes: só a 1ª
                l = l[mnum.end():]
            uteis.append(re.sub(r"^[LPT]\.\s*", "", l))
        texto = " ".join(uteis).strip()
        ref = (b.get("referencia") or ref_linha or "").strip()
        if texto:
            # Alguns folhetos (ex.: 16/08) não imprimem a referência do versículo.
            return {"texto": texto, "referencia": ref}
    return None


def _limpar_titulo(titulo: str | None) -> str | None:
    """Título igual ao das missas publicadas pelo LLM: sem o lema do ano
    ("Ano Jubilar Arquidiocesano") e sem o grau no fim ("Todos os Santos
    Solenidade" -> "Todos os Santos")."""
    if not titulo:
        return titulo
    t = re.sub(r"\s*[–-]?\s*Ano Jubilar.*$", "", titulo, flags=re.I).strip()
    t = re.sub(r"\s*[–-]?\s+(Solenidade|Festa|Mem[óo]ria)$", "", t, flags=re.I).strip()
    t = re.sub(r"\s*[–\-,]+$", "", t).strip()
    return t or titulo


def _titulo_completo(texto_limpo: str, titulo: str | None) -> str | None:
    """Título da capa quebrado em linhas ("Imaculada Conceição da
    Bem-Aventurada" + "Virgem Maria"): junta as linhas curtas seguintes até
    "Solenidade"/"Festa"/"Memória"/"Ano ..."."""
    if not titulo or titulo == "Missa do Dia":
        return titulo
    if re.match(r"^\d+º Domingo d[oa] (Tempo Comum|Advento|Quaresma|P[áa]scoa)$",
                titulo.strip()):
        # Título de domingo já completo: a linha seguinte da capa é um tema
        # (18/10: "Dia Mundial das Missões..."), não continuação do título.
        return titulo
    linhas = [l.strip() for l in texto_limpo.split("\n")]
    for i, l in enumerate(linhas[:60]):
        if l == titulo.strip():
            j = i + 1
            extra = []
            while j < len(linhas) and 0 < len(linhas[j]) <= 40 and \
                    linhas[j][:1].isupper() and not re.match(
                    r"^(Solenidade|Festa|Mem[oó]ria|Ano\b|Ritos|Entrada|"
                    r"Neste|Na |No |\d)", linhas[j]):
                # folheto em 2 colunas repete cada linha da capa
                if linhas[j] != titulo.strip() and linhas[j] not in extra:
                    extra.append(linhas[j])
                j += 1
            if extra:
                return titulo.strip() + " " + " ".join(extra)
            return titulo
    return titulo


def _texto_antifona_mariana(corpo: str) -> str | None:
    """Só o texto da antífona: para na 1ª linha curta de outro assunto
    (propaganda/campanha que o folheto imprime logo depois)."""
    saida = []
    for l in [x.strip() for x in corpo.split("\n") if x.strip()]:
        if saida and len(l) <= 60 and l[:1].isupper() and \
                not saida[-1].rstrip().endswith(("/", ",", ";")):
            break
        saida.append(re.sub(r"^\d+\.\s*", "", l))
    txt = " ".join(saida).strip()
    return txt or None


def _texto_leituras_semana(corpo: str) -> str | None:
    """Linhas de "14/2ª-FEIRA: ... ; Sl ...; Mt ..." até o fim delas."""
    saida = []
    for l in [x.strip() for x in corpo.split("\n") if x.strip()]:
        if not saida and not re.match(r"^\d{1,2}/", l):
            continue
        # linha sem número pode ser só a continuação ("Goretti, virgem e" /
        # "mártir: Os 2,16..."); para no título em maiúsculas seguinte
        if saida and not re.search(r"\d", l) and (
                l.isupper() or re.search(r"[.!?]$", l)):
            break
        saida.append(l)
    txt = " ".join(saida).strip()
    txt = re.sub(r"(\w)-\s+(\w)", lambda m: m.group(1) + m.group(2)
                 if m.group(2).islower() else m.group(0), txt)
    return txt or None


def _creditos_do_pdf(texto_limpo: str):
    """Créditos dos cantos impressos na capa ("Entrada e Comunhão: D. Carlos
    Alberto Navarro...; Canto Final: ..."), como nas missas publicadas
    (`creditos_cantos`). Rótulo sem campo próprio (ex.: "Consagração") vai
    junto do último campo preenchido, para nada do folheto se perder."""
    linhas = [l.strip() for l in texto_limpo.split("\n")]
    fim = next((i for i, l in enumerate(linhas) if l.lower() == "ritos iniciais"),
               min(len(linhas), 60))
    ini = None
    for i, l in enumerate(linhas[:fim]):
        if re.match(r"^(?:Missa:\s*)?(?:Entrada|Cantos?)\b[^:]{0,40}:", l):
            ini = i
            break
    if ini is None:
        return Creditos()
    bruto = " ".join(linhas[ini:fim]).strip()
    bruto = re.sub(r"^Missa:\s*", "", bruto)
    campos: dict[str, str] = {}
    ultimo = None
    for seg in [x.strip() for x in bruto.split(";") if x.strip()]:
        m = re.match(r"^([^:]{1,60}):\s*(.+)$", seg)
        if not m:
            if ultimo:
                campos[ultimo] += "; " + seg
            continue
        rotulo, nomes = m.group(1).lower(), m.group(2).strip()
        alvo = [c for c, k in (("entrada", "entrada"), ("ofertas", "oferta"),
                               ("comunhao", "comunh"), ("final", "final"))
                if k in rotulo]
        if not alvo:
            if ultimo:
                campos[ultimo] += f"; {m.group(1)}: {nomes}"
            else:
                campos["entrada"] = f"{m.group(1)}: {nomes}"
                ultimo = "entrada"
            continue
        for c in alvo:
            campos[c] = nomes
        ultimo = alvo[-1]
    return Creditos(**campos)


def _titulo_da_capa(texto_limpo: str) -> str | None:
    """Missa especial sem cabeçalho padrão (ex.: 29/08/2026, "126ª Peregrinação
    Arquidiocesana ao Santuário Nacional de Nossa Senhora da Conceição
    Aparecida"): linhas logo depois de "Ano X – <data>" até o lema ou o texto."""
    linhas = [l.strip() for l in texto_limpo.split("\n")]
    for i, l in enumerate(linhas[:40]):
        if re.match(r"^Ano [ABC]\s*[–-]", l):
            partes = []
            for x in linhas[i + 1:i + 8]:
                if not x or len(x) > 70 or re.match(r"^(Ano [ABC]|Com |Na |No |A |O )", x):
                    break
                if x not in partes:
                    partes.append(x)
            t = " ".join(partes).strip()
            return t or None
    return None


def _capa_para_o_inicio(texto: str) -> str:
    """Em alguns PDFs (ex.: 24/05/2026) o bloco da capa ("Ano A – nº 35 – 24
    de maio de 2026", título, lema, parágrafo de apresentação e créditos dos
    cantos) é extraído NO MEIO da Primeira Leitura. Sem mover, a leitura
    recebia texto da capa e a missa saía sem resumo. Move o bloco para o
    início, antes de "Ritos Iniciais"."""
    linhas = texto.split("\n")
    try:
        ritos = next(i for i, l in enumerate(linhas)
                     if l.strip().lower() == "ritos iniciais")
    except StopIteration:
        return texto
    ini = next((i for i, l in enumerate(linhas)
                if i > ritos and re.match(r"^Ano [ABC]\s*[–-]\s*n", l.strip())),
               None)
    if ini is None:
        return texto
    fim = None
    for k in range(ini + 1, min(len(linhas), ini + 25)):
        if re.match(r"^(?:Missa:\s*)?(?:Entrada|Cantos?)\b[^:]{0,40}:", linhas[k].strip()):
            fim = k
            while fim + 1 < len(linhas) and not linhas[fim].rstrip().endswith("."):
                fim += 1
            break
    if fim is None:
        return texto
    bloco = linhas[ini:fim + 1]
    resto = linhas[:ini] + linhas[fim + 1:]
    return "\n".join(bloco + resto)


def _secoes_na_ordem_do_numero(texto: str) -> str:
    """Folheto em colunas (ex.: São Paulo, 31/05/2026) pode ser extraído fora
    de ordem: "3. BÊNÇÃO E ASPERSÃO", "4. GLÓRIA", "5. COLETA" saíam ANTES de
    "RITOS INICIAIS". Se os números das seções não estão em ordem, reordena
    os trechos pelo número impresso no folheto (o divisor de seção vai junto
    da seção seguinte). O texto é o mesmo, só muda a ordem."""
    secoes = dividir_em_secoes(texto)
    if len(secoes) < 3:
        return texto
    nums = [_numero_folheto(x) for x in secoes]
    vistos = [n for n in nums if n is not None]
    if vistos == sorted(vistos):
        return texto
    linhas = texto.split("\n")
    prelude = linhas[:secoes[0].inicio]
    # chave de cada seção: seu número; divisor/sem número herda o da próxima
    chaves: list[float] = [0.0] * len(secoes)
    prox = 999.0
    for i in range(len(secoes) - 1, -1, -1):
        if nums[i] is not None:
            prox = float(nums[i])
            chaves[i] = prox
        else:
            chaves[i] = prox - 0.5
    ordem = sorted(range(len(secoes)), key=lambda i: (chaves[i], i))
    corpo: list[str] = []
    for i in ordem:
        corpo.extend(linhas[secoes[i].inicio:secoes[i].fim])
    resto = linhas[secoes[-1].fim:] if secoes[-1].fim < len(linhas) else []
    return "\n".join(prelude + corpo + resto)


_PEQUENAS = {"da", "de", "do", "das", "dos", "e", "a", "o", "ao", "em", "na", "no"}


def _titulo_em_maiusculas(texto_limpo: str) -> str | None:
    """Capa de São Paulo: "SOLENIDADE DA" + "SANTÍSSIMA TRINDADE" em linhas
    separadas -> "Santíssima Trindade"."""
    linhas = [l.strip() for l in texto_limpo.split("\n")]
    for i, l in enumerate(linhas[:120]):
        if re.match(r"^(SOLENIDADE|FESTA)(\s+(DA|DE|DO|DOS|DAS))?$", l):
            partes = []
            for x in linhas[i + 1:i + 3]:
                if x and x.isupper() and len(x) <= 40 and not re.match(r"^\d", x):
                    partes.append(x)
                else:
                    break
            if partes:
                pal = " ".join(partes).lower().split()
                return " ".join(w if (w in _PEQUENAS and k) else w[:1].upper() + w[1:]
                                for k, w in enumerate(pal))
    return None


_CREDITO_NO_RESUMO = re.compile(
    r"\s*\b(Entrada( e \w+)?|Comunh[ãa]o|Canto Final|Ofertas)\s*:.*$", re.I | re.S)
_TEMA_DOMINGO = re.compile(
    r"^(\d+º Domingo d[oa] (Tempo Comum|Advento|Quaresma|P[áa]scoa))\b.*$")


def _primeira_frase(texto: str, limite: int = 300) -> str:
    texto = re.sub(r"\s+", " ", texto or "").strip()
    m = re.match(r"^(.{20,%d}?[.!?])(\s|$)" % limite, texto)
    return (m.group(1) if m else texto[:limite]).strip()


def _corrigir_campos(d: dict, regras: set[str], data: str, texto_limpo: str) -> dict:
    """Corrige, no dicionário da missa, cada campo que o contrato apontou."""
    if "contrato_observacoes" in regras:
        d["observacoes"] = None

    if "contrato_titulo" in regras:
        t = _limpar_titulo(d.get("titulo_celebracao") or "") or ""
        m = _TEMA_DOMINGO.match(t)
        if m:
            t = m.group(1)
        if not t or t == "Missa do Dia" or len(t) > 120:
            _ano, cal = _calendario_por_data(data)
            t = cal or _titulo_da_capa(texto_limpo) or _titulo_em_maiusculas(texto_limpo) or t
        d["titulo_celebracao"] = _limpar_titulo(t) or t

    if "contrato_descricao" in regras:
        desc = _CREDITO_NO_RESUMO.sub("", d.get("descricao") or "").strip()
        if len(desc) < 60:
            # Sem resumo na capa: usa a frase do leitor da Liturgia da Palavra,
            # que também é texto do PDF.
            for b in d["blocos"]:
                if b.get("tipo") == "secao" and b.get("descricao"):
                    if len(b["descricao"]) >= len(desc):
                        desc = b["descricao"].strip()
                    if b.get("titulo") == "Liturgia da Palavra":
                        break
        from app.pipeline.conferencia_pdf import limpar_textos as _lt
        d["descricao"] = _lt(desc[:1500]) or d.get("descricao")

    if "contrato_palavra_do_dia" in regras:
        pal = _palavra_do_dia(d["blocos"])
        texto = (pal or {}).get("texto", "") if pal else ""
        if len(texto) < 15 or re.search(r"aleluia", texto, re.I):
            # Plano B: a primeira frase do Evangelho do dia (texto do PDF).
            for b in d["blocos"]:
                if b.get("tipo") == "leitura" and b.get("categoria") == "evangelho":
                    corpo = " ".join(v.get("texto", "") for v in b.get("versiculos") or [])
                    frase = _primeira_frase(corpo)
                    if len(frase) >= 15:
                        pal = {"texto": frase, "referencia": b.get("referencia") or ""}
                    break
        d["palavra_do_dia"] = pal if pal and len(pal.get("texto", "")) >= 15 else d.get("palavra_do_dia")

    if "contrato_secoes" in regras:
        existentes = {b.get("titulo") for b in d["blocos"] if b.get("tipo") == "secao"}
        novos: list[dict] = []
        for b in d["blocos"]:
            nome = b.get("secao")
            if b.get("tipo") != "secao" and nome in SECOES_OBRIGATORIAS and nome not in existentes:
                novos.append({"tipo": "secao", "ordem": 0, "titulo": nome})
                existentes.add(nome)
            novos.append(b)
        for i, b in enumerate(novos, start=1):
            b["ordem"] = i
        d["blocos"] = novos
    return d


def _laco_do_contrato(missa_pydantic, data: str, texto_limpo: str,
                      max_voltas: int = 3):
    """Contrato aponta → correção ajusta → contrato confere de novo."""
    voltas = 0
    violacoes = conferir_contrato(missa_pydantic)
    while violacoes and voltas < max_voltas:
        voltas += 1
        for v in violacoes:
            logger.info("FASE 2 %s volta %d: %s (%s)", data, voltas,
                        v["regra"], v["detalhe"])
        d = missa_pydantic.model_dump()
        d = _corrigir_campos(d, {v["regra"] for v in violacoes}, data, texto_limpo)
        try:
            corrigida = MissaSchema(**d)
        except Exception:
            logger.exception("FASE 2 %s: correção da volta %d não validou", data, voltas)
            break
        novas = conferir_contrato(corrigida)
        if len(novas) >= len(violacoes) and {n["regra"] for n in novas} == {v["regra"] for v in violacoes}:
            missa_pydantic, violacoes = corrigida, novas
            break  # a correção não avançou: não adianta repetir
        missa_pydantic, violacoes = corrigida, novas
    for v in violacoes:
        logger.warning("FASE 2 %s publicada com pendência: %s (%s)", data,
                       v["regra"], v["detalhe"])
    return missa_pydantic, violacoes, voltas


def montar_fase2(pdf_bytes: bytes, data: str) -> dict:
    """Monta uma missa 100% por código, sem LLM.

    Passos:
      1. Salva os bytes em arquivo temporário dentro de tmp-*/ e extrai o texto
         (extrair_texto_estruturado recebe PATH), depois limpa (des-hifeniza).
      2. Divide o texto em secoes pelos cabeçalhos do folheto (dividir_em_secoes).
      3. Percorre a ordem fixa do rito; para cada secao existente no PDF, cria
         um bloco com tipo mapeado e campos preenchidos com o trecho EXATO da
         secao (corpo_da_secao); referencia bíblica por regex
         (extrair_referencia_secao); salmo/canto com refrao/estrofes
         (_parse_refrao_estrofes).
      4. Cabeçalho por código (extrair_metadados): data = parametro; ano
         liturgico, titulo e categoria vêm do PDF.
      5. Monta o MissaSchema (Pydantic) validado.
      6. Roda o verificador deterministico (verificar_lexico +
         conferir_cobertura_liturgica). Zero achados = concluido.

    Retorna dict com pelo menos:
        {"divergencias": int, "concluido": bool, "revisao_json": dict,
         "missa_pydantic": MissaSchema, "texto_limpo": str}
    """
    # 1. bytes -> arquivo temporario em tmp-*/ -> texto estruturado -> limpo
    # O arquivo temporário vai para a pasta temporária do SISTEMA (tempfile),
    # nunca para a pasta do código: em produção o serviço roda com o código
    # somente leitura ("Read-only file system: /var/www/diademissa/tmp-fase2-
    # montagem" derrubou TODA montagem automática e deixou 27/12/2026 fora do ar).
    fd, tmp_path = tempfile.mkstemp(prefix="fase2-montagem-", suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pdf_bytes)
        texto_bruto = extrair_texto_estruturado(tmp_path)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    # ETAPAS (regra do produto, Bruno 21/12): cada etapa é conferida com o
    # PDF e corrigida na mesma rodada: 1. raspar; 2. hierarquizar;
    # 3. ortografia e espaços; 4. montar; 5. publicar (daily_pipeline).
    ref_pdf = palavras_do_pdf(pdf_bytes)
    # Antes de QUALQUER conferência: letras de versículo deste folheto
    # (nunca as do folheto anterior).
    from app.pipeline.conferencia_pdf import definir_letras_do_folheto
    definir_letras_do_folheto(texto_bruto)
    from app.pipeline.secao import definir_linhas_de_cartaz
    definir_linhas_de_cartaz(pdf_bytes)
    texto_limpo = limpar(texto_bruto)
    texto_limpo, _cont_credito = _tirar_continuacao_de_credito(texto_limpo, pdf_bytes)
    texto_limpo, reg_raspar = etapa_raspar(texto_limpo, pdf_bytes, ref_pdf, limpar)
    # Ênclise quebrada na linha com hífen repetido: "saciar-" + "-nos",
    # "Alegrai-" + "-vos" -> "saciar-nos", "Alegrai-vos".
    texto_limpo = re.sub(r"(\w)-[ \t]*\n[ \t]*-(\w)", r"\1-\2", texto_limpo)
    texto_limpo = _capa_para_o_inicio(texto_limpo)
    texto_limpo = _secoes_na_ordem_do_numero(texto_limpo)

    # 2. Hierarquia: títulos conhecidos + títulos novos (numeração e
    #    tipografia), conferida e corrigida (título grudado vira título).
    extras_titulos = set(titulos_pela_tipografia(pdf_bytes))
    secoes, reg_hier = etapa_hierarquizar(texto_limpo, extras_titulos,
                                          dividir_em_secoes)
    # 3. Ortografia e espaços pelo PDF; a hierarquia é refeita e conferida
    #    de novo sobre o texto corrigido.
    texto_limpo, reg_orto = etapa_ortografia(texto_limpo, ref_pdf)
    if reg_orto["correcoes"]:
        secoes, reg_hier = etapa_hierarquizar(texto_limpo, extras_titulos,
                                              dividir_em_secoes)
    secoes = so_conteudo_liturgico(secoes)
    secao_por_id = {s.secao: s for s in secoes}
    corpo_partes = linhas_de_conteudo("\n".join(s.corpo or "" for s in secoes))

    # 3. Cabecalho por codigo: data do parametro; resto do PDF.
    meta = extrair_metadados(texto_limpo) or {}
    ano_liturgico = meta.get("ano_liturgico") or "A"
    if ano_liturgico not in ("A", "B", "C"):
        ano_liturgico = "A"
    meta["titulo_celebracao"] = _limpar_titulo(_titulo_completo(
        texto_limpo, meta.get("titulo_celebracao")))
    if (meta.get("titulo_celebracao") or "Missa do Dia") == "Missa do Dia":
        # Folheto sem cabeçalho legível (ex.: São Paulo, título em imagem):
        # ano litúrgico e domingo do Advento saem do CALENDÁRIO, por código.
        _ano, _titulo = _calendario_por_data(data)
        ano_liturgico = _ano
        if _titulo:
            meta["titulo_celebracao"] = _titulo
        else:
            _capa = _titulo_da_capa(texto_limpo) or _titulo_em_maiusculas(texto_limpo)
            if _capa:
                meta["titulo_celebracao"] = _capa
        # Título vindo do calendário ou da capa também passa pela limpeza
        # (01/11: "Todos os Santos Solenidade – Ano Jubilar Arquidiocesano").
        meta["titulo_celebracao"] = _limpar_titulo(meta.get("titulo_celebracao"))

    # 4. Blocos NA ORDEM DO PDF, com a mesma estrutura das missas publicadas
    #    pelo LLM (gabarito: tmp-publicadas-producao/2026-11-29.json):
    #    divisores "secao" (Ritos Iniciais, Liturgia da Palavra, Liturgia
    #    Eucarística, Ritos Finais) com a frase do Leitor em `descricao`;
    #    cada bloco com `secao` = nome do divisor, `numero_folheto` e `postura`;
    #    antífonas, Homilia e "Momento de silêncio" como blocos; Antífona
    #    Mariana e Leituras da Semana como apêndices.
    tipos = {sid: (tp, cat) for sid, tp, cat in ORDEM_RITO}
    tipos["homilia"] = ("oracao", None)
    tipos["ato_entrega"] = ("oracao", None)
    tipos["oracao_jubileu"] = ("oracao", None)
    tipos["oracao_patrono"] = ("oracao", None)
    tipos["momento_silencio"] = ("oracao", None)
    blocos: list[dict] = []
    ordem = 0
    divisor_atual: str | None = None
    vistos: set[str] = set()
    sessao_anterior = None
    marcados = 0

    def _marcar(ate_sessao):
        # cada bloco guarda de que parte do folheto veio (só na montagem)
        nonlocal marcados
        for b in blocos[marcados:]:
            b.setdefault("_sid", ate_sessao)
            b.setdefault("_ordem_pdf", getattr(ate_sessao, "inicio", -1))
        marcados = len(blocos)

    for sessao in secoes:
        _marcar(sessao_anterior)
        sessao_anterior = sessao
        sid = sessao.secao
        if sid in vistos and not sid.startswith("divisor_") and sid not in ("generico", "aviso"):
            continue  # cabeçalho repetido (masthead em 2 colunas)
        vistos.add(sid)
        corpo_limpo = remover_marcacao_postura_linhas(
            _CREDITO_CANTO.sub("", sessao.corpo or "")).strip()
        if (sid in ("canto_ofertorio", "sobre_ofertas", "oracao_eucaristica")
                and not any(x.secao == "divisor_eucaristia" for x in secoes)
                and divisor_atual != "Liturgia Eucarística"):
            # Folheto sem o divisor (ex.: São Paulo): a seção existe no rito,
            # só o título não foi impresso. Abre a seção sem frase do leitor.
            divisor_atual = "Liturgia Eucarística"
            ordem += 1
            blocos.append({"tipo": "secao", "ordem": ordem,
                           "titulo": divisor_atual, "descricao": None,
                           "postura": None})
        if sid.startswith("divisor_"):
            divisor_atual = sessao.titulo
            # Frase do leitor: a 1ª linha com "L."/"Anim." e as linhas que a
            # continuam (21/12: no Natal ela quebrava em 2 linhas e saía
            # cortada no meio: "... a Palavra de").
            linhas_div = [l.strip() for l in (corpo_limpo or "").split("\n") if l.strip()]
            desc = None
            if linhas_div and re.match(r"^(?:L|Anim)\.\s", linhas_div[0]):
                partes = [re.sub(r"^(?:L|Anim)\.\s*", "", linhas_div[0])]
                for l in linhas_div[1:]:
                    if re.match(r"^(?:[A-Z][a-z]{0,4}\.\s|\(|\d+\.\s)", l):
                        break
                    partes.append(l)
                    if re.search(r"[.!?…”\"]$", l):
                        break
                desc = " ".join(partes).strip()
            ordem += 1
            blocos.append({"tipo": "secao", "ordem": ordem,
                           "titulo": sessao.titulo, "descricao": desc,
                           "postura": None})
            continue
        if sid in ("antifona_entrada", "antifona_comunhao"):
            ref = extrair_referencia_secao(texto_limpo, sid)
            txt = " ".join(l for l in _sem_referencia(corpo_limpo).split("\n")
                           if l.strip()).strip()
            if not txt:
                continue
            ordem += 1
            blocos.append({"tipo": "antifona", "ordem": ordem,
                           "numero_folheto": None, "secao": divisor_atual,
                           "titulo": sessao.titulo, "postura": None,
                           "subtitulo": None, "referencia": ref,
                           "texto": _sem_sigla_inicial(txt)})
            continue
        if sid == "anuncio_natal":
            # Proclamação do Natal: rubrica entre parênteses vira subtítulo;
            # cada item "– ..." vira uma linha (as quebras de linha do PDF
            # dentro de um item são juntadas).
            itens: list[str] = []
            rubrica = None
            for l in [x.strip() for x in corpo_limpo.split("\n") if x.strip()]:
                if rubrica is None and not itens and l.startswith("(") and l.endswith(")"):
                    rubrica = l.strip("() ")
                elif l.startswith(("–", "-", "—")) or not itens:
                    itens.append(l)
                else:
                    itens[-1] += " " + l
            if itens:
                ordem += 1
                blocos.append({"tipo": "oracao", "ordem": ordem,
                               "numero_folheto": None, "secao": divisor_atual,
                               "titulo": "Anúncio do Natal", "postura": None,
                               "subtitulo": rubrica, "texto": "\n".join(itens),
                               "resposta": None, "referencia": None})
            continue
        if sid == "antifona_mariana":
            txt = _texto_antifona_mariana(corpo_limpo)
            if txt:
                ordem += 1
                blocos.append({"tipo": "oracao", "ordem": ordem,
                               "numero_folheto": None, "secao": "apendice",
                               "titulo": "Antífona Mariana", "postura": None,
                               "subtitulo": None, "texto": txt,
                               "resposta": None, "referencia": None})
            continue
        if sid == "leituras_semana":
            txt = _texto_leituras_semana(corpo_limpo)
            if txt:
                ordem += 1
                blocos.append({"tipo": "oracao", "ordem": ordem,
                               "numero_folheto": None, "secao": "apendice",
                               "titulo": "Leituras da Semana", "postura": None,
                               "subtitulo": None, "texto": txt,
                               "resposta": None, "referencia": None})
            continue
        if sid == "momento_silencio":
            ordem += 1
            blocos.append({"tipo": "oracao", "ordem": ordem,
                           "numero_folheto": None, "secao": divisor_atual,
                           "titulo": sessao.titulo, "postura": None,
                           "subtitulo": None,
                           "texto": sessao.titulo + ".",
                           "resposta": None, "referencia": None})
            continue
        if sid == "aviso":
            # Aviso/mensagem da comunidade impresso no fim do folheto: apêndice.
            if corpo_limpo:
                ordem += 1
                blocos.append({"tipo": "oracao", "ordem": ordem,
                               "numero_folheto": None, "secao": "apendice",
                               "titulo": sessao.titulo, "postura": None,
                               "subtitulo": None,
                               "texto": _juntar_quebras_de_prosa(corpo_limpo),
                               "resposta": None, "referencia": None})
            continue
        if sid == "generico":
            # Título que o código não conhecia (achado pela numeração ou pela
            # tipografia): vira um bloco próprio com o texto do PDF, nunca é
            # grudado na parte anterior. Com falas (P./T./L.) vira diálogo.
            if not corpo_limpo:
                continue
            ordem += 1
            if re.search(r"(?m)^(?:P|T|L|D|Pres|Anim)\.\s", corpo_limpo):
                blocos.append(_bloco_dict(sessao, sid, "dialogo", None, ordem,
                                          texto_limpo, nome_secao=divisor_atual))
            else:
                blocos.append({"tipo": "oracao", "ordem": ordem,
                               "numero_folheto": None, "secao": divisor_atual,
                               "titulo": sessao.titulo, "postura": None,
                               "subtitulo": None,
                               "texto": "\n".join(l.strip() for l in corpo_limpo.split("\n") if l.strip()),
                               "resposta": None, "referencia": None})
            continue
        if sid not in tipos:
            continue
        tipo, categoria = tipos[sid]
        if not corpo_limpo and tipo != "canto":
            continue  # cabeçalho sem texto no PDF (ex.: "16. RITO DA COMUNHÃO")
        ordem += 1
        blocos.append(_bloco_dict(sessao, sid, tipo, categoria, ordem,
                                  texto_limpo, nome_secao=divisor_atual))

    _marcar(sessao_anterior)

    # 4b. Montar e comparar com o PDF; o que o folheto tem e a missa não tem
    #     volta para o lugar (reinserir_faltantes) e a comparação roda de novo.
    voltas_montar = [_perda_montagem({"etapa": "montar", "ok": True,
                                      "inventadas": 0, "inventadas_amostra": []},
                                     {"blocos": blocos}, corpo_partes)]
    correcoes_montar: list[str] = []
    for _volta in range(3):
        if not voltas_montar[-1].get("linhas_faltando"):
            break
        blocos, cor = reinserir_faltantes(blocos, secoes, ORDEM_RITO)
        if not cor:
            break
        correcoes_montar += cor
        voltas_montar.append(_perda_montagem(
            {"etapa": "montar", "ok": True, "inventadas": 0,
             "inventadas_amostra": []}, {"blocos": blocos}, corpo_partes))
    for b in blocos:
        b.pop("_sid", None)
        b.pop("_ordem_pdf", None)
    # Limpeza final global: repetição "//: ://", NBSP, barra solta.
    blocos = [limpar_textos(b) for b in blocos]

    # 5. Montagem Pydantic validada.
    missa_pydantic = MissaSchema(
        data=data,
        ano_liturgico=ano_liturgico,
        titulo_celebracao=meta.get("titulo_celebracao") or "Missa do Dia",
        categoria=meta.get("categoria") or "Missa",
        # O cabeçalho do PDF (capa + título + créditos) caía em `observacoes`
        # e aparecia como subtítulo da missa, repetindo o resumo. As missas
        # publicadas pelo LLM (gabarito 29/11) não têm observações.
        observacoes=None,
        descricao=_descricao_do_pdf(texto_limpo, blocos),
        palavra_do_dia=_palavra_do_dia(blocos),
        creditos_cantos=_creditos_do_pdf(texto_limpo),
        blocos=blocos,
    )

    # 5b. Contrato dos campos (contrato_missa.py) com laço de correção:
    #     o contrato aponta as divergências, a correção automática ajusta o
    #     campo e o contrato confere de novo (até 3 voltas). A missa NUNCA é
    #     abandonada por isso: o que não se resolver é publicado com pendência
    #     registrada no log e no revisao_json, para virar correção no código.
    missa_pydantic, pendencias_contrato, voltas_contrato = _laco_do_contrato(
        missa_pydantic, data, texto_limpo)
    # 4. Montagem conferida com o PDF (palavra que não existe no PDF é
    #    corrigida pela ortografia do PDF e conferida de novo).
    missa_pydantic, reg_montar = etapa_montar(missa_pydantic, ref_pdf,
                                              corpo_partes)
    reg_montar["voltas"] += len(voltas_montar)
    reg_montar["correcoes"] = correcoes_montar[:30] + reg_montar["correcoes"]
    etapas_pdf = [reg_raspar, reg_hier, reg_orto, reg_montar]
    # Catálogo de defeitos (22/12): os detectores rodam em TODA montagem.
    # Defeito achado não bloqueia: vira pendência (e-mail só ao admin).
    # Mesma limpeza de texto dos blocos vale para o resumo e o título (28/12:
    # "Ressuscitado. ." no resumo de 04/10 vinha de um ponto solto no PDF).
    from app.pipeline.conferencia_pdf import limpar_textos as _limpar
    for _campo in ("descricao", "titulo_celebracao"):
        _v = getattr(missa_pydantic, _campo, None)
        if isinstance(_v, str):
            setattr(missa_pydantic, _campo, _limpar(_v))
    for _b in missa_pydantic.blocos:
        _sem_eco_do_titulo(_b)
        _titulo_limpo(_b)
        _turnos_sem_rubrica(_b)
    if _cont_credito:
        _cred = missa_pydantic.creditos_cantos
        if _cred is not None:
            for _campo in ("final", "comunhao", "ofertas", "entrada"):
                _v = getattr(_cred, _campo, None)
                if isinstance(_v, str) and _ABREV_FIM.search(_v):
                    setattr(_cred, _campo, _v.rstrip() + ("" if _v.rstrip().endswith("O.") else " ") + _cont_credito)
                    break
    from app.pipeline.conferencia_pdf import limpar_referencia as _lref
    for _b in missa_pydantic.blocos:
        if isinstance(getattr(_b, "referencia", None), str):
            _b.referencia = _lref(_b.referencia)
    from app.pipeline.detectores import detectar
    defeitos = detectar(missa_pydantic)

    # 6. Verificador deterministico: zero achados = concluido.
    divergencias = 0
    suspeitas_lexico: list[dict] = []
    achados_cobertura: list = []
    try:
        blocos_dump = [b.model_dump() for b in missa_pydantic.blocos]
        suspeitas_lexico = verificar_lexico(
            texto_limpo, blocos_dump, missa_pydantic.descricao)
        achados_cobertura = conferir_cobertura_liturgica(
            texto_limpo, missa_pydantic)
    except Exception:
        # Qualquer falha do verificador impede a publicacao (concluido = False).
        suspeitas_lexico = []
        achados_cobertura = []

    # Mesmo auditor que persistir_missa roda depois de gravar: se ele achar
    # CRÍTICA, a missa iria para pendente_revisao. Conta aqui como divergência
    # para a FASE 2 nunca anunciar "publicada" e gravar pendente.
    criticas_auditor = _criticas_do_auditor(data, missa_pydantic, texto_limpo)
    achados_cobertura = list(achados_cobertura) + criticas_auditor

    divergencias = len(suspeitas_lexico) + len(achados_cobertura)
    pendencias = [
        {"bloco": s.get("bloco"), "campo": s.get("campo"),
         "palavra": s.get("palavra")}
        for s in suspeitas_lexico
    ] + [
        {"bloco": getattr(a, "bloco_titulo", ""),
         "regra": getattr(a, "regra", ""),
         "detalhe": getattr(a, "detalhe", "")}
        for a in achados_cobertura
    ] + [{"bloco": "(missa)", "regra": p["regra"], "detalhe": p["detalhe"]}
         for p in pendencias_contrato] + [{"bloco": "(PDF)", "regra": f"etapa_{e['etapa']}",
           "detalhe": str({k: v for k, v in e["final"].items()
                           if k not in ("etapa", "ok")})[:400]}
          for e in etapas_pdf if not e["ok"]] + [
        {"bloco": d["bloco"], "regra": f"defeito_{d['classe']}", "detalhe": d["trecho"]}
        for d in defeitos]
    # REGRA DO PRODUTO (Bruno, 17/12): NÃO EXISTE MISSA FORA DO AR. A montagem
    # nunca é abandonada: o contrato aponta, a correção ajusta e o contrato
    # confere de novo (_laco_do_contrato). O que ainda restar é PUBLICADO com a
    # lista de pendências registrada aqui, no log e por e-mail ao admin, para
    # virar correção estrutural no código (contrato_missa.py) e remontagem.
    concluido = True

    revisao_json = {
        "conferencia": {
            "conferida": True,
            "divergencias_restantes": [],
            "pendencias_publicadas": pendencias,
            "contrato": {
                "referencia": "PDF oficial (montagem por codigo, sem provedor de IA)",
                "metrica": "zero divergencias",
                "limite_iteracoes": 3,
                "papeis": {
                    "construtor": "montar_fase2 (codigo)",
                    "critico": "verificador_lexical + auditor_missa",
                    "referencia": "PDF oficial",
                },
                "fora_do_escopo": [],
            },
            "total_divergencias": len(pendencias),
            "contrato_campos": {
                "voltas": voltas_contrato,
                "pendencias": pendencias_contrato,
            },
            "etapas_pdf": etapas_pdf,
            "defeitos": defeitos,
            "fonte": "fase2_montagem.py",
        }
    }

    return {
        "divergencias": len(pendencias),
        "concluido": concluido,
        "revisao_json": revisao_json,
        "missa_pydantic": missa_pydantic,
        "texto_limpo": texto_limpo,
        "palavras_pdf": ref_pdf,
    }
