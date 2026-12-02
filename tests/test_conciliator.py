"""Testes do conciliador (conciliacao/conciliator.py)."""

import datetime as dt
import itertools
from decimal import Decimal
from pathlib import Path

import pytest

from conciliacao.conciliator import Classification, conciliate
from conciliacao.models import Bank, BankTransaction, CrmRecord
from conciliacao.reader import read_chase, read_crm, read_itau
from conciliacao.triage import triage_crm, triage_transactions

DADOS = Path(__file__).resolve().parent.parent / "dados"
TODAY = dt.date(2026, 12, 1)
YES, PARTIAL, NO = Classification.YES, Classification.PARTIAL, Classification.NO

_line = itertools.count(2)


def tx(amount, description, day=10, month=10, currency="BRL"):
    return BankTransaction(
        source=Bank.ITAU, line=next(_line), date=dt.date(2026, month, day),
        description=description, amount=Decimal(amount), currency=currency, bank_type=None,
    )


def rec(id, amount, payer, day=10, month=10, opportunity="OP-1", payment_type="PIX",
        currency="BRL"):
    return CrmRecord(
        id=id, line=2, finance_name=f"Recebimento - {payer}", opportunity=opportunity,
        payer=payer, date=dt.date(2026, month, day), amount=Decimal(amount),
        currency=currency, payment_type=payment_type, bank=Bank.ITAU,
    )


def run(credits, records, excluded=()):
    out = conciliate(credits, records, excluded)
    return out, {id(r.credit): r for r in out.results}


# ----------------------------------------------------- dados reais (ponta a ponta)


@pytest.fixture(scope="module")
def real():
    bank = triage_transactions(itertools.chain(
        read_itau(DADOS / "extrato_itau_out2026.csv", issues=[], today=TODAY),
        read_chase(DADOS / "extrato_chase_oct2026.csv", issues=[], today=TODAY),
    ))
    crm = triage_crm(read_crm(DADOS / "crm_financeiros_zoho.csv", issues=[], today=TODAY))
    out = conciliate(bank.credits, crm.records, [d.item for d in crm.discarded])
    by_line = {(r.credit.source, r.credit.line): r for r in out.results}
    return out, by_line


@pytest.mark.parametrize("source, line, classification, ids, reason", [
    (Bank.ITAU, 3, YES, ["F001"], "nome do pagador"),
    (Bank.ITAU, 5, YES, ["F002"], "oportunidade 10245"),
    (Bank.ITAU, 6, YES, ["F003"], "0,83% abaixo"),
    (Bank.ITAU, 7, NO, [], "outro mês (09/2026)"),            # Carla
    (Bank.ITAU, 8, PARTIAL, ["F005", "F006"], "split"),        # Lucas
    (Bank.ITAU, 9, PARTIAL, ["F007"], "parcelamento"),         # Fernanda 1/2
    (Bank.ITAU, 10, NO, [], "REPASSE"),                        # Beatriz
    (Bank.ITAU, 11, PARTIAL, [], "empate entre F009, F010"),   # depósito
    (Bank.ITAU, 13, PARTIAL, ["F007"], "parcelamento"),        # Fernanda 2/2
    (Bank.ITAU, 15, YES, ["F011"], "oportunidade 10288"),      # Gustavo, após estorno
    (Bank.ITAU, 16, NO, [], "4,44% abaixo"),                   # Helena
    (Bank.ITAU, 17, YES, ["F013"], "nome do pagador"),         # SILVA J P
    (Bank.ITAU, 18, NO, [], "moeda diferente"),                # Marcos (EUR)
    (Bank.CHASE, 2, YES, ["F015"], "oportunidade 10301"),
    (Bank.CHASE, 3, YES, ["F016"], "0,29% abaixo"),
    (Bank.CHASE, 4, PARTIAL, [], "empate entre F017, F018"),   # Andes (duplicado)
    (Bank.CHASE, 5, NO, [], "nenhum registro no CRM"),         # Kim
])
def test_real_data(real, source, line, classification, ids, reason):
    _, by_line = real
    result = by_line[(source, line)]
    assert result.classification is classification
    assert result.crm_ids == ids
    assert reason in result.reason


def test_real_data_one_result_per_credit_and_unmatched(real):
    out, _ = real
    assert len(out.results) == 17
    assert [r.id for r in out.unmatched_records] == [
        "F004", "F009", "F010", "F012", "F014", "F017", "F018", "F019",
    ]


# ------------------------------------------------------------ casamento simples


