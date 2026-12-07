from __future__ import annotations

from pathlib import Path

import fitz

# Marcador de quebra de página injetado entre páginas do PDF. Permite que o
# verificador léxico (e outras camadas) detetem rodapé por repetição entre
# páginas, sem quebrar chamadores existentes que esperam uma única string.
_MARCADOR_PAGINA = "\f"


def extrair_texto_estruturado(pdf_path: str | Path) -> str:
    """Extrai o texto de um PDF, injetando um marcador de quebra de página
    (caractere de form-feed ``\\f``) entre páginas consecutivas.

    O retorno continua sendo uma única string (compatível com chamadores
    existentes), mas cada página fica separada por ``\\f``, possibilitando
    detecção de rodapé por repetição entre páginas.
    """
    doc = fitz.open(str(pdf_path))
    paginas: list[str] = []

    for page in doc:
        linhas: list[str] = []
        for block in page.get_text("dict")["blocks"]:
            if block["type"] != 0:
                continue
            for line in block.get("lines", []):
                texto_linha = ""
                ultimo_span = None
                for span in line["spans"]:
                    if ultimo_span:
                        gap = span["bbox"][0] - ultimo_span["bbox"][2]
                        if gap > 0.25 * ultimo_span["size"]:
                            if not texto_linha.endswith(" "):
                                texto_linha += " "
                    texto_linha += span["text"]
                    ultimo_span = span
                if texto_linha.strip():
                    linhas.append(texto_linha.strip())
        texto_pagina = "\n".join(linhas)
        if texto_pagina.strip():
            paginas.append(texto_pagina)

    doc.close()
    return _MARCADOR_PAGINA.join(paginas)
