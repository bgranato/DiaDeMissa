from __future__ import annotations

import re
import unicodedata


def limpar(texto: str) -> str:
    texto = unicodedata.normalize("NFC", texto)
    # Marcador de quebra de página (\f injetado por extract.extrair_texto_estruturado)
    # vira quebra de linha para não corromper o conteúdo contíguo entre páginas.
    texto = texto.replace("\f", "\n")
    # Hífen suave (U+00AD, \xad): marca de quebra opcional que o extrator às vezes
    # deixa colada ("Ras\xadtejarás") ou no fim de linha ("Ras\xad\ntejarás").
    # Nunca é hífen de verdade (diferente de "pôs-se", "todo-poderoso",
    # "Gn 3,9-15"), então remove sempre entre letras, juntando a palavra.
    texto = re.sub(r"(\w)\xad\s*\n\s*(\w)", r"\1\2", texto)  # no fim de linha
    texto = re.sub(r"(\w)\xad(\w)", r"\1\2", texto)          # dentro da linha
    # De-hifenização de quebra de linha ("necessá-\nrio" -> "necessário"), MAS só
    # quando o caractere antes do "-" é LETRA. Se for dígito, o "-" é hífen de
    # intervalo de citação bíblica ("Ct 3,1-\n4a") e NÃO pode ser removido —
    # senão vira referência errada ("Ct 3,14a").
    # Hífen de fim de linha: junta a palavra ("pala-\nvra" -> "palavra"), mas
    # nome composto com a 2ª parte em maiúscula mantém o hífen ("Dung-\nLac"
    # -> "Dung-Lac", 29/12).
    texto = re.sub(r"(\w*[^\W\d])-\s*\n\s*(\w+)",
                   lambda m: (m.group(1) + "-" + m.group(2)) if m.group(2)[:1].isupper()
                   and m.group(1)[:1].isupper() and not m.group(1).isupper()
                   and not m.group(2).isupper() else m.group(1) + m.group(2), texto)
    # Intervalo numérico quebrado na linha ("3,1-\n4a"): remove só a quebra,
    # PRESERVANDO o hífen do intervalo -> "3,1-4a".
    texto = re.sub(r"(\d-)\s*\n\s*(\d)", r"\1\2", texto)
    texto = re.sub(
        r"([a-záéíóúâêôãõçà,;:])\s*\n\s*([a-záéíóúâêôãõçà])",
        r"\1 \2",
        texto,
    )
    # Descola o marcador de falante ("P.Em" -> "P. Em") ANTES de qualquer
    # não-espaço, não só maiúscula — senão "T.e paz na terra" (Glória) passava
    # colado e virava "Te paz". Lookahead (?=\S) não consome o caractere seguinte.
    texto = re.sub(r"(\s|^)([PTLVR])\.(?=\S)", r"\1\2. ", texto)
    # Indicadores ordinais: o folheto PDF mostra "10º Domingo" mas pdfplumber/poppler
    # extrai como "10o Domingo" (letra 'o' minúscula). Recompõe: dígitos seguidos
    # de 'o' (ou 'a' p/ feminino: "1a Carta") quando não é parte de uma palavra.
    # Aceita: "10o", "1a", "2º" (já correto, mantém), "3ª" — sempre antes de fim
    # de palavra ou espaço/pontuação.
    # Lookbehind (?<![\d.,-]) impede que a citação bíblica seja corrompida:
    # "Ex 19,2-6a" ou "Jo 15,26b.27a" NÃO viram ordinal (6ª/27ª) — o dígito vem
    # colado a vírgula/hífen/ponto. Ordinais soltos ("10o Domingo", "1a Carta"),
    # precedidos de espaço/início, continuam sendo convertidos.
    # Só é ordinal se o que vem depois for palavra com maiúscula, hífen ou
    # "/dia" das Leituras da Semana ("1o/6a-FEIRA" -> "1º/6ª-FEIRA", 27/12/2026)
    # ("1a Carta", "2a-FEIRA", "10o Domingo"). Seguido de minúscula é a letra
    # do versículo ("27a uma virgem", "3a ponto de desejar") e fica como está.
    # Só antes de palavra que pede ordinal: "41o Filho do Homem" (Mt 13,41,
    # artigo colado no número do versículo) NÃO vira "41º" (29/12/2026).
    texto = re.sub(r"(?<![\d.,\-])(\d+)o(?=[ \t]+(?:Domingo|DOMINGO|Dia\b|DIA\b|Semana|SEMANA|"
                   r"Peregrina|PEREGRINA|Anivers|ANIVERS|Congresso|Encontro|Ano\b|ANO\b|Festa|"
                   r"Mist[ée]rio|MIST[ÉE]RIO|Centen|Jubileu|JUBILEU|S[áa]bado|S[ÁA]BADO|Lugar|"
                   r"Mandamento|Prefácio|Prefacio|Volume|Concílio|Congresso|Sínodo|Plano|PLANO|Centenário|Mês)|-|/\d|$)",
                   r"\1º", texto, flags=re.M)
    texto = re.sub(r"(?<![\d.,\-])(\d+)a(?=[ \t]+(?:Carta|CARTA|Leitura|LEITURA|FEIRA|Feira|"
                   r"Semana|SEMANA|Peregrina|PEREGRINA|Romaria|ROMARIA|Edi[çc][ãa]o|Assembleia|"
                   r"Sess[ãa]o|Jornada|JORNADA|Esta[çc][ãa]o|ESTA[ÇC][ÃA]O|Caminhada|Missa|MISSA)|-|/\d|$)",
                   r"\1ª", texto, flags=re.M)
    # A extração às vezes mis-codifica a LETRA do versículo como ordinal
    # ("Jo 15,26b.27ª" no lugar de "27a"). Reverte SÓ dígito+ª/º seguido de
    # pontuação/fim — não toca ordinais reais ("1ª Leitura", "10º Domingo",
    # "2ª-FEIRA"), que vêm seguidos de espaço ou hífen.
    texto = re.sub(r"(\d)ª(?=[).,;:]|$)", r"\1a", texto)
    texto = re.sub(r"(\d)º(?=[).,;:]|$)", r"\1o", texto)
    # Marcas de versículo coladas à palavra seguinte ("20cCristo", "27aSó",
    # "16aAssim"): o folheto imprime a letra do versículo sem espaço. Separa
    # dígito+letra de versículo da palavra quando há camelCase (minúscula→
    # maiúscula), que é o artefato típico desta extração. Vem depois das regras
    # de ordinal para não virar "1ª"/"10º".
    texto = re.sub(r"(\d+[a-záéíóúâêôãõç])(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ])", r"\1 ", texto)
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    texto = "\n".join(linha.strip() for linha in texto.split("\n"))
    return texto.strip()
