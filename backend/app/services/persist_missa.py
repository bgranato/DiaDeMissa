"""Persistência da Missa estruturada (Pydantic) no banco.

Faz a ponte entre o output do pipeline (app/pipeline/processar_pdf) e os
models SQLAlchemy. Cada bloco do Pydantic é serializado em JSON na coluna
`conteudo_estruturado` do BlocoLiturgico, preservando a estrutura rica
(turnos, refrão, versículos, etc.) que o frontend espera.
"""
from __future__ import annotations

import logging
from datetime import date as _date
from typing import Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.pipeline_version import pipeline_version
from app.models.missa import Missa as MissaModel, BlocoLiturgico
from app.schema.missa import Missa as MissaSchema


def _parse_data(data_str: str) -> _date:
    return _date.fromisoformat(data_str)


def conferencia_publicavel(revisao_json: Optional[dict]) -> bool:
    """Só a evidência completa do Gauntlet pode tornar uma missa pública.

    O status ``concluido`` é o que as rotas públicas usam para exibir uma missa.
    Por isso a regra fica na própria fronteira de persistência, e não apenas no
    orquestrador: chamadas legadas não podem pular o PDF, o crítico independente
    ou o contrato registrado.

    Aceita duas formas de entrada sem mudar os requisitos do gate:
    - ``{"conferencia": <meta>}`` (forma usada pelo orquestrador de publicação);
    - o próprio <meta> direto (``conferida``, ``contrato``, ``divergencias_restantes``
      no nível superior), usado por camadas de teste e por chamadas diretas.
    A decisão de publicar é sempre do código: exige conferida=True, contrato com
    referência ao PDF oficial, métrica de "zero divergências", limite de iterações
    entre 1 e 3, papéis e escopo definidos, e divergências restantes vazias. O
    revisor LLM (observacao_llm) é apenas aviso, nunca entra no gate.
    """
    conferencia = (revisao_json or {}).get("conferencia")
    if not isinstance(conferencia, dict):
        # Forma direta: o próprio revisao_json já é a meta.
        conferencia = revisao_json if isinstance(revisao_json, dict) else {}
    contrato = conferencia.get("contrato") if isinstance(conferencia, dict) else None
    return bool(
        isinstance(conferencia, dict)
        and conferencia.get("conferida") is True
        and isinstance(contrato, dict)
        and "PDF oficial" in str(contrato.get("referencia", ""))
        and "zero diverg" in str(contrato.get("metrica", "")).lower()
        and isinstance(contrato.get("limite_iteracoes"), int)
        and 1 <= contrato["limite_iteracoes"] <= 3
        and isinstance(contrato.get("papeis"), dict)
        and {"construtor", "critico", "referencia"}.issubset(contrato["papeis"])
        and isinstance(contrato.get("fora_do_escopo"), list)
        and conferencia.get("divergencias_restantes") == []
    )


