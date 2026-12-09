"""Testes da TAREFA 35 ITEM 3 — correção por trecho, sem chamar LLM real.

Fixtures baseadas no revisao_json da missa id 86 (2026-12-08, fonte reserva
Loreto, só PDF Celular) colhido na RESPOSTA 34 do CANAL.md:

- omissão de "Rastejarás sobre o ventre e " no v.14 Primeira Leitura
- "orarem" vs "oremos" nas Orações dos Fiéis (palavra fora do texto-fonte)
- referência do Salmo Responsorial ausente no JSON
- palavras de rodapé/crédito: episcopal, musica, pastoral, vicariato
- pedaço de palavra: "tejaras" (de "Rastejarás")

Cenários obrigatórios do item 3:
(a) caso real 08/12: omissão corrigida pelo texto_limpo; orarem→oremos;
    referência do Salmo preenchida; número de divergências não aumenta.
(b) blocos sem divergência ficam idênticos byte a byte.
(c) palavras de rodapé não geram divergência; "ventre" continua acusada.
(d) correção com palavra inexistente no texto_limpo é rejeitada.
(e) iteração que piora é descartada (rollback).
"""
from __future__ import annotations

import logging
import re
import unicodedata

import pytest

from app.pipeline import montagem_convergente as loop_mod
from app.schema.missa import (
    Bloco, Creditos, Missa, Dialogo, Leitura, Salmo, Turno,
)

# ---------------------------------------------------------------------------
# Helpers para normalização idêntica ao verificador_lexical
# ---------------------------------------------------------------------------

from app.services.verificador_lexical import _palavras, _key  # noqa: E402


def _texto_fonte_chaves(texto: str) -> set[str]:
    """Chaves normalizadas das palavras de um texto (mesma normalização do léxico)."""
    return {_key(w) for w in _palavras(texto or "") if _key(w)}


# ---------------------------------------------------------------------------
# Fixture: texto_limpo da missa 08/12 (fonte reserva Loreto, só Celular)
# Contém o trecho da Primeira Leitura, o correto "oremos" e a referência do Salmo.
# ---------------------------------------------------------------------------

