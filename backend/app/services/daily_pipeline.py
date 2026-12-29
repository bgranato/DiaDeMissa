"""Verificador diário das fontes oficiais: detecta edições novas → baixa → monta → persiste."""
from __future__ import annotations

import httpx
import logging
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from app.core.database import SessionLocal
from app.core.pipeline_version import pipeline_version
from app.models.missa import Missa as MissaModel
from app.pipeline.download import (
    CACHE_DIR,
    HTTP_HEADERS,
    PDF_URL,
    TIMEOUT,
    FonteFolheto,
    baixar_fontes_oficiais,
    datas_disponiveis,
    datas_disponiveis_ou_reserva,
    hash_pdf,
    obter_pagina_folhetos,
    _validar_pdf,
)
from app.services.alerta_folheto_faltando import alertar_folheto_faltando
from app.services.persist_missa import conferencia_publicavel, persistir_missa

logger = logging.getLogger(__name__)


def selecionar_para_reprocesso(db, hoje: date) -> list[MissaModel]:
    """Missas futuras sem evidência Gauntlet ou com versão antiga.

    São as missas montadas por uma versão ANTIGA das regras — candidatas a
    reprocesso automático. Só entram as que estão no ar (concluido): não mexe
    em pendente_revisao (já sob revisão humana)."""
    from app.services.persist_missa import conferencia_publicavel

    alvo = pipeline_version()
    candidatas = (
        db.query(MissaModel)
        .filter(MissaModel.data >= hoje)
        # Pendente é fila humana; só a migração explícita por PDF arquivado pode
        # reprocessá-la. A seleção automática não deve clobberar uma revisão.
        .filter(MissaModel.status_processamento == "concluido")
        .order_by(MissaModel.data.asc())
        .all()
    )
    return [
        m for m in candidatas
        if not conferencia_publicavel(m.revisao_json) or (m.pipeline_version or "") != alvo
    ]


def reter_montagens_sem_gauntlet(db) -> list[str]:
    """Antes: tirava do ar (pendente_revisao) toda missa sem prova Gauntlet
    completa, de hora em hora. Isso deixava missa fora do ar (27/12/2026).
    REGRA DO PRODUTO: NÃO EXISTE MISSA FORA DO AR. Agora só LISTA essas
    missas no log, para o admin; o status e a exposição não mudam."""
    from app.services.persist_missa import conferencia_publicavel

    sem_prova = [m.data.isoformat() for m in db.query(MissaModel)
                 .filter(MissaModel.status_processamento == "concluido").all()
                 if not conferencia_publicavel(m.revisao_json)]
    if sem_prova:
        logger.warning("Gauntlet: %d missa(s) no ar sem prova completa (continuam no ar): %s",
                       len(sem_prova), ", ".join(sem_prova))
    return sem_prova


def vigiar_missas_no_ar(db, hoje: date, dias: int = 7, alertar: bool = True) -> list[str]:
    """VIGIA: confere se cada DOMINGO de hoje até +``dias`` tem missa no ar.

    Missa montada que ficou em status não público é posta no ar na hora
    (pendente_revisao é status "no ar"; outros status com blocos viram
    pendente_revisao). Domingo sem missa nenhuma vira alerta ao ADMIN
    (nunca a usuários), no máximo 1 por data por dia. Nunca levanta exceção.
    Retorna as datas que continuam sem missa no ar."""
    try:
        from app.api.routes import STATUS_NO_AR
    except Exception:  # pragma: no cover - import circular em scripts
        STATUS_NO_AR = ("concluido", "pendente_revisao")
    faltando: list[str] = []
    try:
        for k in range(dias + 1):
            dia = hoje + timedelta(days=k)
            if dia.weekday() != 6:
                continue
            m = db.query(MissaModel).filter(MissaModel.data == dia).first()
            if m is not None and m.blocos and m.status_processamento not in STATUS_NO_AR:
                logger.warning("VIGIA: missa %s estava fora do ar (status=%s) — posta no ar",
                               dia, m.status_processamento)
                m.status_processamento = "pendente_revisao"
                db.add(m)
                db.commit()
            if m is None or not m.blocos:
                faltando.append(dia.isoformat())
        if faltando:
            logger.warning("VIGIA: domingo(s) sem missa no ar: %s", ", ".join(faltando))
            if alertar:
                _alertar_missa_fora_do_ar(db, hoje, faltando)
    except Exception:
        logger.exception("VIGIA: falha ao conferir missas no ar (não bloqueante)")
        db.rollback()
    return faltando


def _vigiar_em_sessao(hoje: date, alertar: bool) -> list[str]:
    db = SessionLocal()
    try:
        return vigiar_missas_no_ar(db, hoje, alertar=alertar)
    finally:
        db.close()