def persistir_missa(
    db: Session,
    missa_pydantic: MissaSchema,
    *,
    pdf_hash: Optional[str] = None,
    fonte_url: Optional[str] = None,
    pdf_bytes: Optional[bytes] = None,
    revisao_json: Optional[dict] = None,
    fonte_reserva: bool = False,
    usou_openrouter_fallback: bool = False,
    texto_limpo: Optional[str] = None,
) -> MissaModel:
    """Upsert da missa estruturada, publicando somente com Gauntlet aprovado."""
    data = _parse_data(missa_pydantic.data)

    # ANCORAGEM (item 1, ponto único final): garante que o texto gravado no banco
    # é sempre o do PDF, independentemente do caminho que trouxe a missa
    # (montagem convergente, reprocesso seguro ou versão restaurada por rollback).
    if texto_limpo:
        from app.pipeline.montagem_convergente import _ancorar_blocos_da_missa
        missa_pydantic, _n_a, _n_s, _n_d = _ancorar_blocos_da_missa(missa_pydantic, texto_limpo)
        logging.getLogger(__name__).info(
            "ancoragem persist: %d blocos ancorados, %d sem seção", _n_a, _n_s
        )

    existente = db.query(MissaModel).filter(MissaModel.data == data).first()

    # GUARDA (item 0b) — montagem em FALLBACK nunca substitui uma montagem boa
    # existente (concluida, SEM marcador de fallback). Protege contra o clobber
    # que já degradou o 26/07 duas vezes: o job/auto-atualização, ao cair em
    # "[pipeline] fallback=texto", NÃO pode apagar a montagem boa que está no ar.
    _obs_nova = missa_pydantic.observacoes or ""
    if (
        "[pipeline] fallback=" in _obs_nova
        and existente is not None
        and existente.status_processamento == "concluido"
        and conferencia_publicavel(existente.revisao_json)
        and "[pipeline] fallback=" not in (existente.observacoes or "")
    ):
        logging.getLogger(__name__).warning(
            "GUARDA: montagem de %s veio em fallback (%s) — mantida a montagem BOA "
            "existente (id=%s); NÃO substituída.",
            data, _obs_nova[:60], existente.id,
        )
        return existente

    aprovada = conferencia_publicavel(revisao_json)
    status_processamento = "concluido" if aprovada else "pendente_revisao"
    # Item 3a: montagem aprovada na conferência (Gemini ou OpenRouter) publica
    # direto (concluido). A trava anterior forçava pendente_revisao quando
    # usou_openrouter_fallback; removida por decisão de produto (04/12) — o
    # revisor automático aprovou, não há mais bloqueio por provedor.
    payload = dict(
        data=data,
        celebracao=missa_pydantic.titulo_celebracao,
        subtitulo=None,
        descricao=missa_pydantic.descricao,
        tempo_liturgico=None,
        ano_liturgico=missa_pydantic.ano_liturgico,
        categoria=missa_pydantic.categoria,
        observacoes=missa_pydantic.observacoes,
        creditos_cantos=missa_pydantic.creditos_cantos.model_dump() if missa_pydantic.creditos_cantos else None,
        palavra_do_dia=missa_pydantic.palavra_do_dia.model_dump() if missa_pydantic.palavra_do_dia else None,
        fonte_pdf_url=fonte_url or settings.PDF_URL,
        pdf_hash=pdf_hash,
        pipeline_version=pipeline_version(),
        # Sem a conferência registrada, a montagem fica retida por padrão. Isso
        # fecha os caminhos legados que antes podiam publicar só por terem
        # estruturado um PDF ou um texto de outra fonte. Fonte reserva (página
        # oficial sem datas) entra SEMPRE como pendente_revisao, mesmo que
        # aprovada na conferência — aguarda revisão humana antes de publicar.
        status_processamento=status_processamento,
        revisao_json=revisao_json,
    )

    if existente:
        for key, value in payload.items():
            setattr(existente, key, value)
        db.query(BlocoLiturgico).filter(BlocoLiturgico.missa_id == existente.id).delete()
        missa = existente
    else:
        missa = MissaModel(**payload)
        db.add(missa)
        db.flush()

    for bloco in missa_pydantic.blocos:
        bloco_dict = bloco.model_dump()
        db.add(
            BlocoLiturgico(
                missa_id=missa.id,
                ordem=bloco.ordem,
                tipo=bloco_dict.get("tipo", "oracao"),
                titulo=bloco.titulo,
                referencia=bloco_dict.get("referencia"),
                conteudo=None,
                conteudo_formatado=None,
                conteudo_estruturado=bloco_dict,
                visivel=True,
            )
        )

    db.commit()
    db.refresh(missa)

    # Fallback barulhento: se a montagem caiu no REGEX (pior caminho), o
    # structure_llm gravou "[pipeline] fallback=regex" em observacoes. Nesse caso
    # a missa vai para pendente_revisao (esconde do fiel até revisão).
    try:
        if "[pipeline] fallback=regex" in (missa.observacoes or ""):
            missa.status_processamento = "pendente_revisao"
            db.add(missa)
            db.commit()
            db.refresh(missa)
            logging.getLogger(__name__).warning(
                "Missa %s montada por REGEX (fallback) — pendente_revisao", missa.data
            )
    except Exception:
        logging.getLogger(__name__).exception("Falha ao checar fallback %s", missa.data)

    # Verificador LEXICAL (determinístico, roda ANTES do gate): o structure gravou
    # "[lexical] palavras fora do fonte: …" em observacoes se achou palavra da montagem
    # ausente no texto-fonte (suspeita de typo). modo 'bloquear' → pendente_revisao;
    # 'alertar' (default) → e-mail aos admins, sem bloquear.
    try:
        from app.services.verificador_lexical import MARCA_LEXICAL, MARCA_ASPAS, modo, enviar_alerta_lexical
        obs = missa.observacoes or ""
        achados = [m for m in (MARCA_LEXICAL, MARCA_ASPAS) if m in obs]
        if achados:
            detalhe = " · ".join(seg for seg in obs.split(" · ") if seg.startswith("[lexical]") or seg.startswith("[aspas]"))
            if modo() == "bloquear":
                missa.status_processamento = "pendente_revisao"
                db.add(missa); db.commit(); db.refresh(missa)
                logging.getLogger(__name__).warning("VERIF (bloqueio): missa %s -> pendente_revisao — %s", missa.data, detalhe)
            else:
                logging.getLogger(__name__).warning("VERIF (alerta): missa %s — %s", missa.data, detalhe)
                enviar_alerta_lexical(missa.data.isoformat(), [{"palavra": detalhe, "bloco": "-", "campo": "-", "contexto": ""}])
    except Exception:
        logging.getLogger(__name__).exception("Verificador (persist) falhou %s", missa.data)

    # Compare-and-commit: auditoria síncrona pós-persistência.
    # Critérios CRÍTICOS marcam pendente_revisao (escondem do app até revisão).
    try:
        from app.services.auditor_missa import auditar_missa
        rel = auditar_missa(missa)
        if rel.tem_critica:
            # REGRA DO PRODUTO (Bruno, 17/12): NÃO EXISTE MISSA FORA DO AR.
            # O auditor não esconde mais a missa (antes: pendente_revisao);
            # os críticos vão para o log para virar correção na montagem.
            logging.getLogger(__name__).warning(
                "Missa %s publicada com %d crítico(s) do auditor: %s",
                missa.data,
                sum(1 for a in rel.achados if a.severidade == "CRÍTICA"),
                "; ".join(f"{a.regra}: {a.detalhe}" for a in rel.achados
                          if a.severidade == "CRÍTICA")[:800],
            )
    except Exception:
        logging.getLogger(__name__).exception(
            "Falha ao auditar missa %s (não bloqueante)", missa.data
        )

    # Alerta por e-mail "missa disponível" — 1x por missa, só se publicada (concluido).
    try:
        if missa.status_processamento == "concluido":
            from app.services.notif_missa_disponivel import notificar_missa_disponivel
            notificar_missa_disponivel(db, missa)
    except Exception:
        logging.getLogger(__name__).exception(
            "Falha ao notificar 'missa disponível' %s (não bloqueante)", missa.data
        )

    return missa