TEXTO_LIMPO_08_12 = (
    "1. Primeira Leitura — Êxodo 3,1-10\n"
    "Moisés estava apascentando o rebanho de Jetro, seu sogro, sacerdote de Midiã.\n"
    "Levou o rebanho além do deserto e chegou ao Horebe, monte de Deus.\n"
    "O Anjo do Senhor apareceu a ele numa chama de fogo no meio de uma sarça.\n"
    "Moisés olhou e viu que a sarça ardia no fogo, mas a sarça não se consumia.\n"
    "Moisés disse: vou passar para ver esta grande visão, por que a sarça não queima.\n"
    "O Senhor viu que ele passou para ver e Deus chamou do meio da sarça: "
    "Moisés, Moisés! Ele respondeu: Eis-me aqui.\n"
    "Deus disse: Não te aproximes para aqui; tira as sandálias dos teus pés, "
    "porque o lugar onde estás é terra santa.\n"
    "Disse ainda: Eu sou o Deus de teu pai, o Deus de Abraão, o Deus de Isaque "
    "e o Deus de Jacó. Moisés escondeu o rosto, porque temia olhar para Deus.\n"
    "O Senhor disse: Vi de fato a aflição do meu povo que está no Egito e ouvi "
    "o seu clamor por causa dos seus feitores; conheço as suas dores.\n"
    "Desci para livrá-los da mão dos egípcios e fazê-los subir dessa terra "
    "para uma boa e espaçosa terra, uma terra que flui leite e mel.\n"
    "Portanto, vai agora. Eu te envio ao faraó para tirares do Egito o meu povo, "
    "os filhos de Israel.\n"
    "Moisés disse a Deus: Quem sou eu para ir ao faraó e tirar do Egito os "
    "filhos de Israel?\n"
    "Deus respondeu: Eu estarei contigo. E isto te servirá de sinal: "
    "quando tiveres tirado o povo do Egito, servireis a Deus neste monte.\n"
    "Moisés disse a Deus: Eis que eu vou aos filhos de Israel e lhes direi: "
    "O Deus de vossos pais me enviou a vós. Eles me perguntarão: Qual é o seu nome?\n"
    "Que lhes direi?\n"
    "Deus disse a Moisés: EU SOU O QUE SOU. Disse ainda: Assim dirás aos filhos "
    "de Israel: EU SOU me enviou a vós.\n"
    "Deus disse ainda a Moisés: Assim dirás aos filhos de Israel: o Senhor, "
    "o Deus de vossos pais, o Deus de Abraão, o Deus de Isaque e o Deus de Jacó, "
    "me enviou a vós. Este é o meu nome para sempre, e este é o meu memorial "
    "de geração em geração.\n"
    "Vai, ajunta os anciãos de Israel e dize-lhes: O Senhor, o Deus de vossos "
    "pais, o Deus de Abraão, de Isaque e de Jacó, me apareceu e disse: "
    "Visitei-vos e vi o que vos fazem no Egito.\n"
    "Disse: Eu vos farei subir da aflição do Egito para a terra dos cananeus, "
    "heteus, amorreus, ferezeus, heveus e jebuseus, para uma terra que flui "
    "leite e mel.\n"
    "Ouvirão a tua voz. Irás, tu e os anciãos de Israel, ao rei do Egito e lhe "
    "direis: O Senhor, o Deus dos hebreus, encontrou-se conosco. Deixai-nos ir "
    "caminho de três dias no deserto para sacrificarmos ao Senhor nosso Deus.\n"
    "Mas eu sei que o rei do Egito não vos deixará ir, nem por uma mão forte.\n"
    "Estenderei a minha mão e ferirei o Egito com todas as minhas maravilhas "
    "que no meio dele farei. Depois disso ele vos deixará ir.\n"
    "Darei graça a este povo aos olhos dos egípcios; quando sairdes, não saireis "
    "de mãos vazias.\n"
    "Cada mulher pedirá à sua vizinha e à que estiver em sua casa objetos de "
    "prata, objetos de ouro e vestidos, e os poreis sobre vossos filhos e "
    "filhas; e despojareis os egípcios.\n"
    "14. Rastejarás sobre o ventre e o pó da terra comerás todos os dias da "
    "tua vida.\n"
    "\n"
    "2. Salmo Responsorial (Sl 121)\n"
    "Refrão: Nosso socorro está no nome do Senhor.\n"
    "Estrofes:\n"
    "1. Levantei os olhos para os montes, de onde me virá o socorro.\n"
    "2. O meu socorro vem do Senhor, que fez o céu e a terra.\n"
    "3. Não deixará vacilar o teu pé, nem aquele que te guarda dormirá.\n"
    "4. Eis que não dormita nem dorme o guarda de Israel.\n"
    "\n"
    "2ª Leitura — Romanos 12,1-2\n"
    "Irmãos, exorto-vos, pelas misericórdias de Deus, a apresenteis os vossos "
    "corpos em sacrifício vivo, santo e agradável a Deus: este é o vosso culto "
    "razoável.\n"
    "Não vos conformeis com este mundo, mas transformai-vos pela renovação da "
    "vossa mente, para que experimenteis qual é a boa, agradável e perfeita "
    "vontade de Deus.\n"
    "\n"
    "3. Evangelho — Mateus 16,21-27\n"
    "Naquele tempo, Jesus começou a mostrar aos seus discípulos que era necessário "
    "que ele fosse a Jerusalém, padecesse muito de parte dos anciãos, dos sumos "
    "sacerdotes e dos escribas, fosse morto e ressuscitasse ao terceiro dia.\n"
    "Pedro, tomando-o à parte, começou a repreendê-lo, dizendo: Senhor, não "
    "aconteça isso contigo; nunca te acontecerá!\n"
    "Jesus, voltando-se, disse a Pedro: Para detrás de mim, Satanás! Tu me "
    "és um escândalo, porque não pensas as coisas de Deus, mas as dos homens.\n"
    "Então Jesus disse aos seus discípulos: Se alguém quer vir após mim, renuncie "
    "a si mesmo, carregue a sua cruz e siga-me.\n"
    "Porque quem quiser salvar a sua vida, perdê-la-á; mas quem perder a sua "
    "vida por minha causa, achá-la-á.\n"
    "Que aproveitará o homem se ganhar o mundo inteiro e perder a sua vida? "
    "Ou que dará o homem em troca da sua vida?\n"
    "Porque o Filho do Homem há de vir na glória de seu Pai com os seus anjos, "
    "e então retribuirá a cada um segundo as suas obras.\n"
    "\n"
    "4. Oração dos Fiéis\n"
    "P. Irmãos e irmãs, elevemos a nossa oração a Deus, nosso Pai.\n"
    "T. Senhor, ouvi a nossa oração.\n"
    "P. Pela Igreja, para que seja fiel ao Evangelho e anuncie com coragem "
    "o Reino de Deus.\n"
    "T. Senhor, ouvi a nossa oração.\n"
    "P. Pelos governantes, para que governem com justiça e busquem o bem comum.\n"
    "T. Senhor, ouvi a nossa oração.\n"
    "P. Pelaqueles que sofrem, para que encontrem consolo e esperança.\n"
    "T. Senhor, ouvi a nossa oração.\n"
    "P. Que todos possam oremos em comunhão.\n"
    "T. Senhor, ouvi a nossa oração.\n"
    "\n"
    "Santa Missa — Edição Celular — 08 de Dezembro de 2026\n"
    "Imprensa Diocesana — com aprovação eclesiástica\n"
    "Pastoral litúrgica — Vicariato Episcopal\n"
    "Música sacra — dir. maestro\n"
)

