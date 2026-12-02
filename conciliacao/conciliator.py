"""Conciliação: casa cada crédito do extrato com o(s) registro(s) do CRM.

Ordem das passadas (da evidência mais forte para a mais fraca, para que um
crédito com prova fraca não "roube" o registro de quem tem prova forte):

  1. casamento simples com OPORTUNIDADE citada
  2. casamento simples com NOME do pagador
  3. somas: split (1 crédito = 2 registros) e parcelamento (2 créditos = 1 registro),
     exigindo o nome do cliente
  4. casamento simples SEM evidência (só valor, tipo, data)
  5. o que sobrar é "Não", com o motivo do registro mais parecido

Desempate (filtros em sequência; filtro que esvaziaria a lista é ignorado):
  oportunidade -> nome -> tipo de pagamento -> valor mais próximo -> data mais próxima.
Sobrou 1: casa e marca is_used. Sobrou mais de 1: Parcial por empate, ninguém marcado.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import TypeVar

import datetime as dt

from conciliacao.models import BankTransaction, CrmRecord
from conciliacao.rules import (
    TOLERANCE,
    Evidence,
    check_compatibility,
    crm_amount_range,
    evidence,
    extract_opportunity,
    format_money,
    format_percent,
    is_compatible,
    name_matches,
    name_words,
    narrow,
    normalize_text,
    parse_payment_type,
    tokens,
)

T = TypeVar("T")


class Classification(StrEnum):
    YES = "Sim"
    PARTIAL = "Parcial"
    NO = "Não"


@dataclass(slots=True)
class Result:
    """Uma linha do relatório de conciliação (um crédito do extrato)."""

    credit: BankTransaction
    classification: Classification
    crm_ids: list[str]        # vazio em "Não" e em empate; 2 IDs no split
    reason: str


@dataclass(slots=True)
class Conciliation:
    results: list[Result]                 # um por crédito, na ordem do extrato
    unmatched_records: list[CrmRecord]    # registros do CRM sem recebimento


# ------------------------------------------------------------------ índices


def _bucket(currency: str, date: dt.date) -> tuple[str, int, int]:
    """Partição (moeda, ano, mês): só registros da mesma partição podem ser compatíveis."""
    return currency.upper(), date.year, date.month


class _CrmIndex:
    """CRM agrupado por (moeda, ano, mês) e ordenado por valor.

    A faixa compatível com um crédito é achada por busca binária (bisect):
    O(log k) por crédito em vez de varrer o CRM inteiro.
    """

    def __init__(self, records: Iterable[CrmRecord]) -> None:
        groups: dict[tuple, list[CrmRecord]] = defaultdict(list)
        for record in records:
            groups[_bucket(record.currency, record.date)].append(record)
        self._groups: dict[tuple, tuple[list[CrmRecord], list[Decimal]]] = {}
        for key, items in groups.items():
            items.sort(key=lambda r: r.amount)
            self._groups[key] = (items, [r.amount for r in items])

    def candidates(self, tx: BankTransaction) -> list[CrmRecord]:
        """Registros compatíveis e livres para o crédito."""
        group = self._groups.get(_bucket(tx.currency, tx.date))
        if group is None:
            return []
        items, amounts = group
        low, high = crm_amount_range(tx.amount)
        start, end = bisect_left(amounts, low), bisect_right(amounts, high)
        # is_compatible confirma tudo (inclusive is_used) nos poucos que sobraram.
        return [r for r in items[start:end] if is_compatible(tx, r)]


class _WordIndex:
    """Índice invertido: palavra do nome -> itens. Acha quem pode bater pelo nome
    sem comparar com todos (name_matches exige ao menos uma palavra inteira em comum).
    """

    def __init__(self, items: Iterable[T], text_of: Callable[[T], str]) -> None:
        self._by_word: dict[str, list[T]] = defaultdict(list)
        for item in items:
            for word in set(name_words(text_of(item))):
                self._by_word[word].append(item)

    def sharing_words(self, text: str) -> list[T]:
        found: dict[int, T] = {}
        for word in set(tokens(text)):
            for item in self._by_word.get(word, ()):
                found[id(item)] = item
        return list(found.values())


# ------------------------------------------------------------ casamento simples


def _strength(ev: Evidence) -> int:
    """2 = oportunidade, 1 = nome, 0 = sem evidência forte."""
    return 2 if ev.opportunity else 1 if ev.name else 0


def _tiebreak(candidates: list[CrmRecord], evs: dict[int, Evidence]) -> list[CrmRecord]:
    """Filtros de desempate em sequência. Devolve 1 (vencedor) ou vários (empate)."""
    best = narrow(candidates, lambda r: evs[id(r)].opportunity)
    best = narrow(best, lambda r: evs[id(r)].name)
    best = narrow(best, lambda r: evs[id(r)].payment_type)
    closest_amount = min(evs[id(r)].amount_diff for r in best)
    best = [r for r in best if evs[id(r)].amount_diff == closest_amount]
    closest_date = min(evs[id(r)].date_diff for r in best)
    return [r for r in best if evs[id(r)].date_diff == closest_date]


def _describe(tx: BankTransaction, record: CrmRecord, ev: Evidence) -> str:
    """Motivo legível: que evidências ligam o crédito ao registro."""
    parts = []
    if ev.opportunity:
        parts.append(f"oportunidade {extract_opportunity(record.opportunity)} citada no extrato")
    if ev.name:
        parts.append(f"nome do pagador ({record.payer}) na descrição")
    if ev.payment_type:
        parts.append(f"mesmo tipo de pagamento ({parse_payment_type(record.payment_type)})")
    if ev.amount_diff == 0:
        parts.append("valor exato")
    else:
        percent = ev.amount_diff / record.amount * 100
        parts.append(f"valor {format_percent(percent)} abaixo do CRM (tarifa)")
    if ev.date_diff:
        parts.append(f"{ev.date_diff} dia(s) entre as datas")
    return ", ".join(parts)


def _ids(records: Iterable[CrmRecord]) -> str:
    return ", ".join(r.id for r in records)


def _single_result(
    tx: BankTransaction, best: list[CrmRecord], candidates: list[CrmRecord],
    evs: dict[int, Evidence],
) -> Result:
    if len(best) > 1:
        detail = _describe(tx, best[0], evs[id(best[0])])
        return Result(tx, Classification.PARTIAL, [],
                      f"empate entre {_ids(best)}: {detail}; precisa de conferência")

    chosen = best[0]
    ev = evs[id(chosen)]
    strength = _strength(ev)
    chosen.is_used = True
    tx.is_used = True

    others = [r for r in candidates if r is not chosen]
    as_strong = [r for r in others if _strength(evs[id(r)]) >= strength]
    weaker = [r for r in others if _strength(evs[id(r)]) < strength]
    detail = _describe(tx, chosen, ev)

    if strength == 0:
        reason = f"evidência fraca (sem oportunidade nem nome): {detail}"
        return Result(tx, Classification.PARTIAL, [chosen.id], reason)
    if as_strong:
        reason = f"{detail}; outro registro compatível com evidência tão forte: {_ids(as_strong)}"
        return Result(tx, Classification.PARTIAL, [chosen.id], reason)
    if weaker:
        detail += f"; outro registro compatível, com evidência mais fraca: {_ids(weaker)}"
    return Result(tx, Classification.YES, [chosen.id], detail)


def _single_pass(
    pending: list[BankTransaction], index: _CrmIndex, results: dict[int, Result],
    min_strength: int,
) -> list[BankTransaction]:
    """Casamento simples para os créditos com evidência >= min_strength.

    Devolve os créditos que continuam pendentes para as próximas passadas.
    """
    still_pending = []
    for tx in pending:
        candidates = index.candidates(tx)
        evs = {id(r): evidence(tx, r) for r in candidates}
        eligible = [r for r in candidates if _strength(evs[id(r)]) >= min_strength]
        if not eligible:
            still_pending.append(tx)
            continue
        results[id(tx)] = _single_result(tx, _tiebreak(eligible, evs), candidates, evs)
    return still_pending


# -------------------------------------------------------------------- somas


def _best_pair(
    items: list[T], amount_of: Callable[[T], Decimal],
    low: Decimal, high: Decimal, ideal: Decimal,
) -> tuple[T, T] | None:
    """Par cuja soma fica em [low, high], preferindo a soma mais próxima de `ideal`.

    Ordena por valor e, para cada item, acha o complemento por busca binária:
    O(k log k), sem testar todos os pares.
    """
    ordered = sorted(items, key=amount_of)
    amounts = [amount_of(item) for item in ordered]
    best, best_gap = None, None
    for i, first in enumerate(ordered):
        start = bisect_left(amounts, low - amounts[i], i + 1)
        end = bisect_right(amounts, high - amounts[i], i + 1)
        for j in range(start, end):
            gap = abs(amounts[i] + amounts[j] - ideal)
            if best_gap is None or gap < best_gap:
                best, best_gap = (first, ordered[j]), gap
    return best


def _split_pass(
    pending: list[BankTransaction], crm_names: _WordIndex, results: dict[int, Result],
) -> list[BankTransaction]:
    """Split: um crédito = soma de dois registros livres do MESMO cliente.

    Faixa (mesma regra do 1% para baixo): soma x 0,99 <= crédito <= soma,
    ou seja, soma entre crédito e crédito / 0,99.
    """
    still_pending = []
    for tx in pending:
        key = _bucket(tx.currency, tx.date)
        by_client: dict[str, list[CrmRecord]] = defaultdict(list)
        for record in crm_names.sharing_words(tx.description):
            if (not record.is_used and _bucket(record.currency, record.date) == key
                    and name_matches(record.payer, tx.description)):
                by_client[normalize_text(record.payer)].append(record)

        low, high = crm_amount_range(tx.amount)
        # Melhor par de cada cliente; entre clientes, a soma mais próxima do crédito.
        pairs = [_best_pair(records, lambda r: r.amount, low, high, tx.amount)
                 for records in by_client.values()]
        pairs = [p for p in pairs if p is not None]
        pair = min(pairs, key=lambda p: p[0].amount + p[1].amount - tx.amount, default=None)
        if pair is None:
            still_pending.append(tx)
            continue

        first, second = sorted(pair, key=lambda r: r.id)
        first.is_used = second.is_used = True
        tx.is_used = True
        total = first.amount + second.amount
        reason = (
            f"split: crédito corresponde à soma de {first.id} ({format_money(first.amount)}) "
            f"+ {second.id} ({format_money(second.amount)}) = {format_money(total)}, "
            f"mesmo cliente ({first.payer})"
        )
        if total != tx.amount:
            reason += f", {format_percent((total - tx.amount) / total * 100)} abaixo (tarifa)"
        results[id(tx)] = Result(tx, Classification.PARTIAL, [first.id, second.id], reason)
    return still_pending


def _installment_pass(
    pending: list[BankTransaction], records: list[CrmRecord], results: dict[int, Result],
) -> list[BankTransaction]:
    """Parcelamento: um registro = soma de dois créditos, ambos com o nome do pagador.

    Faixa: registro x 0,99 <= soma dos créditos <= registro.
    """
    credit_names = _WordIndex(pending, lambda c: c.description)
    for record in records:
        if record.is_used:
            continue
        key = _bucket(record.currency, record.date)
        credits = [
            c for c in credit_names.sharing_words(record.payer)
            if not c.is_used and _bucket(c.currency, c.date) == key
            and name_matches(record.payer, c.description)
        ]
        low = record.amount * (1 - TOLERANCE)
        pair = _best_pair(credits, lambda c: c.amount, low, record.amount, record.amount)
        if pair is None:
            continue

        first, second = sorted(pair, key=lambda c: (c.date, c.line))
        record.is_used = first.is_used = second.is_used = True
        total = first.amount + second.amount
        for this, other in ((first, second), (second, first)):
            reason = (
                f"parcelamento: este crédito + o da linha {other.line} "
                f"({other.date:%d/%m/%Y}, {format_money(other.amount)}) = "
                f"{format_money(total)}, registro {record.id} "
                f"({format_money(record.amount)}) do mesmo cliente ({record.payer})"
            )
            results[id(this)] = Result(this, Classification.PARTIAL, [record.id], reason)
    return [c for c in pending if id(c) not in results]


# --------------------------------------------------------------------- "Não"


def _explain_no_match(
    tx: BankTransaction, names: _WordIndex, by_amount: dict[Decimal, list[CrmRecord]],
    excluded: set[int],
) -> str:
    """Motivo do "Não": acha o registro mais parecido e diz por que ele não serve.

    Mais parecido = mesmo nome; se não houver, mesmo valor. Entre eles, prefere
    registro não descartado, de mesmo valor e de data mais próxima.
    """
    related = [r for r in names.sharing_words(tx.description)
               if name_matches(r.payer, tx.description)]
    if not related:
        related = by_amount.get(tx.amount, [])
    if not related:
        return "nenhum registro compatível: nenhum registro no CRM com o mesmo nome ou valor"

    related.sort(key=lambda r: (id(r) in excluded, r.amount != tx.amount,
                                abs((r.date - tx.date).days)))
    record = related[0]
    if id(record) in excluded:
        return (f"nenhum registro compatível: o registro do pagador ({record.id}) é "
                f"REPASSE e foi descartado (não é recebimento de cliente)")
    return (f"nenhum registro compatível: {record.id} ({record.payer}) tem "
            f"{check_compatibility(tx, record)}")


# ------------------------------------------------------------------ principal


def conciliate(
    credits: list[BankTransaction],
    records: list[CrmRecord],
    excluded: Iterable[CrmRecord] = (),
) -> Conciliation:
    """Concilia os créditos (já triados) com os registros do CRM (sem REPASSE).

    `excluded` são os registros descartados na triagem (REPASSE): não casam com
    nada, mas ajudam a explicar o "Não" (ex.: Beatriz).
    """
    excluded = list(excluded)
    results: dict[int, Result] = {}
    index = _CrmIndex(records)
    crm_names = _WordIndex(records, lambda r: r.payer)

    pending = list(credits)
    pending = _single_pass(pending, index, results, min_strength=2)  # oportunidade
    pending = _single_pass(pending, index, results, min_strength=1)  # nome
    pending = _split_pass(pending, crm_names, results)
    pending = _installment_pass(pending, records, results)
    pending = _single_pass(pending, index, results, min_strength=0)  # sem evidência

    all_names = _WordIndex([*records, *excluded], lambda r: r.payer)
    by_amount: dict[Decimal, list[CrmRecord]] = defaultdict(list)
    for record in [*records, *excluded]:
        by_amount[record.amount].append(record)
    excluded_ids = {id(r) for r in excluded}
    for tx in pending:
        reason = _explain_no_match(tx, all_names, by_amount, excluded_ids)
        results[id(tx)] = Result(tx, Classification.NO, [], reason)

    return Conciliation(
        results=[results[id(c)] for c in credits],
        unmatched_records=[r for r in records if not r.is_used],
    )
