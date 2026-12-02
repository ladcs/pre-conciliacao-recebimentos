"""Testes dos leitores de CSV (conciliacao/reader.py)."""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from conciliacao.models import Bank
from conciliacao.reader import (
    IssueAction,
    DATE_BR,
    DATE_US,
    ReadError,
    detect_encoding,
    parse_amount_br,
    parse_amount_plain,
    parse_amount_us,
    parse_date,
    read_chase,
    read_crm,
    read_itau,
)

DADOS = Path(__file__).resolve().parent.parent / "dados"
TODAY = dt.date(2026, 12, 1)  # referência fixa: os testes não dependem do dia em que rodam

ITAU_HEADER = "Data;Lançamento;Valor (R$);Saldo (R$)"


def write(tmp_path: Path, lines: list[str], encoding: str = "utf-8", name: str = "f.csv") -> Path:
    path = tmp_path / name
    path.write_bytes(("\n".join(lines) + "\n").encode(encoding))
    return path


# ------------------------------------------------------------------ valores


@pytest.mark.parametrize("text, expected", [
    ("12.500,00", Decimal("12500.00")),
    ("-89,90", Decimal("-89.90")),
    ("1.234.567,89", Decimal("1234567.89")),
    ("", None),
    ("   ", None),
])
def test_parse_amount_br(text, expected):
    assert parse_amount_br(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("25,000.00", Decimal("25000.00")),
    ("-15.00", Decimal("-15.00")),
    ("", None),
])
def test_parse_amount_us(text, expected):
    assert parse_amount_us(text) == expected


def test_parse_amount_plain():
    assert parse_amount_plain("12500.00") == Decimal("12500.00")


@pytest.mark.parametrize("func, text", [
    (parse_amount_br, "12,5,00"),
    (parse_amount_br, "abc"),
    (parse_amount_br, "NaN"),        # Decimal aceita NaN; para dinheiro é inválido
    (parse_amount_us, "Infinity"),
    (parse_amount_plain, ""),        # no CRM o valor é obrigatório
])
def test_parse_amount_invalid(func, text):
    with pytest.raises(ValueError):
        func(text)


def test_amount_is_exact_decimal_not_float():
    # 0.1 + 0.2 != 0.3 em float; em Decimal é exato.
    assert parse_amount_br("0,10") + parse_amount_br("0,20") == Decimal("0.30")


# -------------------------------------------------------------------- datas


@pytest.mark.parametrize("text, today, expected_date, corrected", [
    # formato esperado, sem correção
    ("05/10/2026", TODAY, dt.date(2026, 10, 5), False),
    # ambígua (05/10 e 10/05 no passado): fica no formato esperado
    ("05/10/2026", dt.date(2026, 11, 1), dt.date(2026, 10, 5), False),
    # mês 25 não existe: só pode ser mm/dd
    ("10/25/2026", TODAY, dt.date(2026, 10, 25), True),
    # 02/11 como dd/mm seria futuro em 01/11: lida como mm/dd (11/fev)
    ("02/11/2026", dt.date(2026, 11, 1), dt.date(2026, 2, 11), True),
    # mesmo caso com mês maior que o atual
    ("01/12/2026", dt.date(2026, 11, 1), dt.date(2026, 1, 12), True),
])
def test_parse_date_br(text, today, expected_date, corrected):
    value, correction = parse_date(text, DATE_BR, DATE_US, today)
    assert value == expected_date
    assert (correction is not None) == corrected


def test_parse_date_us_chase():
    # Chase usa mm/dd: 10/03 é 3 de outubro, não 10 de março.
    value, correction = parse_date("10/03/2026", DATE_US, DATE_BR, TODAY)
    assert value == dt.date(2026, 10, 3)
    assert correction is None


def test_parse_date_future_in_both_formats_is_invalid():
    with pytest.raises(ValueError, match="futuro"):
        parse_date("12/12/2026", DATE_BR, DATE_US, dt.date(2026, 11, 1))


def test_parse_date_invalid_in_both_formats():
    with pytest.raises(ValueError, match="data inválida"):
        parse_date("32/13/2026", DATE_BR, DATE_US, TODAY)


# ----------------------------------------------------------------- encoding

CRM_SAMPLE = [
    "ID do Registro,Nome do Financeiro,Número da Oportunidade,Pagador,"
    "Data de Recebimento,Valor Recebido,Moeda,Tipo de Pagamento,Banco",
    "F001,Recebimento - João Pedro Silva,OP-10231,João Pedro Silva,05/10/2026,12500.00,BRL,PIX,Itaú",
]