def _alertar_missa_fora_do_ar(db, hoje: date, datas: list[str]) -> None:
    """E-mail só ao admin, no máximo 1 por data por dia."""
    try:
        from app.services.alerta_folheto_faltando import _destinatarios, _diretorio_dados
        from app.services.email_sender import enviar_email
        controle = _diretorio_dados() / "vigia_missa_fora_do_ar.txt"
        try:
            ja = set(controle.read_text(encoding="utf-8").split())
        except FileNotFoundError:
            ja = set()
        novas = [d for d in datas if f"{hoje.isoformat()}:{d}" not in ja]
        if not novas:
            return
        for email, _nome in _destinatarios(db):
            enviar_email(
                email,
                f"⚠️ Dia de Missa: missa de {', '.join(novas)} FORA DO AR",
                "<p>O vigia não encontrou missa no ar para: <b>"
                + ", ".join(novas)
                + "</b>.</p><p>O folheto ainda não foi capturado ou a montagem falhou. "
                "Rode deploy/montar-agora.sh com a data.</p>",
            )
        ja.update(f"{hoje.isoformat()}:{d}" for d in novas)
        controle.write_text(" ".join(sorted(ja)), encoding="utf-8")
    except Exception:
        logger.exception("VIGIA: falha ao enviar alerta de missa fora do ar")


def auto_atualizar_montagens(db, hoje: Optional[date] = None) -> dict:
    """Varre missas futuras montadas por versão antiga e reprocessa com segurança.

    Só reprocessa quem tem PDF arquivado (CACHE_DIR/archive/<data>.pdf). Cada
    reprocesso é não-regressivo: se cair em pendente_revisao, restaura o backup
    e mantém a montagem boa. Idempotente: após atualizar, a missa passa a ter a
    versão atual e não é mais selecionada."""
    from app.services.publicacao_convergente import montar_e_publicar
    from app.pipeline.extract import extrair_texto_estruturado
    from app.pipeline.clean import limpar

    # SEGURANÇA: a auto-atualização roda no event loop do scheduler e o fluxo
    # convergente é pesado (LLM de visão, minutos) — se rodar em rajada, BLOQUEIA
    # o worker (→ 502). Fica DESLIGADA por padrão no processo do serviço; rode-a
    # como processo separado (scripts/reprocessar_convergente.py) ou ligue com
    # AUTO_ATUALIZAR_MISSAS=1. LIMITE por tick evita tempestade.
    if os.getenv("AUTO_ATUALIZAR_MISSAS", "0").strip().lower() not in ("1", "true", "yes", "on"):
        return {"selecionadas": 0, "atualizadas": 0, "desligada": True}
    limite = int(os.getenv("AUTO_ATUALIZAR_LIMITE", "1"))

    hoje = hoje or date.today()
    alvos = selecionar_para_reprocesso(db, hoje)[:limite]
    resultados = []
    for m in alvos:
        pdf_path = CACHE_DIR / "archive" / f"{m.data.isoformat()}.pdf"
        if not pdf_path.exists():
            logger.info("auto-atualiza %s: sem PDF arquivado — pulando", m.data)
            resultados.append({"data": m.data.isoformat(), "resultado": "sem_pdf"})
            continue
        try:
            pdf_bytes = pdf_path.read_bytes()
            texto = limpar(extrair_texto_estruturado(pdf_path))
        except OSError as e:
            logger.warning("auto-atualiza %s: erro lendo PDF (%s)", m.data, e)
            resultados.append({"data": m.data.isoformat(), "resultado": "sem_pdf"})
            continue
        # Fluxo NOVO (conferência convergente): só montagem aprovada substitui;
        # reprovada/erro-de-montagem NÃO clobbera a boa existente (guarda item 0b).
        pdf_celebrante_path = CACHE_DIR / "archive" / f"{m.data.isoformat()}-celebrante.pdf"
        if not pdf_celebrante_path.exists():
            logger.info("auto-atualiza %s: sem PDF Celebrante arquivado — pulando", m.data)
            resultados.append({"data": m.data.isoformat(), "resultado": "sem_pdf_celebrante"})
            continue
        fontes = ((m.revisao_json or {}).get("conferencia", {}).get("fontes", {}))
        fonte_celular = fontes.get("principal") or {}
        fonte_celebrante = fontes.get("secundaria") or {}
        url_celular = fonte_celular.get("url")
        url_celebrante = fonte_celebrante.get("url")
        if not url_celular or not url_celebrante:
            logger.info("auto-atualiza %s: sem evidência das fontes oficiais — pulando", m.data)
            resultados.append({"data": m.data.isoformat(), "resultado": "sem_evidencia_fontes"})
            continue
        resultados.append(montar_e_publicar(
            db, m.data.isoformat(), pdf_bytes, texto,
            pdf_celebrante_bytes=pdf_celebrante_path.read_bytes(),
            fonte_celular_url=url_celular,
            fonte_celebrante_url=url_celebrante,
            fonte_celular_tipo=fonte_celular.get("tipo"),
            fonte_celebrante_tipo=fonte_celebrante.get("tipo"),
        ))
    resumo = {
        "alvo_pipeline_version": pipeline_version(),
        "selecionadas": len(alvos),
        "atualizadas": sum(1 for r in resultados if r.get("resultado") == "atualizado"),
        "revertidas": sum(1 for r in resultados if r.get("resultado") == "revertido"),
        "sem_pdf": sum(1 for r in resultados if r.get("resultado") == "sem_pdf"),
        "erros": sum(1 for r in resultados if r.get("resultado") == "erro"),
        "detalhes": resultados,
    }
    if alvos:
        logger.info("auto-atualiza montagens: %s", {k: v for k, v in resumo.items() if k != "detalhes"})
    return resumo


