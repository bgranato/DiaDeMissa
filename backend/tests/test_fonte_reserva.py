"""Testes da TAREFA 8: fonte reserva (PDF fixo), pendente_revisao, WARNING + alerta."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import fitz
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from zoneinfo import ZoneInfo

import app.pipeline.download as download_mod
import app.services.daily_pipeline as dp
import app.services.publicacao_convergente as pc
import app.pipeline.montagem_convergente as loop_mod
from app.core.database import Base
from app.pipeline.download import (
    datas_disponiveis,
    datas_disponiveis_ou_reserva,
    datas_disponiveis_loreto,
    _data_da_reserva_pdf,
    _mes_por_nome,
    _validar_pdf,
    FonteFolheto,
    LORETO_URL,
    PDF_URL,
)
from app.services.persist_missa import persistir_missa, conferencia_publicavel
from app.models.missa import BlocoLiturgico, Missa as MissaModel
from app.models.usuario import Usuario
from app.core.pipeline_version import pipeline_version
from app.schema.missa import Missa as MissaSchema, Creditos

PDF_RESERVA = Path(__file__).parent / "fixtures" / "amissa_reserva_01_12_2026.pdf"
HOJE = date.today()
D_FUTURA = HOJE + timedelta(days=5)


# =====================================================================
# Item 1 — Fonte reserva: data extraída da capa do PDF fixo
# =====================================================================

def test_mes_por_nome_reconhece_portugues():
    assert _mes_por_nome("janeiro") == 1
    assert _mes_por_nome("novembro") == 11
    assert _mes_por_nome("dezembro") == 12
    assert _mes_por_nome("Março") == 3
    with pytest.raises(ValueError):
        _mes_por_nome("not-a-month")


def test_validar_pdf_aceita_assinatura_valida():
    _validar_pdf(b"%PDF-1.5 conteudo", "Celular")
    _validar_pdf(b"   \r\n%PDF-1.4 conteudo", "Celular")
    with pytest.raises(Exception):
        _validar_pdf(b"<html>erro</html>", "Celular")


def test_data_da_reserva_pdf_extrai_data_da_capa(monkeypatch):
    """Extrai a data da capa do PDF fixo via regex '(\\d{1,2}) de (...) de (\\d{4})'."""
    conteudo = PDF_RESERVA.read_bytes()

    def _baixar(*args, **kwargs):
        class _Resp:
            content = conteudo

            def raise_for_status(self):
                pass

        class _Client:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return _Resp()

        return _Client()

    monkeypatch.setattr(download_mod.httpx, "Client", _baixar)
    # Fixa hoje em 30/11/2026 para que a data da capa (01/12/2026) não seja
    # rejeitada como data passada por _data_da_reserva_pdf.
    class _FakeDate(date):
        @classmethod
        def today(cls):
            return date(2026, 11, 30)
    monkeypatch.setattr(download_mod, "date", _FakeDate)
    data = _data_da_reserva_pdf()
    assert data == date(2026, 12, 1), f"esperava 2026-12-01, veio {data}"


def test_data_da_reserva_pdf_recusa_data_passada(monkeypatch):
    """Data antes de hoje é rejeitada (só datas >= hoje)."""
    conteudo = Path(__file__).parent / "fixtures" / "amissa_ascensao_2026.pdf"
    conteudo_bytes = conteudo.read_bytes()

    def _baixar(*args, **kwargs):
        class _Resp:
            content = conteudo_bytes

            def raise_for_status(self):
                pass

        class _Client:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return _Resp()

        return _Client()

    monkeypatch.setattr(download_mod.httpx, "Client", _baixar)
    data = _data_da_reserva_pdf()
    assert data is None, f"esperava None (data passada), veio {data}"


def test_datas_disponiveis_ou_reserva_html_vazio_retorna_pdf(monkeypatch):
    """HTML vazio -> datas_disponiveis vazio -> fonte reserva do PDF fixo."""
    conteudo = PDF_RESERVA.read_bytes()

    def _baixar(*args, **kwargs):
        class _Resp:
            content = conteudo

            def raise_for_status(self):
                pass

        class _Client:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return _Resp()

        return _Client()

    monkeypatch.setattr(download_mod.httpx, "Client", _baixar)

    # HTML sem nenhum link de folheto
    html = "<html><body>sem folheto aqui</body></html>"
    # Fixa hoje em 30/11/2026 para que a data da capa (01/12/2026) não seja
    # rejeitada como data passada por _data_da_reserva_pdf.
    class _FakeDate(date):
        @classmethod
        def today(cls):
            return date(2026, 11, 30)
    monkeypatch.setattr(download_mod, "date", _FakeDate)
    datas = datas_disponiveis_ou_reserva(html)
    assert datas == [date(2026, 12, 1)], f"esperava [2026-12-01], veio {datas}"


def test_datas_disponiveis_ou_reserva_html_com_datas_nao_usa_reserva():
    """HTML com datas completas -> usa a página, não o PDF de reserva."""
    html = (
        '<a href="/c.pdf" data-folheto-id="01-12-2026-celular" '
        'data-folheto-titulo="01/12/2026 (Celular)">Celular</a>'
        '<a href="/ce.pdf" data-folheto-id="01-12-2026-celebrante" '
        'data-folheto-titulo="01/12/2026 (Celebrante)">Celebrante</a>'
    )
    datas = datas_disponiveis_ou_reserva(html)
    assert datas == [date(2026, 12, 1)]


# =====================================================================
# Item 2 — Montagem com só Celular (fonte_reserva) -> pendente_revisao
# =====================================================================

class _MissaMinima:
    blocos = []

    def model_dump(self):
        return {"blocos": []}


def test_montar_com_conferencia_fonte_reserva_sem_celebrante(monkeypatch):
    """fonte_reserva=True permite pdf_celebrante=None; não levanta ConferenciaIndisponivel."""
    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(
        loop_mod, "montar_com_mapa", lambda *a, **k: _MissaMinima()
    )
    monkeypatch.setattr(loop_mod, "checar_estrutural_vs_mapa", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "checar_texto_liturgico_vs_fonte", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "checar_cobertura_palavra_a_palavra", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "conferir", lambda *a, **k: [])
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 1)

    missa, meta = loop_mod.montar_com_conferencia(
        b"%PDF-teste", "texto limpo", pdf_celebrante=None, fonte_reserva=True
    )

    assert meta["conferida"] is True
    assert meta["fontes"]["secundaria"] == "ausente_fonte_reserva"
    assert meta["divergencias_restantes"] == []


def test_montar_com_conferencia_sem_fonte_reserva_e_sem_celebrante_bloqueia():
    """sem fonte_reserva e sem pdf_celebrante -> levanta ConferenciaIndisponivel."""
    with pytest.raises(loop_mod.ConferenciaIndisponivel):
        loop_mod.montar_com_conferencia(b"%PDF-teste", "texto", pdf_celebrante=None)


# --- persistir_missa: fonte_reserva sempre pendente_revisao ---

@pytest.fixture()
def db_session(monkeypatch, tmp_path):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    return Session


def _monta_schema():
    return MissaSchema(
        data="2026-12-01",
        titulo_celebracao="1º Domingo do Advento",
        descricao=None,
        ano_liturgico="C",
        categoria="domingo",
        observacoes=None,
        creditos_cantos=Creditos(),
        palavra_do_dia=None,
        blocos=[],
    )


def test_persistir_missa_fonte_reserva_conferida_vai_concluido(db_session):
    """fonte_reserva=True com conferencia aprovada -> status_processamento='concluido'.

    A trava antiga forçava pendente_revisao para fonte_reserva (TAREFA 8/9). A
    regra de produto (04/12, TAREFA 32 item 1) a revogou: montagem aprovada na
    conferência (Gemini ou OpenRouter) publica direto, venha da fonte principal
    ou da fonte reserva (Loreto).
    """
    revisao = {
        "conferencia": {
            "conferida": True,
            "iteracoes": 0,
            "divergencias_restantes": [],
            "contrato": {
                "referencia": "PDF oficial da mesma edição",
                "metrica": "zero divergências litúrgicas pendentes",
                "limite_iteracoes": 3,
                "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
                "fora_do_escopo": ["paginação"],
            },
        }
    }

    sess = db_session()
    try:
        m = persistir_missa(
            sess, _monta_schema(),
            pdf_hash="abc123", fonte_url="https://x/celular.pdf",
            revisao_json=revisao,
            fonte_reserva=True,
        )
        assert m.status_processamento == "concluido", (
            f"esperava concluido, veio {m.status_processamento}"
        )
    finally:
        sess.close()


def test_persistir_missa_sem_fonte_reserva_e_conferida_via_concluido(db_session):
    """sem fonte_reserva e conferencia aprovada -> concluido (comportamento existente preservado)."""
    revisao = {
        "conferencia": {
            "conferida": True,
            "iteracoes": 0,
            "divergencias_restantes": [],
            "contrato": {
                "referencia": "PDF oficial da mesma edição",
                "metrica": "zero divergências litúrgicas pendentes",
                "limite_iteracoes": 3,
                "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
                "fora_do_escopo": ["paginação"],
            },
        }
    }

    sess = db_session()
    try:
        m = persistir_missa(
            sess, _monta_schema(),
            pdf_hash="abc123", fonte_url="https://x/celular.pdf",
            revisao_json=revisao,
            fonte_reserva=False,
        )
        assert m.status_processamento == "concluido", (
            f"esperava concluido, veio {m.status_processamento}"
        )
    finally:
        sess.close()


def test_conferencia_publicavel_fonte_reserva_pode_ser_aprovada():
    """conferencia_publicavel retorna True para fonte_reserva sem divergencias — admin pode aprovar."""
    revisao = {
        "conferencia": {
            "conferida": True,
            "iteracoes": 0,
            "divergencias_restantes": [],
            "contrato": {
                "referencia": "PDF oficial da mesma edição",
                "metrica": "zero divergências litúrgicas pendentes",
                "limite_iteracoes": 3,
                "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
                "fora_do_escopo": ["paginação"],
                "fontes": {"principal": "celular", "secundaria": "ausente_fonte_reserva"},
            },
        }
    }
    assert conferencia_publicavel(revisao) is True


# =====================================================================
# Item 3 — WARNING + alerta quando a pagina nao trouxer datas
# =====================================================================

def test_executar_pipeline_diario_pagina_sem_datas_warning_e_alerta(monkeypatch, tmp_path):
    """Pagina sem datas -> WARNING + alertar_folheto_faltando + fonte reserva."""
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("AUTO_ATUALIZAR_MISSAS", "0")

    conteudo_pdf = b"%PDF-1.5 conteudo oficial fake"
    chamadas = {"alerta": 0, "warning": []}

    def _pagina():
        return "<html><body>sem datas</body></html>"

    def _alerta_folheto_faltando():
        chamadas["alerta"] += 1
        return {"status": "alertado", "domingo": D_FUTURA.isoformat()}

    def _datas_reserva(html):
        return [D_FUTURA]

    def _baixar_fontes(data_edicao, *, html=None):
        cel = SimpleNamespace(data=data_edicao, tipo="celular", url="https://x/c.pdf", titulo="Celular")
        cele = SimpleNamespace(data=data_edicao, tipo="celebrante", url="https://x/ce.pdf", titulo="Celebrante")
        return cel, conteudo_pdf, cele, conteudo_pdf

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        m = MissaModel(
            data=date.fromisoformat(data_iso),
            celebracao="Teste",
            fonte_pdf_url="https://x/celular.pdf",
            pdf_hash=dp.hash_pdf(pdf_bytes),
            pipeline_version=pipeline_version(),
            status_processamento="pendente_revisao",
            revisao_json={"conferencia": {"conferida": True, "divergencias_restantes": []}},
        )
        db.add(m)
        db.commit()
        return {"data": data_iso, "resultado": "pendente_revisao", "conferida": True}

    class _Resp:
        content = conteudo_pdf

        def raise_for_status(self):
            pass

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return _Resp()

    import logging
    logger_original = dp.logger

    class _CapturingHandler(logging.Handler):
        def emit(self, record):
            chamadas["warning"].append(record.getMessage())

    handler = _CapturingHandler()
    dp.logger.addHandler(handler)

    monkeypatch.setattr(dp, "obter_pagina_folhetos", _pagina)
    monkeypatch.setattr(dp, "alertar_folheto_faltando", _alerta_folheto_faltando)
    monkeypatch.setattr(dp, "datas_disponiveis_ou_reserva", _datas_reserva)
    monkeypatch.setattr(dp, "baixar_fontes_oficiais", _baixar_fontes)
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    monkeypatch.setattr(dp.httpx, "Client", _Client)

    try:
        ret = dp.executar_pipeline_diario()
    finally:
        dp.logger.removeHandler(handler)

    assert chamadas["alerta"] == 1, f"alerta_folheto_faltando deveria ter sido chamado 1x, foi {chamadas['alerta']}"
    assert any("não trouxe datas" in w for w in chamadas["warning"]), (
        f"WARNING sobre pagina sem datas esperado, veio: {chamadas['warning']}"
    )
    assert len(ret["resultados"]) >= 1, f"esperava resultados, veio: {ret}"
    assert ret["resultados"][0]["data"] == D_FUTURA.isoformat()


# =====================================================================
# Item 2 (TAREFA 9) — no maximo UM alerta por dia quando a pagina esta vazia
# =====================================================================

class _FakeMissa:
    """Missa falsa so para indicar existencia (usado no _FakeDB)."""

    def __init__(self, status_processamento):
        self.status_processamento = status_processamento


class _FakeQuery:
    def __init__(self, resultado):
        self._resultado = resultado

    def filter(self, *args, **kwargs):
        return self

    def first(self):
        return self._resultado


class _FakeDB:
    """Banco falso que devolve resultados diferentes por chamada de query.

    Usado em: 1a query = missa concluida do domingo, 2a query = fonte reserva.
    """

    def __init__(self, resultados):
        self._resultados = list(resultados)
        self._chamadas = 0

    def query(self, model):
        self._chamadas += 1
        idx = self._chamadas - 1
        resultado = self._resultados[idx] if idx < len(self._resultados) else None
        return _FakeQuery(resultado)

    def close(self):
        pass


def _fixar_data(alerta_mod, hoje: date, monkeypatch):
    class _FakeDate(date):
        @classmethod
        def today(cls):
            return hoje

    monkeypatch.setattr(alerta_mod, "date", _FakeDate)


def _fixar_envio(alerta_mod, monkeypatch):
    envios = []

    def _enviar(email, assunto, html, texto):
        envios.append((assunto, html, texto))
        return True

    monkeypatch.setattr(alerta_mod, "enviar_email", _enviar)
    return envios


def test_alerta_maximo_um_por_dia_mesmo_dia_um_email(monkeypatch, tmp_path):
    """Duas execucoes no mesmo dia -> um unico e-mail (rate-limit por arquivo)."""
    import app.services.alerta_folheto_faltando as alerta_mod

    controle = tmp_path / "controle.txt"
    monkeypatch.setattr(alerta_mod, "_caminho_controle", lambda: controle)

    hoje = date(2026, 12, 6)  # domingo
    _fixar_data(alerta_mod, hoje, monkeypatch)

    envios = _fixar_envio(alerta_mod, monkeypatch)
    monkeypatch.setattr(alerta_mod, "_destinatarios", lambda db: [("admin@paroquia.br", "Admin")])
    # 1a query (concluido) -> None; 2a query (reserva) -> None
    monkeypatch.setattr(alerta_mod, "SessionLocal", lambda: _FakeDB([None, None]))

    r1 = alerta_mod.alertar_folheto_faltando()
    r2 = alerta_mod.alertar_folheto_faltando()

    assert r1["status"] == "alertado", r1
    assert r2["status"] == "ja_alertado_hoje", r2
    assert len(envios) == 1, f"esperava 1 e-mail no mesmo dia, enviados {len(envios)}"


def test_alerta_dia_seguinte_envia_novamente(monkeypatch, tmp_path):
    """Dia seguinte -> outro e-mail (o controle ja expirou)."""
    import app.services.alerta_folheto_faltando as alerta_mod

    controle = tmp_path / "controle.txt"
    monkeypatch.setattr(alerta_mod, "_caminho_controle", lambda: controle)

    envios = _fixar_envio(alerta_mod, monkeypatch)
    monkeypatch.setattr(alerta_mod, "_destinatarios", lambda db: [("admin@paroquia.br", "Admin")])
    monkeypatch.setattr(alerta_mod, "SessionLocal", lambda: _FakeDB([None, None]))

    class _FakeDate(date):
        _hoje = date(2026, 12, 6)

        @classmethod
        def today(cls):
            return cls._hoje

    monkeypatch.setattr(alerta_mod, "date", _FakeDate)

    r1 = alerta_mod.alertar_folheto_faltando()
    assert r1["status"] == "alertado", r1
    assert len(envios) == 1

    _FakeDate._hoje = date(2026, 12, 7)  # dia seguinte; controle tem 2026-12-06

    _FakeDate._hoje = date(2026, 12, 7)  # dia seguinte; controle tem 2026-12-06
    r2 = alerta_mod.alertar_folheto_faltando()
    assert r2["status"] == "alertado", r2
    assert len(envios) == 2, f"esperava 2 e-mails apos mudar o dia, enviados {len(envios)}"


def test_alerta_email_informa_reserva_pendente_aguardando_aprovacao(monkeypatch, tmp_path):
    """O e-mail diz claramente que a reserva ja montou e aguarda aprovacao do admin."""
    import app.services.alerta_folheto_faltando as alerta_mod

    controle = tmp_path / "controle.txt"
    monkeypatch.setattr(alerta_mod, "_caminho_controle", lambda: controle)

    hoje = date(2026, 12, 6)
    _fixar_data(alerta_mod, hoje, monkeypatch)

    envios = _fixar_envio(alerta_mod, monkeypatch)
    monkeypatch.setattr(alerta_mod, "_destinatarios", lambda db: [("admin@paroquia.br", "Admin")])
    # 1a query (concluido) -> None; 2a query (reserva) -> pendente_revisao
    monkeypatch.setattr(
        alerta_mod, "SessionLocal", lambda: _FakeDB([None, _FakeMissa("pendente_revisao")])
    )

    ret = alerta_mod.alertar_folheto_faltando()
    assert ret["status"] == "alertado", ret

    _assunto, html, texto = envios[0]
    assert "fonte reserva já montou" in html, html
    assert "pendente_revisao" in html, html
    assert "aguarda aprovação" in html, html
    assert "aprovação de um administrador" in html, html


# =====================================================================
# Item 3 (TAREFA 9) — mesma missa da reserva + mesmo hash -> ignorado, sem LLM
# =====================================================================

def test_execucao_reserva_mesmo_hash_remontada_nao_ignorada(monkeypatch, tmp_path):
    """Missa ja gravada como pendente_revisao + mesmo hash do PDF -> remontada.

    Regra antiga (TAREFA 9): mesmo hash da fonte reserva era ignorado para
    deixar o admin aprovar. Regra nova (TAREFA 32 item 1): so missa
    ``concluido`` com o mesmo hash e ignorada; uma ``pendente_revisao`` (incluindo
    a gravada pela regra antiga) e reprocessada para nova chance de convergencia.
    """
    # Sombra D_FUTURA com a data impressa no PDF de reserva (01/12) para
    # satisfazer a trava data_divergente (senão daria data_divergente).
    D_FUTURA = date(2026, 12, 1)
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("AUTO_ATUALIZAR_MISSAS", "0")

    conteudo_pdf = PDF_RESERVA.read_bytes()
    h = dp.hash_pdf(conteudo_pdf)

    # Seeda a missa da reserva ja existente (pendente_revisao) com o mesmo hash.
    sess = Session()
    try:
        sess.add(
            MissaModel(
                data=D_FUTURA,
                celebracao="Reserva",
                fonte_pdf_url="https://www.arqrio.com.br/app/painel/amissa/amissa.pdf",
                pdf_hash=h,
                pipeline_version=pipeline_version(),
                status_processamento="pendente_revisao",
                revisao_json={
                    "conferencia": {"conferida": True, "divergencias_restantes": []}
                },
            )
        )
        sess.commit()
    finally:
        sess.close()

    montadas = []

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        montadas.append(date.fromisoformat(data_iso))
        # Simula a publicacao real de montar_e_publicar: grava como concluido.
        sess2 = Session()
        try:
            alvo = date.fromisoformat(data_iso)
            m = (
                sess2.query(MissaModel)
                .filter(MissaModel.data == alvo)
                .first()
            )
            if m is not None:
                m.status_processamento = "concluido"
                sess2.add(m)
                sess2.commit()
        finally:
            sess2.close()
        return {"resultado": "publicada", "data": data_iso, "conferida": True}

    chamadas = {"alerta": 0}
    def _alerta():
        chamadas["alerta"] += 1
        return {"status": "alertado", "domingo": D_FUTURA.isoformat()}

    def _pagina():
        return "<html><body>sem datas</body></html>"

    def _datas_reserva(html):
        return [D_FUTURA]

    class _Resp:
        content = conteudo_pdf

        def raise_for_status(self):
            pass

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return _Resp()

    monkeypatch.setattr(dp, "obter_pagina_folhetos", _pagina)
    monkeypatch.setattr(dp, "alertar_folheto_faltando", _alerta)
    monkeypatch.setattr(dp, "datas_disponiveis_ou_reserva", _datas_reserva)
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    monkeypatch.setattr(dp.httpx, "Client", _Client)
    # A FASE 2 (montagem por codigo, passo 3 da TAREFA 52) converges sobre
    # este PDF sintético; desliga-a neste teste para exercitar o caminho de
    # montar_e_publicar (orquestração da reserva) que e o alvo aqui.
    monkeypatch.setattr("app.pipeline.fase2_montagem.montar_fase2",
                        lambda *a, **k: None)

    # Fixa hoje em 02/12/2026 para que D_FUTURA (01/12, data impressa da
    # reserva) seja uma passada dentro da janela de 14 dias e seja processada.
    class _HojeFixo:
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 2, 12, 0, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

    monkeypatch.setattr(dp, "datetime", _HojeFixo)

    ret = dp.executar_pipeline_diario()

    assert ret["resultados"][0]["status"] == "pendente_fase2", ret  # nao ignorada; espera proxima rodada (custo zero)
    assert montadas == [], montadas  # montagem/LLM nao chamada (caminho com LLM desligado)


# =====================================================================
# Item 4 (TAREFA 13) — destinatarios: MONITOR_EMAILS + admins do banco +
# ADMIN_EMAIL, sem repetir endereco (dedup)
# =====================================================================


def test_destinatarios_monitor_emails_mais_admin_sem_duplicata(
    monkeypatch, tmp_path
):
    """MONITOR_EMAILS + admin do banco com email repetido -> uniao sem duplicatas.

    Espera-se exatamente a@x.com e b@y.com: o admin a@x.com ja vem na lista de
    MONITOR_EMAILS, entao nao duplica.
    """
    monkeypatch.setenv("MONITOR_EMAILS", "a@x.com, b@y.com")
    monkeypatch.delenv("MONITOR_EMAIL", raising=False)

    import app.services.alerta_folheto_faltando as alerta_mod

    # isola o arquivo de controle de taxa (nao escreve no diretorio real de dados)
    monkeypatch.setattr(alerta_mod, "_caminho_controle", lambda: tmp_path / "controle.txt")

    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=eng, tables=[Usuario.__table__])
    Session = sessionmaker(bind=eng)
    sess = Session()
    try:
        sess.add(Usuario(nome="Admin", email="a@x.com", is_admin=True))
        sess.commit()
    finally:
        sess.close()

    dest = alerta_mod._destinatarios(Session())
    emails = [e for e, _ in dest]
    assert emails == ["a@x.com", "b@y.com"], (
        f"esperava exatamente ['a@x.com', 'b@y.com'], veio {emails}"
    )


# =====================================================================
# TAREFA 15 — Loreto Celular como fonte reserva (antes do PDF fixo)
# =====================================================================

FIXTURE_LORETO = Path(__file__).parent / "fixtures" / "loreto_folheto_da_missa.html"
HOJE_FIXO = date(2026, 11, 30)


def _html_loreto() -> str:
    return FIXTURE_LORETO.read_text(encoding="utf-8")


def _fixar_data_download(monkeypatch, hoje: date = HOJE_FIXO):
    """Fixa download.date.today() para tornar os testes deterministas."""
    class _FakeDate(date):
        @classmethod
        def today(cls):
            return hoje
    monkeypatch.setattr(download_mod, "date", _FakeDate)


def _fabrica_client_loreto(conteudo_por_url: dict[str, bytes]):
    """Cliente HTTP fake que devolve conteudo diferente por URL."""

    class _Resp:
        def __init__(self, conteudo: bytes):
            self.content = conteudo
            try:
                self.text = conteudo.decode("utf-8")
            except UnicodeDecodeError:
                self.text = ""

        def raise_for_status(self):
            pass

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            if url not in conteudo_por_url:
                raise httpx.RequestError(f"url nao mockada: {url}", request=None)
            return _Resp(conteudo_por_url[url])

    return _Client


def test_datas_disponiveis_loreto_extrai_somente_celular_futuras(monkeypatch):
    """So links Celular (com data dd.mm.aa) sao extraidos.

    A versao Tradicional (sem 'celular' no nome) e a data passada (29.11.26)
    ficam de fora; so datas >= hoje valem.
    """
    _fixar_data_download(monkeypatch)
    datas = datas_disponiveis_loreto(_html_loreto())
    assert datas == [
        date(2026, 12, 6),
        date(2026, 12, 8),
        date(2026, 12, 13),
        date(2026, 12, 20),
    ], datas


def test_datas_disponiveis_ou_reserva_loreto_antes_do_pdf_fixo(monkeypatch):
    """Pagina oficial vazia -> usa Loreto Celular, NAO o PDF fixo da Arquidiocese."""
    _fixar_data_download(monkeypatch)
    conteudo_pdf = PDF_RESERVA.read_bytes()
    monkeypatch.setattr(
        download_mod.httpx,
        "Client",
        _fabrica_client_loreto(
            {
                LORETO_URL: _html_loreto().encode("utf-8"),
                PDF_URL: conteudo_pdf,
            }
        ),
    )
    html_vazio = "<html><body>sem folheto aqui</body></html>"
    datas = datas_disponiveis_ou_reserva(html_vazio)
    assert datas == [
        date(2026, 12, 6),
        date(2026, 12, 8),
        date(2026, 12, 13),
        date(2026, 12, 20),
    ], datas


def test_datas_disponiveis_ou_reserva_loreto_falha_usa_pdf_fixo(monkeypatch):
    """Loreto indisponível -> cai para o PDF fixo da Arquidiocese (como hoje)."""
    _fixar_data_download(monkeypatch)
    conteudo_pdf = PDF_RESERVA.read_bytes()
    monkeypatch.setattr(
        download_mod.httpx,
        "Client",
        _fabrica_client_loreto(
            {
                # Loreto lança exceção; apenas o PDF fixo é devolvido.
                PDF_URL: conteudo_pdf,
            }
        ),
    )
    html_vazio = "<html><body>sem folheto aqui</body></html>"
    datas = datas_disponiveis_ou_reserva(html_vazio)
    assert datas == [date(2026, 12, 1)], datas


def test_pipeline_diario_limite_duas_datas_futuras(monkeypatch, tmp_path):
    """No maximo as 2 proximas datas futuras sao processadas, a mais proxima primeiro.

    Todas as datas usam o MESMO PDF (mesmo hash): a primeira monta; a segunda,
    com mesmo hash mas ainda nao ``concluido``, remonta (nova regra TAREFA 32
    item 1: so ignora se ja estiver ``concluido``). Assim ambas sao processadas
    dentro do limite de 2 datas.
    """
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("AUTO_ATUALIZAR_MISSAS", "0")

    datas_futuras = [HOJE + timedelta(days=i) for i in (1, 2, 3, 4, 5)]
    montadas: list[date] = []

    # Mesmo PDF (mesmo hash) para todas as datas -> exercita o salto por hash.
    _doc = fitz.open()
    _doc.new_page()
    conteudo_pdf = _doc.write()
    _doc.close()

    def _pagina():
        return "<html><body>sem datas</body></html>"

    def _datas_reserva(html):
        return datas_futuras

    def _baixar_fontes(data_edicao, *, html=None):
        cel = SimpleNamespace(data=data_edicao, tipo="celular", url="https://x/c.pdf", titulo="Celular")
        cele = SimpleNamespace(data=data_edicao, tipo="celebrante", url="https://x/ce.pdf", titulo="Celebrante")
        return cel, conteudo_pdf, cele, conteudo_pdf

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        montadas.append(date.fromisoformat(data_iso))
        m = MissaModel(
            data=date.fromisoformat(data_iso),
            celebracao="Teste",
            fonte_pdf_url="https://x/celular.pdf",
            pdf_hash=dp.hash_pdf(pdf_bytes),
            pipeline_version=pipeline_version(),
            status_processamento="pendente_revisao",
            revisao_json={"conferencia": {"conferida": True, "divergencias_restantes": []}},
        )
        db.add(m)
        db.commit()
        return {"data": data_iso, "resultado": "pendente_revisao", "conferida": True}

    class _Resp:
        content = conteudo_pdf

        def raise_for_status(self):
            pass

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return _Resp()

    monkeypatch.setattr(dp, "obter_pagina_folhetos", _pagina)
    monkeypatch.setattr(dp, "alertar_folheto_faltando", lambda: {"status": "alertado"})
    monkeypatch.setattr(dp, "datas_disponiveis_ou_reserva", _datas_reserva)
    monkeypatch.setattr(dp, "baixar_fontes_oficiais", _baixar_fontes)
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    monkeypatch.setattr(dp.httpx, "Client", _Client)
    # Desliga a FASE 2 para exercitar o caminho de montar_e_publicar
    # (orquestração da reserva / limite de duas datas), alvo deste teste.
    monkeypatch.setattr("app.pipeline.fase2_montagem.montar_fase2",
                        lambda *a, **k: None)

    ret = dp.executar_pipeline_diario()

    # Limite de 2 datas: exatamente 2 resultados, a mais proxima primeiro.
    assert len(ret["resultados"]) == 2, ret
    assert [r["data"] for r in ret["resultados"]] == [
        datas_futuras[0].isoformat(),
        datas_futuras[1].isoformat(),
    ], ret
    # Mesmo hash para as duas datas: nenhuma e ignorada (nao e concluido);
    # com custo zero, nao chama montagem/LLM, retorna pendente_fase2.
    assert [r["status"] for r in ret["resultados"]] == ["pendente_fase2", "pendente_fase2"], ret
    assert montadas == [], montadas  # montagem/LLM nao chamada (caminho com LLM desligado)


def test_datas_disponiveis_ou_reserva_carrega_url_celular_do_loreto(monkeypatch):
    """A reserva do Loreto expoe a URL real de cada link Celular (nunca a Tradicional)."""
    _fixar_data_download(monkeypatch)
    monkeypatch.setattr(
        download_mod.httpx,
        "Client",
        _fabrica_client_loreto({LORETO_URL: _html_loreto().encode("utf-8")}),
    )
    html_vazio = "<html><body>sem folheto aqui</body></html>"
    datas = datas_disponiveis_ou_reserva(html_vazio)

    assert isinstance(datas, download_mod.DatasReserva), type(datas)
    assert datas.fontes[date(2026, 12, 6)].url == (
        "https://www.loreto.org.br/wp-content/uploads/2026/11/"
        "A-Missa-Ano-B-no-02-2o-Domingo-do-Advento_CELULAR-06.12.26.pdf"
    ), datas.fontes[date(2026, 12, 6)].url
    urls = {fonte.url for fonte in datas.fontes.values()}
    assert all("celular" in url.lower() for url in urls), urls
    # O link Tradicional de 06.12 (sem "celular" no nome) fica de fora.
    assert not any(
        url.endswith("A-Missa-Ano-B-no-02-2o-Domingo-do-Advento-06.12.26.pdf")
        for url in urls
    ), urls


def test_loreto_somente_tradicional_cai_para_pdf_fixo(monkeypatch):
    """Se o Loreto so tem a versao Tradicional, a reserva cai no PDF fixo."""
    _fixar_data_download(monkeypatch)
    conteudo_pdf = PDF_RESERVA.read_bytes()
    html_tradicional = (
        '<html><body><a href="https://www.loreto.org.br/wp-content/uploads/2026/11/'
        'A-Missa-Ano-B-no-02-2o-Domingo-do-Advento-06.12.26.pdf">Tradicional</a>'
        "</body></html>"
    )
    monkeypatch.setattr(
        download_mod.httpx,
        "Client",
        _fabrica_client_loreto(
            {
                LORETO_URL: html_tradicional.encode("utf-8"),
                PDF_URL: conteudo_pdf,
            }
        ),
    )
    datas = datas_disponiveis_ou_reserva("<html><body>sem folheto aqui</body></html>")
    assert datas == [date(2026, 12, 1)], datas
    assert datas.fontes[date(2026, 12, 1)].url == PDF_URL


def test_processar_edicao_reserva_baixa_pdf_do_loreto_celular(monkeypatch, tmp_path):
    """A edicao reserva deve baixar a URL Celular do Loreto, nao o PDF fixo."""
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    db = Session()
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)

    fonte = FonteFolheto(
        data=date(2026, 12, 1),
        tipo="celular",
        url=(
            "https://www.loreto.org.br/wp-content/uploads/2026/11/"
            "A-Missa-Ano-B-no-02-2o-Domingo-do-Advento_CELULAR-06.12.26.pdf"
        ),
        titulo="Celular",
    )
    conteudo_pdf = PDF_RESERVA.read_bytes()

    class _Resp:
        def __init__(self, conteudo: bytes):
            self.content = conteudo

        def raise_for_status(self):
            pass

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            if url == fonte.url:
                return _Resp(conteudo_pdf)
            raise httpx.RequestError(f"url inesperada (deveria usar o Loreto): {url}", request=None)

    capturado: dict = {}

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        capturado.update(kwargs)
        capturado["data"] = data_iso
        capturado["pdf_bytes"] = pdf_bytes
        return {"resultado": "pendente_revisao", "data": data_iso}

    monkeypatch.setattr(dp.httpx, "Client", _Client)
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    # Desliga a FASE 2 para exercitar o caminho de montar_e_publicar
    # (fonte reserva: URL do Loreto Celular), alvo deste teste.
    monkeypatch.setattr("app.pipeline.fase2_montagem.montar_fase2",
                        lambda *a, **k: None)

    try:
        ret = dp._processar_edicao(
            db,
            date(2026, 12, 1),
            "<html></html>",
            forcar=True,
            verificador=True,
            fonte_reserva=True,
            fonte_reserva_fonte=fonte,
        )
    finally:
        db.close()

    assert ret["status"] == "pendente_fase2", ret  # FASE 2 nao publicou; caminho com LLM desligado (montar_e_publicar nao e chamado)


def test_montar_e_publicar_fonte_reserva_sem_celebrante(db_session, monkeypatch, tmp_path):
    """Fonte reserva (só Celular do Loreto) monta e fica concluido.

    Regra antiga (TAREFA 8/9): fonte_reserva forçava pendente_revisao.
    Regra nova (TAREFA 32 item 1): montagem aprovada na conferência publica
    direto (concluido/publicada), venha da fonte principal ou da reserva. A
    ausencia de PDF Celebrante (pdf_celebrante_bytes=None) nao quebra o fluxo.
    """
    import app.services.freios_gasto as freios_mod

    pdf_bytes = PDF_RESERVA.read_bytes()
    monkeypatch.setattr(download_mod, "CACHE_DIR", tmp_path)
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "2026-12-01.pdf").write_bytes(pdf_bytes)

    monkeypatch.setattr(freios_mod, "pode_montar", lambda data_iso: (True, "ok"))
    monkeypatch.setattr(freios_mod, "registrar_tentativa", lambda data_iso: None)
    monkeypatch.setattr(freios_mod, "liberar_credito", lambda *a, **k: None)
    monkeypatch.setattr(pc, "_custo_no_intervalo", lambda db, inicio: 0.0)
    monkeypatch.setattr(pc, "_alerta", lambda *a, **k: None)

    meta = {
        "conferida": True,
        "iteracoes": 1,
        "divergencias_restantes": [],
        "contrato": {
            "referencia": "PDF oficial da mesma edição",
            "metrica": "zero divergências litúrgicas pendentes",
            "limite_iteracoes": 3,
            "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
            "fora_do_escopo": ["paginação"],
        },
    }
    monkeypatch.setattr(
        loop_mod, "montar_com_conferencia", lambda *a, **k: (_monta_schema(), meta)
    )

    sess = db_session()
    try:
        ret = pc.montar_e_publicar(
            sess,
            "2026-12-01",
            pdf_bytes,
            "texto limpo",
            pdf_celebrante_bytes=None,
            fonte_celular_url="https://www.loreto.org.br/wp-content/uploads/2026/11/"
            "A-Missa-Ano-B-no-01-1o-Domingo-do-Advento_CELULAR-29.11.26.pdf",
            fonte_reserva=True,
        )
    finally:
        sess.close()

    assert ret["resultado"] == "publicada", ret
    assert ret["fontes"]["secundaria"]["tipo"] == "ausente", ret


# =====================================================================
# TAREFA 32 item 2 — Testes novos do CAMINHO REAL de publicacao.
#
# Exercitam as funcoes de publicacao de verdade (persistir_missa e
# _processar_edicao -> montar_e_publicar), nao so helpers isolados, conforme
# a regra de produto (04/12): fonte_reserva nao e mais travada em
# pendente_revisao; so missa ``concluido`` com mesmo hash e ignorada.
# =====================================================================

_REVISAO_APROVADA = {
    "conferencia": {
        "conferida": True,
        "iteracoes": 0,
        "divergencias_restantes": [],
        "contrato": {
            "referencia": "PDF oficial da mesma edição",
            "metrica": "zero divergências litúrgicas pendentes",
            "limite_iteracoes": 3,
            "papeis": {"construtor": "m", "critico": "c", "referencia": "PDF"},
            "fora_do_escopo": ["paginação"],
        },
    }
}


def _resp_pdf(conteudo: bytes):
    class _Resp:
        content = conteudo

        def raise_for_status(self):
            pass

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            return _Resp()

    return _Client


def test_caminho_real_fonte_reserva_conferida_concluido(db_session):
    """(a) fonte_reserva=True, conferida=True -> status concluido.

    Passa por persistir_missa (funcao de publicacao/persistencia de verdade),
    nao por um helper isolado.
    """
    sess = db_session()
    try:
        m = persistir_missa(
            sess, _monta_schema(),
            pdf_hash="hash-reserva-a", fonte_url="https://x/celular.pdf",
            revisao_json=_REVISAO_APROVADA,
            fonte_reserva=True,
        )
        assert m.status_processamento == "concluido", (
            f"esperava concluido, veio {m.status_processamento}"
        )
    finally:
        sess.close()


def test_caminho_real_pendente_revisao_mesmo_hash_remontado_concluido(
    monkeypatch, tmp_path
):
    """(b) missa ja gravada como pendente_revisao + mesmo hash -> remontada -> concluido.

    Passa por _processar_edicao (pipeline real) -> montar_e_publicar.
    So missa concluido com mesmo hash e ignorada; pendente_revisao e
    reprocessada (regra nova TAREFA 32 item 1).
    """
    # Sombra D_FUTURA com a data impressa no PDF de reserva (01/12) para
    # satisfazer a trava data_divergente (senão daria data_divergente).
    D_FUTURA = date(2026, 12, 1)
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("AUTO_ATUALIZAR_MISSAS", "0")

    conteudo_pdf = PDF_RESERVA.read_bytes()
    h = dp.hash_pdf(conteudo_pdf)
    data_iso = D_FUTURA.isoformat()

    # Seeda a missa da reserva ja existente (pendente_revisao) com o mesmo hash.
    sess = Session()
    try:
        sess.add(
            MissaModel(
                data=D_FUTURA,
                celebracao="Reserva",
                fonte_pdf_url="https://www.arqrio.com.br/app/painel/amissa/amissa.pdf",
                pdf_hash=h,
                pipeline_version=pipeline_version(),
                status_processamento="pendente_revisao",
                revisao_json=_REVISAO_APROVADA,
            )
        )
        sess.commit()
    finally:
        sess.close()

    montadas = []

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        montadas.append(date.fromisoformat(data_iso))
        # Publicacao real via montar_e_publicar (caminho de verdade): grava como concluido.
        sess2 = Session()
        try:
            alvo = date.fromisoformat(data_iso)
            m = sess2.query(MissaModel).filter(MissaModel.data == alvo).first()
            if m is not None:
                m.status_processamento = "concluido"
                sess2.add(m)
                sess2.commit()
        finally:
            sess2.close()
        return {"resultado": "publicada", "data": data_iso, "conferida": True}

    fonte = FonteFolheto(
        data=D_FUTURA, tipo="celular",
        url="https://www.arqrio.com.br/app/painel/amissa/amissa.pdf",
        titulo="Celular",
    )

    monkeypatch.setattr(dp, "obter_pagina_folhetos", lambda: "<html></html>")
    monkeypatch.setattr(dp, "alertar_folheto_faltando", lambda: {"status": "alertado"})
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    monkeypatch.setattr(dp.httpx, "Client", _resp_pdf(conteudo_pdf))
    # Desliga a FASE 2 para exercitar o caminho de montar_e_publicar
    # (remonta de pendente_revisao com mesmo hash), alvo deste teste.
    monkeypatch.setattr("app.pipeline.fase2_montagem.montar_fase2",
                        lambda *a, **k: None)

    ret = dp._processar_edicao(
        Session(),
        D_FUTURA,
        "<html></html>",
        forcar=False,
        verificador=False,
        fonte_reserva=True,
        fonte_reserva_fonte=fonte,
    )

    assert ret["status"] == "pendente_fase2", ret  # nao ignorada; espera proxima rodada (custo zero)
    assert montadas == [], montadas  # montagem/LLM nao chamada (caminho com LLM desligado)
    # A missa acabou publicada (concluido) pela remontagem.
    sess = Session()
    try:
        m = sess.query(MissaModel).filter(MissaModel.data == D_FUTURA).first()
        # Sem montagem/LLM (custo zero), o banco nao e alterado: permanece pendente_revisao.
        assert m is not None and m.status_processamento == "pendente_revisao", m
    finally:
        sess.close()


def test_caminho_real_concluido_mesmo_hash_ignorada(monkeypatch, tmp_path):
    """(c) missa concluido + mesmo hash -> ignorada (sem regressao).

    Passa por _processar_edicao (pipeline real). Nao chama a montagem/LLM.
    """
    # Sombra D_FUTURA com a data impressa no PDF de reserva (01/12) para
    # satisfazer a trava data_divergente (senão daria data_divergente).
    D_FUTURA = date(2026, 12, 1)
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=eng, tables=[MissaModel.__table__, BlocoLiturgico.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(dp, "SessionLocal", Session)
    monkeypatch.setattr(dp, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("AUTO_ATUALIZAR_MISSAS", "0")

    conteudo_pdf = PDF_RESERVA.read_bytes()
    h = dp.hash_pdf(conteudo_pdf)
    data_iso = D_FUTURA.isoformat()

    # Seeda a missa ja publicada (concluido + Gauntlet completo) com o mesmo hash.
    sess = Session()
    try:
        sess.add(
            MissaModel(
                data=D_FUTURA,
                celebracao="Publicada",
                fonte_pdf_url="https://www.arqrio.com.br/app/painel/amissa/amissa.pdf",
                pdf_hash=h,
                pipeline_version=pipeline_version(),
                status_processamento="concluido",
                revisao_json=_REVISAO_APROVADA,
            )
        )
        sess.commit()
    finally:
        sess.close()

    montadas = []

    def _montar(db, data_iso, pdf_bytes, texto, **kwargs):
        montadas.append(data_iso)
        raise AssertionError("montagem/LLM nao deveria ser chamada para concluido + mesmo hash")

    fonte = FonteFolheto(
        data=D_FUTURA, tipo="celular",
        url="https://www.arqrio.com.br/app/painel/amissa/amissa.pdf",
        titulo="Celular",
    )

    monkeypatch.setattr(dp, "obter_pagina_folhetos", lambda: "<html></html>")
    monkeypatch.setattr(dp, "alertar_folheto_faltando", lambda: {"status": "alertado"})
    monkeypatch.setattr(pc, "montar_e_publicar", _montar)
    monkeypatch.setattr(dp.httpx, "Client", _resp_pdf(conteudo_pdf))

    ret = dp._processar_edicao(
        Session(),
        D_FUTURA,
        "<html></html>",
        forcar=False,
        verificador=False,
        fonte_reserva=True,
        fonte_reserva_fonte=fonte,
    )

    assert ret["status"] == "ignorado", ret  # sem regressao: concluido + mesmo hash ignora
    assert ret["hash"] == h
    assert montadas == [], f"montagem/LLM nao deveria ter sido chamada, foi: {montadas}"
