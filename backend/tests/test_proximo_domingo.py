"""Regras do próximo domingo nos endpoints /missa/proxima e /missa/agenda.

A home só pode exibir a missa do próximo domingo (hoje se hoje for domingo),
nunca uma posterior. Quando nenhum folheto está publicável no intervalo
[hoje, prox_dom], retorna montada=False com a data do próximo domingo.
"""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pytest

import app.api.routes as routes


# ---------------------------------------------------------------------------
# Fixture de revisão aprovada pelo Gauntlet (faz missa_publicavel devolver True)
# ---------------------------------------------------------------------------
_REVISAO_OK = {
    "conferencia": {
        "conferida": True,
        "divergencias_restantes": [],
        "contrato": {
            "referencia": "PDF oficial",
            "metrica": "zero diverg",
            "limite_iteracoes": 1,
            "papeis": {"construtor": "c", "critico": "r", "referencia": "f"},
            "fora_do_escopo": [],
        },
    }
}


def _missa(data, celebracao="Missa", categoria=None, publicavel=True, missa_id=1):
    """Constrói uma Missa falsa. publicavel=False => revisao_json None/blocos vazios."""
    return SimpleNamespace(
        id=missa_id,
        data=data,
        celebracao=celebracao,
        categoria=categoria,
        status_processamento="concluido",
        revisao_json=_REVISAO_OK if publicavel else None,
        blocos=[SimpleNamespace()] if publicavel else [],
    )


def _fixar_hoje(dia: date):
    """Substitui _agora_brasilia para retornar sempre `dia` à meia-noite."""
    routes._agora_brasilia = lambda: datetime(dia.year, dia.month, dia.day)


class _UsuarioFake:
    id = 1


# ---------------------------------------------------------------------------
# Fake de banco de dados que aplica os filtros de data/status da consulta
# ---------------------------------------------------------------------------
import operator as _op


def _satisfez(expr, linha):
    col = getattr(expr.left, "key", None)
    if col is None:
        return True
    valor = getattr(linha, col, None)
    alvo = getattr(expr.right, "value", expr.right)  # BindParameter encapsula o valor real
    nome = getattr(expr.operator, "__name__", str(expr.operator))
    mapa = {
        "eq": lambda a, b: a == b,
        "ne": lambda a, b: a != b,
        "lt": lambda a, b: a < b,
        "le": lambda a, b: a <= b,
        "gt": lambda a, b: a > b,
        "ge": lambda a, b: a >= b,
    }
    func = mapa.get(nome)
    if func is None:
        return True
    return func(valor, alvo)


class _QueryFake:
    def __init__(self, linhas):
        self.linhas = linhas
        self.criterios = []

    def filter(self, *exprs):
        self.criterios.extend(exprs)
        return self

    def order_by(self, *args, **kwargs):
        return self

    def all(self):
        selecionadas = [
            l for l in self.linhas if all(_satisfez(e, l) for e in self.criterios)
        ]
        selecionadas.sort(key=lambda l: l.data)
        return selecionadas


class _DbFake:
    def __init__(self, linhas):
        self.linhas = linhas

    def query(self, modelo):
        return _QueryFake(self.linhas)


@pytest.fixture(autouse=True)
def _restaura_agora():
    original = routes._agora_brasilia
    yield
    routes._agora_brasilia = original


# ---------------------------------------------------------------------------
# Datas de referência
# ---------------------------------------------------------------------------
DOMINGO_29_11 = date(2026, 11, 29)  # domingo
DOMINGO_06_12 = date(2026, 12, 6)  # domingo seguinte


def _duas_missas_prontas():
    return [
        _missa(DOMINGO_29_11, celebracao="29/11 Domingo", missa_id=1),
        _missa(DOMINGO_06_12, celebracao="06/12 Domingo", missa_id=2),
    ]