def executar_pipeline_diario(forcar: bool = False, data_referencia: date | None = None) -> dict:
    """Verificador barato das fontes oficiais: detecta edições novas e monta só o que falta.

    Modo automático (``data_referencia`` omitido — cron e rotas): o verificador
    lê a página de folhetos UMA vez (1 GET), lista as edições completas
    (Celular + Celebrante) com data >= hoje e processa cada alvo:

    Para limitar o custo de LLM, sao processadas no máximo as 2 próximas datas
    futuras por execução (a mais próxima primeiro).

    1. missa já ``concluido`` + Gauntlet completo → ``ja_publicada`` SEM baixar
       PDF e SEM chamada LLM — o ciclo com tudo publicado custa só o GET;
    2. demais → baixa PDFs (HTML reaproveitado, sem refetch) → idempotência por
       hash → monta via ``montar_e_publicar`` (convergência + Gauntlet).

    Datas passadas e edições incompletas ficam de fora do modo automático: não
    há mais ``FonteFolhetoIndisponivel`` em dia sem folheto. Falha de página por
    data não interrompe as demais.

    Modo explícito (``data_referencia``): processa SÓ essa data com o contrato
    antigo (download + idempotência por hash), inclusive no passado — rota
    ``processar-pdf`` e scripts. ``forcar=True`` pula a pulagem e o hash nos dois
    modos.

    Returns:
        dict com {status, motivo, hoje, resultados, auto_atualizacao?}. Quando há
        um único alvo, as chaves dele (missa_id, data, hash...) são espelhadas no
        topo para manter o contrato antigo.
    """
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    verificador = data_referencia is None
    modo = "verificador" if verificador else "explícito"
    logger.info(
        "Iniciando pipeline diário [%s] (forcar=%s, referencia=%s)",
        modo, forcar, data_referencia,
    )

    # A retenção não depende de rede ou do PDF de hoje. Ela precisa ocorrer até
    # quando o download falha, para que legado sem prova nunca continue público.
    db_retenção = SessionLocal()
    try:
        reter_montagens_sem_gauntlet(db_retenção)
    finally:
        db_retenção.close()

    try:
        html = obter_pagina_folhetos()
    except Exception as e:
        logger.exception("Falha ao ler a página de folhetos da Arquidiocese")
        return {"status": "erro_download", "motivo": str(e), "hoje": hoje.isoformat(), "resultados": [],
                "fora_do_ar": _vigiar_em_sessao(hoje, verificador)}

    if verificador:
        alvos_pagina = datas_disponiveis(html)
        veio_da_reserva = False
        fontes_reserva: dict[date, FonteFolheto] = {}
        if not alvos_pagina:
            # Página oficial não trouxe datas: WARNING + alerta + fonte reserva
            # (Loreto Celular; se falhar, PDF fixo Celular).
            logger.warning(
                "Página de folhetos da Arquidiocese não trouxe datas — ativando fonte reserva (Celular)"
            )
            alertar_folheto_faltando()
            alvos_reserva = datas_disponiveis_ou_reserva(html)
            if alvos_reserva:
                alvos_pagina = alvos_reserva
                veio_da_reserva = True
                fontes_reserva = getattr(alvos_reserva, "fontes", {})
        alvos_futuras = sorted(d for d in alvos_pagina if d >= hoje)[:2]

        # Candidatas passadas: pendente_revisao dos últimos 14 dias (máx 2),
        # fuso America/Sao_Paulo. Nunca usa != "concluido".
        fontes_passadas: dict[date, str] = {}
        db_passadas = SessionLocal()
        try:
            data_limite = hoje - timedelta(days=14)
            candidatas_passadas = (
                db_passadas.query(MissaModel)
                .filter(MissaModel.status_processamento == "pendente_revisao")
                .filter(MissaModel.data >= data_limite)
                .filter(MissaModel.data < hoje)
                .order_by(MissaModel.data.desc())
                .limit(2)
                .all()
            )
            fontes_passadas = {c.data: c.fonte_pdf_url for c in candidatas_passadas}
        finally:
            db_passadas.close()

        alvos = alvos_futuras + sorted(fontes_passadas.keys(), reverse=True)
    else:
        alvos = [data_referencia]
        veio_da_reserva = False
        fontes_reserva = {}
        fontes_passadas = {}
    if not alvos:
        logger.info("Nenhuma edição nova nas fontes oficiais (hoje=%s) — sem download, sem LLM.", hoje)
        return {
            "status": "sem_novidade",
            "motivo": "nenhuma edição completa disponível na página oficial",
            "hoje": hoje.isoformat(),
            "resultados": [],
            "fora_do_ar": _vigiar_em_sessao(hoje, verificador),
        }
    logger.info("Edições candidatas: %s", ", ".join(d.isoformat() for d in alvos))

    db = SessionLocal()
    try:
        resultados: list[dict] = []
        baixou = False
        for data_alvo in alvos:
            try:
                resultado = _processar_edicao(
                    db,
                    data_alvo,
                    html,
                    forcar=forcar,
                    verificador=verificador,
                    fonte_reserva=veio_da_reserva,
                    fonte_reserva_fonte=fontes_reserva.get(data_alvo),
                    fonte_url_passada=fontes_passadas.get(data_alvo),
                )
            except Exception as e:
                logger.exception("Falha ao processar edição %s", data_alvo)
                db.rollback()
                resultado = {"status": "erro_parse", "motivo": str(e), "data": data_alvo.isoformat()}
            resultados.append(resultado)
            baixou = baixou or resultado["status"] in ("ok", "ignorado")

        # Mesmo sem folheto novo para esta data, varre missas futuras montadas por
        # versão antiga (a evolução do pipeline não pode deixar buracos). Só roda
        # se houve download nesta execução — o mesmo gatilho do código antigo.
        auto = auto_atualizar_montagens(db) if baixou else None
        resumo: dict = {
            "status": _status_geral(resultados),
            "motivo": _motivo_geral(resultados),
            "hoje": hoje.isoformat(),
            "resultados": resultados,
        }
        if auto is not None:
            resumo["auto_atualizacao"] = auto
        # Conferência diária das missas publicadas que os usuários vão abrir
        # (hoje até +14 dias) com os detectores do catálogo. Defeito -> e-mail
        # só ao admin. Nunca derruba o pipeline.
        # (só no modo automático do dia; remontagem e scripts não disparam)
        if data_referencia is None and not forcar:
            resumo["defeitos_publicados"] = conferir_missas_publicadas(db, hoje)
        # VIGIA (sempre, depois de tentar montar): domingos até +7 dias no ar.
        resumo["fora_do_ar"] = vigiar_missas_no_ar(db, hoje, alertar=data_referencia is None)
        if len(resultados) == 1:
            resumo.update({k: v for k, v in resultados[0].items() if k not in resumo})
        logger.info("Pipeline diário [%s] concluído: status=%s", modo, resumo["status"])
        return resumo
    finally:
        db.close()