@pytest.mark.parametrize("encoding, detected", [
    ("utf-8", "utf-8"),
    ("utf-8-sig", "utf-8-sig"),
    ("utf-16", "utf-16"),
    ("cp1252", "cp1252"),
    ("latin-1", "cp1252"),  # idênticos para acentos do português
])
def test_detect_encoding_and_read(tmp_path, encoding, detected):
    path = write(tmp_path, CRM_SAMPLE, encoding)
    assert detect_encoding(path) == detected
    [record] = list(read_crm(path, today=TODAY))
    assert record.payer == "João Pedro Silva"
    assert record.bank is Bank.ITAU


def test_wrong_manual_encoding_raises_clear_error(tmp_path):
    path = write(tmp_path, CRM_SAMPLE, "latin-1")  # "ã" em latin-1 é inválido em utf-8
    with pytest.raises(ReadError, match="não está em utf-8"):
        list(read_crm(path, encoding="utf-8", today=TODAY))


def test_missing_header_column_rejects_file(tmp_path):
    path = write(tmp_path, ["Data;Historico;Valor", "05/10/2026;PIX;10,00"])
    with pytest.raises(ReadError, match="colunas ausentes"):
        list(read_itau(path, issues=[], today=TODAY))


# ------------------------------------------------------------ arquivos reais


def test_read_itau_real_file():
    issues = []
    rows = list(read_itau(DADOS / "extrato_itau_out2026.csv", issues=issues, today=TODAY))
    assert len(rows) == 18
    assert issues == []
    # linhas de saldo vêm sem valor (o leitor não descarta nada)
    assert rows[0].description == "SALDO ANTERIOR" and rows[0].amount is None
    assert rows[-1].description == "SALDO DO DIA" and rows[-1].amount is None
    mariana = rows[3]
    assert mariana.line == 5
    assert mariana.date == dt.date(2026, 10, 7)
    assert mariana.amount == Decimal("8320.00")
    assert mariana.currency == "BRL"
    # estorno vem negativo
    assert any(r.amount == Decimal("-9100.00") for r in rows)


def test_read_chase_real_file():
    issues = []
    rows = list(read_chase(DADOS / "extrato_chase_oct2026.csv", issues=issues, today=TODAY))
    assert len(rows) == 5
    assert issues == []
    assert rows[0].date == dt.date(2026, 10, 3)  # 10/03 = 3 de outubro (mm/dd)
    assert rows[0].amount == Decimal("25000.00")
    assert rows[0].currency == "USD"
    assert rows[-1].bank_type == "DEBIT" and rows[-1].amount == Decimal("-15.00")


def test_read_crm_real_file():
    issues = []
    rows = list(read_crm(DADOS / "crm_financeiros_zoho.csv", issues=issues, today=TODAY))
    assert len(rows) == 19
    assert issues == []
    f001 = rows[0]
    assert (f001.id, f001.opportunity, f001.payer) == ("F001", "OP-10231", "João Pedro Silva")
    assert f001.amount == Decimal("12500.00")
    assert {r.currency for r in rows} == {"BRL", "USD", "EUR"}


# --------------------------------------------------------- linhas inválidas


def test_invalid_lines_are_skipped_and_reported(tmp_path):
    path = write(tmp_path, [
        ITAU_HEADER,
        "05/10/2026;PIX OK;1.000,00;1",
        "32/10/2026;DATA RUIM;500,00;1",
        "06/10/2026;VALOR RUIM;12,5,00;1",
        "08/10/2026",                       # truncada
        "09/10/2026;A;B;10,00;1;extra",     # colunas a mais
        "10/10/2026;PIX OK 2;2.000,00;1",
    ])
    issues = []
    rows = list(read_itau(path, issues=issues, today=TODAY))

    assert [r.description for r in rows] == ["PIX OK", "PIX OK 2"]
    assert [i.line for i in issues] == [3, 4, 5, 6]
    assert all(i.action == IssueAction.SKIPPED for i in issues)
    assert "data inválida" in issues[0].reason
    assert "valor inválido" in issues[1].reason
    assert "incompleta" in issues[2].reason
    assert "colunas a mais" in issues[3].reason
    assert issues[1].raw == "06/10/2026;VALOR RUIM;12,5,00;1"


def test_strict_mode_raises_without_issues_list(tmp_path):
    path = write(tmp_path, [ITAU_HEADER, "32/10/2026;DATA RUIM;500,00;1"])
    with pytest.raises(ReadError, match="linha 2"):
        list(read_itau(path, today=TODAY))


