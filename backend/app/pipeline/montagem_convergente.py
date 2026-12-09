"""Fluxo "montagem com conferência convergente" (passos 3–6 do redesenho).

3. MAPA LITÚRGICO prévio (visão, não monta): lê o PDF e produz o mapa do conteúdo
   e da hierarquia litúrgica, sem avaliar o projeto editorial.
4. MONTAGEM só-multimodal (Sonnet + mapa). Falhou o multimodal → levanta exceção
   (o chamador agenda retry + alerta). Texto puro NUNCA publica por aqui.
5. Verificações em camadas: schema (no montar) + correções determinísticas +
   checagens de conteúdo e hierarquia litúrgica contra o MAPA.
6. CONFERENTE independente com LAÇO: compara o conteúdo litúrgico da montagem
   com o PDF, emite
   divergências acionáveis, corrige e reconfere (máx. 3 iterações). Convergiu
   limpo → aprovada; senão → não aprovada (chamador põe pendente_revisao + e-mail).

Modelos configuráveis por env (MODELO_MAPA, MODELO_CONFERENTE); se apontarem para
um modelo Gemini/Google e houver OPENROUTER_API_KEY, roteia via OpenRouter; senão
usa o modelo multimodal padrão (ANTHROPIC_MODEL_MM, ex.: claude-sonnet-5).
"""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from pydantic import ValidationError
from typing import Optional

from app.schema.missa import Missa
from app.llm.prompts import SYSTEM_PROMPT, build_user_prompt_mm
from app.pipeline.secao import ancorar_blocos, dividir_em_secoes, mapear_bloco
from app.pipeline.structure_llm import (
    _run_coro, _montar_missa, _limpar_cercas, _norm_busca,
    _corrigir_posicao_refrao, _inserir_repeticoes_estrofes,
    _limpar_numero_estrofe_orfao, _dedup_momento_silencio,
    _TIPO_PARA_CLASSE, _coagir_nulos,
)

logger = logging.getLogger(__name__)

# O limite é parte do contrato operacional: configuração não pode aumentá-lo
# silenciosamente acima das três tentativas aprovadas para esta etapa.
MAX_ITER_CONFERENCIA = max(1, min(int(os.getenv("CONFERENCIA_MAX_ITER", "3")), 3))

# Seções litúrgicas obrigatórias: se o modelo declarar um bloco desses mas o PDF
# oficial não tiver a seção correspondente, é divergência crítica (não publica).
SECOES_OBRIGATORIAS = {
    "primeira_leitura", "segunda_leitura", "salmo", "salmo_responsorial",
    "evangelho", "creio", "preces",
}

# Sinaliza se alguma chamada do pipeline usou o OpenRouter como fallback de
# retryable do Gemini (503/429/529 esgotados no primário + reserva). É resetado
# a cada montagem em montar_com_conferencia e lido para incluir em `meta` e
# forçar pendente_revisao no orquestrador de publicação.
_usou_openrouter_fallback = False


class ConferenciaIndisponivel(RuntimeError):
    """A fonte de verdade ou o crítico não pôde ser consultado.

    A ausência de uma crítica independente não é evidência de aprovação.  O
    chamador transforma esta exceção em ``pendente_revisao`` e preserva uma
    publicação anterior que já tenha sido aprovada.
    """


def _contrato_gauntlet() -> dict:
    """Evidência persistida do contrato usado nesta execução.

    O contrato torna auditável o que foi aceito: o PDF é a referência; a métrica
    não inclui diagramação, apenas texto e hierarquia litúrgicos; e o limite
    automático é de três correções antes de retenção humana.
    """
    return {
        "objetivo": "fidelidade do conteúdo e da hierarquia litúrgicos ao PDF oficial",
        "referencia": "PDF oficial da mesma edição — versão Celular",
        "metrica": "zero divergências litúrgicas pendentes",
        "limite_iteracoes": MAX_ITER_CONFERENCIA,
        "fora_do_escopo": [
            "projeto editorial", "diagramação", "paginação", "cores", "tipografia", "imagens",
        ],
        "papeis": {
            "construtor": "montagem a partir do PDF oficial versão Celular",
            "critico": "conferente em contexto separado, sem o raciocínio do construtor",
            "referencia": "mapa litúrgico + texto extraído do PDF Celular",
        },
        "fontes": {
            "principal": "Celular: única fonte de extração e estruturação",
            "secundaria": "Celebrante: conferência de falas do presidente, rubricas e Oração Eucarística",
            "vedada_para_extracao": "Assembleia: nunca usada como fallback ou fonte de extração",
        },
    }


# ---------------------------------------------------------------- modelos/roteamento
def _modelo(papel: str) -> str:
    # O default muda com o provider: o Gemini usa seu próprio catálogo de modelos
    # (gemini-2.0-flash, gemini-3.6-flash) — pedir "claude-sonnet-5" para o Gemini
    # retorna 404. Anthropic e DeepSeek mantêm o histórico.
    provider = os.getenv("LLM_PROVIDER", "anthropic").lower()
    if provider == "gemini":
        padrao = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
    elif provider == "deepseek":
        padrao = os.getenv("DEEPSEEK_MODEL_MM", "deepseek-chat")
    else:
        padrao = os.getenv("ANTHROPIC_MODEL_MM", "claude-sonnet-5")
    if papel == "mapa":
        return os.getenv("MODELO_MAPA") or padrao
    if papel == "conferente_celebrante":
        return os.getenv("MODELO_CONFERENTE_CELEBRANTE") or os.getenv("MODELO_MAPA") or padrao
    if papel.startswith("conferente"):
        return os.getenv("MODELO_CONFERENTE") or padrao
    return padrao  # montagem


def _pdf_para_provedor(pdf_bytes: bytes) -> bytes:
    """Remove só espaço em branco antes do cabeçalho para transporte ao LLM.

    Alguns PDFs oficiais linearizados vêm com CR/LF/espaços antes de ``%PDF``.
    Isso é aceito pelos leitores de PDF, mas certos provedores multimodais exigem
    que o cabeçalho esteja no byte zero. A normalização é uma cópia exclusiva do
    transporte: o PDF bruto continua sendo o que é arquivado, hasheado e usado
    como referência auditável do Gauntlet.
    """
    if pdf_bytes.startswith(b"%PDF-"):
        return pdf_bytes
    normalizado = pdf_bytes.lstrip(b"\x09\x0a\x0c\x0d\x20")
    if normalizado.startswith(b"%PDF-"):
        logger.info("PDF oficial normalizado para transporte ao provedor (%d bytes de prefixo)",
                    len(pdf_bytes) - len(normalizado))
        return normalizado
    return pdf_bytes