def _processar_edicao(db, data_alvo: date, html: str, *, forcar: bool, verificador: bool,
                      fonte_reserva: bool = False,
                      fonte_reserva_fonte: FonteFolheto | None = None,
                      fonte_url_passada: str | None = None,
                      conteudo_pdf: bytes | None = None) -> dict:
    """Baixa, arquiva e monta uma edição. Uma falha aqui não zera as demais.

    Quando fonte_reserva=True (página oficial sem datas), usa a versão Celular
    como única fonte — sem Celebrante, sem validação cruzada de arquivos. A URL
    vem de ``fonte_reserva_fonte`` (Loreto Celular ou PDF fixo); na ausência
    dela, cai no PDF fixo da Arquidiocese.

    Quando fonte_url_passada é informada (candidata passada pendente_revisao),
    o PDF é baixado da URL já gravada no banco (fonte_pdf_url) e a montagem usa
    o mesmo caminho de produção (montar_com_conferencia + persistir_missa).
    """
    iso = data_alvo.isoformat()
    eh_passada = fonte_url_passada is not None

    # PULO barato (só modo verificador): montagem concluída + Gauntlet completo
    # → sem download e sem LLM. É o "montou 1x, espera a próxima".
    if verificador and not forcar and not eh_passada:
        publicada = (
            db.query(MissaModel)
            .filter(MissaModel.data == data_alvo)
            .filter(MissaModel.status_processamento == "concluido")
            .first()
        )
        if publicada is not None and conferencia_publicavel(publicada.revisao_json):
            logger.info("Missa %s já publicada (id=%s) — sem download nem remontagem", iso, publicada.id)
            return {
                "status": "ja_publicada",
                "motivo": "montagem concluída e conferida",
                "data": iso,
                "missa_id": publicada.id,
            }

    if eh_passada:
        # Bytes locais fornecidos pelo chamador (--pdf de montar_data.py): monta a
        # a partir do arquivo sem baixar a página oficial nem os PDFs remotos.
        if conteudo_pdf is not None:
            conteudo = conteudo_pdf
            _validar_pdf(conteudo, "Celular")
            fonte_celular = FonteFolheto(data=data_alvo, tipo="celular", url="", titulo="PDF local (--pdf)")
            fonte_celebrante = None
            conteudo_celebrante = None
            fonte_reserva = True
        else:
            # Candidata passada: baixar a fonte_pdf_url já gravada no banco.
            if not fonte_url_passada:
                logger.warning("Missa %s (pendente_revisao, passado): fonte_pdf_url vazia — pulando sem tentativa", iso)
                return {"status": "pulado_sem_tentativa", "motivo": "fonte_pdf_url vazia", "data": iso}
            try:
                with httpx.Client(timeout=httpx.Timeout(TIMEOUT), follow_redirects=True, headers=HTTP_HEADERS) as client:
                    resposta = client.get(fonte_url_passada)
                    resposta.raise_for_status()
                    conteudo = resposta.content
            except Exception as e:
                logger.exception("Falha ao baixar PDF da fonte gravada (%s) para %s", fonte_url_passada, iso)
                return {"status": "erro_download", "motivo": str(e), "data": iso}
            _validar_pdf(conteudo, "Celular")
            fonte_celular = FonteFolheto(data=data_alvo, tipo="celular", url=fonte_url_passada, titulo="")
            fonte_celebrante = None
            conteudo_celebrante = None
            fonte_reserva = True
    elif conteudo_pdf is not None:
        # Bytes locais fornecidos pelo chamador (--pdf de montar_data.py): monta a
        # partir do arquivo sem baixar a página oficial nem os PDFs remotos.
        conteudo = conteudo_pdf
        _validar_pdf(conteudo, "Celular")
        fonte_celular = FonteFolheto(data=data_alvo, tipo="celular", url="", titulo="PDF local (--pdf)")
        fonte_celebrante = None
        conteudo_celebrante = None
        fonte_reserva = True
    elif fonte_reserva:
        # Fonte reserva: baixar a edição Celular resolvida (Loreto primeiro; PDF
        # fixo da Arquidiocese como fallback), sem Celebrante.
        url_reserva = fonte_reserva_fonte.url if fonte_reserva_fonte is not None else PDF_URL
        try:
            with httpx.Client(timeout=httpx.Timeout(TIMEOUT), follow_redirects=True, headers=HTTP_HEADERS) as client:
                resposta = client.get(url_reserva)
                resposta.raise_for_status()
                conteudo = resposta.content
        except Exception as e:
            logger.exception("Falha ao baixar PDF da fonte reserva (%s)", url_reserva)
            return {"status": "erro_download", "motivo": str(e), "data": iso}
        _validar_pdf(conteudo, "Celular")
        # Registra a fonte real da montagem (URL auditável), inclusive quando é o
        # Loreto. Sem PDF fixo baixado, não há Celebrante para conferência cruzada.
        fonte_celular = fonte_reserva_fonte
        fonte_celebrante = None
        conteudo_celebrante = None
    else:
        try:
            fonte_celular, conteudo, fonte_celebrante, conteudo_celebrante = baixar_fontes_oficiais(data_alvo, html=html)
        except Exception as e:
            logger.exception("Falha no download das fontes oficiais Celular/Celebrante (%s)", iso)
            return {"status": "erro_download", "motivo": str(e), "data": iso}

    # A DATA IMPRESSA NO PDF MANDA (18/12): folheto de outra data não é
    # arquivado nem gravado nesta data. Evita o erro de 12/06 (folheto de 06/12)
    # e de 07 a 12/09 (cópias de 06/09 e 13/09). Não tira missa do ar: a data
    # pedida não tem folheto próprio; o folheto já vale na data dele.
    try:
        import fitz as _fitz
        from app.pipeline.contrato_missa import conferir_data_do_folheto
        _doc = _fitz.open(stream=conteudo, filetype="pdf")
        _texto_capa = " ".join(_doc[i].get_text() for i in range(min(2, _doc.page_count)))
        _doc.close()
        _motivo_data = conferir_data_do_folheto(_texto_capa, data_alvo)
    except Exception:
        logger.exception("Não foi possível ler a data impressa do folheto de %s", iso)
        _motivo_data = None
    if _motivo_data:
        logger.error("FOLHETO DE OUTRA DATA, não gravado em %s: %s", iso, _motivo_data)
        return {"status": "data_divergente", "motivo": _motivo_data, "data": iso}

    h = hash_pdf(conteudo)
    # O PDF arquivado é a referência auditável do Gauntlet. Sem conseguir
    # preservá-lo, não existe fonte contra a qual a montagem possa ser conferida
    # ou reprocessada, portanto a publicação é bloqueada antes de tocar no BD.
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        pdf_path = CACHE_DIR / f"{h}.pdf"
        if not pdf_path.exists():
            pdf_path.write_bytes(conteudo)
        archive_dir = CACHE_DIR / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        (archive_dir / f"{iso}.pdf").write_bytes(conteudo)
        if not fonte_reserva:
            (archive_dir / f"{iso}-celebrante.pdf").write_bytes(conteudo_celebrante)
    except (OSError, PermissionError) as e:
        logger.error("PDF não pôde ser arquivado em %s (%s) — publicação bloqueada", CACHE_DIR, e)
        return {"status": "erro_arquivamento", "motivo": str(e), "data": iso, "hash": h}

    if not forcar:
        existente = db.query(MissaModel).filter(MissaModel.pdf_hash == h).first()
        if existente:
            # Só ignora se a missa já estiver publicada (concluido + Gauntlet completo).
            # Se estiver pendente_revisao (incluindo a gravada pela regra antiga de
            # fonte reserva) ou concluída sem prova completa, reprocessa para dar
            # nova chance de convergência. Só missa concluido com o mesmo hash é ignorada.
            if (existente.status_processamento == "concluido"
                    and conferencia_publicavel(existente.revisao_json)):
                logger.info("PDF não alterado (hash %s). Missa id=%s já publicada — pulando.", h[:8], existente.id)
                return {
                    "status": "ignorado",
                    "motivo": "hash inalterado",
                    "data": iso,
                    "missa_id": existente.id,
                    "hash": h,
                }
            logger.info("PDF não alterado (hash %s) mas missa id=%s não está publicável — reprocessando", h[:8], existente.id)

    # Gauntlet Loop: a montagem só pode seguir para publicação depois de uma
    # conferência independente contra este mesmo PDF.  ``processar_pdf``
    # continua disponível para testes determinísticos do parser, mas não é
    # uma rota de publicação de produção.
    from app.pipeline.clean import limpar
    from app.pipeline.extract import extrair_texto_estruturado
    from app.pipeline.fase2_montagem import montar_fase2
    from app.services.publicacao_convergente import montar_e_publicar

    # Re-leitura de status antes da persistência (segurança contra corrida).
    # Aborta se a missa já foi concluída por outra execução.
    # forcar=True ("montar agora", pedido explícito) remonta mesmo concluída:
    # é o único jeito de uma correção da montagem chegar a uma missa já no ar.
    if eh_passada and not forcar:
        missa_atual = db.query(MissaModel).filter(MissaModel.data == data_alvo).first()
        if missa_atual is not None and missa_atual.status_processamento == "concluido":
            logger.info("Missa %s já concluída no banco — pulando persistência", iso)
            return {"status": "ja_publicada", "motivo": "já concluída no banco", "data": iso}

    try:
        texto_limpo = limpar(extrair_texto_estruturado(pdf_path))

        # TENTATIVA FASE 2: montagem 100% por código, sem LLM.
        # Se o verificador determinístico der zero divergências, publica direto
        # (concluido) e encerra aqui, sem gastar a chamada de LLM. Qualquer
        # exceção ou divergência restante cai no caminho atual (montar_e_publicar).
        try:
            resultado_fase2 = montar_fase2(conteudo, iso)
        except Exception:
            # Antes a exceção sumia em silêncio (29/08 ficou pendente sem
            # motivo no log). Agora o motivo vai para o log.
            logger.exception("FASE 2 falhou com exceção para %s", iso)
            resultado_fase2 = None
        # REGRA DO PRODUTO (Bruno, 17/12): NÃO EXISTE MISSA FORA DO AR.
        # Toda montagem da FASE 2 é publicada. Pendências que o laço de
        # correção não resolveu vão para o log e por e-mail ao admin, para
        # virarem correção estrutural (contrato_missa.py) e remontagem.
        if resultado_fase2 is not None:
            missa_db = persistir_missa(
                db,
                resultado_fase2["missa_pydantic"],
                pdf_hash=h,
                fonte_url=(fonte_celular.url if fonte_celular else None),
                revisao_json=resultado_fase2["revisao_json"],
            )
            # 5. Publicar e comparar: relê o que ficou gravado e confere com a
            #    missa montada e com o PDF; se divergir, grava de novo (1 vez)
            #    e confere outra vez. O que restar vira pendência.
            reg_pub = _conferir_publicada(db, missa_db.id, resultado_fase2)
            if reg_pub and not reg_pub["ok"]:
                missa_db = persistir_missa(
                    db, resultado_fase2["missa_pydantic"], pdf_hash=h,
                    fonte_url=(fonte_celular.url if fonte_celular else None),
                    revisao_json=resultado_fase2["revisao_json"],
                )
                reg_pub = _conferir_publicada(db, missa_db.id, resultado_fase2)
            pendencias = ((resultado_fase2.get("revisao_json") or {})
                          .get("conferencia") or {}).get("pendencias_publicadas") or []
            if reg_pub and not reg_pub["ok"]:
                pendencias = list(pendencias) + [{
                    "bloco": "(publicada)", "regra": "etapa_publicar",
                    "detalhe": str({k: v for k, v in reg_pub.items()
                                    if k in ("diferente_da_montada",
                                             "inventadas_amostra")})[:400]}]
            logger.info(
                "Missa %s gravada pela FASE 2 (sem LLM), id=%s, divergencias=%s, "
                "status=%s", iso, missa_db.id, len(pendencias),
                missa_db.status_processamento,
            )
            if pendencias:
                logger.warning("Missa %s publicada com %d pendência(s): %s",
                               iso, len(pendencias), str(pendencias)[:800])
                if not forcar:
                    _alertar_pendencias(db, iso, pendencias)
            return {
                "status": "publicada_fase2",
                "data": iso,
                "hash": h,
                "divergencias": len(pendencias),
            }
        # Senão (divergencias > 0, nao concluido ou excecao na FASE 2).
        if resultado_fase2 is not None:
            logger.warning(
                "FASE 2 não publicou %s: divergencias=%s concluido=%s restantes=%s",
                iso, resultado_fase2.get("divergencias"),
                resultado_fase2.get("concluido"),
                str(((resultado_fase2.get("revisao_json") or {})
                     .get("conferencia") or {})
                    .get("divergencias_restantes"))[:800],
            )
        # CUSTO ZERO (regra do Bruno, 07/12 e 14/12): o caminho antigo com LLM
        # gerava gasto (alertas de US$ 5/semana) e um e-mail de falha por
        # tentativa. Fica DESLIGADO por padrão: sem FASE 2, a data espera a
        # próxima rodada (o aviso "folheto sem missa" já sai 1x por dia).
        # Religar só com DIADEMISSA_LLM_FALLBACK=1 no ambiente.
        if os.getenv("DIADEMISSA_LLM_FALLBACK", "0") != "1":
            return {
                "status": "pendente_fase2",
                "motivo": "FASE 2 não publicou; caminho com LLM desligado (custo zero)",
                "data": iso,
                "hash": h,
            }
        resultado = montar_e_publicar(
            db, iso, conteudo, texto_limpo,
            pdf_celebrante_bytes=conteudo_celebrante,
            fonte_celular_url=(fonte_celular.url if fonte_celular else None),
            fonte_celebrante_url=(fonte_celebrante.url if fonte_celebrante else None),
            fonte_celular_tipo=(fonte_celular.tipo if fonte_celular else None),
            fonte_celebrante_tipo=(fonte_celebrante.tipo if fonte_celebrante else None),
            fonte_reserva=fonte_reserva,
        )
        if resultado.get("resultado") != "publicada":
            return {
                "status": resultado.get("resultado", "pendente_revisao"),
                "data": resultado.get("data"),
                "hash": h,
                "conferencia": resultado,
            }
        missa_db = db.query(MissaModel).filter(MissaModel.data == resultado["data"]).first()
        if missa_db is None:
            raise RuntimeError("conferência aprovada sem missa persistida")
        logger.info(
            "Missa persistida id=%s data=%s blocos=%d",
            missa_db.id, missa_db.data, len(missa_db.blocos),
        )
        return {
            "status": "ok",
            "motivo": "montada e conferida",
            "data": missa_db.data.isoformat(),
            "missa_id": missa_db.id,
            "hash": h,
            "blocos": len(missa_db.blocos),
        }
    except Exception as e:
        logger.exception("Falha no parsing/persistência (%s)", iso)
        db.rollback()
        return {"status": "erro_parse", "motivo": str(e), "data": iso, "hash": h}


