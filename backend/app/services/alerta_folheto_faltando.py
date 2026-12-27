"""Alerta admin: domingo sem folheto capturado (redundância / vigia).

A fonte do arqrio é uma URL rotativa que serve só o folheto vigente — se a
captura de uma semana falha (ou o folheto é publicado tarde), aquela edição
sai do ar e o domingo fica sem missa, silenciosamente (foi o caso de 31/05).

Este job roda no SÁBADO (aviso) e no DOMINGO de manhã (escalada): se o próximo
domingo (ou hoje, se domingo) não tem missa CONCLUÍDA no banco, envia e-mail aos
administradores para recuperarem o folheto manualmente (mirror de paróquia)
enquanto ainda está disponível.

Limitação conhecida (fase 1): cobre DOMINGOS. Solenidades em dia de semana
(ex.: Corpus Christi numa quinta) não são detectadas aqui — fase 2.
"""
from __future__ import annotations

import logging
import os
from datetime import date, timedelta
from pathlib import Path

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.missa import Missa
from app.models.usuario import Usuario
from app.services.email_sender import enviar_email

logger = logging.getLogger(__name__)

_ARQRIO = "https://www.arqrio.com.br/app/painel/amissa/amissa.pdf"
_MIRROR = "https://www.loreto.org.br/folheto-da-missa/"


def _diretorio_dados() -> Path:
    """Diretório persistente de dados: /var/lib/diademissa em produção,
    backend/data/ em dev. Nunca grava segredos, apenas a data do último alerta."""
    for base in (Path("/var/lib/diademissa"), Path(__file__).resolve().parents[2] / "data"):
        try:
            base.mkdir(parents=True, exist_ok=True)
            return base
        except OSError:
            continue
    return Path(__file__).resolve().parents[2] / "data"


def _caminho_controle() -> Path:
    """Arquivo que guarda a data (ISO) do último alerta enviado (máximo 1/dia)."""
    return _diretorio_dados() / "ultimo_alerta_folheto.txt"


def _ler_ultimo_alerta() -> date | None:
    try:
        texto = _caminho_controle().read_text(encoding="utf-8").strip()
        return date.fromisoformat(texto)
    except (FileNotFoundError, ValueError):
        return None


def _salvar_ultimo_alerta(hoje: date) -> None:
    _caminho_controle().write_text(hoje.isoformat(), encoding="utf-8")


def _proximo_domingo(hoje: date) -> date:
    """Próximo domingo; se hoje já é domingo, retorna hoje. (Mon=0 … Sun=6)"""
    return hoje + timedelta(days=(6 - hoje.weekday()) % 7)


def _destinatarios(db) -> list[tuple[str, str]]:
    # (a) MONITOR_EMAILS — mesma leitura de app/services/monitor_llm.py
    #     (lista separada por virgula; fallback MONITOR_EMAIL por compatibilidade).
    #     Dedup case-insensitive preservando a ordem de chegada.
    alvo = (os.getenv("MONITOR_EMAILS", "") or os.getenv("MONITOR_EMAIL", "")).strip()
    vistos: set[str] = set()
    dest: list[tuple[str, str]] = []
    for e in alvo.split(","):
        e = e.strip()
        if e and e.lower() not in vistos:
            vistos.add(e.lower())
            dest.append((e, "monitor"))

    # (b) admins do banco de dados
    admins = db.query(Usuario).filter(Usuario.is_admin.is_(True)).all()
    for u in admins:
        if u.email and u.email.lower() not in vistos:
            vistos.add(u.email.lower())
            dest.append((u.email, u.nome or "admin"))

    # (c) ADMIN_EMAIL opcional (via settings)
    extra = getattr(settings, "ADMIN_EMAIL", None)
    if extra and extra.lower() not in vistos:
        dest.append((extra, "admin"))

    return dest


