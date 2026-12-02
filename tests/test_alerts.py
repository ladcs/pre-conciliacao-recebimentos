"""Testes dos alertas (conciliacao/alerts.py)."""

import datetime as dt
import itertools
from decimal import Decimal
from pathlib import Path

import pytest

from conciliacao.alerts import AlertType, Severity, build_alerts
from conciliacao.conciliator import conciliate
from conciliacao.models import Bank, BankTransaction, CrmRecord
from conciliacao.reader import IssueAction, ReadIssue, read_chase, read_crm, read_itau
from conciliacao.triage import triage_crm, triage_transactions

DADOS = Path(__file__).resolve().parent.parent / "dados"
TODAY = dt.date(2026, 12, 1)
ATTENTION, INFO = Severity.ATTENTION, Severity.INFO

_line = itertools.count(2)


def tx(amount, description, day=10, source=Bank.ITAU):
    return BankTransaction(
        source=source, line=next(_line), date=dt.date(2026, 10, day), description=description,
        amount=Decimal(amount) if amount is not None else None,
        currency="BRL" if source is Bank.ITAU else "USD", bank_type=None,
    )


def rec(id, amount, payer, finance_name=None, currency="BRL", bank=Bank.ITAU, day=10):
    return CrmRecord(
        id=id, line=2, finance_name=finance_name or f"Recebimento - {payer}",
        opportunity="OP-1", payer=payer, date=dt.date(2026, 10, day), amount=Decimal(amount),
        currency=currency, payment_type="PIX", bank=bank,
    )


def alerts_for(transactions, records, issues=()):
    bank = triage_transactions(transactions)
    crm = triage_crm(records)
    out = conciliate(bank.credits, crm.records, [d.item for d in crm.discarded])
    return build_alerts(issues, bank, crm, out)


def of_type(alerts, type_):
    return [a for a in alerts if a.type is type_]


# ------------------------------------------------------------- dados reais


@pytest.fixture(scope="module")
def real_alerts():
    issues = []
    bank = triage_transactions(itertools.chain(
        read_itau(DADOS / "extrato_itau_out2026.csv", issues=issues, today=TODAY),
        read_chase(DADOS / "extrato_chase_oct2026.csv", issues=issues, today=TODAY),
    ))
    crm = triage_crm(read_crm(DADOS / "crm_financeiros_zoho.csv", issues=issues, today=TODAY))
    out = conciliate(bank.credits, crm.records, [d.item for d in crm.discarded])
    return build_alerts(issues, bank, crm, out)


def test_real_attention_alerts(real_alerts):
    attention = {(a.type, a.source, a.reference) for a in real_alerts if a.severity is ATTENTION}
    assert attention == {
        (AlertType.DUPLICATE, "crm", "F018"),            # Andes Travel
        (AlertType.CURRENCY, "crm", "F014"),             # Marcos, EUR no Itaú
        (AlertType.REPASSE_ONLY, "itau", "10"),          # Beatriz
        (AlertType.REVERSAL, "itau", "14"),              # estorno do Gustavo
        (AlertType.REVERSAL, "itau", "12"),              # crédito estornado
    }


def test_real_info_alerts(real_alerts):
    info = {(a.source, a.reference) for a in real_alerts if a.severity is INFO}
    assert info == {("itau", "2"), ("itau", "4"), ("itau", "19"), ("chase", "6"), ("crm", "F008")}


def test_real_currency_alert_mentions_unmatched_credit(real_alerts):
    [alert] = of_type(real_alerts, AlertType.CURRENCY)
    assert "EUR" in alert.reason and "Itaú" in alert.reason and "linha 18" in alert.reason


def test_attention_comes_before_info(real_alerts):
    severities = [a.severity for a in real_alerts]
    assert severities == sorted(severities, key=lambda s: s is not ATTENTION)


# -------------------------------------------------------------- duplicidade


def test_identical_records_are_duplicates():
    alerts = alerts_for([], [rec("F17", "5000", "Andes Travel LLC"),
                             rec("F18", "5000", "Andes Travel LLC")])
    [dup] = of_type(alerts, AlertType.DUPLICATE)
    assert dup.reference == "F18" and "F17" in dup.reason


