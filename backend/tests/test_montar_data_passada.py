"""montar_data.py (deploy/montar-agora.sh) com data PASSADA.

Erro real de 28/12/2026: 09/08, 29/08 e 13/12 "remontadas" com STATUS concluido
e 0 divergências, mas nada mudou no site: sem --pdf, o script baixava o folheto
da SEMANA (27/12), a regra "a data impressa manda" recusava gravar e o STATUS
vinha da versão antiga do banco.

PONTUAL/ESTRUTURAL: data passada usa o PDF arquivado DAQUELA data, e o script
diz "REMONTAGEM: NAO GRAVADA" (código 1) quando a montagem nova não entrou."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


class _Sessao:
    def query(self, *_a):
        return self
    def filter(self, *_a):
        return self
    def first(self):
        return None
    def expire_all(self):
        pass
    def close(self):
        pass


@pytest.fixture()
def md(monkeypatch, tmp_path):
    import montar_data as md
    monkeypatch.setattr(md, "LOCK_FILE", tmp_path / "lock")
    monkeypatch.setattr(md, "HOJE", date(2026, 12, 28))
    monkeypatch.setattr(md, "ARQUIVO_PDFS", tmp_path / "archive")
    monkeypatch.setattr(md, "FOLHETOS_MANUAIS", tmp_path / "manuais")
    monkeypatch.setattr(md.database_mod, "SessionLocal", lambda: _Sessao())
    monkeypatch.setattr(md.download_mod, "obter_pagina_folhetos", lambda: "<html></html>")
    (tmp_path / "archive").mkdir()
    return md


def test_data_passada_usa_o_pdf_arquivado_desta_data(md, monkeypatch, capsys, tmp_path):
    (tmp_path / "archive" / "2026-08-09.pdf").write_bytes(b"%PDF-09-08")
    recebido = {}

    def processar(db, data_alvo, html, **kw):
        recebido["pdf"] = kw.get("conteudo_pdf")
        return {"status": "publicada_fase2", "data": data_alvo.isoformat(), "divergencias": 0}
    monkeypatch.setattr(md, "_processar_edicao", processar)

    codigo = md.main(["montar_data.py", "2026-08-09"])
    saida = capsys.readouterr().out
    assert recebido["pdf"] == b"%PDF-09-08"
    assert "REMONTAGEM: GRAVADA" in saida
    assert "PENDENCIAS: 0" in saida
    assert codigo == 0


def test_quando_nao_grava_diz_e_sai_com_erro(md, monkeypatch, capsys, tmp_path):
    (tmp_path / "archive" / "2026-08-29.pdf").write_bytes(b"%PDF-29-08")
    monkeypatch.setattr(md, "_processar_edicao",
                        lambda db, d, html, **kw: {"status": "data_divergente", "motivo": "folheto de 2026-12-27"})
    codigo = md.main(["montar_data.py", "2026-08-29"])
    saida = capsys.readouterr().out
    assert "REMONTAGEM: NAO GRAVADA (data_divergente" in saida
    assert codigo == 1


def test_pendente_fase2_nao_conta_como_gravada(md, monkeypatch, capsys, tmp_path):
    # pendente_fase2 = a FASE 2 não publicou e nada foi gravado.
    (tmp_path / "archive" / "2026-12-13.pdf").write_bytes(b"%PDF-13-12")
    monkeypatch.setattr(md, "_processar_edicao",
                        lambda db, d, html, **kw: {"status": "pendente_fase2"})
    codigo = md.main(["montar_data.py", "2026-12-13"])
    assert "REMONTAGEM: NAO GRAVADA (pendente_fase2" in capsys.readouterr().out
    assert codigo == 1


def test_folheto_manual_tem_prioridade(md, monkeypatch, capsys, tmp_path):
    (tmp_path / "manuais").mkdir()
    (tmp_path / "manuais" / "09-08-2026-folheto.pdf").write_bytes(b"%PDF-manual")
    (tmp_path / "archive" / "2026-08-09.pdf").write_bytes(b"%PDF-arquivo")
    recebido = {}

    def processar(db, d, html, **kw):
        recebido["pdf"] = kw.get("conteudo_pdf")
        return {"status": "publicada_fase2"}
    monkeypatch.setattr(md, "_processar_edicao", processar)
    assert md.main(["montar_data.py", "2026-08-09"]) == 0
    assert recebido["pdf"] == b"%PDF-manual"


def test_data_passada_sem_pdf_nao_baixa_folheto_da_semana(md, monkeypatch, capsys):
    chamou = []
    monkeypatch.setattr(md.download_mod, "obter_pagina_folhetos", lambda: chamou.append(1) or "")
    monkeypatch.setattr(md, "_processar_edicao", lambda *a, **k: chamou.append(2) or {"status": "publicada_fase2"})
    codigo = md.main(["montar_data.py", "2026-08-29"])
    assert "REMONTAGEM: NAO GRAVADA (sem PDF arquivado" in capsys.readouterr().out
    assert codigo == 1 and chamou == []


def test_excecao_tambem_diz_nao_gravada(md, monkeypatch, capsys, tmp_path):
    (tmp_path / "archive" / "2026-08-29.pdf").write_bytes(b"%PDF")

    def explode(*a, **k):
        raise ValueError("pdf invalido")
    monkeypatch.setattr(md, "_processar_edicao", explode)
    codigo = md.main(["montar_data.py", "2026-08-29"])
    assert "REMONTAGEM: NAO GRAVADA (excecao: ValueError" in capsys.readouterr().out
    assert codigo == 1