def alertar_folheto_faltando() -> dict:
    """Verifica o domingo iminente; alerta admins por e-mail se não houver missa.

    No máximo UM alerta por dia (controlado por arquivo em _caminho_controle):
    execuções de hora em hora no mesmo dia não reenviam o e-mail.
    """
    db = SessionLocal()
    try:
        hoje = date.today()
        domingo = _proximo_domingo(hoje)

        # Rate-limit: já alertamos hoje? Não reenvia (evita até 18 e-mails/dia).
        ultimo = _ler_ultimo_alerta()
        if ultimo == hoje:
            logger.info(
                "Folheto de %s ausente, mas alerta de hoje já enviado — pulando (máximo 1/dia)",
                domingo,
            )
            return {
                "status": "ja_alertado_hoje",
                "domingo": domingo.isoformat(),
                "motivo": "alerta de folheto faltando já enviado hoje",
            }

        missa = db.query(Missa).filter(
            Missa.data == domingo,
            Missa.status_processamento.in_(("concluido", "pendente_revisao")),
        ).first()
        if missa:
            return {"status": "ok", "domingo": domingo.isoformat(), "tem_missa": True}

        # Fonte reserva já montou esta missa? (pendente_revisao aguarda aprovação)
        reserva = db.query(Missa).filter(
            Missa.data == domingo,
            Missa.status_processamento == "pendente_revisao",
        ).first()
        tem_reserva = reserva is not None

        dest = _destinatarios(db)
        if not dest:
            logger.warning("Folheto de %s ausente, mas nenhum admin p/ alertar", domingo)
            return {"status": "sem_destinatario", "domingo": domingo.isoformat()}

        dstr = domingo.strftime("%d/%m/%Y")
        assunto = f"⚠️ Folheto de {dstr} ainda sem missa no Dia de Missa"
        app_url = getattr(settings, "APP_URL", None) or "https://diademissa.com.br"
        reserva_linha = ""
        if tem_reserva:
            reserva_linha = (
                f"\n\nA fonte reserva JÁ montou a missa de {dstr}, mas ela está como "
                "pendente_revisao — aguarda aprovação de um administrador antes de "
                "aparecer no app (rota POST /admin/missas/{data}/aprovar)."
            )
        texto = (
            f"Atenção: o domingo {dstr} ainda NÃO tem missa montada no app.{reserva_linha}\n\n"
            "A fonte do arqrio é rotativa e some quando a semana passa — recupere "
            "o folheto manualmente enquanto está no ar:\n"
            f"- arqrio (atual): {_ARQRIO}\n"
            f"- mirror por data (Loreto): {_MIRROR}\n\n"
            f"App: {app_url}"
        )
        html = (
            '<div style="font-family:-apple-system,sans-serif;max-width:520px;margin:auto;padding:24px">'
            f'<h2 style="color:#B00020">⚠️ Folheto de {dstr} ainda sem missa</h2>'
            f'<p>O domingo <strong>{dstr}</strong> ainda <strong>não tem missa montada</strong> no Dia de Missa.</p>'
        )
        if tem_reserva:
            html += (
                f'<p><strong>A fonte reserva já montou a missa de {dstr}, mas ela está '
                'como pendente_revisao — aguarda aprovação de um administrador</strong> '
                'antes de aparecer no app.</p>'
            )
        html += (
            '<p>A fonte do arqrio é rotativa e some quando a semana passa — vale recuperar '
            'o folheto manualmente enquanto está no ar:</p>'
            f'<ul><li><a href="{_ARQRIO}">Folheto atual (arqrio)</a></li>'
            f'<li><a href="{_MIRROR}">Mirror por data (Loreto)</a></li></ul>'
            f'<p><a href="{app_url}">Abrir o app</a></p></div>'
        )
        enviados = sum(1 for email, _nome in dest if enviar_email(email, assunto, html, texto))
        # Marca o alerta de hoje como feito (seja qual for o resultado do envio),
        # para não reenviar nas execuções de hora em hora restantes.
        _salvar_ultimo_alerta(hoje)
        logger.info("Alerta folheto faltando %s: %d/%d e-mails", domingo, enviados, len(dest))
        return {
            "status": "alertado",
            "domingo": domingo.isoformat(),
            "enviados": enviados,
            "destinatarios": len(dest),
        }
    except Exception as e:
        logger.exception("Falha no alerta de folheto faltando")
        return {"status": "erro", "motivo": str(e)}
    finally:
        db.close()
