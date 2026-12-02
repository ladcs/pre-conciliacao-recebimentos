"""Escreve as saídas em CSV.

Formato pensado para abrir direto no Excel em português:
- separador ";" (com "," o Excel pt-BR põe tudo numa coluna só);
- encoding utf-8-sig (UTF-8 com BOM: sem ele o Excel mostra "JoÃ£o");
- valores no formato brasileiro ("12.500,00") e datas dd/mm/aaaa.
"""

import csv
from collections.abc import Iterable
from pathlib import Path

from conciliacao.alerts import BANK_NAME, Alert
from conciliacao.conciliator import Result
from conciliacao.models import CrmRecord
from conciliacao.rules import format_money

DELIMITER = ";"
ENCODING = "utf-8-sig"

_SOURCE_NAME = {bank.value: name for bank, name in BANK_NAME.items()} | {"crm": "CRM"}


def _write(path: Path, header: list[str], rows: Iterable[list[str]]) -> int:
    """Escreve linha a linha (sem montar o arquivo em memória). Devolve quantas linhas."""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", encoding=ENCODING, newline="") as file:
        writer = csv.writer(file, delimiter=DELIMITER)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def _money(value) -> str:
    return format_money(value) if value is not None else ""


def write_conciliation(path: Path, results: Iterable[Result]) -> int:
    """Uma linha por crédito, com as colunas pedidas no enunciado."""
    header = ["origem", "data", "descrição", "valor", "moeda",
              "classificação", "ID do CRM", "motivo"]
    rows = (
        [
            BANK_NAME[r.credit.source],
            f"{r.credit.date:%d/%m/%Y}",
            r.credit.description,
            _money(r.credit.amount),
            r.credit.currency,
            r.classification.value,
            " + ".join(r.crm_ids),   # split: "F005 + F006"
            r.reason,
        ]
        for r in results
    )
    return _write(path, header, rows)


def write_unmatched(path: Path, records: Iterable[CrmRecord]) -> int:
    """Registros do CRM que não foram usados por nenhum crédito."""
    header = ["ID do Registro", "Nome do Financeiro", "Número da Oportunidade", "Pagador",
              "Data de Recebimento", "Valor Recebido", "Moeda", "Tipo de Pagamento", "Banco"]
    rows = (
        [
            r.id, r.finance_name, r.opportunity, r.payer, f"{r.date:%d/%m/%Y}",
            _money(r.amount), r.currency, r.payment_type, BANK_NAME[r.bank],
        ]
        for r in records
    )
    return _write(path, header, rows)


def write_alerts(path: Path, alerts: Iterable[Alert]) -> int:
    header = ["gravidade", "tipo", "origem", "referência", "descrição", "valor", "motivo"]
    rows = (
        [
            a.severity.value, a.type.value, _SOURCE_NAME.get(a.source, a.source),
            a.reference, a.description, _money(a.amount), a.reason,
        ]
        for a in alerts
    )
    return _write(path, header, rows)
