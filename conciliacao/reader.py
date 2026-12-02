"""Leitores dos três CSVs de entrada.

Cada arquivo vem de um sistema diferente (separador, formato de data e de valor
diferentes). Cada leitor traduz o seu formato para o modelo comum de models.py.

Todos são geradores (yield): devolvem uma linha por vez, sem carregar o arquivo
inteiro na memória. Quem chama decide se guarda tudo em lista ou processa em fluxo.

Tratamento de erros:
- Erro em UMA linha (data/valor inválido, campo obrigatório vazio): a linha é
  pulada e registrada como ReadIssue na lista `issues` (vira alerta).
- Erro no ARQUIVO (cabeçalho errado, encoding errado): ReadError, o arquivo
  inteiro é recusado, porque nenhuma linha dele é confiável.
- Data no formato invertido (mm/dd em vez de dd/mm, ou o contrário) é corrigida
  e registrada como alerta "data corrigida". Se mais de 10% das linhas do arquivo
  vierem invertidas, o arquivo é recusado (ReadError).
- Se `issues` não for informada, qualquer erro de linha também gera ReadError.
  Assim nenhuma linha é perdida em silêncio por esquecimento de quem chama.
"""

import codecs
import csv
import datetime as dt
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import TypeVar

from conciliacao.models import Bank, BankTransaction, CrmRecord
from conciliacao.rules import ACCOUNT_CURRENCY

T = TypeVar("T")


class ReadError(ValueError):
    """Arquivo ou linha que não pôde ser interpretado. A mensagem diz onde."""


class IssueAction(StrEnum):
    """O que o leitor fez com a linha problemática."""

    SKIPPED = "linha ignorada"       # não pôde ser lida e ficou de fora
    DATE_SWAPPED = "data corrigida"  # data veio invertida (dd/mm x mm/dd) e foi corrigida


@dataclass(slots=True, frozen=True)
class ReadIssue:
    """Problema encontrado na leitura de uma linha. Vira alerta no relatório.

    Não é modelo de arquivo de entrada (por isso não está em models.py): é o
    registro do que o leitor pulou ou corrigiu, para nada sumir sem aviso.
    """

    file: str                 # nome do arquivo
    line: int                 # número da linha no arquivo
    action: IssueAction
    reason: str               # motivo em português, ex.: "valor inválido: '12,5,00'"
    raw: str                  # conteúdo original da linha, para o financeiro conferir


# ----------------------------------------------------------------- encoding

# BOM = marcador no início do arquivo. Quando existe, o encoding é certo.
BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

# Sem BOM, testamos nesta ordem:
# - utf-8: é rígido; texto latin-1/cp1252 com acento (ex.: "ç" = byte 0xE7)
#   gera UnicodeDecodeError, então não há risco de aceitar o encoding errado.
# - cp1252: padrão do Excel/Windows no Brasil.
# - latin-1: aceita qualquer byte, então é o último recurso (nunca falha).
CANDIDATES = ("utf-8", "cp1252", "latin-1")

CHUNK_SIZE = 64 * 1024  # 64 KB por leitura: memória constante, mesmo em arquivo grande.


def _decodes_fully(path: Path, encoding: str) -> bool:
    """True se o arquivo inteiro é válido no encoding, lendo em blocos (memória O(1))."""
    decoder = codecs.getincrementaldecoder(encoding)()
    try:
        with open(path, "rb") as file:
            while chunk := file.read(CHUNK_SIZE):
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        # Encoding errado para este arquivo: não é erro, só tentamos o próximo.
        return False
    return True


def detect_encoding(path: str | Path) -> str:
    """Descobre o encoding do arquivo: primeiro pelo BOM, depois testando candidatos."""
    path = Path(path)
    with open(path, "rb") as file:
        head = file.read(4)
    for bom, encoding in BOMS:
        if head.startswith(bom):
            return encoding
    for encoding in CANDIDATES:
        if _decodes_fully(path, encoding):
            return encoding
    raise ReadError(f"{path.name}: não foi possível identificar o encoding")


# ---------------------------------------------------------------- conversões
# Todas levantam ValueError com mensagem em português; o leitor transforma isso
# em ReadIssue (linha pulada) ou ReadError (modo estrito).