# ---------------------------------------------------------------------------
# /missa/proxima
# ---------------------------------------------------------------------------
def test_proxima_retorna_primeiro_domingo_dentro_do_intervalo():
    """29/11 e 06/12 prontas -> retorna 29/11 (o proximo domingo), nunca 06/12."""
    hoje = date(2026, 11, 28)  # sabado; prox_dom = 29/11
    _fixar_hoje(hoje)
    db = _DbFake(_duas_missas_prontas())

    resposta = routes.missa_proxima(db=db)

    assert resposta["montada"] is True
    assert resposta["data"] == DOMINGO_29_11.isoformat()
    assert resposta["celebracao"] == "29/11 Domingo"
    assert resposta["categoria"] is None


def test_proxima_somente_domingo_seguinte_retorna_nao_montada():
    """Só 06/12 pronta -> fora do intervalo [28/11, 29/11]; montada False com 29/11."""
    hoje = date(2026, 11, 28)
    _fixar_hoje(hoje)
    db = _DbFake([_missa(DOMINGO_06_12, celebracao="06/12 Domingo", missa_id=2)])

    resposta = routes.missa_proxima(db=db)

    assert resposta["montada"] is False
    assert resposta["data"] == DOMINGO_29_11.isoformat()
    assert resposta["celebracao"] is None
    assert resposta["categoria"] is None


def test_proxima_hoje_e_domingo_retorna_hoje():
    """Hoje e domingo (29/11) e esta pronto -> retorna 29/11 (proximo domingo = hoje)."""
    hoje = DOMINGO_29_11
    _fixar_hoje(hoje)
    db = _DbFake([_missa(DOMINGO_29_11, celebracao="29/11 Domingo")])

    resposta = routes.missa_proxima(db=db)

    assert resposta["montada"] is True
    assert resposta["data"] == DOMINGO_29_11.isoformat()


def test_proxima_ignora_missa_fora_do_intervalo():
    """Missa pronta depois do proximo domingo nao e considerada."""
    hoje = date(2026, 11, 28)
    _fixar_hoje(hoje)
    db = _DbFake([_missa(DOMINGO_06_12, celebracao="06/12 Domingo")])

    resposta = routes.missa_proxima(db=db)

    assert resposta["montada"] is False
    assert resposta["data"] == DOMINGO_29_11.isoformat()


# ---------------------------------------------------------------------------
# /missa/agenda
# ---------------------------------------------------------------------------
def test_agenda_retorna_primeiro_domingo_dentro_do_intervalo():
    """29/11 e 06/12 prontas -> agenda.proxima = 29/11 montada."""
    hoje = date(2026, 11, 28)
    _fixar_hoje(hoje)
    db = _DbFake(_duas_missas_prontas())

    resposta = routes.missa_agenda(db=db, usuario=_UsuarioFake())

    proxima = resposta["proxima"]
    assert proxima["montada"] is True
    assert proxima["data"] == DOMINGO_29_11.isoformat()


def test_agenda_somente_domingo_seguinte_retorna_nao_montada():
    """Só 06/12 pronta -> agenda.proxima montada False com data 29/11."""
    hoje = date(2026, 11, 28)
    _fixar_hoje(hoje)
    db = _DbFake([_missa(DOMINGO_06_12, celebracao="06/12 Domingo")])

    resposta = routes.missa_agenda(db=db, usuario=_UsuarioFake())

    proxima = resposta["proxima"]
    assert proxima["montada"] is False
    assert proxima["data"] == DOMINGO_29_11.isoformat()
    assert proxima["celebracao"] is None


# ---------------------------------------------------------------------------
# Solenidade entre semana dentro do intervalo
# ---------------------------------------------------------------------------
def test_solenidade_entre_semana_dentro_do_intervalo_eh_retornada():
    """Solenidade num dia util entre hoje e prox_dom e retornada (esta no intervalo)."""
    hoje = date(2026, 11, 25)  # quarta-feira; prox_dom = 29/11
    _fixar_hoje(hoje)
    solenidade = _missa(date(2026, 11, 26), celebracao="Solenidade", missa_id=1)
    fora = _missa(DOMINGO_06_12, celebracao="06/12", missa_id=2)
    db = _DbFake([fora, solenidade])  # ordem embarcada: testa ordenacao por data

    resposta = routes.missa_proxima(db=db)

    assert resposta["montada"] is True
    assert resposta["data"] == date(2026, 11, 26).isoformat()
    assert resposta["celebracao"] == "Solenidade"
