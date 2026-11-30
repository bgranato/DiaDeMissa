from __future__ import annotations

import hashlib
import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

import fitz
import httpx

logger = logging.getLogger(__name__)

# A URL fixa abaixo é mantida apenas por compatibilidade com instalações antigas.
# A montagem produtiva não a usa: a página oficial de folhetos informa qual é a
# edição "Celular" e qual é a "Celebrante" de cada data.
PDF_URL = "https://www.arqrio.com.br/app/painel/amissa/amissa.pdf"
FOLHETOS_URL = "https://arqrio.org.br/folhetos"
LORETO_URL = "https://www.loreto.org.br/folheto-da-missa/"
# A versão Celular do Loreto é a primeira fonte reserva: links .pdf com "celular"
# no nome (sem diferenciar maiusculas) e data dd.mm.aa (ano de 2 digitos) no nome.
# A versao Tradicional do Loreto NAO e usada.
# Cache de PDFs em path absoluto fora do diretório do app (writable, persistente,
# imune a deploy rsync --delete e a problemas transitórios de filesystem do app).
# Override via env DIADEMISSA_PDF_CACHE; em dev, default é ./data/pdfs (relativo).
_DEFAULT_CACHE = "/var/lib/diademissa/pdfs" if Path("/var/lib/diademissa").exists() else "data/pdfs"
CACHE_DIR = Path(os.environ.get("DIADEMISSA_PDF_CACHE", _DEFAULT_CACHE))
TIMEOUT = 30
# A página oficial protege requisições sem identificação de navegador. A
# identificação é estável, transparente e só é usada para leitura dos próprios
# links públicos da Arquidiocese; não tenta burlar login ou qualquer restrição.
HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; DiaDeMissa/1.0; +https://diademissa.com.br)",
    "Accept-Language": "pt-BR,pt;q=0.9",
}


class FonteFolhetoIndisponivel(RuntimeError):
    """A edição oficial exigida pelo contrato não estava disponível."""


@dataclass(frozen=True)
class FonteFolheto:
    """Um link oficial, classificado pela própria página da Arquidiocese."""

    data: date
    tipo: str  # celular | celebrante
    url: str
    titulo: str


def _normalizar(valor: str) -> str:
    sem_acentos = "".join(
        c for c in unicodedata.normalize("NFKD", valor or "")
        if not unicodedata.combining(c)
    )
    return re.sub(r"\s+", " ", sem_acentos.lower()).strip()


def _tipo_folheto(valor: str) -> str | None:
    normalizado = _normalizar(valor)
    if "celular" in normalizado:
        return "celular"
    if "celebrante" in normalizado:
        return "celebrante"
    if "assembleia" in normalizado:
        return "assembleia"
    return None


def _data_do_link(valor: str) -> date | None:
    encontrado = re.search(r"(\d{2})-(\d{2})-(\d{4})", valor or "")
    if not encontrado:
        encontrado = re.search(r"(\d{2})/(\d{2})/(\d{4})", valor or "")
    if not encontrado:
        return None
    try:
        dia, mes, ano = (int(x) for x in encontrado.groups())
        return date(ano, mes, dia)
    except ValueError:
        return None


class _LeitorFolhetos(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        dados = {chave.lower(): valor or "" for chave, valor in attrs}
        href = dados.get("href", "")
        identificador = dados.get("data-folheto-id", "")
        titulo = dados.get("data-folheto-titulo", "")
        if href and (identificador or titulo):
            self.links.append((href, identificador, titulo))


_LORETO_DATA_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{2})")


def _nome_eh_celular(nome: str) -> bool:
    """True se o link (nome do arquivo ou texto do link) e da versao Celular."""
    return "celular" in (nome or "").lower()


def _data_do_link_loreto(valor: str) -> date | None:
    """Extrai data dd.mm.aa (ano de 2 digitos -> 2000+ano) de um link do Loreto.

    Ex.: ..._CELULAR-06.12.26.pdf -> 2026-12-06.
    """
    encontrado = _LORETO_DATA_RE.search(valor or "")
    if not encontrado:
        return None
    try:
        dia, mes, ano = (int(x) for x in encontrado.groups())
        return date(2000 + ano, mes, dia)
    except ValueError:
        return None


