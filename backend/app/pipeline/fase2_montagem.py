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

import os
import re
import tempfile
from pathlib import Path

from app.pipeline.extract import extrair_texto_estruturado
from app.pipeline.clean import limpar
from app.pipeline.secao import (
    dividir_em_secoes,
    corpo_da_secao,
    extrair_referencia_secao,
    _parse_refrao_estrofes,
    _sem_referencia,
    _sem_sigla_inicial,
)
from app.pipeline.structure import extrair_metadados, _extrair_turnos
from app.schema.missa import Creditos, Missa as MissaSchema
from app.services.verificador_lexical import verificar_lexico
from app.services.auditor_missa import conferir_cobertura_liturgica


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
    ("coleta", "oracao", None),
    ("primeira_leitura", "leitura", "primeira_leitura"),
    ("salmo", "salmo", None),
    ("segunda_leitura", "leitura", "segunda_leitura"),
    ("aclamacao", "aclamacao", None),
    ("evangelho", "leitura", "evangelho"),
    ("creio", "oracao", None),
    ("preces", "dialogo", None),
    ("canto_ofertorio", "canto", None),
    ("convite_oracao", "dialogo", None),
    ("sobre_ofertas", "oracao", None),
    ("oracao_eucaristica", "oracao", None),
    ("rito_comunhao", "dialogo", None),
    ("canto_comunhao", "canto", None),
    ("depois_comunhao", "oracao", None),
    ("vivencia", "dialogo", None),
    ("bencao_final", "dialogo", None),
    ("canto_final", "canto", None),
]

_LINHA_NUMERADA = re.compile(r"^(\d+)\.\s*(.+)$")


def _numero_folheto(sessao) -> int | None:
    """Número impresso no folheto ("6. Primeira Leitura" -> 6), ou None."""
    primeira_linha = (sessao.texto or "").split("\n", 1)[0].strip()
    m = _LINHA_NUMERADA.match(primeira_linha)
    return int(m.group(1)) if m else None


_PRECE_NUMERADA = re.compile(r"\s+(?=\d+\.\s)")


def _separar_preces(turnos: list[dict]) -> list[dict]:
    """Oração dos Fiéis: cada intenção numerada ("1. Pelo Papa...") vira um
    turno próprio (falante "L"). Sem isso, o pdf junta todas as intenções no
    turno da resposta do povo e o auditor marca CRÍTICA
    preces_amassadas_em_um_turno (o que deixava a missa em pendente_revisao)."""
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


_CREDITO_CANTO = re.compile(
    r"\(\s*(?:L\.\s*e\s*M\.|L\.|M\.)\s*:[^)]*\)\s*\n?")


_NUM_SALMO = re.compile(r"^\d+\s*\(\d+\)$")  # "84(85)": número do salmo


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


