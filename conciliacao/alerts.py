"""Alertas: tudo que o financeiro precisa olhar além da classificação.

Gravidade:
- atenção:     problema ou caso que pede conferência humana
- informativo: descarte de rotina (saldo, tarifa), registrado para nada sumir

Fontes dos alertas:
- leitura (linhas ignoradas ou com data corrigida)
- triagem (estornos, inconsistências, descartes de rotina, REPASSE)
- CRM (duplicidade, moeda diferente da conta do banco)
- conciliação (crédito cujo único registro é REPASSE, extrato acima do CRM)
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from conciliacao.conciliator import Classification, Conciliation, WordIndex
from conciliacao.models import Bank, BankTransaction, CrmRecord
from conciliacao.reader import IssueAction, ReadIssue
from conciliacao.rules import ACCOUNT_CURRENCY, format_money, name_matches, normalize_text
from conciliacao.triage import BankTriage, CrmTriage, DiscardKind, Discarded


BANK_NAME = {Bank.ITAU: "Itaú", Bank.CHASE: "Chase"}


class Severity(StrEnum):
    ATTENTION = "atenção"
    INFO = "informativo"


class AlertType(StrEnum):
    DUPLICATE = "registro duplicado no CRM"
    REPASSE_ONLY = "crédito de pagador cujo único registro é REPASSE"
    CURRENCY = "moeda divergente entre CRM e banco"
    ABOVE_CRM = "valor do extrato acima do CRM"
    READ_SKIPPED = "linha ignorada na leitura"
    READ_DATE_SWAPPED = "data corrigida na leitura"
    REVERSAL = "estorno"
    TYPE_MISMATCH = "inconsistência no extrato"
    DISCARDED = "descarte de rotina"


@dataclass(slots=True, frozen=True)
class Alert:
    severity: Severity
    type: AlertType
    source: str               # "itau", "chase", "crm" ou nome do arquivo (leitura)
    reference: str            # número da linha ou ID do registro
    description: str          # descrição do lançamento / pagador / linha original
    amount: Decimal | None
    reason: str


# ------------------------------------------------------------------ helpers


def _from_transaction(severity, type_, tx: BankTransaction, reason: str) -> Alert:
    return Alert(severity, type_, tx.source.value, str(tx.line), tx.description,
                 tx.amount, reason)


def _from_record(severity, type_, record: CrmRecord, reason: str) -> Alert:
    return Alert(severity, type_, "crm", record.id, record.payer, record.amount, reason)


# ----------------------------------------------------------------- leitura


def _read_alerts(issues: Iterable[ReadIssue]) -> list[Alert]:
    alerts = []
    for issue in issues:
        type_ = (AlertType.READ_SKIPPED if issue.action is IssueAction.SKIPPED
                 else AlertType.READ_DATE_SWAPPED)
        alerts.append(Alert(Severity.ATTENTION, type_, issue.file, str(issue.line),
                            issue.raw, None, issue.reason))
    return alerts


# ----------------------------------------------------------------- triagem

_DISCARD_ALERT = {
    DiscardKind.BALANCE: (Severity.INFO, AlertType.DISCARDED),
    DiscardKind.FEE: (Severity.INFO, AlertType.DISCARDED),
    DiscardKind.ZERO: (Severity.INFO, AlertType.DISCARDED),
    DiscardKind.REPASSE: (Severity.INFO, AlertType.DISCARDED),
    DiscardKind.TYPE_MISMATCH: (Severity.ATTENTION, AlertType.TYPE_MISMATCH),
    DiscardKind.REVERSAL: (Severity.ATTENTION, AlertType.REVERSAL),
    DiscardKind.REVERSED_CREDIT: (Severity.ATTENTION, AlertType.REVERSAL),
    DiscardKind.ORPHAN_REVERSAL: (Severity.ATTENTION, AlertType.REVERSAL),
}


def _discard_alerts(discarded: Iterable[Discarded]) -> list[Alert]:
    alerts = []
    for item in discarded:
        severity, type_ = _DISCARD_ALERT[item.kind]
        if isinstance(item.item, CrmRecord):
            alerts.append(_from_record(severity, type_, item.item, item.reason))
        else:
            alerts.append(_from_transaction(severity, type_, item.item, item.reason))
    return alerts


# --------------------------------------------------------------------- CRM


def _duplicate_key(record: CrmRecord) -> tuple:
    """Todas as colunas, menos o ID. Inclui o nome do financeiro: F005 (Hotel) e
    F006 (Aéreo) do Lucas têm oportunidade, pagador, valor e data iguais, mas são
    itens diferentes do mesmo pedido, não duplicidade."""
    return (
        normalize_text(record.finance_name), normalize_text(record.opportunity),
        normalize_text(record.payer), record.date, record.amount,
        record.currency.upper(), normalize_text(record.payment_type), record.bank,
    )


def _duplicate_alerts(records: Iterable[CrmRecord]) -> list[Alert]:
    """Agrupa por chave (dicionário): O(n), sem comparar todos com todos."""
    groups: dict[tuple, list[CrmRecord]] = defaultdict(list)
    for record in records:
        groups[_duplicate_key(record)].append(record)
    alerts = []
    for group in groups.values():
        first, *copies = group
        for copy in copies:
            alerts.append(_from_record(
                Severity.ATTENTION, AlertType.DUPLICATE, copy,
                f"idêntico a {first.id} em todas as colunas, exceto o ID",
            ))
    return alerts


def _currency_alerts(records: Iterable[CrmRecord], conciliation: Conciliation) -> list[Alert]:
    """Registro do CRM em moeda diferente da conta do banco dele (sem câmbio)."""
    unmatched = [r.credit for r in conciliation.results if r.classification is Classification.NO]
    alerts = []
    for record in records:
        expected = ACCOUNT_CURRENCY[record.bank]
        if record.currency.upper() == expected:
            continue
        reason = (f"registro em {record.currency}, mas a conta {BANK_NAME[record.bank]} é em "
                  f"{expected}; não há conversão de câmbio")
        related = [c for c in unmatched
                   if c.source is record.bank and name_matches(record.payer, c.description)]
        if related:
            lines = ", ".join(str(c.line) for c in related)
            reason += f"; crédito do mesmo pagador sem conciliação (linha {lines})"
        alerts.append(_from_record(Severity.ATTENTION, AlertType.CURRENCY, record, reason))
    return alerts


# ------------------------------------------------------------- conciliação


def _repasse_only_alerts(
    conciliation: Conciliation, active: list[CrmRecord], repasse: list[CrmRecord]
) -> list[Alert]:
    """Crédito sem conciliação cujo pagador só tem registro de REPASSE no CRM."""
    repasse_names = WordIndex(repasse, lambda r: r.payer)
    active_names = WordIndex(active, lambda r: r.payer)
    alerts = []
    for result in conciliation.results:
        if result.classification is not Classification.NO:
            continue
        tx = result.credit
        repasse_hits = [r for r in repasse_names.sharing_words(tx.description)
                        if name_matches(r.payer, tx.description)]
        if not repasse_hits:
            continue
        if any(name_matches(r.payer, tx.description)
               for r in active_names.sharing_words(tx.description)):
            continue  # o pagador tem outro registro: não é "único"
        ids = ", ".join(r.id for r in repasse_hits)
        alerts.append(_from_transaction(
            Severity.ATTENTION, AlertType.REPASSE_ONLY, tx,
            f"o único registro do pagador no CRM ({ids}) é REPASSE; confirmar se o "
            f"crédito é recebimento de cliente ou se falta registro no CRM",
        ))
    return alerts


def _above_crm_alerts(conciliation: Conciliation, active: list[CrmRecord]) -> list[Alert]:
    """Crédito sem conciliação maior que um registro do mesmo pagador, moeda e mês.

    Tarifa só reduz o valor, então extrato acima do CRM não casa: pode ser juros,
    IOF ou erro de digitação no CRM.
    """
    names = WordIndex(active, lambda r: r.payer)
    alerts = []
    for result in conciliation.results:
        if result.classification is not Classification.NO:
            continue
        tx = result.credit
        for record in names.sharing_words(tx.description):
            if (record.currency.upper() == tx.currency.upper()
                    and (record.date.year, record.date.month) == (tx.date.year, tx.date.month)
                    and record.amount < tx.amount
                    and name_matches(record.payer, tx.description)):
                alerts.append(_from_transaction(
                    Severity.ATTENTION, AlertType.ABOVE_CRM, tx,
                    f"extrato {format_money(tx.amount)} acima do registro {record.id} "
                    f"({format_money(record.amount)}) do mesmo pagador",
                ))
    return alerts


# ------------------------------------------------------------------ principal


def build_alerts(
    read_issues: Iterable[ReadIssue],
    bank: BankTriage,
    crm: CrmTriage,
    conciliation: Conciliation,
) -> list[Alert]:
    """Junta todos os alertas, com os de atenção primeiro."""
    repasse = [d.item for d in crm.discarded if d.kind is DiscardKind.REPASSE]
    all_records = [*crm.records, *repasse]

    alerts = [
        *_read_alerts(read_issues),
        *_duplicate_alerts(all_records),
        *_currency_alerts(all_records, conciliation),
        *_repasse_only_alerts(conciliation, crm.records, repasse),
        *_above_crm_alerts(conciliation, crm.records),
        *_discard_alerts(bank.discarded),
        *_discard_alerts(crm.discarded),
    ]
    # sorted é estável: dentro de cada gravidade, mantém a ordem acima.
    return sorted(alerts, key=lambda a: a.severity is not Severity.ATTENTION)