class _LeitorLoreto(HTMLParser):
    """Captura todos os links <a href="...pdf"> da pagina do Loreto com seu texto."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._em_link = False
        self._href_atual = ""
        self._texto_atual: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        dados = {chave.lower(): valor or "" for chave, valor in attrs}
        href = dados.get("href", "")
        if href and href.lower().endswith(".pdf"):
            self._em_link = True
            self._href_atual = href
            self._texto_atual = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._em_link:
            self._em_link = False
            texto = "".join(self._texto_atual)
            self.links.append((self._href_atual, texto))
            self._href_atual = ""
            self._texto_atual = []

    def handle_data(self, data: str) -> None:
        if self._em_link:
            self._texto_atual.append(data)


def obter_pagina_loreto() -> str:
    """Lê a pagina do Loreto UMA vez (unico GET por ciclo de fonte reserva)."""
    with httpx.Client(timeout=httpx.Timeout(TIMEOUT), follow_redirects=True, headers=HTTP_HEADERS) as client:
        resposta = client.get(LORETO_URL)
        resposta.raise_for_status()
        return resposta.text


def datas_disponiveis_loreto(html: str) -> list[date]:
    """Datas dos links Celular (somente) da pagina do Loreto, so futuras (>= hoje).

    Ignora links Tradicionais (sem "celular" no nome) e datas passadas.
    """
    leitor = _LeitorLoreto()
    leitor.feed(html)
    hoje = date.today()
    datas: list[date] = []
    for href, texto in leitor.links:
        if not _nome_eh_celular(href) and not _nome_eh_celular(texto):
            continue
        data = _data_do_link_loreto(href) or _data_do_link_loreto(texto)
        if data is not None and data >= hoje:
            datas.append(data)
    return sorted(set(datas))


def fontes_reserva_loreto() -> list[FonteFolheto]:
    """Links Celular futuros da pagina do Loreto como fontes prontas para uso.

    Cada link .pdf com "celular" no nome (ou no texto) e data dd.mm.aa vira uma
    :class:`FonteFolheto` com a URL exata a baixar. A versao Tradicional fica de
    fora (nao tem "celular" no nome). Em qualquer falha de rede/leitura,
    retorna [] e registra WARNING.
    """
    try:
        html = obter_pagina_loreto()
    except Exception as e:
        logger.warning("Fonte reserva (Loreto Celular) indisponível (%s): %s", LORETO_URL, e)
        return []

    leitor = _LeitorLoreto()
    leitor.feed(html)
    hoje = date.today()
    por_data: dict[date, FonteFolheto] = {}
    for href, texto in leitor.links:
        if not _nome_eh_celular(href) and not _nome_eh_celular(texto):
            continue
        data_link = _data_do_link_loreto(href) or _data_do_link_loreto(texto)
        if data_link is None or data_link < hoje:
            continue
        por_data.setdefault(
            data_link,
            FonteFolheto(
                data=data_link,
                tipo="celular",
                url=urljoin(LORETO_URL, href),
                titulo=(texto or "").strip() or href,
            ),
        )
    fontes = [por_data[d] for d in sorted(por_data)]
    if fontes:
        logger.warning(
            "Pagina de folhetos sem datas — fonte reserva Loreto Celular (%s) -> %d data(s): %s",
            LORETO_URL, len(fontes), ", ".join(f.data.isoformat() for f in fontes),
        )
    else:
        logger.warning("Loreto Celular nao trouxe datas futuras (%s)", LORETO_URL)
    return fontes


def fontes_reserva() -> list[FonteFolheto]:
    """Fontes da versao Celular quando a pagina oficial nao trouxe datas.

    Ordem: (a) Loreto Celular; (b) se o Loreto falhar ou nao tiver data futura,
    o PDF fixo da Arquidiocese (como antes).
    """
    fontes = fontes_reserva_loreto()
    if fontes:
        return fontes
    data_reserva = _data_da_reserva_pdf()
    if data_reserva is None:
        return []
    return [
        FonteFolheto(
            data=data_reserva,
            tipo="celular",
            url=PDF_URL,
            titulo="PDF fixo Celular (Arquidiocese)",
        )
    ]


def obter_pagina_folhetos() -> str:
    """Lê a página oficial de folhetos UMA vez (único GET necessário por ciclo).

    O verificador diário usa esta função uma única vez e reaproveita o HTML para
    listar as datas disponíveis e para resolver cada edição — sem refetch.
    """
    with httpx.Client(timeout=httpx.Timeout(TIMEOUT), follow_redirects=True, headers=HTTP_HEADERS) as client:
        resposta = client.get(FOLHETOS_URL)
        resposta.raise_for_status()
        return resposta.text


def datas_disponiveis(html: str) -> list[date]:
    """Datas com edição COMPLETA (Celular + Celebrante) na página já lida.

    Edições incompletas (só Assembleia, por exemplo) e datas malformadas ficam de
    fora: sem as duas fontes do contrato não há montagem possível, e o verificador
    não deve tentar (nem alertar) por uma edição parcial.
    """
    leitor = _LeitorFolhetos()
    leitor.feed(html)
    tipos: dict[date, set[str]] = {}
    for _href, identificador, titulo in leitor.links:
        data_link = _data_do_link(identificador) or _data_do_link(titulo)
        if data_link is None:
            continue
        tipo = _tipo_folheto(f"{identificador} {titulo}")
        if tipo in ("celular", "celebrante"):
            tipos.setdefault(data_link, set()).add(tipo)
    completas = [d for d, encontrados in tipos.items() if {"celular", "celebrante"} <= encontrados]
    return sorted(completas)


def resolver_fontes_oficiais(data_edicao: date, *, html: str | None = None) -> tuple[FonteFolheto, FonteFolheto]:
    """Resolve **somente** Celular e Celebrante na página oficial.

    Assembleia é deliberadamente lida apenas para ser descartada: não há fallback
    para ela, pois suas colunas compactas não são uma referência segura para a
    extração. A falta de qualquer uma das duas fontes exigidas fecha o gate.
    """
    if html is None:
        html = obter_pagina_folhetos()

    leitor = _LeitorFolhetos()
    leitor.feed(html)
    encontradas: dict[str, FonteFolheto] = {}
    for href, identificador, titulo in leitor.links:
        if _data_do_link(identificador) != data_edicao and _data_do_link(titulo) != data_edicao:
            continue
        tipo = _tipo_folheto(f"{identificador} {titulo}")
        if tipo == "assembleia":
            continue
        if tipo in ("celular", "celebrante") and tipo not in encontradas:
            encontradas[tipo] = FonteFolheto(
                data=data_edicao,
                tipo=tipo,
                url=urljoin(FOLHETOS_URL, href),
                titulo=titulo or identificador,
            )

    faltantes = [tipo for tipo in ("celular", "celebrante") if tipo not in encontradas]
    if faltantes:
        raise FonteFolhetoIndisponivel(
            f"folheto oficial indisponível para {data_edicao.isoformat()}: {', '.join(faltantes)}"
        )
    return encontradas["celular"], encontradas["celebrante"]


def baixar_fontes_oficiais(data_edicao: date, *, html: str | None = None) -> tuple[FonteFolheto, bytes, FonteFolheto, bytes]:
    """Baixa as duas referências do contrato em uma mesma execução.

    A ordem do retorno é intencional e auditável: Celular (construtor) primeiro,
    Celebrante (crítico secundário) depois. O HTML opcional evita um refetch da
    página quando o verificador diário já a leu uma vez.
    """
    celular, celebrante = resolver_fontes_oficiais(data_edicao, html=html)
    with httpx.Client(timeout=httpx.Timeout(TIMEOUT), follow_redirects=True, headers=HTTP_HEADERS) as client:
        resposta_celular = client.get(celular.url)
        resposta_celular.raise_for_status()
        resposta_celebrante = client.get(celebrante.url)
        resposta_celebrante.raise_for_status()
    _validar_pdf(resposta_celular.content, "Celular")
    _validar_pdf(resposta_celebrante.content, "Celebrante")
    return celular, resposta_celular.content, celebrante, resposta_celebrante.content


def _validar_pdf(conteudo: bytes, tipo: str) -> None:
    """Recusa página HTML/erro no lugar do PDF oficial.

    A Arquidiocese prefixa alguns PDFs com poucos espaços de saída do PHP; por
    isso a assinatura pode aparecer após o byte zero, mas obrigatoriamente nos
    primeiros 1.024 bytes previstos pela especificação do formato.
    """
    if conteudo.find(b"%PDF-") < 0 or conteudo.find(b"%PDF-") >= 1024:
        raise FonteFolhetoIndisponivel(f"fonte {tipo} não retornou um PDF válido")


def obter_pdf() -> bytes:
    """Compatibilidade: retorna a referência Celular, nunca Assembleia.

    A rota produtiva usa :func:`baixar_fontes_oficiais` para preservar também a
    versão Celebrante e executar a conferência secundária obrigatória.
    """
    _celular, conteudo, _celebrante, _conteudo_celebrante = baixar_fontes_oficiais(date.today())
    return conteudo


def hash_pdf(conteudo: bytes) -> str:
    return hashlib.sha256(conteudo).hexdigest()


# ---------------------------------------------------------------------------
# Fonte reserva: PDF fixo (edição Celular) quando a página oficial não traz datas
# ---------------------------------------------------------------------------

_MESES_PT = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "abril": 4, "maio": 5, "junho": 6,
    "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}


def _mes_por_nome(nome: str) -> int:
    chave = nome.strip().lower()
    if chave not in _MESES_PT:
        raise ValueError(f"mês não reconhecido: {nome!r}")
    return _MESES_PT[chave]


def _data_da_reserva_pdf() -> date | None:
    """Baixa o PDF fixo da edição Celular e extrai a data da capa.

    Retorna a data somente se for >= hoje. Em qualquer falha (rede, leitura,
    regex ausente, data passada), retorna None e registra WARNING.
    """
    try:
        with httpx.Client(timeout=httpx.Timeout(TIMEOUT), follow_redirects=True, headers=HTTP_HEADERS) as client:
            resposta = client.get(PDF_URL)
            resposta.raise_for_status()
            conteudo = resposta.content
    except Exception as e:
        logger.warning("Fonte reserva (PDF fixo) indisponível (%s): %s", PDF_URL, e)
        return None

    try:
        doc = fitz.open(stream=conteudo, filetype="pdf")
        texto_capa = doc[0].get_text() if doc.page_count > 0 else ""
        doc.close()
    except Exception as e:
        logger.warning("Não foi possível ler a capa do PDF reserva (%s): %s", PDF_URL, e)
        return None

    encontrado = re.search(r"(\d{1,2}) de ([A-Za-zç]+) de (\d{4})", texto_capa)
    if not encontrado:
        logger.warning("Data não encontrada na capa do PDF reserva (%s)", PDF_URL)
        return None

    dia_str, mes_nome, ano_str = encontrado.groups()
    try:
        mes = _mes_por_nome(mes_nome)
        data = date(int(ano_str), mes, int(dia_str))
    except (ValueError, KeyError) as e:
        logger.warning("Data inválida na capa do PDF reserva (%s): %s", PDF_URL, e)
        return None

    hoje = date.today()
    if data < hoje:
        logger.info("Data do PDF reserva (%s) é anterior a hoje (%s) — ignorada", data.isoformat(), hoje.isoformat())
        return None

    logger.warning(
        "Página de folhetos sem datas — fonte reserva PDF (%s) → data da capa %s",
        PDF_URL, data.isoformat(),
    )
    return data


class DatasReserva(list):
    """Lista de datas reserva (>= hoje) que carrega a fonte de cada data.

    Supertipo de ``list`` para preservar os chamadores/testes que comparam com
    uma lista comum de datas. O atributo ``fontes`` permite ao daily_pipeline
    baixar o PDF certo de cada data (Loreto ou PDF fixo) sem reler a pagina.
    Quando o chamador monkeypatcha ``datas_disponiveis_ou_reserva`` com uma
    lista comum, ``fontes`` fica ausente e o pipeline cai no PDF fixo.
    """

    fontes: dict[date, FonteFolheto]


def datas_disponiveis_ou_reserva(html: str) -> list[date]:
    """Datas da página oficial; se vazia, tenta Loreto Celular; senão, PDF fixo.

    A fonte reserva só vale para datas >= hoje. Quando a página não trouxer datas,
    o chamador (daily_pipeline) deve logar WARNING e disparar
    alertar_folheto_faltando().

    Ordem de fontes reserva:
    (a) Loreto Celular: links .pdf com "celular" no nome e data dd.mm.aa, so
        datas futuras (>= hoje);
    (b) se o Loreto falhar ou nao tiver data futura, o PDF fixo da Arquidiocese.

    O retorno carrega ``.fontes`` (data -> FonteFolheto) com a URL real de cada
    edição Celular, para que o pipeline baixe exatamente o PDF do Loreto.
    """
    datas = datas_disponiveis(html)
    if datas:
        return datas
    fontes = fontes_reserva()
    resultado = DatasReserva(f.data for f in fontes)
    resultado.fontes = {f.data: f for f in fontes}
    return resultado