def test_crm_requires_id(tmp_path):
    path = write(tmp_path, [CRM_SAMPLE[0], ",Sem ID,OP-1,Fulano,05/10/2026,10.00,BRL,PIX,Itaú"])
    issues = []
    assert list(read_crm(path, issues=issues, today=TODAY)) == []
    assert "ID" in issues[0].reason


# ------------------------------------------------------- datas invertidas


def itau_with_swaps(tmp_path: Path, swapped: int, total: int = 20) -> Path:
    """Arquivo Itaú com `swapped` linhas em mm/dd (dia > 12, detectável)."""
    lines = [ITAU_HEADER]
    for i in range(total):
        date = f"10/{13 + i}/2026" if i < swapped else f"{1 + i:02d}/10/2026"
        lines.append(f"{date};PIX {i};100,00;1")
    return write(tmp_path, lines)


def test_swapped_date_is_corrected_and_reported(tmp_path):
    issues = []
    rows = list(read_itau(itau_with_swaps(tmp_path, 1), issues=issues, today=TODAY))
    assert len(rows) == 20
    assert rows[0].date == dt.date(2026, 10, 13)
    assert [i.action for i in issues] == [IssueAction.DATE_SWAPPED]


def test_swapped_dates_at_exactly_10_percent_are_accepted(tmp_path):
    issues = []
    rows = list(read_itau(itau_with_swaps(tmp_path, 2), issues=issues, today=TODAY))
    assert len(rows) == 20 and len(issues) == 2


def test_swapped_dates_above_10_percent_reject_file(tmp_path):
    with pytest.raises(ReadError, match="acima do limite"):
        list(read_itau(itau_with_swaps(tmp_path, 3), issues=[], today=TODAY))


def test_swapped_date_by_future_rule(tmp_path):
    # Hoje 01/11: "02/11" como dd/mm seria 2 de novembro (futuro) -> 11 de fevereiro.
    lines = [ITAU_HEADER, "02/11/2026;PIX;100,00;1"] + [
        f"{d:02d}/10/2026;PIX;100,00;1" for d in range(1, 11)
    ]
    issues = []
    rows = list(read_itau(write(tmp_path, lines), issues=issues, today=dt.date(2026, 11, 1)))
    assert rows[0].date == dt.date(2026, 2, 11)
    assert issues[0].action == IssueAction.DATE_SWAPPED
    assert "futuro" in issues[0].reason


def test_swapped_date_in_strict_mode_raises(tmp_path):
    with pytest.raises(ReadError):
        list(read_itau(itau_with_swaps(tmp_path, 1), today=TODAY))


# ------------------------------------------------------------ modelos: Bank


@pytest.mark.parametrize("text, expected", [
    ("Itaú", Bank.ITAU),
    ("itau", Bank.ITAU),
    ("ITAÚ", Bank.ITAU),
    ("  Itaú ", Bank.ITAU),
    ("Chase", Bank.CHASE),
    ("CHASE", Bank.CHASE),
])
def test_bank_parse_accepts_accent_and_case_variations(text, expected):
    assert Bank.parse(text) is expected


@pytest.mark.parametrize("text", ["Bradesco", "", "Itau Unibanco"])
def test_bank_parse_rejects_unknown_bank(text):
    with pytest.raises(ValueError, match="banco desconhecido"):
        Bank.parse(text)


def test_crm_line_with_unknown_bank_is_skipped(tmp_path):
    path = write(tmp_path, [
        CRM_SAMPLE[0],
        "F001,Rec,OP-1,Fulano,05/10/2026,10.00,BRL,PIX,Bradesco",
        "F002,Rec,OP-2,Ciclano,05/10/2026,20.00,BRL,PIX,itau",
    ])
    issues = []
    rows = list(read_crm(path, issues=issues, today=TODAY))
    assert [r.id for r in rows] == ["F002"]
    assert rows[0].bank is Bank.ITAU
    assert issues[0].action == IssueAction.SKIPPED
    assert "banco desconhecido" in issues[0].reason


# --------------------------------------------------------- modelos: is_used


def test_is_used_defaults_to_false_and_can_be_marked():
    [record] = list(read_crm(DADOS / "crm_financeiros_zoho.csv", today=TODAY))[:1]
    assert record.is_used is False
    record.is_used = True
    assert record.is_used is True


def test_is_used_does_not_affect_equality():
    rows_a = list(read_crm(DADOS / "crm_financeiros_zoho.csv", today=TODAY))
    rows_b = list(read_crm(DADOS / "crm_financeiros_zoho.csv", today=TODAY))
    rows_a[0].is_used = True
    assert rows_a[0] == rows_b[0]