async def _gerar(
    papel: str, system: str, user: str, pdf_bytes: bytes,
    temperature: float | None = None,
) -> str:
    """Gera com `temperature` propagada ao provedor.

    `temperature=0` é o padrão para todas as chamadas do Gauntlet (mapa,
    conferente, conferente Celebrante e correção), tornando a extração e a
    correção determinísticas. O valor é repassado para Gemini, Anthropic e para
    o fallback OpenRouter.
    """
    modelo = _modelo(papel)
    pdf_provedor = _pdf_para_provedor(pdf_bytes)
    ehg = ("google/" in modelo) or ("gemini" in modelo.lower())
    provider = os.getenv("LLM_PROVIDER", "anthropic").lower()
    contexto = f"conv:{papel}"
    # Com LLM_PROVIDER=gemini, o GeminiClient é o primário: retry (até
    # GEMINI_MAX_RETRIES em 503/429/529) + modelo de reserva (uma vez). Se ambos
    # esgotarem em erro retentivo E houver OPENROUTER_API_KEY, o OpenRouter é o
    # fallback de último recurso via on_retryable_fallback. Quando o provedor não
    # é gemini, segue o cliente padrão (Anthropic etc.) — a condição antiga
    # (provider != "gemini") que roteava direto para o OpenRouter foi removida.
    if ehg and provider == "gemini" and os.getenv("OPENROUTER_API_KEY"):
        from app.llm.factory import get_llm_client

        async def _openrouter_fallback() -> str:
            global _usou_openrouter_fallback
            _usou_openrouter_fallback = True
            from app.llm.openrouter_client import OpenRouterClient
            return await OpenRouterClient(
                model=os.getenv("OPENROUTER_MODEL_RESERVA", "nvidia/nemotron-3.5-super-vl:free"),
            ).gerar(
                system, user, pdf_bytes=pdf_provedor, model=None,
                contexto=contexto + "_openrouter_fallback", referencia=None,
                temperature=0,
            )

        return await get_llm_client().gerar(
            system, user, pdf_bytes=pdf_provedor, model=modelo,
            contexto=contexto, on_retryable_fallback=_openrouter_fallback,
            temperature=temperature,
        )
    from app.llm.factory import get_llm_client
    return await get_llm_client().gerar(
        system, user, pdf_bytes=pdf_provedor, model=modelo,
        contexto=contexto, temperature=temperature,
    )


def _maior_valor_json(t: str):
    """Decodifica o MAIOR valor JSON completo (iniciado em `{` ou `[`) em `t`.

    Varre todos os candidatos e fica com o de maior extensão textual. Assim o
    texto explicativo não atrapalha: um `{` inválido é descartado, e um EXEMPLO
    de JSON antes da resposta real perde para o payload maior — o lado seguro
    do contrato: divergência inventada leva à conferência/revisão humana,
    enquanto silenciar divergência publicaria a missa sem conferir de verdade.
    Retorna None se nenhum candidato decodificar (o caller propaga o erro
    original; o retry fica para o tick horário).
    """
    dec = json.JSONDecoder()
    melhor: tuple[int, object] | None = None
    for i, ch in enumerate(t):
        if ch not in "{[":
            continue
        try:
            obj, fim = dec.raw_decode(t, i)
        except json.JSONDecodeError:
            continue
        if melhor is None or (fim - i) > melhor[0]:
            melhor = (fim - i, obj)
    return None if melhor is None else melhor[1]


def _extrair_json(txt: str) -> dict:
    t = _limpar_cercas(txt or "")
    try:
        obj = json.loads(t)
    except json.JSONDecodeError as erro:
        # Regressão 11/10: o provedor devolveu o objeto JSON completo e TEXTO
        # DEPOIS ("Extra data") — json.loads estrito derrubava uma montagem já
        # paga. Usa o maior valor completo e ignora o resto; sem nenhum
        # candidato válido, propaga o erro original (retry no tick horário).
        #
        # RISCO RESIDUAL ACEITO (revisão humana 07/10, opção B): se a resposta
        # contiver DOIS JSONs completos com a mesma chave (ex.: um exemplo
        # maior antes da resposta real), o maior vence e um dos checks LLM de
        # conferência pode ser substituído pelo exemplo. Cenário nunca observado
        # em produção; a montagem continua gateada por conferente independente
        # + estrutural + léxico + mapa. Observar os logs: se ocorrer, migrar
        # para extração por esquema (chave esperada por call site).
        obj = _maior_valor_json(t)
        if obj is None:
            raise erro
    if not isinstance(obj, dict):
        raise ValueError(f"JSON da montagem deveria ser objeto, veio {type(obj).__name__}")
    return obj


def _gerar_json_com_retry(papel: str, system: str, user: str, pdf_bytes: bytes,
                          tentativas: int = 3, temperature: float | None = 0) -> dict:
    """Gera e extrai JSON, repetindo a MESMA chamada até `tentativas` vezes
    quando o JSON vier inválido ou truncado.

    Item 2c: se o JSON vier inválido, repete a mesma chamada até 2 vezes (3
    tentativas no total) antes de desistir da iteração.
    Item 2d: registra no log qual chamada (`papel`) falhou, em qual tentativa e
    o motivo, antes de regenerar. Esgotadas as tentativas, propaga o erro
    original para o chamador (``conferir``/_corrigir``) decidir o veredito.

    `temperature` é propagada para `_gerar` (default 0 → extração/correção
    determinística).
    """
    ultimo_erro: Exception | None = None
    for tentativa in range(1, tentativas + 1):
        try:
            bruto = _run_coro(_gerar(papel, system, user, pdf_bytes, temperature=temperature))
            return _extrair_json(bruto)
        except (json.JSONDecodeError, ValueError) as erro:
            ultimo_erro = erro
            logger.warning(
                "JSON inválido na chamada %s (tentativa %d/%d): %s",
                papel, tentativa, tentativas, str(erro)[:200])
            if tentativa < tentativas:
                continue
            raise
    raise ultimo_erro  # p/ type-checker (não é alcançável)


# ------------------------------------------------------------------- passo 3: MAPA
SYSTEM_MAPA = (
    "Você é um analista de conteúdo litúrgico católico. NÃO monta a missa: apenas "
    "LÊ o PDF e descreve seu conteúdo e sua hierarquia litúrgica. Não avalie nem "
    "registre elementos de projeto editorial, diagramação ou paginação."
)
INSTR_MAPA = (
    "Leia o PDF e produza o MAPA LITÚRGICO em JSON, descrevendo somente o conteúdo "
    "litúrgico impresso e sua hierarquia (não invente). Ignore capa, logotipos, créditos "
    "editoriais, cores, fontes, colunas, imagens, cabeçalhos/rodapés gráficos, números e "
    "quebras de página. Campos:\n"
    '{"blocos":[{"ordem":int,"numero_impresso":int|null,"titulo":"...","secao":"...|null"}],\n'
    ' "formula_evangelho":"Proclamação|Conclusão",\n'
    ' "colchetes_forma_breve":{"presente":bool,"onde":"ex.: vv.44-46 do Evangelho"},\n'
    ' "repeticoes":[{"onde":"ex.: Canto Final","marca":"2x|//: ://","quantas":int|null}],\n'
    ' "aspas_discurso_direto":[{"onde":"ex.: Canto de Entrada; Evangelho v.44"}],\n'
    ' "oracao_eucaristica":{"titulo":"ex.: Oração Eucarística IV","prefacio_ou_subtitulo":"...|null","mysterium":"ex.: Mistério da fé!"},\n'
    ' "apendices":["ex.: Leituras da Semana"],\n'
    ' "antifonas":[{"titulo":"Antífona da Comunhão","apos":"ex.: Momento de silêncio"}],\n'
    ' "silencios":["ex.: Momento de silêncio para oração pessoal, antes da Antífona da Comunhão"]}\n'
    "Responda SOMENTE o JSON."
)