def reconstruir_missa(missa_db: MissaModel) -> dict:
    """Reconstrói o dict que o frontend espera (formato Pydantic Missa) a partir do BD.

    Suporta duas origens de bloco:
    1. Blocos do pipeline antigo (PDF Arquidiocese) → têm `conteudo_estruturado` preenchido.
    2. Blocos da liturgia diária CNBB/Canção Nova → têm só `conteudo` (texto).
       Reconstrói o dict no formato esperado pelo BlocoRenderer.
    """
    # Mapeia tipos novos da Canção Nova pra tipos que o BlocoRenderer conhece
    TIPO_MAP = {
        "leitura_1": "primeira_leitura",
        "leitura_2": "segunda_leitura",
        "salmo": "leitura",  # LeituraCard renderiza igual
        "aclamacao": "leitura",
        "evangelho": "evangelho",
    }

    blocos: list[dict] = []
    for b in missa_db.blocos:
        if b.conteudo_estruturado:
            # Formato antigo (Arquidiocese)
            blocos.append(b.conteudo_estruturado)
        elif b.conteudo:
            # Formato novo (liturgia diária — só texto)
            tipo_renderizavel = TIPO_MAP.get(b.tipo, b.tipo)
            blocos.append({
                "ordem": b.ordem,
                "tipo": tipo_renderizavel,
                "tipo_original": b.tipo,
                "titulo": b.titulo,
                "referencia": b.referencia,
                "conteudo": b.conteudo,
                "texto": b.conteudo,
            })

    return {
        "id": missa_db.id,
        "data": missa_db.data.isoformat() if missa_db.data else None,
        "ano_liturgico": missa_db.ano_liturgico,
        "titulo_celebracao": missa_db.celebracao,
        "categoria": missa_db.categoria,
        "descricao": missa_db.descricao,
        "observacoes": missa_db.observacoes,
        "creditos_cantos": missa_db.creditos_cantos or {},
        "palavra_do_dia": missa_db.palavra_do_dia,
        "blocos": blocos,
    }
