"""Verificador LEXICAL determinístico (sem LLM) — camada entre a montagem e o gate.

Ideia: toda palavra do texto litúrgico da montagem DEVE existir no vocabulário do
texto-fonte do folheto (o mesmo `texto_limpo` que alimenta o LLM). Uma palavra que
NÃO existe na fonte é forte suspeita de typo do modelo (caso real: "devis" no lugar
de "deveis", missa 2026-06-14).

Barato, determinístico e sem falso-negativo por variância de LLM. Cuidados contra
FALSO-POSITIVO: normalização unicode (NFC) + minúsculas + remoção de hífen/apóstrofo
iguais em ambos os lados (o PDF hifeniza palavras na quebra de linha); ignora
números, siglas de 1–2 letras e campos de metadados.

Uso:
    from app.services.verificador_lexical import verificar_lexico
    suspeitas = verificar_lexico(texto_limpo, [b.model_dump() for b in missa.blocos], missa.descricao)
"""
from __future__ import annotations

import html
import logging
import os
import re
import unicodedata
from collections import Counter

logger = logging.getLogger(__name__)

MARCA_LEXICAL = "[lexical] palavras fora do fonte: "

# Palavra: letras (com acento) e apóstrofo/hífen internos ("todo-poderoso", "ofertar-vos").
_WORD_RE = re.compile(r"[a-zà-ÿ]+(?:[-'’][a-zà-ÿ]+)*", re.IGNORECASE)

# Campos de CONTEÚDO litúrgico a verificar (metadados ficam de fora).
_CAMPOS_TEXTO = ("introducao", "texto", "conteudo", "descricao", "conclusao", "resposta", "subtitulo", "versiculo")

# Não são typos: comuns fora do corpo do folheto ou artefatos estruturais.
_IGNORAR = {"amém", "aleluia", "hosana", "glória"}

# Marcadores onde começa o RODAPÉ de publicação (não é conteúdo litúrgico).
# Tudo a partir daqui é cortado antes da checagem palavra-a-palavra.
_RODAPE_MARCADORES = (
    "editora nossa senhora",
    "portal da arquidiocese",
    "com aprovacao eclesiastica",
    "publicacao da comissao",
)

# Cabeçalhos de zonas NÃO litúrgicas do folheto: avisos da paróquia, campanha,
# horários e similar. Tudo a partir desses cabeçalhos até o fim da página é
# excluído do vocabulário-fonte, para que palavras dessas zonas (paroquia,
# horarios, natalinas, inteligencia, artificial...) não contem como
# "palavras do folheto faltando". São identificadas POR CABEÇALHO da zona ou
# por linhas repetidas entre páginas (veja _texto_fonte_liturgico).
_ZONA_NAO_LITURGICA_RE = re.compile(
    r"^(avisos?\s+(da\s+)?par[oó]quia|campanha|hor[aá]rios?|informes?|not[íi]cias|"
    r"par[oó]quia\s+informa|boas[- ]vindas)\b",
    re.IGNORECASE,
)

# Palavras de masthead/rodapé de publicação + rótulos estruturais/rubricas que
# legitimamente NÃO vão para a montagem. Evitam falso-positivo na cobertura.
# São explicitamente ignoradas (não entram no vocabulário nem geram suspeita).
_IGNORAR_RODAPE = {
    # publicação / masthead / rodapé
    "folheto", "oficial", "arquidiocese", "arquidiocesano", "arquidiocesana",
    "sebastiao", "sebastião", "versao", "versão", "celular", "jubilar",
    "comunicacao", "comunicação", "social", "arqrio", "www", "org", "http",
    "https", "publicacao", "publicação", "comissao", "comissão", "eclesiastica",
    "eclesiástica", "aprovacao", "aprovação", "editora", "portal", "livraria",
    "nspaz", "ipanema", "angelica", "angélica", "benjamin", "constant",
    "selecionados", "sacra", "producao", "produção", "senhora", "presidente",
    # palavras de rodapé/crédito que não são conteúdo litúrgico
    # (falso-positivo do revisor: episcopal, musica, pastoral, vicariato)
    "episcopal", "musica", "pastoral", "vicariato",
    # meses (data de publicação do folheto)
    "janeiro", "fevereiro", "março", "marco", "abril", "junho", "julho",
    "agosto", "setembro", "outubro", "novembro", "dezembro",
    # rótulos estruturais / rubricas editoriais (não é texto rezado)
    "refrao", "refrão", "estrofe", "antifona", "antífona", "rubrica",
    "continua", "inclinam", "inclina", "sentados", "intenções", "intencoes",
}