def gerar_mapa(pdf_bytes: bytes) -> dict:
    """Passo 3 — obtém o contrato litúrgico do PDF; falha fecha o gate."""
    try:
        mapa = _gerar_json_com_retry("mapa", SYSTEM_MAPA, INSTR_MAPA, pdf_bytes)
        logger.info("mapa: %d blocos, ev=%s, colchetes=%s, repeticoes=%d",
                    len(mapa.get("blocos") or []), mapa.get("formula_evangelho"),
                    (mapa.get("colchetes_forma_breve") or {}).get("presente"),
                    len(mapa.get("repeticoes") or []))
        if not isinstance(mapa, dict) or not isinstance(mapa.get("blocos"), list):
            raise ValueError("mapa sem a lista obrigatória de blocos")
        return mapa
    except Exception as e:  # noqa: BLE001
        logger.warning("mapa litúrgico falhou (%s) — publicação bloqueada", str(e)[:160])
        raise ConferenciaIndisponivel("não foi possível obter o mapa litúrgico do PDF") from e


def _mapa_para_contrato(mapa: dict) -> str:
    if not mapa:
        return ""
    return (
        "\n=== MAPA DO FOLHETO (contrato desta edição — respeite ao montar) ===\n"
        + json.dumps(mapa, ensure_ascii=False)
        + "\n=== FIM DO MAPA ===\n"
    )


def _sincronizar_numero_folheto(missa: Missa, mapa: dict) -> None:
    """Realinha `numero_folheto` de cada bloco com o `numero_impresso` do mapa.

    DETERMINÍSTICO (independe do LLM): o mapa é a leitura do PDF na etapa 3, então
    é a fonte de verdade da numeração impressa. Regras:
    - Bloco do mapa com `numero_impresso` → por título normalizado, o bloco
      correspondente herda esse número (alinhamento fiel ao mapa).
    - Bloco do mapa com `numero_impresso: null` (rubrica, antífona anexada, apêndice)
      → o bloco correspondente fica SEM número (ganha None). Nunca inventamos número.
    - Bloco da montagem SEM correspondência no mapa é preservado como veio: cabe ao
      revisor (`checar_numeracao_vs_mapa`) acusar número suspeito — aqui não zeramos
      nada legítimo que o mapa tenha omitido de propósito.
    Blocos seção (sem o campo) são ignorados. O vínculo é por título normalizado,
    com suporte a títulos repetidos (antífonas iguais em cantos diferentes).
    """
    if not mapa or not getattr(missa, "blocos", None):
        return
    numeros_por_titulo: dict[str, list[Optional[int]]] = {}
    for mb in mapa.get("blocos") or []:
        t = _norm_busca(mb.get("titulo") or "")
        if not t:
            continue
        numeros_por_titulo.setdefault(t, []).append(mb.get("numero_impresso"))
    usados: dict[str, int] = {}
    for bloco in missa.blocos:
        if not hasattr(bloco, "numero_folheto"):
            continue  # bloco de seção não tem numeração de folheto
        t = _norm_busca(getattr(bloco, "titulo", "") or "")
        if not t or t not in numeros_por_titulo:
            continue
        k = usados.get(t, 0)
        candidatos = numeros_por_titulo[t]
        bloco.numero_folheto = candidatos[k % len(candidatos)]
        usados[t] = k + 1


# ------------------------------------------------------- passo 4: MONTAGEM só-MM
async def _montar_mm(pdf_bytes: bytes, texto_limpo: str, mapa: dict,
                     data_hint: Optional[str]) -> Missa:
    user = (
        "O PDF anexado é a versão oficial CELULAR e é a ÚNICA fonte para extrair e "
        "estruturar a missa. Gere blocos estruturados com seção, número, tipo, "
        "falante, texto, referência e postura. Não use conhecimento externo nem "
        "qualquer versão Assembleia.\n"
        + build_user_prompt_mm(texto_limpo, data_hint)
        + _mapa_para_contrato(mapa)
    )
    # Montagem inicial com 3 tentativas de JSON válido (_gerar_json_com_retry).
    # JSON inválido/truncado não mata a rodada na primeira etapa (A2 da TAREFA 31).
    dados = _gerar_json_com_retry("montagem", SYSTEM_PROMPT, user, pdf_bytes)
    # Item 6 — cabeçalho por código: se o modelo omitir campos de cabeçalho
    # (resposta como a de 13/12, sem cabeçalho), preenche por código para que a
    # rodada não caia por falta de cabeçalho. Nunca sobrescreve o que o modelo enviou.
    if not dados.get("data"):
        dados["data"] = data_hint
    if not dados.get("ano_liturgico"):
        dados["ano_liturgico"] = "B"
    if not dados.get("titulo_celebracao"):
        dados["titulo_celebracao"] = "Celebracao"
    if not dados.get("categoria"):
        dados["categoria"] = "solenidade"
    if not dados.get("creditos_cantos"):
        dados["creditos_cantos"] = {}
    return _montar_missa(dados)


def montar_com_mapa(pdf_bytes: bytes, texto_limpo: str, mapa: dict,
                    data_hint: Optional[str] = None) -> Missa:
    """Passo 4 — montagem SÓ multimodal + correções determinísticas. RAISE em falha."""
    missa = _run_coro(_montar_mm(pdf_bytes, texto_limpo, mapa, data_hint))
    _corrigir_posicao_refrao(missa, texto_limpo)
    _inserir_repeticoes_estrofes(missa, texto_limpo)
    _limpar_numero_estrofe_orfao(missa)
    _dedup_momento_silencio(missa)
    # A numeração vem do mapa (fonte da verdade), nunca da inferência do LLM.
    _sincronizar_numero_folheto(missa, mapa)
    return missa


