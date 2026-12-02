"""Testes do ponto de entrada (python -m conciliacao) e das saídas em CSV."""

import csv
from pathlib import Path

import pytest

from conciliacao.__main__ import main

DADOS = Path(__file__).resolve().parent.parent / "dados"
ARGS = [
    "--itau", str(DADOS / "extrato_itau_out2026.csv"),
    "--chase", str(DADOS / "extrato_chase_oct2026.csv"),
    "--crm", str(DADOS / "crm_financeiros_zoho.csv"),
    "--hoje", "01/12/2026",
]


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file, delimiter=";"))


@pytest.fixture(scope="module")
def outputs(tmp_path_factory):
    saida = tmp_path_factory.mktemp("saida")
    assert main([*ARGS, "--saida", str(saida)]) == 0
    return saida


def test_writes_three_files(outputs):
    names = sorted(p.name for p in outputs.iterdir())
    assert names == ["alertas.csv", "conciliacao.csv", "crm_sem_recebimento.csv"]


def test_conciliation_has_columns_from_the_assignment(outputs):
    rows = read_csv(outputs / "conciliacao.csv")
    assert list(rows[0]) == ["origem", "data", "descrição", "valor", "moeda",
                             "classificação", "ID do CRM", "motivo"]
    assert len(rows) == 17
    assert all(r["motivo"] for r in rows)                       # motivo sempre
    assert {r["classificação"] for r in rows} == {"Sim", "Parcial", "Não"}


def test_conciliation_values_in_brazilian_format(outputs):
    rows = read_csv(outputs / "conciliacao.csv")
    first = rows[0]
    assert (first["origem"], first["data"], first["valor"]) == ("Itaú", "05/10/2026", "12.500,00")
    lucas = next(r for r in rows if "LUCAS" in r["descrição"])
    assert lucas["ID do CRM"] == "F005 + F006"


def test_excel_friendly_format(outputs):
    raw = (outputs / "conciliacao.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                      # BOM do UTF-8
    assert raw.splitlines()[0].count(b";") == 7                 # separador ;


def test_unmatched_and_alerts(outputs):
    unmatched = read_csv(outputs / "crm_sem_recebimento.csv")
    assert [r["ID do Registro"] for r in unmatched] == [
        "F004", "F009", "F010", "F012", "F014", "F017", "F018", "F019",
    ]
    alerts = read_csv(outputs / "alertas.csv")
    assert alerts[0]["gravidade"] == "atenção"
    assert sum(a["gravidade"] == "atenção" for a in alerts) == 5


def test_is_used_never_appears_in_outputs(outputs):
    # is_used é controle interno da regra um para um, não informação para o financeiro.
    for path in outputs.iterdir():
        assert "is_used" not in path.read_text(encoding="utf-8-sig").lower()


def test_rejected_file_writes_nothing(tmp_path, capsys):
    bad = tmp_path / "itau.csv"
    bad.write_text("Data;Historico\n05/10/2026;PIX\n", encoding="utf-8")
    saida = tmp_path / "saida"
    code = main([*ARGS, "--itau", str(bad), "--saida", str(saida)])
    assert code == 1
    assert not saida.exists()
    assert "colunas ausentes" in capsys.readouterr().err


def test_missing_file_is_a_clear_error(tmp_path, capsys):
    code = main([*ARGS, "--crm", str(tmp_path / "nao_existe.csv"),
                 "--saida", str(tmp_path / "saida")])
    assert code == 1
    assert "Erro" in capsys.readouterr().err
