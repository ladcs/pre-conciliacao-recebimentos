"""Triagem: separa o que entra na conciliação do que sai, sempre com motivo.

Regra 1 do enunciado: só créditos entram. Saldos, débitos, tarifas e estornos
saem. Regra 7: registros do CRM com REPASSE saem.

Nada é apagado: tudo que sai vira um Discarded com o motivo, para alimentar
os alertas.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from conciliacao.models import Bank, BankTransaction, CrmRecord
from conciliacao.rules import (
    is_repasse,
    is_reversal,
    narrow,
    reversal_name_matches,
    same_payment_type,
)


class DiscardKind(StrEnum):
    """Por que o item saiu. Usado pelos alertas para decidir a gravidade."""

    BALANCE = "linha de saldo"
    FEE = "débito/tarifa"
    ZERO = "valor zero"
    TYPE_MISMATCH = "inconsistência de Type"
    REVERSAL = "estorno"
    REVERSED_CREDIT = "crédito estornado"
    ORPHAN_REVERSAL = "estorno sem crédito"
    REPASSE = "REPASSE"


@dataclass(slots=True, frozen=True)
class Discarded:
    """Item que ficou fora da conciliação, com o motivo (vai para os alertas)."""

    item: BankTransaction | CrmRecord
    kind: DiscardKind
    reason: str


@dataclass(slots=True)
class BankTriage:
    credits: list[BankTransaction] = field(default_factory=list)   # entram na conciliação
    discarded: list[Discarded] = field(default_factory=list)       # saem, com motivo


@dataclass(slots=True)
class CrmTriage:
    records: list[CrmRecord] = field(default_factory=list)         # entram na conciliação
    discarded: list[Discarded] = field(default_factory=list)       # REPASSE, com motivo


# ------------------------------------------------------------------ extrato


def _type_mismatch(tx: BankTransaction) -> str | None:
    """Chase: a coluna Type precisa concordar com o sinal do valor."""
    if tx.bank_type == "CREDIT" and tx.amount < 0:
        return f"inconsistência: Type CREDIT com valor negativo ({tx.amount})"
    if tx.bank_type == "DEBIT" and tx.amount > 0:
        return f"inconsistência: Type DEBIT com valor positivo ({tx.amount})"
    return None


def _find_reversed_credit(
    reversal: BankTransaction, candidates: list[BankTransaction]
) -> BankTransaction | None:
    """Escolhe qual crédito o estorno anula.

    `candidates` já são os créditos em aberto do mesmo extrato, com o mesmo valor
    e que aparecem ANTES do estorno (ordem das linhas). A ordem importa: no caso
    do Gustavo há um crédito igual no mesmo dia, depois do estorno, que não pode
    ser o anulado.
    Filtros (ignorados se esvaziarem a lista): nome -> tipo de pagamento ->
    o mais recente (último da lista, que está na ordem do extrato).
    """
    if not candidates:
        return None
    found = narrow(candidates, lambda c: reversal_name_matches(reversal, c))
    found = narrow(found, lambda c: same_payment_type(reversal.description, c.description))
    # Se sobrarem vários, são idênticos para fins de valor/nome/tipo: o mais recente.
    return found[-1]


def triage_transactions(transactions: Iterable[BankTransaction]) -> BankTriage:
    """Separa os créditos do resto, pareando cada estorno com o crédito que ele anula.

    Uma passada só, na ordem em que as linhas chegam (a ordem do extrato).
    Créditos em aberto ficam num índice por (banco, valor): achar o crédito de um
    estorno custa O(1) em média, sem varrer o extrato.
    """
    result = BankTriage()
    open_credits: dict[tuple[Bank, Decimal], list[BankTransaction]] = defaultdict(list)
    cancelled: dict[int, BankTransaction] = {}  # id(crédito) -> estorno que o anulou
    credits_in_order: list[BankTransaction] = []

    for tx in transactions:
        if tx.amount is None:
            result.discarded.append(Discarded(tx, DiscardKind.BALANCE, "linha de saldo (sem valor)"))
            continue
        if mismatch := _type_mismatch(tx):
            result.discarded.append(Discarded(tx, DiscardKind.TYPE_MISMATCH, mismatch))
            continue
        if tx.amount == 0:
            result.discarded.append(Discarded(tx, DiscardKind.ZERO, "lançamento com valor zero"))
            continue

        if tx.amount > 0:
            credits_in_order.append(tx)
            open_credits[(tx.source, tx.amount)].append(tx)
            continue

        # Valor negativo: estorno anula um crédito; tarifa/débito só sai.
        if not is_reversal(tx):
            result.discarded.append(Discarded(tx, DiscardKind.FEE, "débito/tarifa (valor negativo)"))
            continue

        candidates = open_credits[(tx.source, -tx.amount)]
        credit = _find_reversed_credit(tx, candidates)
        if credit is None:
            result.discarded.append(
                Discarded(tx, DiscardKind.ORPHAN_REVERSAL,
                          "estorno sem crédito correspondente antes dele no extrato")
            )
            continue
        candidates.remove(credit)  # não pode ser anulado duas vezes
        cancelled[id(credit)] = tx
        result.discarded.append(
            Discarded(tx, DiscardKind.REVERSAL, f"estorno; anula o crédito da linha {credit.line} "
                          f"({credit.date:%d/%m/%Y})")
        )

    for credit in credits_in_order:
        reversal = cancelled.get(id(credit))
        if reversal is None:
            result.credits.append(credit)
        else:
            result.discarded.append(
                Discarded(credit, DiscardKind.REVERSED_CREDIT, f"crédito anulado pelo estorno da linha {reversal.line} "
                                  f"({reversal.date:%d/%m/%Y})")
            )
    return result


# ---------------------------------------------------------------------- CRM


def triage_crm(records: Iterable[CrmRecord]) -> CrmTriage:
    """Tira os registros de REPASSE (regra 7), guardando-os para os alertas."""
    result = CrmTriage()
    for record in records:
        if is_repasse(record):
            result.discarded.append(
                Discarded(record, DiscardKind.REPASSE, "REPASSE no nome do financeiro: não é recebimento de cliente")
            )
        else:
            result.records.append(record)
    return result