def _status_geral(resultados: list[dict]) -> str:
    """Status único para o lote: erros → montagem concluída → demais → puro skip."""
    if not resultados:
        return "sem_novidade"
    for r in resultados:
        if str(r.get("status", "")).startswith("erro"):
            return r["status"]
    if any(r.get("status") == "ok" for r in resultados):
        return "ok"
    demais = [r.get("status") for r in resultados if r.get("status") != "ja_publicada"]
    if demais:
        return demais[0]
    return "ja_publicada"


def _motivo_geral(resultados: list[dict]) -> str:
    if not resultados:
        return "nenhuma edição nova"
    contagem: dict[str, int] = {}
    for r in resultados:
        contagem[r.get("status", "?")] = contagem.get(r.get("status", "?"), 0) + 1
    return f"{len(resultados)} edição(ões): " + ", ".join(f"{v}x {k}" for k, v in sorted(contagem.items()))


def _conferir_publicada(db, missa_id: int, resultado_fase2: dict) -> dict | None:
    """Etapa 5: a missa gravada (blocos do banco) é a montada, palavra por
    palavra, e continua conferindo com o PDF."""
    try:
        from app.models.missa import BlocoLiturgico
        from app.pipeline.conferencia_pdf import comparar_publicada
        db.expire_all()
        blocos = (db.query(BlocoLiturgico)
                  .filter(BlocoLiturgico.missa_id == missa_id)
                  .order_by(BlocoLiturgico.ordem).all())
        publicada = {"blocos": [b.conteudo_estruturado or {} for b in blocos]}
        reg = comparar_publicada(publicada, resultado_fase2["missa_pydantic"],
                                 resultado_fase2.get("palavras_pdf") or [])
        logger.info("Missa id=%s etapa publicar: ok=%s", missa_id, reg["ok"])
        return reg
    except Exception:
        logger.exception("Etapa publicar: falha ao conferir missa id=%s", missa_id)
        return None


