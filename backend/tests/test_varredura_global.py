"""Varredura global de defeitos (28/12/2026, pedido do Bruno: "corrija tudo").

Defeitos achados nas 39 missas no ar: postura e referência repetidas no
subtítulo (09/08, 10/12, 18/10, 25/12, 27/12), subtítulo com a referência mal
impressa (02/11), "Ressuscitado. ." no resumo (04/10), postura dentro da
referência (02/11) e "l0" no lugar de "10" (09/08).

PONTUAL: as datas reais abaixo, montadas do PDF real, saem limpas.
ESTRUTURAL: cada defeito virou detector (roda em toda montagem e conta como
pendência), a limpeza vale para todos os blocos, e o cron varre TODAS as
missas no ar (não só hoje..+14) e avisa o admin uma vez por dia."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.pipeline.detectores import detectar
from app.pipeline.fase2_montagem import montar_fase2

PASTA = Path(__file__).parent / "fixtures" / "folhetos-arquivo"


def test_detectores_novos_pegam_cada_defeito():
    ruim = {"descricao": "Cristo Ressuscitado. .", "titulo_celebracao": "19o Domingo do Tempo Comum",
            "blocos": [
                {"tipo": "leitura", "titulo": "Primeira Leitura", "numero_folheto": 6,
                 "subtitulo": "(1Rs 19,9a.11-13a) (Sentados)", "referencia": "1Rs 19,9a.11-13a",
                 "introducao": "Leitura do Primeiro Livro dos Reis", "versiculos": [{"numero": 9, "texto": "Naqueles dias"}]},
                {"tipo": "salmo", "titulo": "Salmo Responsorial", "numero_folheto": 7,
                 "subtitulo": "[(114(116A),5.6; SI 115,10", "referencia": "Sl 84(85),9ab-l0.11"},
                {"tipo": "aclamacao", "titulo": "Aclamação ao Evangelho", "numero_folheto": 9,
                 "referencia": "Jo 11,25a.26 (De pé)", "versiculo": "Eu sou a ressurreição"},
                {"tipo": "oracao", "titulo": "Coleta", "numero_folheto": 4, "texto": "Coleta."},
            ]}
    classes = {a["classe"] for a in detectar(ruim)}
    for c in ("pontuacao_ruim", "ordinal_sem_sinal", "postura_no_subtitulo",
              "referencia_repetida_no_subtitulo", "subtitulo_quebrado",
              "letra_no_lugar_de_numero", "postura_na_referencia", "texto_repete_titulo"):
        assert c in classes, c


def test_rubrica_sem_numero_nao_e_defeito():
    # "Momento de silêncio para oração pessoal": o app mostra uma vez só.
    ok = {"blocos": [{"tipo": "oracao", "titulo": "Momento de silêncio para oração pessoal",
                      "numero_folheto": None, "texto": "Momento de silêncio para oração pessoal."}]}
    assert detectar(ok) == []


def test_limpezas():
    from app.pipeline.conferencia_pdf import (
        _limpar_texto, _sem_referencia_nem_postura, limpar_referencia)
    assert limpar_referencia("Jo 11,25a.26 (De pé)") == "Jo 11,25a.26"
    assert limpar_referencia("Sl 84(85),9ab-l0.11-12") == "Sl 84(85),9ab-10.11-12"
    assert limpar_referencia("1Rs 19,9a.11-13a") == "1Rs 19,9a.11-13a"
    assert _sem_referencia_nem_postura("(1Rs 19,9a.11-13a) (Sentados)", "1Rs 19,9a.11-13a") == ""
    assert _sem_referencia_nem_postura("(Lc 2,22-40) mais breve: (Lc 2,22.39-40)",
                                       "Lc 2,22-40") == "Mais breve: (Lc 2,22.39-40)"
    assert _sem_referencia_nem_postura("[(114(116A),5.6; SI 115,10-11.15-16ac (R. 114,9)]",
                                       "Sl 114(116A),5.6; Sl 115,10-11.15-16ac (R. 114,9)") == ""
    assert _limpar_texto("de Cristo Ressuscitado.\n.") == "de Cristo Ressuscitado."
    assert _limpar_texto("Reticências... ficam") == "Reticências... ficam"
    assert _limpar_texto("disse . . . vinde") == "disse . . . vinde"
    assert _limpar_texto("Senhor , ouvi") == "Senhor, ouvi"
    assert _limpar_texto("disse : sim") == "disse: sim"
    assert limpar_referencia("Jo 1O,2 (Ajoelhados)") == "Jo 10,2"


def test_reticencias_espacadas_nao_sao_defeito():
    assert detectar({"descricao": "Ele disse . . . Vinde a mim.", "blocos": []}) == []


@pytest.mark.parametrize("data", ["2026-08-09", "2026-10-04", "2026-10-12",
                                  "2026-10-18", "2026-11-02", "2026-12-27"])
def test_datas_reais_saem_limpas(data):
    m = montar_fase2((PASTA / f"{data}.pdf").read_bytes(), data)["missa_pydantic"].model_dump()
    assert ". ." not in (m["descricao"] or "")
    for b in m["blocos"]:
        sub, ref = b.get("subtitulo") or "", b.get("referencia") or ""
        assert not (ref and ref in sub), (b["titulo"], sub)
        assert "(Sentad" not in sub and "(De pé" not in sub and "(De pé" not in ref, (b["titulo"], sub, ref)
        assert "-l0" not in ref
    assert detectar(m) == []


def test_evangelho_mantem_a_forma_breve_sem_repetir_a_referencia():
    m = montar_fase2((PASTA / "2026-12-27.pdf").read_bytes(), "2026-12-27")["missa_pydantic"].model_dump()
    ev = next(b for b in m["blocos"] if b["titulo"] == "Evangelho")
    assert ev["referencia"] == "Lc 2,22-40"
    assert ev["subtitulo"] == "Mais breve: (Lc 2,22.39-40)"


@pytest.fixture()
def banco():
    import app.models  # noqa: F401
    from app.core.database import Base
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng)


def _missa_com_bloco(Sessao, dia, bloco):
    from app.models.missa import BlocoLiturgico, Missa
    db = Sessao()
    m = Missa(data=dia, celebracao="X", descricao="Resumo.", fonte_pdf_url="x",
              pdf_hash=f"h{dia}", status_processamento="concluido")
    db.add(m); db.flush()
    db.add(BlocoLiturgico(missa_id=m.id, ordem=1, tipo=bloco["tipo"], titulo=bloco["titulo"],
                          conteudo_estruturado=bloco))
    db.commit(); db.close()


def test_varredura_pega_defeito_em_missa_PASSADA_e_avisa_uma_vez_por_dia(banco, monkeypatch, tmp_path):
    from app.services import daily_pipeline as dp
    import app.services.alerta_folheto_faltando as af
    import app.services.email_sender as es
    _missa_com_bloco(banco, date(2026, 8, 9), {
        "tipo": "leitura", "titulo": "Primeira Leitura", "numero_folheto": 6,
        "subtitulo": "(1Rs 19,9a.11-13a) (Sentados)", "referencia": "1Rs 19,9a.11-13a",
        "introducao": "Leitura do Primeiro Livro dos Reis",
        "versiculos": [{"numero": 9, "texto": "Naqueles dias"}]})
    enviados = []
    monkeypatch.setattr(af, "_destinatarios", lambda db: [("admin@x", "Admin")])
    monkeypatch.setattr(af, "_diretorio_dados", lambda: tmp_path)
    monkeypatch.setattr(es, "enviar_email", lambda *a, **k: enviados.append(a))
    db = banco()
    hoje = date(2026, 12, 28)
    r = dp.varrer_todas_publicadas(db, hoje)
    assert "2026-08-09" in r and "postura_no_subtitulo" in r["2026-08-09"]
    dp.varrer_todas_publicadas(db, hoje)  # 2ª vez no mesmo dia: sem e-mail novo
    assert len(enviados) == 1 and enviados[0][0] == "admin@x"


def test_cron_mostra_defeitos_no_ar(banco, monkeypatch, tmp_path, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import garantir_missas as gm
    monkeypatch.setattr(gm.database_mod, "SessionLocal", banco)
    monkeypatch.setattr(gm, "LOCK_FILE", tmp_path / "lock")
    monkeypatch.setattr(gm.dp, "executar_pipeline_diario", lambda: {"status": "sem_novidade"})
    monkeypatch.setattr(gm.dp, "_alertar_missa_fora_do_ar", lambda *a: None)
    monkeypatch.setattr(gm.dp, "varrer_todas_publicadas",
                        lambda db, hoje, alertar=True, extras=None: {"2026-08-09": ["postura_no_subtitulo"]})
    monkeypatch.setattr(gm, "leituras_diferentes_do_pdf", lambda db: {})
    gm.main([])
    saida = capsys.readouterr().out
    assert "DEFEITOS_NO_AR: 1 missa(s)" in saida
    assert "2026-08-09: postura_no_subtitulo" in saida