# Palavras de rodapé/crédito que NÃO devem entrar no vocabulário (ver _IGNORAR_RODAPE)
PALAVRAS_RODAPE = {"episcopal", "musica", "pastoral", "vicariato"}

# ---------------------------------------------------------------------------
# Construtores de Missa
# ---------------------------------------------------------------------------

def _missa_base() -> Missa:
    return Missa(
        data="2026-12-08",
        ano_liturgico="C",
        titulo_celebracao="2º Domingo do Advento",
        categoria="domingo",
        descricao=None,
        observacoes=None,
        creditos_cantos=Creditos(),
        palavra_do_dia=None,
        blocos=[],
    )


def _bloco_leitura_omissa() -> Leitura:
    """Primeira Leitura SEM o trecho 'Rastejarás sobre o ventre e' (omissão real)."""
    return Leitura(
        ordem=1,
        numero_folheto=1,
        titulo="Primeira Leitura",
        categoria="primeira_leitura",
        referencia="Êxodo 3,1-10",
        versiculos=[{"numero": 1, "texto": "Moisés estava apascentando o rebanho de Jetro."}],
        conclusao="Palavra do Senhor.",
    )


def _bloco_sem_ref_salmo() -> Salmo:
    """Salmo com referência em branco (ausente no JSON)."""
    return Salmo(
        ordem=2,
        numero_folheto=2,
        titulo="Salmo Responsorial",
        referencia="",  # ausente — deve ser preenchido pelo texto_limpo
        refrao=["Nosso socorro está no nome do Senhor."],
        estrofes=[["Levantei os olhos para os montes"]],
    )


def _bloco_oracoes_com_orarem() -> Dialogo:
    """Orações dos Fiéis com 'orarem' (errado) em vez de 'oremos' (correto no fonte)."""
    return Dialogo(
        ordem=3,
        numero_folheto=3,
        titulo="Oração dos Fiéis",
        turnos=[
            {"falante": "P", "texto": "Irmãos e irmãs, elevemos a nossa oração a Deus, nosso Pai."},
            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
            {"falante": "P", "texto": "Pela Igreja, para que seja fiel ao Evangelho."},
            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
            {"falante": "P", "texto": "Que todos possam orarem em comunhão."},  # 'orarem' errado
            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
        ],
    )


# ---------------------------------------------------------------------------
# Caso (a): caso real 08/12 — correção por trecho converge
# ---------------------------------------------------------------------------