# --------------------------------------------- passo 5: checagens estruturais vs mapa
def checar_numeracao_vs_mapa(missa: Missa, mapa: dict) -> list[dict]:
    """Numeração do folheto: nenhum bloco pode inventar, duplicar ou regredir número.

    O mapa (etapa 3) é a fonte da verdade da numeração impressa. Valida:
    - número no bloco sem `numero_impresso` correspondente no mapa (inventado);
    - número duplicado entre blocos (o folheto nunca repete numeração);
    - numeração em ordem decrescente entre blocos que SÃO numerados (o folheto
      sempre cresce; blocos sem número no meio não podem quebrar a sequência);
    - bloco numerado no mapa ausente na montagem (omissão estrutural).
    Números com pulo (ex.: 1, 2, 4) são aceitos: alguns folhetos pulam números.
    """
    if not mapa or not getattr(missa, "blocos", None):
        return []
    divs: list[dict] = []
    blocos = missa.blocos or []

    # 1) números que o mapa conhece, por título normalizado (com repetidos)
    numeros_mapa: dict[str, list[Optional[int]]] = {}
    for mb in mapa.get("blocos") or []:
        t = _norm_busca(mb.get("titulo") or "")
        if not t:
            continue
        numeros_mapa.setdefault(t, []).append(mb.get("numero_impresso"))

    # 2) numeração da montagem: inventada, duplicada, decrescente
    vistos: dict[int, str] = {}
    ultimo_numero: Optional[int] = None
    for bloco in (missa.blocos or []):
        num = getattr(bloco, "numero_folheto", None)
        titulo = (bloco.titulo or "")[:60]
        if num is None:
            continue
        t = _norm_busca(bloco.titulo or "")
        # inventado: o mapa conhece o título mas não o numera
        if t in numeros_mapa and num not in (numeros_mapa[t] or []):
            divs.append({"severidade": "critica", "tipo": "bloco", "local": titulo,
                         "detalhe": f"número {num} inventado: o mapa não numera este bloco"})
        elif t not in numeros_mapa:
            divs.append({"severidade": "critica", "tipo": "bloco", "local": titulo,
                         "detalhe": f"número {num} sem bloco correspondente no mapa (apêndice/rubrica numerada?)"})
        if num in vistos:
            divs.append({"severidade": "critica", "tipo": "bloco",
                         "local": f"{vistos[num]} e {titulo}",
                         "detalhe": f"número {num} repetido: o folheto não duplica numeração"})
        else:
            vistos[num] = titulo
        if ultimo_numero is not None and num <= ultimo_numero:
            divs.append({"severidade": "critica", "tipo": "bloco", "local": titulo,
                         "detalhe": f"número {num} regride (anterior {ultimo_numero}): ordem de numeração quebrada"})
        ultimo_numero = num

    # 3) bloco numerado no mapa ausente na montagem (omissão de conteúdo numerado)
    titulos_montagem = {_norm_busca(getattr(b, "titulo", "") or "") for b in (missa.blocos or [])}
    for mb in mapa.get("blocos") or []:
        num = mb.get("numero_impresso")
        if num is None:
            continue
        t = _norm_busca(mb.get("titulo") or "")
        if t and t not in titulos_montagem:
            divs.append({"severidade": "critica", "tipo": "bloco",
                         "local": (mb.get("titulo") or "")[:60],
                         "detalhe": f"bloco numerado {num} no mapa, ausente na montagem"})
    return divs


def checar_estrutural_vs_mapa(missa: Missa, mapa: dict) -> list[dict]:
    """Divergências estruturais determinísticas entre montagem e mapa."""
    if not mapa:
        return []
    divs: list[dict] = []
    divs.extend(checar_numeracao_vs_mapa(missa, mapa))
    blocos = missa.blocos or []
    def acha(sub):
        sub = sub.lower()
        return next((b for b in blocos if sub in (getattr(b, "titulo", "") or "").lower()), None)

    cb = (mapa.get("colchetes_forma_breve") or {})
    if cb.get("presente"):
        ev = acha("evangelho")
        tem = ev is not None and "[" in json.dumps(
            [v.model_dump() if hasattr(v, "model_dump") else v for v in (getattr(ev, "versiculos", None) or [])],
            ensure_ascii=False)
        if not tem:
            divs.append({"severidade": "critica", "tipo": "texto", "local": f"Evangelho {cb.get('onde','')}",
                         "detalhe": "mapa indica colchetes de forma breve, ausentes na montagem"})
    for rep in (mapa.get("repeticoes") or []):
        onde = (rep.get("onde") or "")
        b = acha(onde) if onde else None
        if b is not None and getattr(b, "tipo", None) == "canto":
            estr = getattr(b, "estrofes", None) or []
            marca = (rep.get("marca") or "").lower()
            # Repetição ESTRUTURAL de refrão ("Refrão + N estrofes") está
            # representada guardando o refrão UMA única vez no campo `refrao`
            # (contrato: INSTR_CONF manda ignorar essa repetição visual).
            # Só repetições inline reais ("//: … ://", "2x") exigem linha
            # duplicada DENTRO de alguma estrofe.
            if ("refrão" in marca or "refrao" in marca) and getattr(b, "refrao", None):
                continue
            achou = any(len(e) != len(set(e)) for e in estr)
            if estr and not achou:
                divs.append({"severidade": "baixa", "tipo": "texto", "local": onde,
                             "detalhe": f"mapa indica repetição ({rep.get('marca')}), não encontrada nas estrofes"})
    # silêncios do mapa devem ter bloco correspondente na montagem
    def _tem_silencio():
        return any("silênci" in (getattr(b, "titulo", "") or "").lower()
                   or "silenci" in (getattr(b, "titulo", "") or "").lower()
                   for b in blocos)
    sils = mapa.get("silencios") or []
    # o mapa às vezes lista 2 (Homilia + oração pessoal); exige ao menos 1 bloco de silêncio
    if sils and not _tem_silencio():
        divs.append({"severidade": "critica", "tipo": "bloco",
                     "local": (sils[0] if isinstance(sils[0], str) else str(sils[0])),
                     "detalhe": "mapa indica Momento de silêncio impresso, ausente como bloco na montagem"})
    return divs


def checar_texto_liturgico_vs_fonte(texto_limpo: str, missa: Missa) -> list[dict]:
    """Crítico determinístico: não aceita palavras inventadas fora do PDF.

    Esta camada é independente do julgamento multimodal. Ela só lê o texto
    litúrgico estruturado da montagem e o texto extraído do PDF; não inspeciona
    layout, fontes, cores, páginas ou qualquer elemento editorial.
    """
    try:
        from app.services.verificador_lexical import (
            verificar_lexico, verificar_respostas_literais,
        )

        blocos = [b.model_dump() for b in (missa.blocos or [])]
        suspeitas = verificar_lexico(texto_limpo, blocos, getattr(missa, "descricao", None))
        divs = [
            {
                "severidade": "critica",
                "escopo": "conteudo_liturgico",
                "local": f"{s['bloco']} · {s['campo']}",
                "esperado_pdf": "palavra presente no texto litúrgico do PDF",
                "encontrado_montagem": s["palavra"],
                "detalhe": f"palavra fora do texto-fonte: {s['palavra']}",
            }
            for s in suspeitas
        ]
        # Respostas curtas (≤3 palavras) precisam aparecer LITERALMENTE no PDF,
        # na mesma ordem — vocabulário por palavra não basta (reordenação ou
        # resposta inventada passaria despercebida).
        for r in verificar_respostas_literais(texto_limpo, blocos):
            divs.append({
                "severidade": "critica",
                "escopo": "conteudo_liturgico",
                "local": f"{r['bloco']} · {r['campo']}",
                "esperado_pdf": "resposta curta presente no PDF na mesma ordem",
                "encontrado_montagem": r["texto"],
                "detalhe": r["detalhe"],
            })
        return divs
    except Exception as e:  # noqa: BLE001
        logger.warning("checagem lexical falhou (%s) — publicação bloqueada", str(e)[:160])
        raise ConferenciaIndisponivel("não foi possível conferir o texto litúrgico contra o PDF") from e


def checar_cobertura_palavra_a_palavra(texto_limpo: str, missa: Missa) -> list[dict]:
    """Gate determinístico de omissões: texto da montagem contra PDF Celular.

    A comparação opera em tokens normalizados e preserva a tolerância mínima
    para artefatos conhecidos da extração de PDF. Qualquer achado continua no
    laço de correção; não há aprovação por amostragem ou por aparência visual.
    """
    try:
        from app.services.auditor_missa import conferir_cobertura_liturgica

        severidades = {"CRÍTICA": "critica", "ALTA": "alta", "MÉDIA": "media", "BAIXA": "baixa"}
        return [
            {
                "severidade": severidades.get(achado.severidade, "critica"),
                "escopo": "conteudo_liturgico",
                "local": achado.bloco_titulo or "Missa (geral)",
                "regra": achado.regra,
                "detalhe": achado.detalhe,
            }
            for achado in conferir_cobertura_liturgica(texto_limpo, missa)
        ]
    except Exception as e:  # noqa: BLE001
        logger.warning("checagem de cobertura falhou (%s) — publicação bloqueada", str(e)[:160])
        raise ConferenciaIndisponivel("não foi possível auditar palavra a palavra contra o PDF") from e