def test_different_finance_name_is_not_duplicate():
    # Caso Lucas: mesma oportunidade, pagador, valor e data; hotel x aéreo.
    alerts = alerts_for([], [
        rec("F5", "3000", "Lucas Oliveira", "Recebimento - Lucas Oliveira - Hotel"),
        rec("F6", "3000", "Lucas Oliveira", "Recebimento - Lucas Oliveira - Aéreo"),
    ])
    assert of_type(alerts, AlertType.DUPLICATE) == []


def test_three_copies_give_two_alerts():
    records = [rec(f"F{i}", "100", "Ana Souza") for i in range(3)]
    assert len(of_type(alerts_for([], records), AlertType.DUPLICATE)) == 2


def test_duplicate_ignores_accent_and_case():
    alerts = alerts_for([], [rec("F1", "100", "João Silva"), rec("F2", "100", "JOAO SILVA")])
    assert len(of_type(alerts, AlertType.DUPLICATE)) == 1


# -------------------------------------------------------------------- moeda


def test_record_currency_different_from_bank_account():
    alerts = alerts_for([], [rec("F14", "4400", "Marcos Vieira", currency="EUR")])
    [alert] = of_type(alerts, AlertType.CURRENCY)
    assert alert.reference == "F14" and alert.severity is ATTENTION


def test_chase_record_in_usd_is_fine():
    alerts = alerts_for([], [rec("F1", "100", "Emily Davis", currency="USD", bank=Bank.CHASE)])
    assert of_type(alerts, AlertType.CURRENCY) == []


# ------------------------------------------------------------------ REPASSE


def test_credit_whose_only_record_is_repasse():
    credit = tx("7200.00", "PIX RECEBIDO BEATRIZ ROCHA")
    alerts = alerts_for([credit], [rec("F8", "7200", "Beatriz Rocha", "REPASSE fornecedor")])
    [alert] = of_type(alerts, AlertType.REPASSE_ONLY)
    assert alert.reference == str(credit.line) and "F8" in alert.reason


def test_no_repasse_alert_when_payer_has_other_record():
    credit = tx("7200.00", "PIX RECEBIDO BEATRIZ ROCHA")
    alerts = alerts_for([credit], [
        rec("F8", "7200", "Beatriz Rocha", "REPASSE fornecedor"),
        rec("F9", "100", "Beatriz Rocha", day=1),          # outro registro, outro valor
    ])
    assert of_type(alerts, AlertType.REPASSE_ONLY) == []


# ------------------------------------------------------------ acima do CRM


def test_bank_amount_above_crm():
    credit = tx("1005.00", "PIX RECEBIDO ANA SOUZA")
    alerts = alerts_for([credit], [rec("F1", "1000", "Ana Souza")])
    [alert] = of_type(alerts, AlertType.ABOVE_CRM)
    assert "F1" in alert.reason and "1.005,00" in alert.reason


def test_no_above_crm_alert_for_other_payer():
    credit = tx("1005.00", "PIX RECEBIDO ANA SOUZA")
    alerts = alerts_for([credit], [rec("F1", "1000", "Bia Lima")])
    assert of_type(alerts, AlertType.ABOVE_CRM) == []


# ------------------------------------------------------- leitura e triagem


def test_read_issues_become_attention_alerts():
    issues = [
        ReadIssue("x.csv", 7, IssueAction.SKIPPED, "valor inválido: 'abc'", "a;b;abc"),
        ReadIssue("x.csv", 9, IssueAction.DATE_SWAPPED, "data corrigida", "10/25/2026;..."),
    ]
    alerts = alerts_for([], [], issues)
    assert [(a.type, a.reference, a.severity) for a in alerts] == [
        (AlertType.READ_SKIPPED, "7", ATTENTION),
        (AlertType.READ_DATE_SWAPPED, "9", ATTENTION),
    ]


def test_orphan_reversal_is_attention():
    alerts = alerts_for([tx("-500.00", "ESTORNO PIX FULANO")], [])
    [alert] = of_type(alerts, AlertType.REVERSAL)
    assert alert.severity is ATTENTION and "sem crédito" in alert.reason


def test_fee_and_balance_are_info():
    alerts = alerts_for([tx(None, "SALDO ANTERIOR"), tx("-89.90", "TARIFA")], [])
    assert {a.severity for a in alerts} == {INFO}