def conferir_missas_publicadas(db, hoje: date, dias: int = 14,
                               alertar: bool = True) -> dict:
    """Roda os detectores de defeito nas missas publicadas de ``hoje`` até
    ``hoje + dias`` (o que o usuário vai abrir). Retorna {data: [classes]}."""
    from datetime import timedelta
    try:
        from app.models.missa import BlocoLiturgico
        from app.pipeline.detectores import detectar
        achados: dict[str, list] = {}
        missas = (db.query(MissaModel)
                  .filter(MissaModel.data >= hoje,
                          MissaModel.data <= hoje + timedelta(days=dias))
                  .all())
        for m in missas:
            blocos = (db.query(BlocoLiturgico)
                      .filter(BlocoLiturgico.missa_id == m.id)
                      .order_by(BlocoLiturgico.ordem).all())
            dados = {"descricao": getattr(m, "descricao", None),
                     "titulo_celebracao": getattr(m, "celebracao", None),
                     "blocos": [b.conteudo_estruturado or {} for b in blocos]}
            d = detectar(dados)
            if d:
                achados[m.data.isoformat()] = d
        if achados and alertar:
            for iso, d in achados.items():
                _alertar_pendencias(db, iso, [
                    {"bloco": x["bloco"], "regra": f"defeito_{x['classe']}",
                     "detalhe": x["trecho"]} for x in d])
        logger.info("Conferência das missas publicadas: %d com defeito", len(achados))
        return {k: sorted({x["classe"] for x in v}) for k, v in achados.items()}
    except Exception:
        logger.exception("Falha na conferência das missas publicadas")
        return {"erro": ["conferencia_falhou"]}