def test_match_marks_both_as_used():
    credit = tx("100.00", "PIX RECEBIDO ANA SOUZA")
    record = rec("F1", "100.00", "Ana Souza")
    run([credit], [record])
    assert credit.is_used and record.is_used


def test_record_used_only_once():
    a = tx("100.00", "PIX RECEBIDO ANA SOUZA", day=1)
    b = tx("100.00", "PIX RECEBIDO ANA SOUZA", day=2)
    _, res = run([a, b], [rec("F1", "100.00", "Ana Souza", day=1)])
    assert res[id(a)].crm_ids == ["F1"]
    assert res[id(b)].classification is NO
    assert "já usado" in res[id(b)].reason


def test_weak_evidence_is_partial():
    credit = tx("100.00", "DEP DINHEIRO AG 1")
    _, res = run([credit], [rec("F1", "100.00", "Ana Souza", payment_type="Depósito")])
    assert res[id(credit)].classification is PARTIAL
    assert "evidência fraca" in res[id(credit)].reason


def test_weaker_competitor_does_not_prevent_yes():
    credit = tx("100.00", "PIX RECEBIDO ANA SOUZA")
    _, res = run([credit], [rec("F1", "100.00", "Ana Souza"), rec("F2", "100.00", "Bia Lima")])
    assert res[id(credit)].classification is YES
    assert res[id(credit)].crm_ids == ["F1"]
    assert "evidência mais fraca: F2" in res[id(credit)].reason


def test_equally_strong_competitor_makes_partial():
    # Mesmo nome nos dois; o valor mais próximo escolhe, mas o outro concorre.
    credit = tx("99.50", "PIX RECEBIDO ANA SOUZA")
    _, res = run([credit], [rec("F1", "100.00", "Ana Souza"), rec("F2", "99.60", "Ana Souza")])
    assert res[id(credit)].classification is PARTIAL
    assert res[id(credit)].crm_ids == ["F2"]
    assert "evidência tão forte: F1" in res[id(credit)].reason


def test_tie_marks_nobody():
    credit = tx("100.00", "DEP DINHEIRO AG 1")
    a, b = rec("F1", "100.00", "Ana Souza"), rec("F2", "100.00", "Bia Lima")
    out, res = run([credit], [a, b])
    assert res[id(credit)].classification is PARTIAL and res[id(credit)].crm_ids == []
    assert not a.is_used and not b.is_used and not credit.is_used


@pytest.mark.parametrize("description, records", [
    # 0 oportunidade vence nome: F1 tem o nome, F2 tem a oportunidade citada
    ("PIX RECEBIDO ANA SOUZA REF OP77",
     [rec("F1", "100", "Ana Souza"), rec("F2", "100", "Bia Lima", opportunity="OP-77")]),
    # 1 nome vence tipo de pagamento
    ("PIX RECEBIDO BIA LIMA",
     [rec("F1", "100", "Ana Souza"), rec("F2", "100", "Bia Lima", payment_type="TED")]),
    # 2 tipo de pagamento (PIX) vence valor mais próximo
    ("PIX RECEBIDO",
     [rec("F1", "99.90", "Ana", payment_type="TED"), rec("F2", "100.00", "Bia")]),
    # 3 valor mais próximo vence data mais próxima
    ("PIX RECEBIDO",
     [rec("F1", "100.00", "Ana", day=10), rec("F2", "99.95", "Bia", day=1)]),
    # 4 data mais próxima
    ("PIX RECEBIDO",
     [rec("F1", "100", "Ana", day=1), rec("F2", "100", "Bia", day=9)]),
])
def test_tiebreak_order(description, records):
    credit = tx("99.90", description)
    _, res = run([credit], records)
    assert res[id(credit)].crm_ids == ["F2"]


def test_strong_evidence_goes_first_greedy_problem():
    # O crédito sem nome vem antes no extrato, mas não pode "roubar" o registro
    # do crédito que cita o nome.
    weak = tx("100.00", "DEP DINHEIRO AG 1", day=1)
    strong = tx("100.00", "PIX RECEBIDO ANA SOUZA", day=20)
    ana = rec("F1", "100.00", "Ana Souza", day=1)
    _, res = run([weak, strong], [ana])
    assert res[id(strong)].crm_ids == ["F1"] and res[id(strong)].classification is YES
    assert res[id(weak)].classification is NO


# -------------------------------------------------------------------- somas


