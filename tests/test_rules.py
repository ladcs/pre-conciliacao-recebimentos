"""Testes das regras de negócio (conciliacao/rules.py)."""

import datetime as dt
from decimal import Decimal

import pytest

from conciliacao.models import Bank, BankTransaction, CrmRecord
from conciliacao.rules import (
    Evidence,
    PaymentType,
    amount_in_range,
    check_compatibility,
    crm_amount_range,
    evidence,
    extract_opportunity,
    is_compatible,
    name_matches,
    normalize_text,
    parse_payment_type,
)


def tx(amount="1000.00", date=dt.date(2026, 10, 10), description="PIX RECEBIDO FULANO",
       currency="BRL") -> BankTransaction:
    return BankTransaction(
        source=Bank.ITAU, line=2, date=date, description=description,
        amount=Decimal(amount) if amount is not None else None,
        currency=currency, bank_type=None,
    )


def rec(amount="1000.00", date=dt.date(2026, 10, 10), payer="Fulano de Tal",
        opportunity="OP-1", payment_type="PIX", currency="BRL", id="F1") -> CrmRecord:
    return CrmRecord(
        id=id, line=2, finance_name=f"Recebimento - {payer}", opportunity=opportunity,
        payer=payer, date=date, amount=Decimal(amount), currency=currency,
        payment_type=payment_type, bank=Bank.ITAU,
    )


# ------------------------------------------------------------ normalização


@pytest.mark.parametrize("text, expected", [
    ("João Pedro Silva", "JOAO PEDRO SILVA"),
    ("Agência Viajar Bem Ltda", "AGENCIA VIAJAR BEM LTDA"),
    ("  ORG: ANDES-TRAVEL  ", "ORG ANDES TRAVEL"),
])
def test_normalize_text(text, expected):
    assert normalize_text(text) == expected


# ------------------------------------------------------------- oportunidade


@pytest.mark.parametrize("text, expected", [
    ("TED 341 MARIANA C FERREIRA OP10245", "10245"),
    ("TED GUSTAVO R PEREIRA OP-10288", "10288"),
    ("TED AGENCIA VIAJAR BEM LTDA REF 10252", "10252"),
    ("WIRE INCOMING ORG: SMITH FAMILY TRUST REF OP10301", "10301"),
    ("OP-10245", "10245"),                      # formato do CRM
    ("op 010245", "10245"),                     # minúsculo e zero à esquerda
    # sem oportunidade: a maioria das linhas não cita, e isso não é erro
    ("PIX RECEBIDO JOAO PEDRO SILVA", None),
    ("TED 341 LUCAS", None),                    # 341 é código do banco
    ("DEP DINHEIRO AG 0912", None),             # 0912 é agência
    ("TOP 10 VIAGENS", None),                   # "OP" dentro de outra palavra
])
def test_extract_opportunity(text, expected):
    assert extract_opportunity(text) == expected


# --------------------------------------------------------------------- nome


@pytest.mark.parametrize("payer, description", [
    ("João Pedro Silva", "PIX RECEBIDO JOAO PEDRO SILVA"),
    ("Mariana Costa Ferreira", "TED 341 MARIANA C FERREIRA OP10245"),
    ("Carla Mendes Souza", "PIX RECEBIDO CARLA M SOUZA"),
    ("João Pedro Silva", "PIX RECEBIDO SILVA J P"),          # sobrenome primeiro
    ("Gustavo Rocha Pereira", "TED GUSTAVO R PEREIRA OP-10288"),
    ("Agência Viajar Bem Ltda", "TED AGENCIA VIAJAR BEM LTDA REF 10252"),
    ("Andes Travel LLC", "FEDWIRE CREDIT VIA BANK OF AMERICA ORG: ANDES TRAVEL LLC"),
    ("Robert Johnson", "WIRE INCOMING ORG: ROBERT JOHNSON"),
    ("Fernanda Lima", "PIX RECEBIDO FERNANDA LÍMA"),         # acento na descrição
])
def test_name_matches(payer, description):
    assert name_matches(payer, description)


@pytest.mark.parametrize("payer, description", [
    ("Gustavo Rocha Pereira", "PIX RECEBIDO BEATRIZ ROCHA"),  # só um sobrenome em comum
    ("Paulo Mendes", "PIX RECEBIDO CARLA M SOUZA"),
    ("Ana Torres", "DEP DINHEIRO AG 0912"),
    ("Emily Davis", "WIRE INCOMING ORG: KIM NAKAMURA"),
    # sufixo de empresa não conta como nome
    ("Outra Empresa LLC", "FEDWIRE CREDIT ORG: ANDES TRAVEL LLC"),
    # uma inicial não vale para duas palavras
    ("Joao Jose Silva", "PIX SILVA J"),
])
def test_name_does_not_match(payer, description):
    assert not name_matches(payer, description)


# -------------------------------------------------------- tipo de pagamento


