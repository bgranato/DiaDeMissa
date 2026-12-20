"""Tira da pasta de fixtures os PDFs cuja data IMPRESSA não bate com a data do
nome do arquivo (regra 11 do produto, 18/12).

Por que existe: o portão baixa o arquivo da VPS antes de testar. Enquanto um
folheto em data errada ainda estiver lá (ex.: 2026-09-07.pdf com o folheto de
06/09), ele voltava para os testes e travava o portão. Aqui ele é retirado com
aviso, e o teste roda só com folhetos verdadeiros.

Uso: python backend/scripts/conferir_datas_fixtures.py [PASTA]
"""
from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402

from app.pipeline.contrato_missa import conferir_data_do_folheto  # noqa: E402

PASTA = Path(sys.argv[1]) if len(sys.argv) > 1 else (
    Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "folhetos-arquivo")
RE_DATA = re.compile(r"(\d{4})-(\d{2})-(\d{2})|(\d{2})-(\d{2})-(\d{4})")


def _data(nome: str):
    m = RE_DATA.search(nome)
    if not m:
        return None
    if m.group(1):
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return date(int(m.group(6)), int(m.group(5)), int(m.group(4)))


retirados = 0
for pdf in sorted(PASTA.glob("*.pdf")):
    d = _data(pdf.name)
    if d is None:
        continue
    try:
        doc = fitz.open(pdf)
        texto = " ".join(doc[i].get_text() for i in range(min(2, doc.page_count)))
        doc.close()
    except Exception as e:  # PDF ilegível fica para o teste acusar
        print(f"AVISO: não li {pdf.name}: {e}")
        continue
    motivo = conferir_data_do_folheto(texto, d)
    if motivo:
        pdf.unlink()
        retirados += 1
        print(f"RETIRADO {pdf.name}: {motivo}")
print(f"Conferência de datas: {retirados} folheto(s) em data errada retirado(s) de {PASTA}")