def _to_decimal(text: str, original: str) -> Decimal:
    """Converte texto já normalizado ('12500.00') em Decimal finito."""
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"valor inválido: '{original}'") from None
    # Decimal aceita "NaN" e "Infinity" sem erro; para dinheiro isso é inválido.
    if not value.is_finite():
        raise ValueError(f"valor inválido: '{original}'")
    return value


def parse_amount_br(text: str) -> Decimal | None:
    """'12.500,00' -> Decimal('12500.00'); '-89,90' -> Decimal('-89.90'); '' -> None."""
    text = text.strip()
    if not text:
        return None
    return _to_decimal(text.replace(".", "").replace(",", "."), text)


def parse_amount_us(text: str) -> Decimal | None:
    """'25,000.00' -> Decimal('25000.00'); '-15.00' -> Decimal('-15.00'); '' -> None."""
    text = text.strip()
    if not text:
        return None
    return _to_decimal(text.replace(",", ""), text)


def parse_amount_plain(text: str) -> Decimal:
    """'12500.00' -> Decimal('12500.00'). Formato do CRM; valor obrigatório."""
    text = text.strip()
    if not text:
        raise ValueError("valor vazio")
    return _to_decimal(text, text)


@dataclass(slots=True, frozen=True)
class DateFormat:
    pattern: str   # formato do strptime
    label: str     # como aparece nas mensagens


DATE_BR = DateFormat("%d/%m/%Y", "dd/mm/aaaa")
DATE_US = DateFormat("%m/%d/%Y", "mm/dd/aaaa")

# Acima desta fração de datas invertidas, o arquivo é recusado: provavelmente
# está todo no outro formato, e as datas ambíguas (dia <= 12) foram lidas erradas.
MAX_SWAPPED_RATIO = Decimal("0.10")


def _try_parse(text: str, fmt: DateFormat) -> dt.date | None:
    try:
        return dt.datetime.strptime(text, fmt.pattern).date()
    except ValueError:
        return None


def parse_date(
    text: str, expected: DateFormat, alternate: DateFormat, today: dt.date
) -> tuple[dt.date, str | None]:
    """Lê a data no formato esperado, usando o invertido quando o esperado não serve.

    Devolve (data, motivo_da_correção). O motivo é None quando não houve inversão.
    Uma leitura "não serve" se for inválida ou se cair no futuro (depois de `today`):
    extrato e recebimento não podem ter data futura.

    Exemplos com expected=DATE_BR e today=01/11/2026:
      '05/10/2026' -> 05/10 (sem correção; 10/05 também seria passado: ambígua)
      '10/25/2026' -> 25/10 (corrigida: mês 25 não existe)
      '02/11/2026' -> 11/02 (corrigida: 02/11 seria futuro)
      '12/12/2026' -> ValueError (futuro nos dois formatos)
      '32/10/2026' -> ValueError (inválida nos dois formatos)
    """
    text = text.strip()
    primary = _try_parse(text, expected)
    secondary = _try_parse(text, alternate)

    if primary is None and secondary is None:
        raise ValueError(f"data inválida: '{text}' (esperado {expected.label})")

    primary_future = primary is not None and primary > today
    secondary_future = secondary is not None and secondary > today

    if primary is not None and not primary_future:
        return primary, None
    if secondary is not None and not secondary_future:
        why = "no futuro" if primary_future else "inválida"
        return secondary, (
            f"data '{text}' {why} como {expected.label}; "
            f"lida como {alternate.label} = {secondary:%d/%m/%Y}"
        )
    raise ValueError(f"data no futuro: '{text}' (referência {today:%d/%m/%Y})")


class _DateReader:
    """Lê as datas de UM arquivo e anota as correções da linha atual.

    O leitor de cada formato chama read_date(texto) sem se preocupar com inversão;
    o laço comum (_read) decide depois se a correção vira alerta ou erro.
    """

    __slots__ = ("expected", "alternate", "today", "pending")

    def __init__(self, expected: DateFormat, today: dt.date) -> None:
        self.expected = expected
        self.alternate = DATE_US if expected is DATE_BR else DATE_BR
        self.today = today
        self.pending: list[str] = []  # correções da linha atual

    def __call__(self, text: str) -> dt.date:
        value, correction = parse_date(text, self.expected, self.alternate, self.today)
        if correction:
            self.pending.append(correction)
        return value


# ------------------------------------------------------------------ genérico


