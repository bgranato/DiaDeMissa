"""Remove missas gravadas em DATA ERRADA (folheto de outra data).

Por que existe (18/12): 12/06/2026 tinha o folheto de 06/12 e 07 a 12/09
tinham cópias dos folhetos de 06/09 e 13/09. A trava nova em
`_processar_edicao` impede que isso se repita; este script limpa o que já
estava gravado.

Segurança:
- Sem `--executar`, só mostra o que faria.
- Só remove uma data se o PDF arquivado dela estiver impresso para OUTRA data
  (mesma conferência da trava). Data cujo folheto confere NÃO é removida.
- Antes de qualquer remoção, copia o banco SQLite para data/backups/.
- O histórico dos usuários daquela missa é apagado (a missa não existe);
  lembretes e apoios ficam, só perdem o vínculo com ela.
- O PDF arquivado vai para <CACHE_DIR>/quarentena/ (não é apagado).

Uso: python scripts/remover_missa_data_errada.py AAAA-MM-DD [...] [--executar]
"""
from __future__ import annotations

import shutil
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402

from app.core import database as database_mod  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.models import Apoio, BlocoLiturgico, HistoricoUsuario, Lembrete  # noqa: E402
from app.models.missa import Missa  # noqa: E402
from app.pipeline.contrato_missa import conferir_data_do_folheto  # noqa: E402
from app.pipeline.download import CACHE_DIR  # noqa: E402


def _texto(pdf: Path) -> str:
    doc = fitz.open(pdf)
    try:
        return " ".join(doc[i].get_text() for i in range(min(2, doc.page_count)))
    finally:
        doc.close()


def _backup_banco() -> Path | None:
    url = settings.DATABASE_URL
    if not url.startswith("sqlite"):
        return None
    caminho = Path(url.split("///", 1)[1])
    destino_dir = Path(__file__).resolve().parents[1] / "data" / "backups"
    destino_dir.mkdir(parents=True, exist_ok=True)
    destino = destino_dir / f"missas-antes-remocao-{datetime.now():%Y%m%d-%H%M%S}.db"
    shutil.copy2(caminho, destino)
    return destino


def main(argv: list[str]) -> int:
    executar = "--executar" in argv
    datas = [a for a in argv[1:] if a != "--executar"]
    if not datas:
        print(__doc__)
        return 2
    alvo: list[tuple[date, str]] = []
    for texto_data in datas:
        d = date.fromisoformat(texto_data)
        pdf = CACHE_DIR / "archive" / f"{d.isoformat()}.pdf"
        if not pdf.exists():
            print(f"{d}: MANTIDA (sem PDF arquivado para conferir)")
            continue
        motivo = conferir_data_do_folheto(_texto(pdf), d)
        if not motivo:
            print(f"{d}: MANTIDA (o folheto confere com a data)")
            continue
        alvo.append((d, motivo))
        print(f"{d}: REMOVER ({motivo})")
    if not executar or not alvo:
        print("Nada removido." if not executar else "Nenhuma data para remover.")
        return 0

    backup = _backup_banco()
    print(f"Backup do banco: {backup}")
    quarentena = CACHE_DIR / "quarentena"
    quarentena.mkdir(parents=True, exist_ok=True)
    db = database_mod.SessionLocal()
    try:
        for d, _motivo in alvo:
            missa = db.query(Missa).filter(Missa.data == d).first()
            if missa is not None:
                h = db.query(HistoricoUsuario).filter(HistoricoUsuario.missa_id == missa.id).delete()
                db.query(Lembrete).filter(Lembrete.missa_id == missa.id).update({"missa_id": None})
                db.query(Apoio).filter(Apoio.missa_id == missa.id).update({"missa_id": None})
                b = db.query(BlocoLiturgico).filter(BlocoLiturgico.missa_id == missa.id).delete()
                db.delete(missa)
                db.commit()
                print(f"{d}: removida (id={missa.id}, {b} blocos, {h} históricos)")
            else:
                print(f"{d}: não estava no banco")
            for nome in (f"{d.isoformat()}.pdf", f"{d.isoformat()}-celebrante.pdf"):
                p = CACHE_DIR / "archive" / nome
                if p.exists():
                    shutil.move(str(p), str(quarentena / nome))
                    print(f"{d}: {nome} movido para {quarentena}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