# --------------------------------------------------- passo 6: CONFERENTE com laço
SYSTEM_CONF = (
    "Você é um conferente rigoroso e independente de fidelidade litúrgica. Compara a "
    "MONTAGEM (JSON) com o PDF OFICIAL e emite divergências ACIONÁVEIS apenas de "
    "conteúdo ou hierarquia litúrgica. Conservador: na dúvida, não acuse."
)
INSTR_CONF = (
    "O PDF anexado é o folheto OFICIAL (fonte da verdade). Abaixo, a MONTAGEM (JSON).\n"
    "Aponte somente divergências REAIS de conteúdo ou hierarquia litúrgica: texto, "
    "referência, rubrica, título litúrgico, seção, bloco, fórmula do Evangelho, número "
    "de versículo, colchetes de forma breve, aspas de discurso direto, numeração das "
    "preces e ordem dos blocos litúrgicos.\n"
    "IGNORE TOTALMENTE: capa, logotipos, créditos editoriais, tipografia, cores, imagens, "
    "colunas, alinhamento, espaçamento, quebras de linha ou página, cabeçalhos/rodapés "
    "gráficos, numeração de páginas, selos de postura e outros elementos editoriais. "
    "Também ignore uma repetição visual do refrão ou resposta quando a montagem a guarda "
    "corretamente uma única vez. Ignore também a posição do refrão dentro do canto: o "
    "campo `posicao_refrao_apos` é recalculado por código a partir do texto do PDF "
    "sempre que o refrão é localizado nele; 0 "
    "significa 'refrão antes das estrofes' — nunca é divergência por si só.\n"
    "Créditos dos cantos também são EDITORIAIS: os campos `creditos_cantos` "
    "(entrada/ofertas/comunhao/final) e a sua separação são projeto editorial. "
    "Mesmo que o PDF agrupe em uma linha ('Entrada e Comunhão: Ir. Míria') e a "
    "montagem separe por campo (ou o contrário), a informação é a mesma — NUNCA "
    "aponte isso como divergência litúrgica. Se só restarem itens editoriais "
    "desse tipo, devolva a lista vazia.\n"
    'Responda SOMENTE JSON: {"divergencias":[{"severidade":"critica|baixa","escopo":"conteudo_liturgico|hierarquia_liturgica","local":"onde",'
    '"esperado_pdf":"...","encontrado_montagem":"...","detalhe":"..."}]}'
)

SYSTEM_CONF_CELEBRANTE = (
    "Você é um segundo conferente independente de fidelidade litúrgica. O PDF "
    "anexado é a versão oficial CELEBRANTE; compare-o com a MONTAGEM JSON sem "
    "reconstruí-la e sem avaliar qualquer escolha editorial."
)
INSTR_CONF_CELEBRANTE = (
    "O PDF anexado é a versão CELEBRANTE, usada SOMENTE como conferência secundária. "
    "Confira exclusivamente: falas do presidente (P), rubricas, postura e a Oração "
    "Eucarística, incluindo título e prefácio. Não extraia nem reordene a missa a "
    "partir dele; não avalie cantos, colunas, diagramação, paginação, cores, fontes, "
    "imagens ou outros elementos editoriais.\n"
    "Aponte apenas divergências reais de conteúdo/hierarquia no JSON. "
    'Responda SOMENTE JSON: {"divergencias":[{"severidade":"critica|baixa",'
    '"escopo":"conteudo_liturgico|hierarquia_liturgica","local":"onde",'
    '"esperado_pdf":"...","encontrado_montagem":"...","detalhe":"..."}]}'
)


def _montagem_json(missa: Missa) -> str:
    return json.dumps(missa.model_dump(), ensure_ascii=False)


# ------------------------------------------------- correção por trecho (patch)

def _aplicar_patch_blocos(missa: Missa, blocos_corrigidos: list[dict]) -> dict:
    """Aplica correções por trecho sobre a missa, substituindo APENAS os blocos
    citados em ``blocos_corrigidos``.

    Localiza cada bloco por ``ordem`` (primário) + título normalizado (fallback).
    Blocos não citados permanecem byte-a-byte idênticos (via ``model_dump``).
    Retorna um dict compatível com _montar_missa (campos de cabeçalho + blocos).
    """
    novos_blocos: list[dict] = []
    for bloco_atual in (missa.blocos or []):
        substituto = None
        for correcao in (blocos_corrigidos or []):
            if not isinstance(correcao, dict):
                continue
            bloco_corr = correcao.get("bloco")
            if bloco_corr is None:
                continue
            ordem_corr = correcao.get("ordem")
            titulo_corr = correcao.get("titulo") or ""
            # Primário: mesma ordem
            if ordem_corr is not None and bloco_atual.ordem == ordem_corr:
                substituto = bloco_corr
                break
            # Fallback: título normalizado igual
            if _norm_busca(bloco_atual.titulo) == _norm_busca(titulo_corr):
                substituto = bloco_corr
                break
        if substituto is not None:
            novos_blocos.append(substituto)
        else:
            novos_blocos.append(bloco_atual.model_dump())

    return {
        "data": missa.data,
        "ano_liturgico": missa.ano_liturgico,
        "titulo_celebracao": missa.titulo_celebracao,
        "categoria": missa.categoria,
        "descricao": missa.descricao,
        "observacoes": missa.observacoes,
        "creditos_cantos": (
            missa.creditos_cantos.model_dump() if missa.creditos_cantos else {}
        ),
        "palavra_do_dia": (
            missa.palavra_do_dia.model_dump() if missa.palavra_do_dia else None
        ),
        "blocos": novos_blocos,
    }


def _palavras_texto(texto: str):
    """Palavras normalizadas (NFC, minúsculas, sem hífen/apóstrofo) de um texto."""
    from app.services.verificador_lexical import _palavras, _key

    return {_key(w) for w in _palavras(texto or "") if _key(w)}


def _palavras_novas_no_fonte(patched_dict: dict, ultima_valida: Missa,
                             texto_limpo: str) -> bool:
    """Verifica se toda palavra nova dos blocos corrigidos existe no texto_limpo.

    Extrai palavras dos blocos corrigidos que NÃO existiam na ultima_valida;
    se qualquer uma delas não estiver no texto_fonte (mesma normalização do
    verificador_lexical), rejeita a correção (retorna False).
    """
    from app.services.verificador_lexical import _textos_do_bloco

    # Palavras já presentes na versão válida
    palavras_antigas: set[str] = set()
    for b in (ultima_valida.blocos or []):
        bd = b.model_dump()
        for _campo, texto in _textos_do_bloco(bd):
            palavras_antigas |= _palavras_texto(texto)

    # Palavras dos blocos corrigidos que são novas
    palavras_novas: set[str] = set()
    for bd in (patched_dict.get("blocos") or []):
        for _campo, texto in _textos_do_bloco(bd):
            for k in _palavras_texto(texto):
                if k not in palavras_antigas:
                    palavras_novas.add(k)

    # Palavras do texto-fonte
    palavras_fonte = _palavras_texto(texto_limpo)

    for k in palavras_novas:
        if len(k) < 3:
            continue
        if k not in palavras_fonte:
            return False
    return True


