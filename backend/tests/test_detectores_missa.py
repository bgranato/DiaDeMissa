"""Catálogo de defeitos (22/12/2026): cada classe é um detector, e TODOS os
folhetos do arquivo têm de dar zero em todos os detectores."""
from pathlib import Path

import pytest

from app.pipeline.detectores import detectar
from app.pipeline.fase2_montagem import montar_fase2

PASTA = Path(__file__).parent / "fixtures" / "folhetos-arquivo"
PDFS = sorted(PASTA.glob("20*.pdf"))


@pytest.mark.parametrize("pdf", PDFS, ids=lambda p: p.stem[:10])
def test_missa_sem_nenhum_defeito_do_catalogo(pdf):
    r = montar_fase2(pdf.read_bytes(), pdf.stem[:10])
    achados = detectar(r["missa_pydantic"])
    assert achados == [], achados[:5]
    # e nenhuma pendência da conferência (auditor, léxico, etapas do PDF):
    # é o que a remontagem na VPS conta como "com falha ou pendência"
    pend = r["revisao_json"]["conferencia"]["pendencias_publicadas"]
    assert pend == [], pend[:5]


def test_detectores_pegam_os_defeitos_do_catalogo():
    ruim = {"descricao": "brasil é transferida", "titulo_celebracao": "X –", "blocos": [
        {"tipo": "canto", "titulo": "Canto Final", "refrao": ["[L. e M.: José Alves]"],
         "estrofes": [["Sábado, 8 de agosto – 08h às 16h30 //:Tantas graças"]]},
        {"tipo": "leitura", "titulo": "Evangelho", "referencia": "",
         "introducao": "P. Proclamação do Evangelho segundo",
         "versiculos": [{"numero": 1, "texto": "Mateus. T. Glória"}, {"numero": 2, "texto": "“25Vós"}]},
        {"tipo": "aclamacao", "titulo": "Aclamação ao Evangelho", "versiculo": "1. Tu és Pedro\nIgreja"},
        {"tipo": "oracao", "titulo": "Oração Eucarística para Diversas", "texto": "Jesus, caminho"},
        {"tipo": "dialogo", "titulo": "Bênção Final", "turnos": [{"falante": "T", "texto": "Amém. D. Abençoe-vos"}]},
    ]}
    classes = {a["classe"] for a in detectar(ruim)}
    for c in ("resumo_comeca_no_meio", "titulo_celebracao_cortado", "credito_dentro_do_canto",
              "aviso_dentro_do_canto", "sinal_de_repeticao_bruto", "leitura_sem_referencia",
              "introducao_do_evangelho_cortada", "lixo_no_versiculo_1", "numero_de_versiculo_grudado",
              "aclamacao_com_numero_ou_quebra", "pedaco_de_parte_virou_bloco", "sigla_no_meio_da_fala"):
        assert c in classes, c


def test_montagem_registra_defeitos_na_conferencia():
    pdf = PDFS[-1]
    r = montar_fase2(pdf.read_bytes(), pdf.stem[:10])
    assert r["revisao_json"]["conferencia"]["defeitos"] == []


def test_conferencia_diaria_das_publicadas_acha_e_alerta(tmp_path, monkeypatch):
    from datetime import date
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.core.database import Base
    import app.models  # noqa: F401
    from app.models.missa import BlocoLiturgico, Missa
    from app.services import daily_pipeline as dp

    eng = create_engine(f"sqlite:///{tmp_path/'t.db'}")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    m = Missa(data=date(2026, 12, 24), celebracao="Natal", descricao="Nesta noite.",
              fonte_pdf_url="x", pdf_hash="x",
              status_processamento="concluido")
    db.add(m); db.commit()
    db.add(BlocoLiturgico(missa_id=m.id, ordem=1, tipo="canto", titulo="Canto Final",
                          conteudo_estruturado={"tipo": "canto", "titulo": "Canto Final",
                                                "estrofes": [["Senhor //:Tantas graças"]]}))
    db.commit()
    enviados = []
    monkeypatch.setattr(dp, "_alertar_pendencias", lambda db, iso, p: enviados.append((iso, p)))
    r = dp.conferir_missas_publicadas(db, date(2026, 12, 22))
    assert r == {"2026-12-24": ["sinal_de_repeticao_bruto"]}
    assert enviados and enviados[0][0] == "2026-12-24"


def test_montagem_nao_grava_na_pasta_do_codigo(monkeypatch):
    """Em produção o código é somente leitura. A montagem só pode gravar o PDF
    temporário na pasta temporária do sistema (27/12/2026 ficou fora do ar
    porque ela gravava em /var/www/diademissa/tmp-fase2-montagem)."""
    import tempfile
    from pathlib import Path
    import app.pipeline.fase2_montagem as f2

    usados = []
    original = tempfile.mkstemp

    def espiao(*a, **kw):
        usados.append(kw.get("dir"))
        return original(*a, **kw)

    monkeypatch.setattr(f2.tempfile, "mkstemp", espiao)
    pdf = sorted(Path(__file__).parent.glob("fixtures/folhetos-arquivo/20*.pdf"))[0]
    f2.montar_fase2(pdf.read_bytes(), pdf.name[:10])
    assert usados and all(d is None for d in usados), usados
    assert not (Path(f2.__file__).resolve().parents[3] / "tmp-fase2-montagem").exists()