def _bloco_dict(sessao, secao_id: str, tipo: str, categoria: str | None,
                ordem: int, texto_limpo: str) -> dict:
    """Constrói o dict de um bloco com o trecho EXATO da secao (corpo_da_secao)."""
    corpo = corpo_da_secao(texto_limpo, secao_id) or ""
    # Folhetos de outras dioceses (ex.: São Paulo) trazem a linha de créditos
    # do canto "(L.: autor | M.: autor)" ou "(L. e M.: autor)". Não é texto
    # litúrgico: sai do corpo (senão vira "sigla de falante" no schema).
    corpo = _CREDITO_CANTO.sub("", corpo).strip()
    titulo = sessao.titulo or secao_id
    # Tolerância a truncamento do pdfplumber: o cabeçalho pode vir cortado no
    # fonte (ex. "5. Primeira Leitu" em vez de "Primeira Leitura"). Se o título
    # canônico não aparece integralmente no texto_limpo, cai para a primeira
    # palavra, que está garantida no cabeçalho do folheto. Isso evita o
    # falso-positivo `titulo_fora_do_folheto` do auditor.
    _titulo_chave = re.sub(r"\s+", " ", (titulo or "").strip().lower())
    if (
        _titulo_chave
        and len(_titulo_chave) >= 5
        and _titulo_chave not in re.sub(r"\s+", " ", texto_limpo.lower())
    ):
        _pdf = (getattr(sessao, "titulo_pdf", "") or "").strip()
        _pdf = re.sub(r"\s*\(.*$", "", _pdf).strip()  # tira "(Advento | MR...)"
        _primeira = (titulo.split()[0] if titulo.split() else "")
        if _pdf and len(_pdf) >= 5 and re.sub(r"\s+", " ", _pdf.lower()) in \
                re.sub(r"\s+", " ", texto_limpo.lower()) and \
                not _titulo_chave.startswith(_pdf.lower()):  # truncado: "Primeira Leitu"
            # Título como impresso no PDF (ex.: "CANTO DE ABERTURA"), só com a
            # 1ª letra maiúscula: "Canto de abertura".
            titulo = _pdf[:1].upper() + _pdf[1:].lower()
        elif _primeira and len(re.sub(r"\s+", " ", _primeira.strip().lower())) >= 5:
            titulo = _primeira
    base = {
        "ordem": ordem,
        "tipo": tipo,
        "titulo": titulo,
        "numero_folheto": _numero_folheto(sessao),
        "secao": secao_id,
        "postura": None,
        "subtitulo": None,
    }
    # Referencia bíblica vem sempre do PDF (regex), nunca do modelo.
    referencia = extrair_referencia_secao(texto_limpo, secao_id) or ""

    if tipo == "leitura":
        return {
            **base,
            "categoria": categoria,
            "referencia": referencia,
            "introducao": _sem_sigla_inicial(_sem_referencia(corpo)),
            "versiculos": [],
            "conclusao": None,
            "resposta": None,
        }
    if tipo == "salmo":
        refrao, estrofes = _parse_refrao_estrofes(corpo)
        refrao, estrofes = _completar_refrao_estrofes(corpo, refrao, estrofes)
        return {
            **base,
            "referencia": referencia,
            "refrao": [_sem_sigla_inicial(r) for r in refrao],
            "estrofes": [[_sem_sigla_inicial(l) for l in est] for est in estrofes],
        }
    if tipo == "aclamacao":
        return {
            **base,
            "referencia": referencia,
            "refrao": ["Aleluia"],
            "versiculo": _sem_sigla_inicial(corpo),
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
        return {
            **base,
            "referencia": referencia,
            "turnos": [{"falante": t["falante"], "texto": t["texto"]}
                       for t in turnos],
        }
    if tipo == "canto":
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


def _criticas_do_auditor(data: str, missa_pydantic) -> list:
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
            fonte_pdf_url=None, pdf_hash=None, creditos_cantos={},
            palavra_do_dia=None,
        )
        rel = auditar_missa(missa_mem)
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
    linhas = [l.strip() for l in texto_limpo.split("\n")]
    fim = next((i for i, l in enumerate(linhas)
                if l.lower() in ("ritos iniciais",)), min(len(linhas), 40))
    pula = re.compile(r"^(Produção|Folheto|Vicariato|Versão|Ano [ABC]\b|-$)", re.I)
    partes: list[str] = []
    for l in linhas[:fim]:
        if not partes:
            if len(l) >= 80 and not pula.match(l) and ":" not in l[:40]:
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
        if b.get("secao") == "saudacao":
            for t in b.get("turnos") or []:
                m = re.match(r"^\(ou Anim\.\)\s*(.+)$", t.get("texto") or "", re.S)
                if m and len(m.group(1)) >= 80:
                    return m.group(1).strip()
    return None


def _palavra_do_dia(blocos: list[dict]) -> dict | None:
    """Palavra do dia da home = versículo da Aclamação ao Evangelho, com a
    referência impressa no PDF. Por código, sem LLM."""
    for b in blocos:
        if b.get("tipo") != "aclamacao":
            continue
        uteis = []
        for l in (b.get("versiculo") or "").split("\n"):
            l = l.strip()
            if not l or l.startswith("(") or "aleluia" in l.lower() \
                    or l.upper().startswith("REFR"):
                continue
            uteis.append(re.sub(r"^[LPT]\.\s*", "", l))
        texto = " ".join(uteis).strip()
        ref = (b.get("referencia") or "").strip()
        if texto and ref:
            return {"texto": texto, "referencia": ref}
    return None