def _extrair_frase_omissao(detalhe: str) -> str:
    """Extrai a frase omitida do detalhe da divergência (após 'omissão:'),
    cortando marcadores de versículo (ex.: ' v.14', ' v 14')."""
    m = re.search(r"omiss(?:ão|ao)\s*:\s*(.+)", detalhe, re.IGNORECASE)
    if not m:
        return ""
    frase = m.group(1).strip().strip('"\'“”’')
    frase = re.split(r"\s+v\.\?\s*\d", frase, maxsplit=1)[0].strip()
    return frase


def _trechos_omissao_texto_fonte(divergencias: list[dict], texto_limpo: str) -> str:
    """Para divergências de OMISSÃO, extrai o TRECHO EXATO (literal) do
    texto_limpo correspondente à omissão. Retorna blocos de texto para incluir
    no prompt com instrução de cópia exata.

    Regra rígida: só há sugestão se a frase da omissão for encontrada
    LITERALMENTE no texto_fonte. Sem correspondência exata, não se pede nem se
    aceita reescrita para aquela omissão (o modelo não inventa o trecho).
    """
    if not divergencias:
        return ""
    trechos: list[str] = []
    fonte_norm = re.sub(r"\s+", " ", unicodedata.normalize("NFC", texto_limpo or "").lower())
    for d in divergencias:
        if not isinstance(d, dict):
            continue
        detalhe = d.get("detalhe") or ""
        local = d.get("local") or ""
        escopo = d.get("escopo") or ""
        if "omiss" not in (detalhe + " " + local + " " + escopo).lower():
            continue
        frase = _extrair_frase_omissao(detalhe)
        if not frase:
            continue
        frase_norm = re.sub(r"\s+", " ", unicodedata.normalize("NFC", frase).lower())
        i = fonte_norm.find(frase_norm)
        if i < 0:
            continue  # sem correspondência exata → não sugere reescrita
        trechos.append(f"…{fonte_norm[i:i + len(frase_norm)]}…")
    if not trechos:
        return ""
    return "\n".join(f"- {t}" for t in trechos[:5])


# ------------------------------------------------- contagem de divergências

def _checar_todas_divergencias(pdf_bytes: bytes, texto_limpo: str, missa: Missa,
                               mapa: dict, fonte_reserva: bool,
                               pdf_celebrante: bytes | None) -> list[dict]:
    """Executa todas as camadas de checagem e retorna a lista unificada de
    divergências. Usado pelo rollback de montar_com_conferencia."""
    estruturais = checar_estrutural_vs_mapa(missa, mapa)
    textuais = checar_texto_liturgico_vs_fonte(texto_limpo, missa)
    cobertura = checar_cobertura_palavra_a_palavra(texto_limpo, missa)
    visuais = conferir(pdf_bytes, missa)
    if fonte_reserva:
        celebrante: list[dict] = []
    else:
        celebrante = conferir_celebrante(pdf_celebrante, missa)
    return estruturais + textuais + cobertura + visuais + celebrante


def conferir(pdf_bytes: bytes, missa: Missa) -> list[dict]:
    """Passo 6 — crítica independente; indisponibilidade nunca aprova a missa."""
    try:
        user = INSTR_CONF + "\n\n=== MONTAGEM (JSON) ===\n" + _montagem_json(missa)
        data = _gerar_json_com_retry("conferente", SYSTEM_CONF, user, pdf_bytes)
        divergencias = data.get("divergencias")
        if not isinstance(divergencias, list):
            raise ValueError("resposta do conferente sem lista de divergências")
        return divergencias
    except Exception as e:  # noqa: BLE001
        logger.warning("conferente falhou (%s) — publicação bloqueada", str(e)[:160])
        raise ConferenciaIndisponivel("não foi possível executar a crítica independente") from e


def conferir_celebrante(pdf_bytes: bytes, missa: Missa) -> list[dict]:
    """Crítica secundária focada no que a versão Celebrante esclarece melhor."""
    try:
        user = INSTR_CONF_CELEBRANTE + "\n\n=== MONTAGEM (JSON) ===\n" + _montagem_json(missa)
        data = _gerar_json_com_retry(
            "conferente_celebrante", SYSTEM_CONF_CELEBRANTE, user, pdf_bytes
        )
        divergencias = data.get("divergencias")
        if not isinstance(divergencias, list):
            raise ValueError("resposta do conferente Celebrante sem lista de divergências")
        return divergencias
    except Exception as e:  # noqa: BLE001
        logger.warning("conferente Celebrante falhou (%s) — publicação bloqueada", str(e)[:160])
        raise ConferenciaIndisponivel("não foi possível executar a conferência secundária Celebrante") from e


def _extrair_referencia_salmo(texto_limpo: str) -> str | None:
    """Extrai a referência bíblica do Salmo Responsorial direto do texto_limpo.

    Busca padrões como "Sl 121", "Sl 85(86)" ou "Salmo Responsorial (Sl 121)".
    Nunca aceita a referência fornecida pelo modelo. Retorna None se não houver
    referência exata — nesse caso a divergência de referência permanece aberta.
    """
    if not texto_limpo:
        return None
    m = re.search(r"\bSl\s*\d+[a-z]?(?:\(\d+\))?", texto_limpo, re.IGNORECASE)
    if m:
        return m.group(0)
    return None


def _aplicar_referencia_salmo_a_corrigidos(blocos_corrigidos: list[dict], texto_limpo: str) -> None:
    """Sobrescreve `referencia` dos blocos tipo "salmo" efetivamente corrigidos
    (citados em blocos_corrigidos) com o valor extraído do texto_limpo,
    ignorando a referência enviada pelo modelo. Blocos não citados não são
    tocados (permanecem byte-a-byte idênticos à ultima_valida)."""
    ref = _extrair_referencia_salmo(texto_limpo)
    for correcao in (blocos_corrigidos or []):
        if not isinstance(correcao, dict):
            continue
        bloco = correcao.get("bloco")
        if isinstance(bloco, dict) and bloco.get("tipo") == "salmo":
            bloco["referencia"] = ref if ref else ""


