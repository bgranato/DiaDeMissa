"""Remontagem de missa passada nunca manda e-mail aos usuários (18/12: todos os
usuários receberam e-mails a cada correção retroativa)."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
import app.services.notif_missa_disponivel as notif
from app.core.database import Base
from app.models.missa import Missa
from app.models.usuario import Usuario


def _db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    s.add(Usuario(email="fiel@exemplo.com", nome="Fiel", senha_hash="x"))
    s.commit()
    return s


def _missa(db, d):
    m = Missa(data=d, celebracao="Teste", status_processamento="concluido",
              fonte_pdf_url="u", pdf_hash=str(d), alerta_email_enviado=False)
    db.add(m)
    db.commit()
    return m


def test_missa_passada_nao_avisa(monkeypatch):
    enviados = []
    monkeypatch.setattr(notif, "enviar_email_missa_disponivel",
                        lambda *a, **k: enviados.append(a) or True)
    db = _db()
    ontem = datetime.now(ZoneInfo("America/Sao_Paulo")).date() - timedelta(days=1)
    m = _missa(db, ontem)
    r = notif.notificar_missa_disponivel(db, m)
    assert enviados == [] and r["enviados"] == 0
    assert m.alerta_email_enviado is True  # nunca mais tenta


def test_missa_nova_avisa_uma_vez(monkeypatch):
    enviados = []
    monkeypatch.setattr(notif, "enviar_email_missa_disponivel",
                        lambda *a, **k: enviados.append(a) or True)
    db = _db()
    amanha = datetime.now(ZoneInfo("America/Sao_Paulo")).date() + timedelta(days=1)
    m = _missa(db, amanha)
    notif.notificar_missa_disponivel(db, m)
    notif.notificar_missa_disponivel(db, m)  # remontagem: não repete
    assert len(enviados) == 1