@pytest.mark.parametrize("text, expected", [
    ("PIX RECEBIDO JOAO PEDRO SILVA", PaymentType.PIX),
    ("TED 341 MARIANA C FERREIRA", PaymentType.TED),
    ("DEP DINHEIRO AG 0912", PaymentType.DEPOSIT),
    ("WIRE INCOMING ORG: ROBERT JOHNSON", PaymentType.WIRE),
    ("FEDWIRE CREDIT VIA BANK OF AMERICA", PaymentType.WIRE),
    ("Depósito", PaymentType.DEPOSIT),        # coluna do CRM, com acento
    ("Wire", PaymentType.WIRE),
    ("Boleto", None),                         # desconhecido não é erro
    ("MONTHLY SERVICE FEE", None),
])
def test_parse_payment_type(text, expected):
    assert parse_payment_type(text) == expected


# ----------------------------------------------------------- compatibilidade


@pytest.mark.parametrize("bank, crm, expected", [
    ("1000.00", "1000.00", True),    # igual
    ("990.00", "1000.00", True),     # exatamente 1% abaixo: aceito
    ("989.99", "1000.00", False),    # pouco mais de 1% abaixo
    ("1000.01", "1000.00", False),   # acima do CRM: tarifa não aumenta valor
    ("29750.00", "30000.00", True),  # Agência Viajar Bem (0,83%)
    ("11965.00", "12000.00", True),  # Robert Johnson (0,29%)
    ("2150.00", "2250.00", False),   # Helena Duarte (4,44%)
])
def test_amount_in_range(bank, crm, expected):
    assert amount_in_range(Decimal(bank), Decimal(crm)) is expected


def test_crm_amount_range_matches_amount_in_range():
    low, high = crm_amount_range(Decimal("9900.00"))
    assert (low, high) == (Decimal("9900.00"), Decimal("10000"))
    assert amount_in_range(Decimal("9900.00"), high)
    assert amount_in_range(Decimal("9900.00"), low)


def test_compatible():
    assert is_compatible(tx("995.00"), rec("1000.00"))
    assert check_compatibility(tx("995.00"), rec("1000.00")) is None


@pytest.mark.parametrize("transaction, record, reason", [
    (tx(currency="BRL"), rec(currency="EUR"), "moeda diferente"),
    # Carla: mesmo valor, mas o CRM registra em setembro
    (tx(date=dt.date(2026, 10, 12)), rec(date=dt.date(2026, 9, 28)), "outro mês (09/2026)"),
    (tx(date=dt.date(2026, 10, 1)), rec(date=dt.date(2025, 10, 1)), "outro mês"),  # outro ano
    (tx("1000.01"), rec("1000.00"), "acima do CRM"),
    (tx("2150.00"), rec("2250.00"), "4,44% abaixo"),
    (tx(amount=None), rec(), "sem valor"),
])
def test_incompatible_with_reason(transaction, record, reason):
    result = check_compatibility(transaction, record)
    assert result is not None and reason in result
    assert not is_compatible(transaction, record)


# ----------------------------------------------------------------- evidência


def test_evidence_with_opportunity_and_name():
    e = evidence(
        tx("8320.00", dt.date(2026, 10, 7), "TED 341 MARIANA C FERREIRA OP10245"),
        rec("8320.00", dt.date(2026, 10, 7), "Mariana Costa Ferreira", "OP-10245", "TED"),
    )
    assert e == Evidence(opportunity=True, name=True, payment_type=True,
                         amount_diff=Decimal("0.00"), date_diff=0)
    assert e.is_strong


def test_evidence_without_name_or_opportunity_is_weak():
    e = evidence(
        tx("3500.00", dt.date(2026, 10, 20), "DEP DINHEIRO AG 0912"),
        rec("3500.00", dt.date(2026, 10, 20), "Paulo Mendes", "OP-10280", "Depósito"),
    )
    assert (e.opportunity, e.name, e.payment_type) == (False, False, True)
    assert not e.is_strong


def test_missing_opportunity_does_not_count_against():
    # Sem oportunidade na descrição: só deixa de ajudar; o nome decide.
    e = evidence(tx(description="PIX RECEBIDO FULANO TAL"), rec(payer="Fulano Tal"))
    assert not e.opportunity and e.name and e.is_strong


def test_different_opportunity_is_not_evidence():
    e = evidence(tx(description="TED FULANO OP-999"), rec(opportunity="OP-1"))
    assert not e.opportunity


# ------------------------------------------------------- is_used (um para um)


def test_used_crm_record_is_not_compatible():
    record = rec("1000.00")
    assert is_compatible(tx("1000.00"), record)
    record.is_used = True
    reason = check_compatibility(tx("1000.00"), record)
    assert reason is not None and "F1 já usado" in reason


def test_used_transaction_is_not_compatible():
    transaction = tx("1000.00")
    transaction.is_used = True
    assert "já usado" in check_compatibility(transaction, rec("1000.00"))


def test_already_used_is_checked_first():
    # Registro usado E de outro mês: sai na hora como "já usado", sem outros testes.
    record = rec(date=dt.date(2026, 9, 28))
    record.is_used = True
    assert "já usado" in check_compatibility(tx(), record)


def test_format_money_and_percent():
    from conciliacao.rules import format_money, format_percent
    assert format_money(Decimal("29750")) == "29.750,00"
    assert format_money(Decimal("1234567.891")) == "1.234.567,89"
    assert format_percent(Decimal("0.83333")) == "0,83%"