def _corrigir(pdf_bytes: bytes, texto_limpo: str, mapa: dict, missa: Missa,
              divergencias: list[dict], data_hint: Optional[str]) -> Missa:
    """Corrige a missa por TRECHO (patch) sobre a última versão válida.

    Contrato do prompt: o LLM devolve APENAS os blocos afetados:
        {"blocos_corrigidos": [{"ordem": int, "titulo": str, "bloco": {...}}]}

    O patch é aplicado sobre ``ultima_valida``: localiza o bloco por ordem
    (primário) + título normalizado (fallback) e substitui apenas esse bloco;
    blocos não citados ficam byte-a-byte idênticos.

    Validação prévia por código: antes de _montar(), extrai palavras novas dos
    blocos corrigidos vs. ultima_valida e confere se cada uma existe no
    texto_limpo (mesma normalização do verificador_lexical). Se qualquer palavra
    nova não existir, rejeita a correção inteira e tenta novamente.

    Mantém casos 2a/2b/2c da TAREFA 31 para compatibilidade com o formato antigo
    de resposta (chave "blocos" = JSON completo da missa).
    """
    divs = json.dumps(divergencias, ensure_ascii=False)

    # Trechos exatos do texto-fonte para omissões (instrução de cópia exata).
    trechos_omissao = _trechos_omissao_texto_fonte(divergencias, texto_limpo)
    sugestao_omissao = ""
    if trechos_omissao:
        sugestao_omissao = (
            "\n=== TRECHOS EXATOS DO TEXTO-FONTE (para omissões) ===\n"
            + trechos_omissao
            + "\nPara omissões: COPIE EXATAMENTE o trecho acima do texto-fonte. Não reescreva."
        )

    base_user = (
        build_user_prompt_mm(texto_limpo, data_hint) + _mapa_para_contrato(mapa)
        + "\n=== MONTAGEM ATUAL (blocos) ===\n"
        + _montagem_json(missa)
        + "\n=== DIVERGÊNCIAS A CORRIGIR ===\n" + divs
        + sugestao_omissao
    )

    def _prompt(extra: str = "") -> str:
        fim = (
            'Devolva SOMENTE {"blocos_corrigidos": [{"ordem": int, "titulo": str, '
            '"bloco": {...}}]} com APENAS os blocos afetados pelas divergências. '
            "Blocos não citados permanecem inalterados. Use temperatura 0. "
            "Não seja criativo: extraia e corrija fielmente. Só o JSON."
        )
        return base_user + ("\n" + extra if extra else "") + "\n" + fim

    def _montar(dados: dict) -> Missa:
        nova = _montar_missa(dados)
        _corrigir_posicao_refrao(nova, texto_limpo)
        _inserir_repeticoes_estrofes(nova, texto_limpo)
        _limpar_numero_estrofe_orfao(nova)
        _dedup_momento_silencio(nova)
        _sincronizar_numero_folheto(nova, mapa)
        return nova

    CAMPOS_CABECALHO = ("data", "ano_liturgico", "titulo_celebracao", "categoria",
                        "descricao", "observacoes", "creditos_cantos", "palavra_do_dia")
    MAX_TENTATIVAS = 3  # 1 tentativa original + até 2 repetições (2b)

    ultima_valida = missa
    houve_falha = False

    for tentativa in range(1, MAX_TENTATIVAS + 1):
        if tentativa == 1:
            user = _prompt()
        else:
            user = _prompt(
                "ATENÇÃO: a tentativa anterior não devolveu uma correção válida. "
                "Devolva apenas os blocos corrigidos no formato esperado, "
                "sem campos de cabeçalho a menos que estejam entre as divergências."
            )

        try:
            dados = _gerar_json_com_retry("montagem", SYSTEM_PROMPT, user, pdf_bytes)
        except (json.JSONDecodeError, ValueError) as erro:
            houve_falha = True
            logger.warning(
                "correção tentativa %d/%d: saída inválida (%s)",
                tentativa, MAX_TENTATIVAS, str(erro)[:160])
            if tentativa >= MAX_TENTATIVAS:
                logger.warning("correção esgotou %d tentativas — mantém última versão válida, caso c",
                               MAX_TENTATIVAS)
                return ultima_valida
            continue

        # Detectar formato: novo (blocos_corrigidos = patch) ou legado
        # (blocos = JSON completo). O legado é mantido por compatibilidade, mas
        # submetido à MESMA validação de palavras novas vs texto_fonte (fecha o
        # bypass do achado 1: nenhum conteúdo é isento de conferência).
        blocos_corrigidos = dados.get("blocos_corrigidos")
        cabecalho_preenchido = False
        if blocos_corrigidos is not None:
            # --- NOVO FORMATO: patch por trecho ---
            try:
                patched = _aplicar_patch_blocos(ultima_valida, blocos_corrigidos)
            except Exception as erro:
                houve_falha = True
                logger.warning(
                    "correção tentativa %d/%d: falha ao aplicar patch (%s)",
                    tentativa, MAX_TENTATIVAS, str(erro)[:160])
                if tentativa >= MAX_TENTATIVAS:
                    return ultima_valida
                continue

            # (g) Referência do Salmo vem do texto_limpo, nunca do modelo: ignora
            # o que o modelo enviou, aplicada apenas aos blocos efetivamente
            # corrigidos (blocos_corrigidos). Blocos não citados permanecem
            # byte-a-byte idênticos à ultima_valida.
            _aplicar_referencia_salmo_a_corrigidos(blocos_corrigidos, texto_limpo)
        else:
            # --- FORMATO LEGADO: JSON completo ("blocos") ---
            preencheu = False
            for campo in CAMPOS_CABECALHO:
                if dados.get(campo) in (None, ""):
                    dados[campo] = getattr(missa, campo)
                    preencheu = True
            if preencheu:
                cabecalho_preenchido = True
            patched = dados  # JSON completo já é o dict compatível com _montar

        # Validação prévia por código (mesma para legado e novo): palavras novas
        # dos blocos corrigidos devem existir no texto_limpo. Fecha o bypass:
        # conteúdo legado não é mais isento de conferência contra o texto-fonte.
        if not _palavras_novas_no_fonte(patched, ultima_valida, texto_limpo):
            houve_falha = True
            logger.warning(
                "correção tentativa %d/%d: palavra nova não existe no texto-fonte — rejeitada",
                tentativa, MAX_TENTATIVAS)
            if tentativa >= MAX_TENTATIVAS:
                return ultima_valida
            continue

        try:
            nova = _montar(patched)
        except (ValidationError, ValueError) as erro:
            houve_falha = True
            logger.warning(
                "correção tentativa %d/%d: validação falhou (%s)",
                tentativa, MAX_TENTATIVAS, str(erro)[:160])
            if tentativa >= MAX_TENTATIVAS:
                logger.warning("correção esgotou %d tentativas — mantém última versão válida, caso c",
                               MAX_TENTATIVAS)
                return ultima_valida
            continue

        # Sucesso — classifica o caso para o log (2d)
        if cabecalho_preenchido and not houve_falha:
            logger.info("correção convergiu: cabecalho preenchido da versão anterior, caso a")
        elif houve_falha:
            logger.info("correção convergiu na tentativa %d após falha anterior, caso b",
                        tentativa)
        else:
            logger.info("correção convergiu na tentativa %d", tentativa)
        return nova

    # Não é alcançável: toda tentativa retorna dentro do laço (sucesso ou caso c)
    return ultima_valida