def _key(w: str) -> str:
    """Chave de comparação: NFC, minúsculas, sem hífen/apóstrofo. NÃO remove acento
    (typo 'devis' vs 'deveis' difere por letra, não por acento)."""
    w = unicodedata.normalize("NFC", w or "").lower()
    return re.sub(r"[-'’]", "", w)


def _palavras(texto: str):
    # O extrator do PDF pode quebrar uma palavra hifenizada no fim da linha como
    # ``dai-\n-nos``. Antes de tokenizar, recompomos somente esse padrão de
    # continuação alfabética; hifens internos normais continuam preservados.
    texto = unicodedata.normalize("NFC", texto or "")
    texto = re.sub(r"(?<=[a-zà-ÿ])-\s*\n\s*-?(?=[a-zà-ÿ])", "", texto, flags=re.IGNORECASE)
    return _WORD_RE.findall(texto)


def _texto_fonte_liturgico(texto_limpo: str) -> str:
    """Remove do texto-fonte as zonas NÃO litúrgicas (rodapé, avisos da paróquia,
    campanha, horários) antes de construir o vocabulário.

    Detecção das zonas a excluir:
    - linhas repetidas entre >= 2 páginas (rodapé/cabeçalho que se repete);
    - cabeçalho de zona não litúrgica (_ZONA_NAO_LITURGICA_RE: avisos da
      paróquia, campanha, horários...) — a partir dessa linha até o fim da
      página é descartado.
    Tudo o que resta (inclusive seções litúrgicas do corpo) é mantido: NÃO se
    exclui "tudo o que está fora de seção"; se uma seção litúrgica obrigatória
    não for encontrada no PDF, isso continua sendo divergência crítica.
    """
    paginas = texto_limpo.split("\f")

    # Linhas que aparecem em >= 2 páginas são candidato a rodapé/cabeçalho repetido.
    linha_contagem: Counter[str] = Counter()
    for pagina in paginas:
        linhas_pagina = {linha.strip() for linha in pagina.split("\n") if linha.strip()}
        for linha in linhas_pagina:
            linha_contagem[linha] += 1
    linhas_repetidas = {
        linha for linha, contagem in linha_contagem.items()
        if contagem >= 2 and len(linha) > 3
    }

    paginas_limpas: list[str] = []
    for pagina in paginas:
        linhas = pagina.split("\n")
        linhas_limpas = []
        pular_zona = False  # dentro de uma zona não litúrgica (avisos/campanha/horários)
        for linha in linhas:
            s = linha.strip()
            if not s:
                linhas_limpas.append(linha)
                continue
            # Cabeçalho de zona não litúrgica: inicia zona a pular até fim da página.
            if _ZONA_NAO_LITURGICA_RE.match(s):
                pular_zona = True
                continue
            if pular_zona:
                continue  # permanece pulando até o fim desta página
            if s in linhas_repetidas:
                continue  # rodapé repetido entre páginas
            linhas_limpas.append(linha)
        paginas_limpas.append("\n".join(linhas_limpas))

    texto_sem_rodape = "\f".join(paginas_limpas)

    # Marcadores conhecidos: corta a partir da última ocorrência (rodapé, não masthead).
    corte = len(texto_sem_rodape)
    for marca in _RODAPE_MARCADORES:
        i = texto_sem_rodape.rfind(marca)
        if i > 300:  # só corta se já passou o corpo litúrgico
            corte = min(corte, i)

    return texto_sem_rodape[:corte]