def _field(row: dict, name: str) -> str:
    """Valor da coluna sem espaços. Linha com colunas faltando vem como None -> ''."""
    return (row.get(name) or "").strip()


def _raw(row: dict, delimiter: str) -> str:
    """Reconstrói a linha original para mostrar no alerta."""
    values = [v for k, v in row.items() if k is not None and v is not None]
    return delimiter.join(values)


def _check_shape(row: dict) -> None:
    """Recusa linha truncada ou com colunas a mais.

    O DictReader preenche colunas faltando com None e junta as excedentes na
    chave None. Sem esta checagem, uma linha cortada ("08/10/2026") passaria
    como se fosse uma linha de saldo, com valor vazio.
    """
    if None in row:
        raise ValueError("linha com colunas a mais (separador dentro de um campo?)")
    if any(value is None for value in row.values()):
        raise ValueError("linha incompleta (colunas faltando)")


def _rows(
    path: Path, delimiter: str, columns: set[str], encoding: str | None
) -> Iterator[tuple[int, dict]]:
    """Abre o CSV, confere o cabeçalho e devolve (número da linha, dicionário da linha).

    encoding=None -> detecta automaticamente. Informar o encoding pula a detecção.
    newline="" é exigido pelo módulo csv: ele mesmo trata \\r\\n (o extrato do Itaú
    usa quebra de linha do Windows).
    """
    encoding = encoding or detect_encoding(path)
    line_no = 0  # última linha lida com sucesso; usada só na mensagem de erro
    try:
        with open(path, encoding=encoding, newline="") as file:
            reader = csv.DictReader(file, delimiter=delimiter)
            # Rede de segurança: se o encoding estiver errado, nomes com acento
            # ("Lançamento") não batem e o erro aparece aqui, não no meio dos dados.
            missing = columns - set(reader.fieldnames or [])
            if missing:
                raise ReadError(
                    f"{path.name} (encoding {encoding}): colunas ausentes no cabeçalho: "
                    f"{sorted(missing)}"
                )
            # A linha 1 é o cabeçalho, então os dados começam na linha 2.
            for line_no, row in enumerate(reader, start=2):
                yield line_no, row
    except UnicodeDecodeError as error:
        # Só acontece quando o encoding foi informado manualmente e está errado
        # (ex.: arquivo latin-1 lido como utf-8). A detecção automática já evita isso.
        raise ReadError(
            f"{path.name}: o arquivo não está em {encoding} "
            f"(falha perto da linha {line_no + 1}). "
            f"Informe outro encoding ou deixe em branco para detectar automaticamente."
        ) from error


def _report(
    issues: list[ReadIssue] | None, path: Path, line_no: int,
    action: IssueAction, reason: str, row: dict, delimiter: str,
) -> None:
    """Registra o problema na lista; sem lista (modo estrito), interrompe."""
    if issues is None:
        raise ReadError(f"{path.name}, linha {line_no}: {reason}")
    issues.append(ReadIssue(file=path.name, line=line_no, action=action,
                            reason=reason, raw=_raw(row, delimiter)))


def _check_swapped_ratio(path: Path, swapped: int, total: int, dates: _DateReader) -> None:
    """Recusa o arquivo se datas invertidas passarem de MAX_SWAPPED_RATIO."""
    if total and Decimal(swapped) / Decimal(total) > MAX_SWAPPED_RATIO:
        percent = Decimal(100 * swapped) / Decimal(total)
        raise ReadError(
            f"{path.name}: {swapped} de {total} linhas ({percent:.0f}%) com data no "
            f"formato {dates.alternate.label} em vez de {dates.expected.label}, acima do "
            f"limite de {MAX_SWAPPED_RATIO:.0%}. O arquivo provavelmente está todo em "
            f"{dates.alternate.label}, e datas com dia até 12 podem ter sido lidas "
            f"erradas sem erro. Verifique o formato do arquivo."
        )


