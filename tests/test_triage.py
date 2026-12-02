"""Testes da triagem (conciliacao/triage.py) e das regras usadas por ela."""

import datetime as dt
import itertools
from decimal import Decimal
from pathlib import Path

import pytest

from conciliacao.models import Bank, BankTransaction, CrmRecord
from conciliacao.reader import read_chase, read_crm, read_itau
from conciliacao.rules import REVERSAL_WORDS, is_repasse, is_reversal, narrow
from conciliacao.triage import triage_crm, triage_transactions

DADOS = Path(__file__).resolve().parent.parent / "dados"
TODAY = dt.date(2026, 12, 1)


def tx(line, amount, description, day=10, source=Bank.ITAU, bank_type=None):
    return BankTransaction(
        source=source, line=line, date=dt.date(2026, 10, day), description=description,
        amount=Decimal(amount) if amount is not None else None,
        currency="BRL" if source is Bank.ITAU else "USD", bank_type=bank_type,
    )


def crm(id, finance_name):
    return CrmRecord(
        id=id, line=2, finance_name=finance_name, opportunity="OP-1", payer="Fulano",
        date=dt.date(2026, 10, 1), amount=Decimal("100.00"), currency="BRL",
        payment_type="PIX", bank=Bank.ITAU,
    )


# ------------------------------------------------------------------- regras


@pytest.mark.parametrize("description, amount, expected", [
    ("ESTORNO TED GUSTAVO R PEREIRA", "-9100.00", True),
    ("DEVOLUÇÃO PIX FULANO", "-50.00", True),          # acento: normalizado
    ("WIRE REVERSAL ORG: ACME", "-10.00", True),
    ("TARIFA PACOTE SERVICOS", "-89.90", False),       # negativo, mas não é estorno
    ("MONTHLY SERVICE FEE", "-15.00", False),
    ("ESTORNO TED FULANO", "100.00", False),           # positivo nunca é estorno
])
def test_is_reversal(description, amount, expected):
    assert is_reversal(tx(2, amount, description)) is expected


def test_reversal_words_is_a_list():
    assert isinstance(REVERSAL_WORDS, list) and "ESTORNO" in REVERSAL_WORDS


@pytest.mark.parametrize("finance_name, expected", [
    ("REPASSE fornecedor - Beatriz Rocha", True),
    ("Repasse ao hotel", True),
    ("Recebimento - Beatriz Rocha", False),
    ("Recebimento - Repassetur Ltda", False),          # palavra inteira, não pedaço
])
def test_is_repasse(finance_name, expected):
    assert is_repasse(crm("F1", finance_name)) is expected


def test_narrow_ignores_filter_that_empties_the_list():
    assert narrow([1, 2, 3], lambda n: n > 1) == [2, 3]
    assert narrow([1, 2, 3], lambda n: n > 9) == [1, 2, 3]


# ------------------------------------------------------- triagem do extrato


def test_real_files():
    txs = itertools.chain(
        read_itau(DADOS / "extrato_itau_out2026.csv", issues=[], today=TODAY),
        read_chase(DADOS / "extrato_chase_oct2026.csv", issues=[], today=TODAY),
    )
    result = triage_transactions(txs)

    itau_credits = [c.line for c in result.credits if c.source is Bank.ITAU]
    chase_credits = [c.line for c in result.credits if c.source is Bank.CHASE]
    assert itau_credits == [3, 5, 6, 7, 8, 9, 10, 11, 13, 15, 16, 17, 18]  # sem a 12
    assert chase_credits == [2, 3, 4, 5]

    reasons = {(d.item.source, d.item.line): d.reason for d in result.discarded}
    assert "saldo" in reasons[(Bank.ITAU, 2)]
    assert "tarifa" in reasons[(Bank.ITAU, 4)]
    assert "anula o crédito da linha 12" in reasons[(Bank.ITAU, 14)]
    assert "anulado pelo estorno da linha 14" in reasons[(Bank.ITAU, 12)]
    assert "saldo" in reasons[(Bank.ITAU, 19)]
    assert "tarifa" in reasons[(Bank.CHASE, 6)]