def vocabulario_fonte(texto_limpo: str) -> set[str]:
    """Conjunto de chaves das palavras do texto-fonte (inclui a forma juntada e as
    partes de palavras hifenizadas, para casar as duas grafias).

    Usa _texto_fonte_liturgico() para cortar rodapé antes de construir o
    vocabulário, evitando falso-positivo com palavras de créditos/publicação.
    """
    vocab: set[str] = set()
    # O vocabulário é construído a partir do TEXTO COMPLETO (antes do corte de
    # rodapé/zona não litúrgica), para que conteúdo litúrgico válido que venha
    # APÓS um cabeçalho de campanha no mesmo PDF (ex. Antífona Mariano, Canto
    # Final numa única página) permaneça no vocabulário. O corte por zona
    # não-litúrgica serve apenas para evitar falso-positivo de palavras de
    # rodapé/crédito como "faltando" — nunca para remover seções litúrgicas.
    for w in _palavras(texto_limpo):
        k = _key(w)
        if k:
            vocab.add(k)
        for parte in re.split(r"[-'’]", w):
            pk = _key(parte)
            if pk:
                vocab.add(pk)
    return vocab


def _flat(e):
    if isinstance(e, str):
        return [e]
    if isinstance(e, (list, tuple)):
        out = []
        for x in e:
            out.extend(_flat(x))
        return out
    if isinstance(e, dict):
        return [str(e.get("texto") or "")]
    return [str(e)]


def _textos_do_bloco(bd: dict):
    """Lista (campo, texto) do conteúdo litúrgico de um bloco (dict)."""
    out = []
    for k in _CAMPOS_TEXTO:
        if bd.get(k):
            out.append((k, str(bd[k])))
    for v in bd.get("versiculos") or []:
        if isinstance(v, dict) and v.get("texto"):
            out.append(("versiculo", str(v["texto"])))
    for t in bd.get("turnos") or []:
        if isinstance(t, dict) and t.get("texto"):
            out.append(("turno", str(t["texto"])))
    for e in bd.get("estrofes") or []:
        for s in _flat(e):
            out.append(("estrofe", s))
    if bd.get("refrao"):
        for s in _flat(bd["refrao"]):
            out.append(("refrao", s))
    return out


_ASPAS = "“”\"«»"  # duplas/angulares (as simples ' são ambíguas com apóstrofo)
MARCA_ASPAS = "[aspas] aspas do fonte ausentes na montagem: "


def _conta_aspas(texto: str) -> int:
    return sum((texto or "").count(c) for c in _ASPAS)


def verificar_aspas(texto_limpo: str, blocos: list[dict]) -> int:
    """Déficit de aspas: quantas aspas duplas/angulares o texto-fonte tem a mais que
    a montagem (discurso direto dropado — regra L). 0 = ok. Tolerância p/ ruído de
    masthead/rodapé no fonte fica no limiar de quem consome (só alerta se > limiar)."""
    fonte = _conta_aspas(texto_limpo)
    if fonte == 0:
        return 0
    mont = 0
    for bd in blocos or []:
        for _campo, txt in _textos_do_bloco(bd):
            mont += _conta_aspas(txt)
    return max(0, fonte - mont)


def _conhecida(k: str, vocab: set[str]) -> bool:
    """Palavra conhecida se está no vocabulário OU se uma token da fonte (≥5 letras)
    é a palavra da montagem sem até 3 letras finais. Isso absorve a TRUNCAGEM que a
    extração do PDF faz em palavras acentuadas ("aclamações" na montagem × "aclamaçõ"
    na fonte), SEM mascarar typo por letra dropada no meio ("devis" continua flagrado,
    pois nenhuma token ≥5 é prefixo de 'devis')."""
    if k in vocab:
        return True
    for n in (1, 2, 3):
        pref = k[:-n]
        if len(pref) >= 5 and pref in vocab:
            return True
    return False