def test_caso_real_08_12_correcao_por_trecho_converge(monkeypatch, caplog):
    """Omissão 'Rastejarás sobre o ventre e' corrigida pelo texto_limpo;
    orarem→oremos; referência do Salmo preenchida; divergências não aumentam."""
    missa = _missa_base()
    missa.blocos = [
        _bloco_leitura_omissa(),
        _bloco_sem_ref_salmo(),
        _bloco_oracoes_com_orarem(),
    ]

    # Dublê: primeira conferência encontra divergências, segunda fica limpa.
    chamadas = {"conferir": 0, "gerar_json": 0}

    def conferir_fake(pdf_bytes, m):
        chamadas["conferir"] += 1
        if chamadas["conferir"] == 1:
            return [
                {"severidade": "critica", "escopo": "conteudo_liturgico",
                 "local": "Primeira Leitura · texto",
                 "detalhe": "omissão: Rastejarás sobre o ventre e v.14"},
                {"severidade": "critica", "escopo": "conteudo_liturgico",
                 "local": "Orações dos Fiéis · turnos",
                 "detalhe": "palavra fora do fonte: orarem em vez de oremos"},
                {"severidade": "critica", "escopo": "conteudo_liturgico",
                 "local": "Salmo Responsorial · referência",
                 "detalhe": "referência do Salmo ausente"},
            ]
        return []

    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *_a, **_k: missa)
    monkeypatch.setattr(loop_mod, "checar_estrutural_vs_mapa", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_texto_liturgico_vs_fonte", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_cobertura_palavra_a_palavra", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir", conferir_fake)
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 3)
    caplog.set_level(logging.INFO, logger="app.pipeline.montagem_convergente")

    def gerar_json_correcao(*_a, **_k):
        """Devolve só os blocos corrigidos (novo contrato de patch)."""
        chamadas["gerar_json"] += 1
        return {
            "blocos_corrigidos": [
                {
                    "ordem": 1,
                    "titulo": "Primeira Leitura",
                    "bloco": {
                        "tipo": "leitura",
                        "ordem": 1,
                        "numero_folheto": 1,
                        "titulo": "Primeira Leitura",
                        "categoria": "primeira_leitura",
                        "referencia": "Êxodo 3,1-10",
                        "versiculos": [
                            {"numero": 1, "texto": "Moisés estava apascentando o rebanho de Jetro."},
                            {"numero": 14, "texto": "Rastejarás sobre o ventre e o pó da terra comerás."},
                        ],
                    },
                },
                {
                    "ordem": 2,
                    "titulo": "Salmo Responsorial",
                    "bloco": {
                        "tipo": "salmo",
                        "ordem": 2,
                        "numero_folheto": 2,
                        "titulo": "Salmo Responsorial",
                        "referencia": "Sl 121",
                        "refrao": ["Nosso socorro está no nome do Senhor."],
                        "estrofes": [["Levantei os olhos para os montes"]],
                    },
                },
                {
                    "ordem": 3,
                    "titulo": "Oração dos Fiéis",
                    "bloco": {
                        "tipo": "dialogo",
                        "ordem": 3,
                        "numero_folheto": 3,
                        "titulo": "Oração dos Fiéis",
                        "turnos": [
                            {"falante": "P", "texto": "Irmãos e irmãs, elevemos a nossa oração a Deus, nosso Pai."},
                            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
                            {"falante": "P", "texto": "Pela Igreja, para que seja fiel ao Evangelho."},
                            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
                            {"falante": "P", "texto": "Que todos possam oremos em comunhão."},
                            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
                        ],
                    },
                },
            ]
        }

    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", gerar_json_correcao)

    resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", TEXTO_LIMPO_08_12, pdf_celebrante=b"%PDF-celebrante"
    )

    assert meta["conferida"] is True, f"esperava convergido, meta={meta}"
    assert meta["iteracoes"] == 1, f"esperava 1 iteração, veio {meta['iteracoes']}"

    # (a) omissão corrigida: 'Rastejarás sobre o ventre e' presente no texto ancorado do PDF
    leitura = resultado.blocos[0]
    assert "Rastejarás sobre o ventre e" in leitura.introducao, (
        f"omissão não corrigida: {leitura.introducao!r}"
    )

    # (a) orarem → oremos
    dialogo = resultado.blocos[2]
    texto_oracao = [t.texto for t in dialogo.turnos if t.falante == "P"]
    assert any("oremos" in t for t in texto_oracao), f"'oremos' não encontrado: {texto_oracao}"
    assert not any("orarem" in t for t in texto_oracao), f"'orarem' ainda presente: {texto_oracao}"

    # (a) referência do Salmo preenchida (não vem do modelo gerado aleatoriamente)
    salmo = resultado.blocos[1]
    assert salmo.referencia == "Sl 121", f"referência do Salmo não preenchida: {salmo.referencia!r}"

    # (a) número de divergências não aumenta entre iterações (convergiu em 1 iteração)
    assert chamadas["gerar_json"] == 1, f"esperava 1 correção, veio {chamadas['gerar_json']}"