def test_split_with_tolerance():
    credit = tx("5950.00", "TED LUCAS OLIVEIRA")
    _, res = run([credit], [rec("F5", "3000", "Lucas Oliveira"), rec("F6", "3000", "Lucas Oliveira")])
    assert res[id(credit)].classification is PARTIAL
    assert res[id(credit)].crm_ids == ["F5", "F6"]
    assert "abaixo (tarifa)" in res[id(credit)].reason


def test_split_above_tolerance_is_no():
    credit = tx("5900.00", "TED LUCAS OLIVEIRA")
    _, res = run([credit], [rec("F5", "3000", "Lucas Oliveira"), rec("F6", "3000", "Lucas Oliveira")])
    assert res[id(credit)].classification is NO


def test_split_requires_same_client():
    credit = tx("6000.00", "TED LUCAS OLIVEIRA")
    _, res = run([credit], [rec("F5", "3000", "Lucas Oliveira"), rec("F6", "3000", "Ana Souza")])
    assert res[id(credit)].classification is NO


def test_exact_single_match_wins_over_split():
    credit = tx("6000.00", "TED LUCAS OLIVEIRA")
    records = [rec("F5", "3000", "Lucas Oliveira"), rec("F6", "3000", "Lucas Oliveira"),
               rec("F99", "6000", "Lucas Oliveira")]
    out, res = run([credit], records)
    assert res[id(credit)].crm_ids == ["F99"]
    assert [r.id for r in out.unmatched_records] == ["F5", "F6"]


def test_weak_credit_does_not_steal_split_record():
    weak = tx("3000.00", "DEP DINHEIRO AG 1", day=1)
    lucas = tx("6000.00", "TED LUCAS OLIVEIRA", day=14)
    _, res = run([weak, lucas], [rec("F5", "3000", "Lucas Oliveira"), rec("F6", "3000", "Lucas Oliveira")])
    assert res[id(lucas)].crm_ids == ["F5", "F6"]
    assert res[id(weak)].classification is NO


def test_installment_with_tolerance():
    a = tx("9950.00", "PIX RECEBIDO FERNANDA LIMA", day=15)
    b = tx("9950.00", "PIX RECEBIDO FERNANDA LIMA", day=22)
    _, res = run([a, b], [rec("F7", "20000", "Fernanda Lima", day=15)])
    assert res[id(a)].classification is PARTIAL and res[id(a)].crm_ids == ["F7"]
    assert res[id(b)].crm_ids == ["F7"]
    assert f"linha {b.line}" in res[id(a)].reason


def test_installment_requires_name_in_both_credits():
    a = tx("10000.00", "PIX RECEBIDO FERNANDA LIMA", day=15)
    b = tx("10000.00", "PIX RECEBIDO OUTRA PESSOA", day=22)
    _, res = run([a, b], [rec("F7", "20000", "Fernanda Lima", day=15)])
    assert res[id(a)].classification is NO and res[id(b)].classification is NO


def test_installment_must_be_same_month():
    a = tx("10000.00", "PIX RECEBIDO FERNANDA LIMA", day=30, month=9)
    b = tx("10000.00", "PIX RECEBIDO FERNANDA LIMA", day=15)
    _, res = run([a, b], [rec("F7", "20000", "Fernanda Lima", day=15)])
    assert res[id(b)].classification is NO


# ---------------------------------------------------------------- motivo do Não


def test_no_match_explains_other_month():
    credit = tx("15000.00", "PIX RECEBIDO CARLA M SOUZA", day=12)
    _, res = run([credit], [rec("F4", "15000", "Carla Mendes Souza", day=28, month=9)])
    assert "F4" in res[id(credit)].reason and "outro mês" in res[id(credit)].reason


def test_no_match_explains_same_amount_without_name():
    credit = tx("777.00", "PIX RECEBIDO FULANO")
    _, res = run([credit], [rec("F1", "777.00", "Ciclano Beltrano", currency="USD")])
    assert "moeda diferente" in res[id(credit)].reason


def test_no_match_explains_repasse():
    credit = tx("7200.00", "PIX RECEBIDO BEATRIZ ROCHA")
    repasse = rec("F8", "7200", "Beatriz Rocha")
    _, res = run([credit], [], excluded=[repasse])
    assert "REPASSE" in res[id(credit)].reason


def test_no_match_without_any_related_record():
    credit = tx("8750.00", "WIRE INCOMING ORG: KIM NAKAMURA")
    _, res = run([credit], [rec("F1", "100", "Ana Souza")])
    assert "nenhum registro no CRM com o mesmo nome ou valor" in res[id(credit)].reason