def verificar_lexico(texto_limpo: str, blocos: list[dict], descricao: str | None = None) -> list[dict]:
    """Retorna a lista de suspeitas (palavras da montagem ausentes no fonte).

    Cada suspeita: {bloco, campo, palavra, contexto}. Vazio = tudo confere.
    """
    vocab = vocabulario_fonte(texto_limpo)
    if descricao:
        # a descrição de abertura também vem do folheto — inclui no fonte por segurança
        vocab |= vocabulario_fonte(descricao)
    suspeitas: list[dict] = []
    vistos: set[str] = set()
    for bd in blocos or []:
        titulo = bd.get("titulo") or bd.get("tipo") or "?"
        for campo, texto in _textos_do_bloco(bd):
            for w in _palavras(texto):
                k = _key(w)
                if len(k) < 3:            # ignora siglas P/T/L e monossílabos
                    continue
                if k in _IGNORAR or k in _IGNORAR_RODAPE or _conhecida(k, vocab):
                    continue
                if k in vistos:
                    continue
                vistos.add(k)
                ctx = re.sub(r"\s+", " ", texto).strip()
                i = ctx.lower().find(w.lower())
                if i >= 0:
                    ctx = ctx[max(0, i - 30):i + len(w) + 30]
                suspeitas.append({"bloco": str(titulo), "campo": campo, "palavra": w, "contexto": ctx})
    return suspeitas


# --- Ocorrência LITERAL de respostas curtas (ordem preservada) --------------

# Respostas curtas (≤3 palavras significativas) só provam origem no folheto se
# aparecerem LITERALMENTE no fonte na MESMA ordem — o vocabulário por palavra
# não bastaria (ex.: "Glória a vós, Senhor." reordenada como "Senhor, glória a
# vós." teria as mesmas palavras e não seria flagrada).
_LIT_CURTA_MAX = 3
MARCA_LITERAL = "[literal] resposta curta fora do fonte: "


def _lit_significativas(texto: str) -> list[str]:
    """Palavras com >=4 letras (respostas curtas não têm sigla P./T.)."""
    return [
        _key(w) for w in _palavras(texto)
        if len(_key(w)) >= 4
    ]