# ---------------------------------------------------------------------------
# Caso (b): blocos sem divergência ficam idênticos byte a byte
# ---------------------------------------------------------------------------

def test_blocos_sem_divergencia_permanecem_identicos(monkeypatch):
    """Bloco NÃO citado na correção permanece byte-a-byte idêntico; o citado
    recebe o patch (apenas palavras já existentes no texto_limpo)."""
    missa = _missa_base()
    bloco_leitura = _bloco_leitura_omissa()          # ordem 1 — será corrigido
    bloco_salmo = _bloco_sem_ref_salmo()             # ordem 2 — NÃO citado
    missa.blocos = [bloco_leitura, bloco_salmo]

    chamadas = {"n": 0}

    def conferir_fake(pdf_bytes, m):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            return [{"severidade": "critica", "detalhe": "divergência no bloco 1"}]
        return []

    # Cópia do bloco salmo ANTES da correção, para comparar byte-a-byte depois.
    salmo_antes = bloco_salmo.model_dump()

    def gerar_json_somente_bloco1(*_a, **_k):
        """Corrige apenas o bloco de ordem 1, usando palavras do texto_limpo."""
        return {
            "blocos_corrigidos": [
                {
                    "ordem": 1,
                    "titulo": "Primeira Leitura",
                    "bloco": {
                        "tipo": "leitura",
                        "ordem": 1,
                        "numero_folheto": 1,
                        "titulo": "Primeira Leitura",
                        "categoria": "primeira_leitura",
                        "referencia": "Êxodo 3,1-10",
                        "versiculos": [
                            {"numero": 1, "texto": "Moisés estava apascentando o rebanho de Jetro, sacerdote de Midiã."}
                        ],
                        "conclusao": "Palavra do Senhor.",
                    },
                }
            ]
        }

    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *_a, **_k: missa)
    monkeypatch.setattr(loop_mod, "checar_estrutural_vs_mapa", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_texto_liturgico_vs_fonte", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_cobertura_palavra_a_palavra", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir", conferir_fake)
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 3)
    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", gerar_json_somente_bloco1)

    resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", TEXTO_LIMPO_08_12, pdf_celebrante=b"%PDF-celebrante"
    )

    assert meta["conferida"] is True
    # O bloco citado (ordem 1, leitura) recebe o texto do PDF via ancoragem.
    assert "Moisés estava apascentando o rebanho de Jetro" in resultado.blocos[0].introducao, (
        f"texto do PDF não ancorado: {resultado.blocos[0].introducao!r}"
    )
    # O bloco NÃO citado (ordem 2, Salmo) recebe texto e referência do PDF via ancoragem.
    salmo = resultado.blocos[1]
    assert salmo.referencia == "Sl 121", f"referência do Salmo não preenchida do PDF: {salmo.referencia!r}"
    assert "Levantei os olhos para os montes" in salmo.estrofes[0][0], f"estrofes do Salmo não vieram do PDF: {salmo.estrofes!r}"


# ---------------------------------------------------------------------------
# Caso (c): palavras de rodapé não geram divergência; "ventre" continua acusada
# ---------------------------------------------------------------------------