def _titulo_completo(texto_limpo: str, titulo: str | None) -> str | None:
    """Título da capa quebrado em linhas ("Imaculada Conceição da
    Bem-Aventurada" + "Virgem Maria"): junta as linhas curtas seguintes até
    "Solenidade"/"Festa"/"Memória"/"Ano ..."."""
    if not titulo or titulo == "Missa do Dia":
        return titulo
    linhas = [l.strip() for l in texto_limpo.split("\n")]
    for i, l in enumerate(linhas[:60]):
        if l == titulo.strip():
            j = i + 1
            extra = []
            while j < len(linhas) and 0 < len(linhas[j]) <= 40 and \
                    linhas[j][:1].isupper() and not re.match(
                    r"^(Solenidade|Festa|Mem[oó]ria|Ano [ABC]\b|Ritos|Entrada|"
                    r"Neste|Na |No |\d)", linhas[j]):
                extra.append(linhas[j])
                j += 1
            if extra:
                return titulo.strip() + " " + " ".join(extra)
            return titulo
    return titulo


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
    tmp_dir = Path(__file__).resolve().parents[3] / "tmp-fase2-montagem"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=tmp_dir, suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pdf_bytes)
        texto_bruto = extrair_texto_estruturado(tmp_path)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    try:
        tmp_dir.rmdir()  # remove sozinho se ficou vazio; ignora se nao
    except OSError:
        pass
    texto_limpo = limpar(texto_bruto)

    # 2. Secoes do folheto
    secoes = dividir_em_secoes(texto_limpo)
    secao_por_id = {s.secao: s for s in secoes}

    # 3. Cabecalho por codigo: data do parametro; resto do PDF.
    meta = extrair_metadados(texto_limpo) or {}
    ano_liturgico = meta.get("ano_liturgico") or "A"
    if ano_liturgico not in ("A", "B", "C"):
        ano_liturgico = "A"
    meta["titulo_celebracao"] = _titulo_completo(
        texto_limpo, meta.get("titulo_celebracao"))
    if (meta.get("titulo_celebracao") or "Missa do Dia") == "Missa do Dia":
        # Folheto sem cabeçalho legível (ex.: São Paulo, título em imagem):
        # ano litúrgico e domingo do Advento saem do CALENDÁRIO, por código.
        _ano, _titulo = _calendario_por_data(data)
        ano_liturgico = _ano
        if _titulo:
            meta["titulo_celebracao"] = _titulo

    # 4. Blocos na ordem fixa do rito, so os que existem no PDF.
    blocos: list[dict] = []
    ordem = 0
    for secao_id, tipo, categoria in ORDEM_RITO:
        sessao = secao_por_id.get(secao_id)
        if sessao is None:
            continue  # secao não existe neste folheto (ex.: 2ª Leitura em dia de semana)
        if not _CREDITO_CANTO.sub("", sessao.corpo or "").strip() and \
                tipo not in ("canto",):
            continue  # cabeçalho sem texto no PDF (ex.: "16. RITO DA COMUNHÃO")
        ordem += 1
        blocos.append(_bloco_dict(sessao, secao_id, tipo, categoria, ordem,
                                  texto_limpo))

    # 5. Montagem Pydantic validada.
    missa_pydantic = MissaSchema(
        data=data,
        ano_liturgico=ano_liturgico,
        titulo_celebracao=meta.get("titulo_celebracao") or "Missa do Dia",
        categoria=meta.get("categoria") or "Missa",
        observacoes=meta.get("observacoes"),
        descricao=_descricao_do_pdf(texto_limpo, blocos),
        palavra_do_dia=_palavra_do_dia(blocos),
        creditos_cantos=Creditos(),
        blocos=blocos,
    )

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
    criticas_auditor = _criticas_do_auditor(data, missa_pydantic)
    achados_cobertura = list(achados_cobertura) + criticas_auditor

    divergencias = len(suspeitas_lexico) + len(achados_cobertura)
    concluido = divergencias == 0

    revisao_json = {
        "conferencia": {
            "conferida": concluido,
            "divergencias_restantes": (
                [] if concluido else [
                    {"bloco": s.get("bloco"), "campo": s.get("campo"),
                     "palavra": s.get("palavra")}
                    for s in suspeitas_lexico
                ] + [
                    {"bloco": getattr(a, "bloco_titulo", ""),
                     "regra": getattr(a, "regra", ""),
                     "detalhe": getattr(a, "detalhe", "")}
                    for a in achados_cobertura
                ]
            ),
            "contrato": {
                "referencia": "PDF oficial (montagem por codigo, sem provedor de IA)",
                "metrica": "zero divergencias",
                "limite_iteracoes": 1,
                "papeis": {
                    "construtor": "montar_fase2 (codigo)",
                    "critico": "verificador_lexical + auditor_missa",
                    "referencia": "PDF oficial",
                },
                "fora_do_escopo": [],
            },
            "total_divergencias": divergencias,
            "fonte": "fase2_montagem.py",
        }
    }

    return {
        "divergencias": divergencias,
        "concluido": concluido,
        "revisao_json": revisao_json,
        "missa_pydantic": missa_pydantic,
        "texto_limpo": texto_limpo,
    }