def _read(
    path: Path,
    delimiter: str,
    columns: set[str],
    encoding: str | None,
    issues: list[ReadIssue] | None,
    date_format: DateFormat,
    today: dt.date | None,
    build: Callable[[int, dict, _DateReader], T],
) -> Iterator[T]:
    """Laço comum aos três leitores: converte cada linha e trata os problemas.

    `build` é a função específica de cada formato que monta o objeto a partir da
    linha; ela recebe `read_date` para ler datas aceitando o formato invertido.

    Ao final do arquivo, confere o limite de datas invertidas. Isso só acontece no
    fim porque, lendo em fluxo, o total de linhas só é conhecido ali. Quem chama
    deve consumir o gerador inteiro antes de gerar qualquer saída.
    """
    # Referência para "data no futuro". Informável para testes reproduzíveis.
    read_date = _DateReader(date_format, today or dt.date.today())
    total = swapped = 0
    for line_no, row in _rows(path, delimiter, columns, encoding):
        total += 1
        read_date.pending.clear()
        try:
            _check_shape(row)
            record = build(line_no, row, read_date)
        except ValueError as error:
            _report(issues, path, line_no, IssueAction.SKIPPED, str(error), row, delimiter)
            continue
        if read_date.pending:
            swapped += 1
            for reason in read_date.pending:
                _report(issues, path, line_no, IssueAction.DATE_SWAPPED, reason, row, delimiter)
        yield record
    _check_swapped_ratio(path, swapped, total, read_date)


# ------------------------------------------------------------------ leitores

ITAU_COLUMNS = {"Data", "Lançamento", "Valor (R$)"}
CHASE_COLUMNS = {"Posting Date", "Description", "Amount", "Type"}
CRM_COLUMNS = {
    "ID do Registro", "Nome do Financeiro", "Número da Oportunidade", "Pagador",
    "Data de Recebimento", "Valor Recebido", "Moeda", "Tipo de Pagamento", "Banco",
}


def read_itau(
    path: str | Path,
    encoding: str | None = None,
    issues: list[ReadIssue] | None = None,
    today: dt.date | None = None,
) -> Iterator[BankTransaction]:
    """Extrato Itaú: separador ';', data dd/mm/aaaa, valor 12.500,00, conta em BRL."""

    def build(line_no: int, row: dict, read_date: _DateReader) -> BankTransaction:
        return BankTransaction(
            source=Bank.ITAU,
            line=line_no,
            date=read_date(_field(row, "Data")),
            description=_field(row, "Lançamento"),
            amount=parse_amount_br(_field(row, "Valor (R$)")),  # vazio = linha de saldo
            currency=ACCOUNT_CURRENCY[Bank.ITAU],
            bank_type=None,
        )

    return _read(Path(path), ";", ITAU_COLUMNS, encoding, issues, DATE_BR, today, build)


def read_chase(
    path: str | Path,
    encoding: str | None = None,
    issues: list[ReadIssue] | None = None,
    today: dt.date | None = None,
) -> Iterator[BankTransaction]:
    """Extrato Chase: separador ',', data mm/dd/aaaa, valor "25,000.00", conta em USD."""

    def build(line_no: int, row: dict, read_date: _DateReader) -> BankTransaction:
        return BankTransaction(
            source=Bank.CHASE,
            line=line_no,
            date=read_date(_field(row, "Posting Date")),
            description=_field(row, "Description"),
            amount=parse_amount_us(_field(row, "Amount")),
            currency=ACCOUNT_CURRENCY[Bank.CHASE],
            bank_type=_field(row, "Type").upper(),
        )

    return _read(Path(path), ",", CHASE_COLUMNS, encoding, issues, DATE_US, today, build)


def read_crm(
    path: str | Path,
    encoding: str | None = None,
    issues: list[ReadIssue] | None = None,
    today: dt.date | None = None,
) -> Iterator[CrmRecord]:
    """Relatório do CRM: separador ',', data dd/mm/aaaa, valor 12500.00."""

    def build(line_no: int, row: dict, read_date: _DateReader) -> CrmRecord:
        record_id = _field(row, "ID do Registro")
        if not record_id:
            raise ValueError("ID do registro vazio")
        return CrmRecord(
            id=record_id,
            line=line_no,
            finance_name=_field(row, "Nome do Financeiro"),
            opportunity=_field(row, "Número da Oportunidade"),
            payer=_field(row, "Pagador"),
            date=read_date(_field(row, "Data de Recebimento")),
            amount=parse_amount_plain(_field(row, "Valor Recebido")),
            currency=_field(row, "Moeda").upper(),
            payment_type=_field(row, "Tipo de Pagamento"),
            bank=Bank.parse(_field(row, "Banco")),  # banco desconhecido -> linha ignorada
        )

    return _read(Path(path), ",", CRM_COLUMNS, encoding, issues, DATE_BR, today, build)
