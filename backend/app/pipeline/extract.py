from __future__ import annotations

from pathlib import Path

import re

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
    creditos: list[str] = []

    for page in doc:
        linhas: list[str] = []
        # Ordem de leitura: blocos de cima para baixo (a ordem interna do PDF
        # às vezes põe o fim da página antes do meio: estrofe depois do
        # expediente). Cada bloco fica inteiro; só a ordem entre blocos muda.
        _blocos = page.get_text("dict")["blocks"]
        def _txt(b):
            return " ".join(sp["text"] for ln in b.get("lines", [])
                            for sp in ln.get("spans", []))
        # Créditos dos cantos ("Entrada: ...; Ofertas: ...; Comunhão: ...")
        # ficam no rodapé da página: são metadado e vão para o começo, senão
        # a palavra hifenizada no fim da página ("regenera-") grudaria neles.
        _cred = re.compile(
            r"^\s*(Canto de )?(Entrada|Ofertas|Comunhão|Final)"
            r"(\s+e\s+(Entrada|Ofertas|Comunhão|Final))?\s*:\s*\S")
        # Página de coluna única (folheto de celular, 1080 px): a maior parte do
        # texto está em blocos largos. Aí vale de cima para baixo. Folheto
        # impresso em 3 colunas: a ordem do PDF já segue as colunas e fica.
        _larg = page.rect.width or 1
        _txtb = [b for b in _blocos if b.get("type") == 0]
        _total = sum(len(_txt(b)) for b in _txtb) or 1
        _largos = sum(len(_txt(b)) for b in _txtb
                      if (b["bbox"][2] - b["bbox"][0]) > 0.6 * _larg)
        if _largos / _total > 0.5:
            _blocos = sorted(_blocos, key=lambda b: (round(b["bbox"][1] / 4), b["bbox"][0]))
        # Créditos dos cantos: metadado. Saem do fluxo da página (senão grudam
        # numa palavra hifenizada ou caem no meio de um canto) e vão para o
        # começo do documento, junto da capa.
        if _largos / _total > 0.5:
            # (só na página de coluna única, onde a ordem foi refeita)
            _fora = set()
            for n, b in enumerate(_blocos):
                if n in _fora:
                    continue
                _rodape_cred = (b.get("type") == 0 and len(_txt(b)) < 300
                                and b["bbox"][1] > 0.85 * page.rect.height
                                and re.search(r"(^|;\s*)(Entrada|Ofertas|Comunhão|Final)\s*:", _txt(b)))
                if b.get("type") == 0 and (_cred.match(_txt(b)) or _rodape_cred) and len(_txt(b)) < 400:
                    _fora.add(n)
                    creditos.append(re.sub(r"\s+", " ", _txt(b)).strip())
                    # continuação do último nome em outro bloco logo abaixo
                    # ("Final: Orani João Cardeal" + "Tempesta, O. Cist. ...")
                    m_ = n
                    while not creditos[-1].rstrip().endswith(".") and m_ + 1 < len(_blocos):
                        prox = _blocos[m_ + 1]
                        if prox.get("type") == 0 and len(_txt(prox)) < 160 and \
                                abs(prox["bbox"][1] - _blocos[m_]["bbox"][3]) < 40:
                            creditos[-1] += " " + re.sub(r"\s+", " ", _txt(prox)).strip()
                            _fora.add(m_ + 1)
                            m_ += 1
                        else:
                            break
            _blocos = [b for n, b in enumerate(_blocos) if n not in _fora]
        for block in _blocos:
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
    if creditos and paginas:
        # Os créditos ficam logo antes de "Ritos Iniciais" (fim da capa), numa
        # linha só, onde a leitura dos créditos os procura.
        linha_cred = " ".join(creditos)
        for n, pg in enumerate(paginas):
            ls = pg.split("\n")
            k = next((i for i, l in enumerate(ls)
                      if re.sub(r"^[IVX]+\.\s*", "", l.strip()).lower() == "ritos iniciais"), None)
            if k is not None:
                ls.insert(k, linha_cred)
                paginas[n] = "\n".join(ls)
                break
        else:
            paginas[0] = linha_cred + "\n" + paginas[0]
    return _MARCADOR_PAGINA.join(paginas)