def _ancorar_blocos_da_missa(missa: Missa, texto_limpo: str) -> tuple[Missa, int, int, list[dict]]:
    """Substitui o texto de cada bloco pelo trecho EXATO da seção do PDF.

    Chamado logo depois de ``montar_com_mapa`` e de cada ``_corrigir``, sempre
    ANTES de ``_checar_todas_divergencias``, para que o verificador e o banco
    vejam sempre o texto do PDF.

    Retorna ``(missa, n_ancorados, n_sem_secao, divergencias_extras)`` onde:
    - ``n_ancorados``: blocos cuja seção foi encontrada no PDF (texto substituído);
    - ``n_sem_secao``: blocos removidos por não ter seção correspondente
      ("fala fora do folheto") ou por a seção declarada não existir no PDF;
    - ``divergencias_extras``: divergências críticas para blocos OBRIGATÓRIOS
      (leituras, salmo, evangelho, Creio, orações) cuja seção está ausente no PDF.
    """
    secoes_disponiveis = {s.secao for s in dividir_em_secoes(texto_limpo)}

    blocos_originais = [b.model_dump() for b in (missa.blocos or [])]
    blocos_ancorados = ancorar_blocos(texto_limpo, blocos_originais)

    n_ancorados = len(blocos_ancorados)
    n_sem_secao = len(blocos_originais) - n_ancorados

    divergencias_extras: list[dict] = []
    for b in blocos_originais:
        secao = mapear_bloco(b.get("titulo"), b.get("tipo"))
        if secao is None:
            continue  # fala fora do folheto: removido, não é erro de conteúdo
        if secao in secoes_disponiveis:
            continue  # seção existe no PDF: foi ancorada
        if secao in SECOES_OBRIGATORIAS:
            divergencias_extras.append({
                "severidade": "critica",
                "tipo": "bloco",
                "local": b.get("titulo", "bloco"),
                "detalhe": (
                    f"bloco obrigatório '{b.get('titulo')}' (seção {secao}) "
                    "não encontrado no texto do PDF oficial"
                ),
            })

    novos_blocos = []
    for d in blocos_ancorados:
        tipo = d.get("tipo")
        classe = _TIPO_PARA_CLASSE.get(tipo)
        if classe is None:
            continue
        d_limpo = {k: v for k, v in d.items() if k not in ("texto_exato_pdf", "secao")}
        novos_blocos.append(classe(**_coagir_nulos(d_limpo)))

    missa.blocos = novos_blocos
    return missa, n_ancorados, n_sem_secao, divergencias_extras


def montar_com_conferencia(pdf_bytes: bytes, texto_limpo: str,
                           pdf_celebrante: bytes | None = None,
                           data_hint: Optional[str] = None,
                           fonte_reserva: bool = False) -> tuple[Missa, dict]:
    """Orquestra os passos 3–6. Retorna (missa, meta).

    meta = {conferida:bool, iteracoes:int, divergencias_restantes:[...], mapa:{...}, contrato:{...}}
    RAISE se a montagem multimodal falhar (passo 4) — o chamador agenda retry/alerta;
    NUNCA cai para texto puro aqui.

    Quando fonte_reserva=True (página oficial sem datas, PDF fixo Celular),
    a ausência de Celebrante não bloqueia: a montagem segue com uma fonte só
    e a conferência secundária do Celebrante é pulada.

    Rollback: mantém ``melhor_missa`` e ``menor_divergencias``. Após cada
    _corrigir(), roda todas as checagens. Se novas_divergencias >
    menor_divergencias → descarta, restaura melhor_missa, loga, não conta como
    progresso. Se < menor → atualiza melhor_missa.
    """
    if not pdf_celebrante and not fonte_reserva:
        raise ConferenciaIndisponivel(
            "PDF oficial versão Celebrante ausente; não há conferência secundária para publicar"
        )
    global _usou_openrouter_fallback
    _usou_openrouter_fallback = False
    mapa = gerar_mapa(pdf_bytes)                                   # passo 3
    missa = montar_com_mapa(pdf_bytes, texto_limpo, mapa, data_hint)  # passo 4 (+5 determ.)
    # ANCORAGEM (item 1): texto do PDF antes de qualquer checagem de divergência.
    missa, n_anc, n_sem, divs_extras_init = _ancorar_blocos_da_missa(missa, texto_limpo)
    logger.info("ancoragem: %d blocos ancorados, %d sem seção", n_anc, n_sem)

    # Contagem inicial de divergências (melhor que se tem até agora).
    divergencias = _checar_todas_divergencias(
        pdf_bytes, texto_limpo, missa, mapa, fonte_reserva, pdf_celebrante
    ) + divs_extras_init
    menor_divergencias = len(divergencias)
    melhor_missa = missa

    iteracoes = 0
    while True:
        if not divergencias:
            _sincronizar_numero_folheto(missa, mapa)
            logger.info("conferência convergiu em %d iteração(ões)", iteracoes)
            return missa, {"conferida": True, "iteracoes": iteracoes,
                           "divergencias_restantes": divergencias, "mapa": mapa,
                           "contrato": _contrato_gauntlet(),
                           "usou_openrouter_fallback": _usou_openrouter_fallback,
                           "fontes": {"principal": "celular",
                                      "secundaria": "celebrante" if not fonte_reserva else "ausente_fonte_reserva"}}

        if iteracoes >= MAX_ITER_CONFERENCIA:
            # Limite de correções atingido. Retorna a melhor versão encontrada.
            break

        iteracoes += 1
        logger.info("iteração %d: %d divergência(s) litúrgica(s) — corrigindo",
                    iteracoes, len(divergencias))

        try:
            nova_missa = _corrigir(pdf_bytes, texto_limpo, mapa, missa, divergencias, data_hint)
        except Exception as e:  # noqa: BLE001
            logger.exception(
                "correção da iteração %d falhou — segue para a próxima iteração", iteracoes
            )
            continue

        # ANCORAGEM (item 1): texto do PDF depois de cada correção, antes de recontar.
        # divs_extras_init (da ancoragem inicial) é preservado: blocos OBRIGATÓRIOS
        # cuja seção está ausente no PDF geram divergência crítica que NÃO pode
        # desaparecer só porque o bloco foi removido pela ancoragem.
        nova_missa, n_anc, n_sem, _ = _ancorar_blocos_da_missa(nova_missa, texto_limpo)
        logger.info("ancoragem: %d blocos ancorados, %d sem seção", n_anc, n_sem)

        # Recontar divergências da versão corrigida para decidir rollback.
        novas_divergencias = _checar_todas_divergencias(
            pdf_bytes, texto_limpo, nova_missa, mapa, fonte_reserva, pdf_celebrante
        ) + divs_extras_init
        n_novas = len(novas_divergencias)

        if n_novas > menor_divergencias:
            # Piorou: descartar, restaurar melhor_missa, não conta como progresso.
            logger.warning(
                "iteração %d piorou (%d > %d) — descartada, restaurando melhor",
                iteracoes, n_novas, menor_divergencias)
            missa = melhor_missa
            divergencias = _checar_todas_divergencias(
                pdf_bytes, texto_limpo, missa, mapa, fonte_reserva, pdf_celebrante
            )
            continue

        missa = nova_missa
        divergencias = novas_divergencias
        if n_novas < menor_divergencias:
            menor_divergencias = n_novas
            melhor_missa = missa

    # Não convergiu — retorna a melhor versão encontrada, com numeração fiel ao mapa.
    _sincronizar_numero_folheto(melhor_missa, mapa)
    return melhor_missa, {"conferida": False, "iteracoes": iteracoes,
                          "divergencias_restantes": divergencias, "mapa": mapa,
                          "contrato": _contrato_gauntlet(),
                          "usou_openrouter_fallback": _usou_openrouter_fallback,
                          "fontes": {"principal": "celular",
                                     "secundaria": "celebrante" if not fonte_reserva else "ausente_fonte_reserva"}}
