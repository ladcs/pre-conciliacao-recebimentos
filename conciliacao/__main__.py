"""Ponto de entrada: python -m conciliacao

Lê os dois extratos e o relatório do CRM, concilia e escreve três CSVs em saida/.
Os caminhos têm padrão nos arquivos de dados/, mas podem ser trocados por argumento
(ex.: para rodar o mês seguinte sem mexer no código).
"""

import argparse
import datetime as dt
import itertools
import sys
from collections import Counter
from pathlib import Path

from conciliacao.alerts import Severity, build_alerts
from conciliacao.conciliator import Classification, conciliate
from conciliacao.reader import ReadError, read_chase, read_crm, read_itau
from conciliacao.report import write_alerts, write_conciliation, write_unmatched
from conciliacao.triage import triage_crm, triage_transactions

DADOS = Path("dados")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m conciliacao",
        description="Pré-conciliação de recebimentos: extratos bancários x CRM.",
    )
    parser.add_argument("--itau", type=Path, default=DADOS / "extrato_itau_out2026.csv")
    parser.add_argument("--chase", type=Path, default=DADOS / "extrato_chase_oct2026.csv")
    parser.add_argument("--crm", type=Path, default=DADOS / "crm_financeiros_zoho.csv")
    parser.add_argument("--saida", type=Path, default=Path("saida"),
                        help="pasta onde os CSVs serão gravados (padrão: saida)")
    parser.add_argument("--hoje", type=lambda s: dt.datetime.strptime(s, "%d/%m/%Y").date(),
                        default=None,
                        help="data de referência para 'data no futuro', dd/mm/aaaa "
                             "(padrão: hoje)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    issues = []

    # Tudo é lido e processado ANTES de gravar qualquer saída: se um arquivo for
    # recusado (cabeçalho, encoding, datas invertidas acima de 10%), nada é escrito
    # e não fica relatório pela metade.
    try:
        bank = triage_transactions(itertools.chain(
            read_itau(args.itau, issues=issues, today=args.hoje),
            read_chase(args.chase, issues=issues, today=args.hoje),
        ))
        crm = triage_crm(read_crm(args.crm, issues=issues, today=args.hoje))
    except (ReadError, OSError) as error:
        print(f"Erro: {error}", file=sys.stderr)
        print("Nenhuma saída foi gravada.", file=sys.stderr)
        return 1

    result = conciliate(bank.credits, crm.records, [d.item for d in crm.discarded])
    alerts = build_alerts(issues, bank, crm, result)

    write_conciliation(args.saida / "conciliacao.csv", result.results)
    write_unmatched(args.saida / "crm_sem_recebimento.csv", result.unmatched_records)
    write_alerts(args.saida / "alertas.csv", alerts)

    counts = Counter(r.classification for r in result.results)
    severities = Counter(a.severity for a in alerts)
    print(f"Créditos conciliados: {len(result.results)} "
          f"(Sim: {counts[Classification.YES]}, Parcial: {counts[Classification.PARTIAL]}, "
          f"Não: {counts[Classification.NO]})")
    print(f"Registros do CRM sem recebimento: {len(result.unmatched_records)}")
    print(f"Alertas: {len(alerts)} (atenção: {severities[Severity.ATTENTION]}, "
          f"informativo: {severities[Severity.INFO]})")
    print(f"Saídas gravadas em {args.saida}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