def varrer_todas_publicadas(db, hoje: date, alertar: bool = True,
                            extras: dict | None = None) -> dict:
    """Detectores de defeito em TODAS as missas no ar, passadas e futuras (28/12:
    a conferência diária só olhava hoje..+14 dias, e defeito em missa passada
    ficava no ar sem ninguém saber). Um único e-mail por dia, só ao admin."""
    achados = conferir_missas_publicadas(db, date(2000, 1, 1), dias=365 * 60,
                                         alertar=False)
    # leitura bíblica diferente do PDF (garantir_missas) entra no mesmo aviso
    for dia, difs in (extras or {}).items():
        achados = dict(achados)
        achados[dia] = list(achados.get(dia, [])) + ["leitura_diferente_do_pdf"]
    if achados and alertar:
        try:
            from app.services.alerta_folheto_faltando import _destinatarios, _diretorio_dados
            from app.services.email_sender import enviar_email
            controle = _diretorio_dados() / "varredura_defeitos.txt"
            try:
                ultima = controle.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                ultima = ""
            if ultima != hoje.isoformat():
                linhas = "".join(f"<li>{d}: {', '.join(c)}</li>"
                                 for d, c in sorted(achados.items()))
                for email, _nome in _destinatarios(db):
                    enviar_email(
                        email,
                        f"Dia de Missa: {len(achados)} missa(s) no ar com defeito",
                        "<p>A varredura diária achou defeitos nestas missas no ar. "
                        "Corrija a regra no código e remonte com "
                        "deploy/remontar-todas.sh.</p><ul>" + linhas + "</ul>")
                controle.write_text(hoje.isoformat(), encoding="utf-8")
        except Exception:
            logger.exception("VARREDURA: falha ao enviar alerta de defeitos")
    return achados


def _alertar_pendencias(db, iso: str, pendencias: list) -> None:
    """E-mail ao admin: missa publicada com pendências da montagem. Não bloqueia."""
    try:
        from app.services.alerta_folheto_faltando import _destinatarios
        from app.services.email_sender import enviar_email
        linhas = "".join(
            f"<li>{p.get('regra') or p.get('campo') or ''}: "
            f"{p.get('detalhe') or p.get('palavra') or ''} ({p.get('bloco') or ''})</li>"
            for p in pendencias[:30])
        for email, _nome in _destinatarios(db):
            enviar_email(
                email,
                f"Dia de Missa: missa {iso} publicada com {len(pendencias)} pendência(s)",
                f"<p>A missa de {iso} foi publicada. A montagem deixou estas "
                f"pendências para corrigir no código:</p><ul>{linhas}</ul>",
            )
    except Exception:
        logger.exception("Falha ao enviar alerta de pendências de %s", iso)