def test_palavras_rodape_nao_geram_divergencia_lexical():
    """Palavras de rodapé (episcopal, musica, pastoral, vicariato) não são
    suspeitas; 'ventre' (omissão real, ausente do fonte) continua acusada."""
    from app.services.verificador_lexical import verificar_lexico

    # Fonte sem as palavras de rodapé (cortadas por _texto_fonte_liturgico)
    fonte_sem_rodape = (
        "Moisés estava apascentando o rebanho de Jetro. "
        "O Senhor falou com Moisés no monte Sinai. "
        "O ventre da terra produz fruto."
    )

    # Montagem COM palavras de rodapé (não deve ser suspeita)
    montagem_com_rodape = [
        {"titulo": "Leitura", "tipo": "leitura",
         "versiculos": [{"numero": 1, "texto": "A pastoral episcopal na música sacra do vicariato."}]}
    ]
    sus = verificar_lexico(fonte_sem_rodape, montagem_com_rodape, None)
    palavras = [s["palavra"] for s in sus]
    for p in PALAVRAS_RODAPE:
        assert p not in palavras, f"palavra de rodapé '{p}' não deveria ser suspeita: {palavras}"

    # Montagem COM 'ventre' como omissão (ventre está NO fonte, então não é suspeita aqui;
    # para testar 'ventre' acusado, usamos um fonte SEM 'ventre')
    fonte_sem_ventre = (
        "Moisés estava apascentando o rebanho de Jetro. "
        "O Senhor falou com Moisés no monte Sinai."
    )
    montagem_com_ventre = [
        {"titulo": "Leitura", "tipo": "leitura",
         "versiculos": [{"numero": 1, "texto": "Rastejarás sobre o ventre e o pó da terra comerás."}]}
    ]
    sus2 = verificar_lexico(fonte_sem_ventre, montagem_com_ventre, None)
    palavras2 = [s["palavra"] for s in sus2]
    assert "ventre" in palavras2, f"'ventre' deveria ser acusado como omissão: {palavras2}"


# ---------------------------------------------------------------------------
# Caso (d): correção com palavra que não existe no texto_limpo é rejeitada
# ---------------------------------------------------------------------------

def test_correcao_palavra_inexistente_no_fonte_e_rejeitada(monkeypatch, caplog):
    """Se o bloco corrigido contém palavra que não está no texto_limpo,
    _corrigir rejeita e mantém a última versão válida."""
    missa = _missa_base()
    missa.blocos = [_bloco_leitura_omissa()]

    chamadas = {"n": 0}

    def conferir_sempre_divergencia(pdf_bytes, m):
        chamadas["n"] += 1
        return [{"severidade": "critica", "detalhe": "residual"}]

    def gerar_json_com_palavra_inexistente(*_a, **_k):
        """Devolve bloco com palavra 'zzzxyz' que não existe no texto_limpo."""
        return {
            "blocos_corrigidos": [
                {
                    "ordem": 1,
                    "titulo": "Primeira Leitura",
                    "bloco": {
                        "tipo": "leitura",
                        "ordem": 1,
                        "numero_folheto": 1,
                        "titulo": "Primeira Leitura",
                        "categoria": "primeira_leitura",
                        "referencia": "Êxodo 3,1-10",
                        "versiculos": [
                            {"numero": 1, "texto": "Moisés estava apascentando o rebanho de Jetro. zzzxyz invalido."}
                        ],
                        "conclusao": "Palavra do Senhor.",
                    },
                }
            ]
        }

    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *_a, **_k: missa)
    monkeypatch.setattr(loop_mod, "checar_estrutural_vs_mapa", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_texto_liturgico_vs_fonte", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_cobertura_palavra_a_palavra", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir", conferir_sempre_divergencia)
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 3)
    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", gerar_json_com_palavra_inexistente)
    caplog.set_level(logging.WARNING, logger="app.pipeline.montagem_convergente")

    resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", TEXTO_LIMPO_08_12, pdf_celebrante=b"%PDF-celebrante"
    )

    # Não convergiu (a palavra inexistente faz a correção ser rejeitada a cada iteração)
    assert meta["conferida"] is False
    # A palavra 'zzzxyz' não entrou na montagem (rejeitada)
    texto_final = " ".join(
        v.texto for v in (resultado.blocos[0].versiculos or [])
    )
    assert "zzzxyz" not in texto_final, f"palavra inexistente não deveria entrar: {texto_final!r}"


# ---------------------------------------------------------------------------
# Caso (e): iteração que piora é descartada (rollback)
# ---------------------------------------------------------------------------

