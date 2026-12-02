"""Modelos dos arquivos de entrada (extratos e CRM).

Aqui ficam apenas os modelos de dados, sem regra de negócio nem conciliação.
A única validação é recusar valores que o modelo não aceita (ex.: banco desconhecido).

slots=True -> menos memória por objeto (sem __dict__), importante para volume grande.
"""

import datetime as dt
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


def _normalize(text: str) -> str:
    """'  Itaú ' -> 'itau': sem acento, sem espaços nas pontas, minúsculo."""
    decomposed = unicodedata.normalize("NFKD", text)  # 'ú' vira 'u' + acento separado
    without_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return without_accents.strip().casefold()


class Bank(StrEnum):
    """Bancos conhecidos. Um terceiro banco gera erro em vez de passar despercebido."""

    ITAU = "itau"
    CHASE = "chase"

    @classmethod
    def parse(cls, text: str) -> "Bank":
        """Aceita 'Itaú', 'itau', 'ITAU', ' Chase '...; qualquer outro valor é erro."""
        try:
            return cls(_normalize(text))
        except ValueError:
            raise ValueError(f"banco desconhecido: '{text}' (esperado Itaú ou Chase)") from None


@dataclass(slots=True)
class BankTransaction:
    """Uma linha de extrato bancário, já traduzida para o formato comum.

    O leitor NÃO decide se a linha é crédito, tarifa ou saldo: isso é regra de
    negócio e fica em rules.py. Aqui só guardamos o que veio, já convertido.
    """

    source: Bank
    line: int                 # número da linha no arquivo (para rastrear o motivo)
    date: dt.date
    description: str
    amount: Decimal | None    # None nas linhas de saldo do Itaú (sem valor)
    currency: str             # "BRL" ou "USD", definida pela conta
    bank_type: str | None     # coluna Type do Chase (CREDIT/DEBIT); Itaú não tem
    # Marcado pela conciliação quando o lançamento já foi usado (ex.: num parcelamento).
    # compare=False: não entra na comparação de igualdade entre dois lançamentos.
    is_used: bool = field(default=False, compare=False)


@dataclass(slots=True)
class CrmRecord:
    """Uma linha do relatório de recebimentos do CRM (a fonte da verdade)."""

    id: str
    line: int
    finance_name: str         # "Nome do Financeiro" (onde aparece REPASSE)
    opportunity: str          # "OP-10245"
    payer: str
    date: dt.date
    amount: Decimal
    currency: str
    payment_type: str
    bank: Bank
    # Regra "um para um": marcado quando o registro já foi casado com um crédito.
    is_used: bool = field(default=False, compare=False)