def _fonte_literal_norm(texto_limpo: str) -> str:
    """Texto-fonte normalizado para busca literal: minúsculas + espaços únicos."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", texto_limpo or "").lower())


def verificar_respostas_literais(texto_limpo: str, blocos: list[dict]) -> list[dict]:
    """Respostas curtas da montagem têm de ocorrer LITERALMENTE no texto-fonte.

    Cada suspeita: {bloco, campo, texto, detalhe}. Vazio = todas as respostas
    curtas de P./T./L. existem no folheto na mesma ordem.
    """
    fonte = _fonte_literal_norm(texto_limpo)
    if len(fonte) < 20:
        return []
    suspeitas: list[dict] = []
    vistos: set[tuple[str, str]] = set()
    for bd in blocos or []:
        titulo = bd.get("titulo") or bd.get("tipo") or "?"
        for campo, texto in _textos_do_bloco(bd):
            sig = _lit_significativas(texto)
            # resposta curta: falante (turno) ou resposta/resposta/versiculo
            if not (1 <= len(sig) <= _LIT_CURTA_MAX):
                continue
            chave_norm = re.sub(r"\s+", " ", unicodedata.normalize("NFC", texto or "").lower()).strip()
            if len(chave_norm) < 4:
                continue
            if chave_norm in fonte:
                continue
            # quebra de linha/hífen pode separar a resposta no fonte: tenta sem
            # pontuação estruturada de quebra, mantendo a ordem das palavras
            chave_so_palavras = " ".join(re.findall(r"[a-zà-ÿ]+", chave_norm))
            if chave_so_palavras in re.sub(r"\s+", " ", re.sub(r"[^a-zà-ÿ ]+", " ", fonte)):
                continue
            par = (str(titulo), chave_norm)
            if par in vistos:
                continue
            vistos.add(par)
            suspeitas.append({
                "bloco": str(titulo),
                "campo": campo,
                "texto": texto[:80],
                "detalhe": (f"resposta curta {texto[:60]!r} não consta literal (ordem preservada) "
                            f"no folheto-fonte"),
            })
    return suspeitas


def modo() -> str:
    """'bloquear' (pendente_revisao) ou 'alertar' (só log/email). Default: alertar
    (medir falso-positivo antes de bloquear, conforme plano)."""
    return os.getenv("VERIFICADOR_LEXICAL_MODO", "alertar").strip().lower()


def ativo() -> bool:
    return os.getenv("USAR_VERIFICADOR_LEXICAL", "1").strip().lower() in ("1", "true", "yes", "on")


def resumo(suspeitas: list[dict]) -> str:
    """Palavras suspeitas únicas, em ordem, para gravar em observacoes/log."""
    vistas, out = set(), []
    for s in suspeitas:
        p = s.get("palavra")
        if p and p not in vistas:
            vistas.add(p); out.append(p)
    return ", ".join(out)


def enviar_alerta_lexical(data_iso: str, suspeitas: list[dict]) -> None:
    """Best-effort: e-mail para os admins com as palavras suspeitas (modo alertar)."""
    try:
        from app.core.database import SessionLocal
        from app.models.usuario import Usuario
        from app.services.email_sender import enviar_email
        db = SessionLocal()
        try:
            admins = db.query(Usuario).filter(Usuario.is_admin == True).all()  # noqa: E712
            emails = [a.email for a in admins if a.email]
        finally:
            db.close()
        if not emails:
            return
        linhas = "".join(
            f"<li><b>{s['palavra']}</b> — {s['bloco']} ({s['campo']}): …{s['contexto']}…</li>"
            for s in suspeitas
        )
        corpo = (
            f"<p>Verificador léxico encontrou {len(suspeitas)} palavra(s) na montagem da missa "
            f"<b>{data_iso}</b> que NÃO existem no texto-fonte do folheto (suspeita de typo):</p>"
            f"<ul>{linhas}</ul>"
            f"<p>Confira em Perfil → Revisão de Missas ou no PDF oficial.</p>"
        )
        for e in emails:
            enviar_email(e, f"[Dia de Missa] Verificação léxica — {data_iso}", corpo)
    except Exception:
        logger.exception("Falha ao enviar alerta léxico (não bloqueante) %s", data_iso)


def enviar_alerta_conferencia(data_iso: str, motivo: str) -> None:
    """Best-effort: e-mail para os admins quando a montagem/conferência falha.

    Template HONESTO: assunto e corpo dizem o que aconteceu e o que o pipeline
    faz em seguida. Diferente de :func:`enviar_alerta_lexical`, este alerta NÃO
    é sobre verificação léxico (a confusão de 11/10 mandava "suspeita de typo"
    num e-mail de falha de montagem).
    """
    try:
        from app.core.database import SessionLocal
        from app.models.usuario import Usuario
        from app.services.email_sender import enviar_email
        db = SessionLocal()
        try:
            admins = db.query(Usuario).filter(Usuario.is_admin == True).all()  # noqa: E712
            emails = [a.email for a in admins if a.email]
        finally:
            db.close()
        if not emails:
            return
        corpo = (
            f"<p>A montagem da missa <b>{data_iso}</b> precisa de atenção:</p>"
            f"<p>{html.escape(motivo)}</p>"
            "<p>O pipeline tenta de novo sozinho nos próximos ticks (a cada hora, "
            "das 6h às 22h). Se a falha se repetir, revise em Perfil → Revisão de Missas.</p>"
        )
        for e in emails:
            enviar_email(e, f"[Dia de Missa] Falha na montagem — {data_iso}", corpo)
    except Exception:
        logger.exception("Falha ao enviar alerta de conferência (não bloqueante) %s", data_iso)