def test_reversal_cancels_credit_before_it_not_same_day_after():
    # Caso Gustavo: o crédito igual DEPOIS do estorno (mesmo dia) não pode ser anulado.
    result = triage_transactions([
        tx(12, "9100.00", "TED GUSTAVO R PEREIRA OP-10288", day=21),
        tx(14, "-9100.00", "ESTORNO TED GUSTAVO R PEREIRA", day=23),
        tx(15, "9100.00", "TED GUSTAVO R PEREIRA OP-10288", day=23),
    ])
    assert [c.line for c in result.credits] == [15]


def test_fee_does_not_cancel_credit_of_same_amount():
    result = triage_transactions([
        tx(2, "89.90", "PIX RECEBIDO FULANO"),
        tx(3, "-89.90", "TARIFA PACOTE SERVICOS"),
    ])
    assert [c.line for c in result.credits] == [2]
    assert "tarifa" in result.discarded[0].reason


def test_reversal_without_credit_is_reported():
    result = triage_transactions([tx(2, "-500.00", "ESTORNO PIX FULANO")])
    assert result.credits == []
    assert "sem crédito correspondente" in result.discarded[0].reason


def test_reversal_requires_exact_amount():
    result = triage_transactions([
        tx(2, "500.00", "PIX RECEBIDO FULANO"),
        tx(3, "-499.00", "ESTORNO PIX FULANO"),
    ])
    assert [c.line for c in result.credits] == [2]


def test_reversal_prefers_name_over_most_recent():
    result = triage_transactions([
        tx(2, "500.00", "PIX RECEBIDO MARIA SOUZA", day=1),
        tx(3, "500.00", "PIX RECEBIDO JOAO LIMA", day=2),   # mais recente, outro nome
        tx(4, "-500.00", "ESTORNO PIX MARIA SOUZA", day=3),
    ])
    assert [c.line for c in result.credits] == [3]


def test_reversal_takes_most_recent_when_identical():
    result = triage_transactions([
        tx(2, "500.00", "PIX RECEBIDO MARIA SOUZA", day=1),
        tx(3, "500.00", "PIX RECEBIDO MARIA SOUZA", day=2),
        tx(4, "-500.00", "ESTORNO PIX MARIA SOUZA", day=3),
    ])
    assert [c.line for c in result.credits] == [2]


def test_one_credit_cannot_be_cancelled_twice():
    result = triage_transactions([
        tx(2, "500.00", "PIX RECEBIDO MARIA SOUZA"),
        tx(3, "-500.00", "ESTORNO PIX MARIA SOUZA"),
        tx(4, "-500.00", "ESTORNO PIX MARIA SOUZA"),
    ])
    assert result.credits == []
    assert "sem crédito correspondente" in result.discarded[1].reason


def test_reversal_only_within_same_bank():
    result = triage_transactions([
        tx(2, "500.00", "WIRE INCOMING ORG: ACME", source=Bank.CHASE, bank_type="CREDIT"),
        tx(3, "-500.00", "ESTORNO TED ACME"),                 # Itaú
    ])
    assert [c.line for c in result.credits] == [2]


@pytest.mark.parametrize("amount, bank_type", [("-10.00", "CREDIT"), ("10.00", "DEBIT")])
def test_chase_type_inconsistent_with_sign(amount, bank_type):
    result = triage_transactions([tx(2, amount, "X", source=Bank.CHASE, bank_type=bank_type)])
    assert result.credits == []
    assert "inconsistência" in result.discarded[0].reason


def test_zero_amount_is_discarded():
    result = triage_transactions([tx(2, "0.00", "PIX RECEBIDO FULANO")])
    assert result.credits == [] and "zero" in result.discarded[0].reason


# ---------------------------------------------------------- triagem do CRM


def test_crm_real_file_removes_repasse():
    result = triage_crm(read_crm(DADOS / "crm_financeiros_zoho.csv", issues=[], today=TODAY))
    assert len(result.records) == 18
    assert [d.item.id for d in result.discarded] == ["F008"]
    assert "REPASSE" in result.discarded[0].reason