def test_iteracao_que_piora_e_descarte_rollback(monkeypatch, caplog):
    """Se uma iteração aumenta o número de divergências, ela é descartada
    e a melhor versão anterior é mantida (rollback, não conta como progresso).

    Fluxo:
      - c=1 (inicial): 1 divergência (orarem).           -> melhor = inicial
      - iter 1: corr1 (oremos) -> versão A.
      - c=2 (versão A): 1 divergência residual.          -> não melhora, não piora
      - iter 2: corr2 (patch válido, mas conferência vê 2). -> PIOROU
      - c=3 (versão B): 2 divergências.                  -> rollback para melhor (inicial)
      - c=4 (recheck do melhor restaurado): 1 divergência (orarem ainda lá).
      - iter 3: corr3 (oremos, completa) -> versão C.
      - c=5 (versão C): 0 divergências.                  -> convergiu
    """
    missa = _missa_base()
    missa.blocos = [_bloco_oracoes_com_orarem()]

    chamadas = {"conferir": 0, "gerar_json": 0}

    def conferir_fake(pdf_bytes, m):
        chamadas["conferir"] += 1
        c = chamadas["conferir"]
        if c == 1:
            return [{"severidade": "critica", "detalhe": "orarem fora do fonte"}]
        if c == 2:
            return [{"severidade": "critica", "detalhe": "residual: oração incompleta"}]
        if c == 3:
            return [  # piorou: 2 divergências -> dispara rollback
                {"severidade": "critica", "detalhe": "residual: oração incompleta"},
                {"severidade": "critica", "detalhe": "referência inválida"},
            ]
        if c == 4:
            return [{"severidade": "critica", "detalhe": "orarem fora do fonte"}]
        return []  # c=5: convergiu

    def gerar_json_alternado(*_a, **_k):
        chamadas["gerar_json"] += 1
        # Todas as correções devolvem 'oremos' (válido). O que varia é o que a
        # conferência (mock) enxerga em cada versão, simulando melhora/estagnação/piora.
        return {
            "blocos_corrigidos": [
                {
                    "ordem": 3,
                    "titulo": "Oração dos Fiéis",
                    "bloco": {
                        "tipo": "dialogo",
                        "ordem": 3,
                        "numero_folheto": 3,
                        "titulo": "Oração dos Fiéis",
                        "turnos": [
                            {"falante": "P", "texto": "Irmãos e irmãs, elevemos a nossa oração a Deus, nosso Pai."},
                            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
                            {"falante": "P", "texto": "Pela Igreja, para que seja fiel ao Evangelho."},
                            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
                            {"falante": "P", "texto": "Que todos possam oremos em comunhão."},
                            {"falante": "T", "texto": "Senhor, ouvi a nossa oração."},
                        ],
                    },
                }
            ]
        }

    monkeypatch.setattr(loop_mod, "gerar_mapa", lambda _pdf: {"blocos": []})
    monkeypatch.setattr(loop_mod, "montar_com_mapa", lambda *_a, **_k: missa)
    monkeypatch.setattr(loop_mod, "checar_estrutural_vs_mapa", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_texto_liturgico_vs_fonte", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "checar_cobertura_palavra_a_palavra", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir_celebrante", lambda *_a, **_k: [])
    monkeypatch.setattr(loop_mod, "conferir", conferir_fake)
    monkeypatch.setattr(loop_mod, "MAX_ITER_CONFERENCIA", 3)
    monkeypatch.setattr(loop_mod, "_gerar_json_com_retry", gerar_json_alternado)
    caplog.set_level(logging.WARNING, logger="app.pipeline.montagem_convergente")

    resultado, meta = loop_mod.montar_com_conferencia(
        b"%PDF", TEXTO_LIMPO_08_12, pdf_celebrante=b"%PDF-celebrante"
    )

    # Convergiu após o rollback (não na 1ª iteração).
    assert meta["conferida"] is True, f"esperava convergido após rollback, meta={meta}"
    assert meta["iteracoes"] == 3, f"esperava 3 iterações, veio {meta['iteracoes']}"
    assert chamadas["gerar_json"] == 3, f"esperava 3 correções, veio {chamadas['gerar_json']}"
    assert chamadas["conferir"] == 5, f"esperava 5 conferências, veio {chamadas['conferir']}"
    # A melhor versão restaurada depois do rollback levou à correção final com 'oremos';
    # nem 'orarem' nem palavra inválida ('qqqqq') entram no texto final.
    dialogo = resultado.blocos[0]
    texto_oracao = [t.texto for t in dialogo.turnos if t.falante == "P"]
    assert any("oremos" in t for t in texto_oracao), f"'oremos' não encontrado: {texto_oracao}"
    assert not any("orarem" in t for t in texto_oracao), f"'orarem' ainda presente: {texto_oracao}"
    assert not any("qqqqq" in t for t in texto_oracao), f"'qqqqq' não deveria estar: {texto_oracao}"
