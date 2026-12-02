"""Regras de negócio usadas na conciliação.

Funções que só leem os dados e devolvem uma resposta: não alteram nada (nem
is_used, que quem marca é o conciliador) e não guardam estado.
Quem decide o casamento (um para um, empate, somas) é o conciliator.py;
aqui ficam só as perguntas que ele faz sobre UM crédito e UM registro:

- O registro é compatível com o crédito?   -> check_compatibility / is_compatible
- Que evidências ligam os dois?            -> evidence (oportunidade, nome, tipo,
                                              diferença de valor e de data)

A ordem de desempate (filtros em sequência) fica no conciliator.py.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import TypeVar

from conciliacao.models import Bank, BankTransaction, CrmRecord

T = TypeVar("T")

# ------------------------------------------------------------ normalização


def normalize_text(text: str) -> str:
    """'João Pedro-Silva' -> 'JOAO PEDRO SILVA': sem acento, maiúsculo, só letras/números."""
    decomposed = unicodedata.normalize("NFKD", text)  # 'ã' vira 'a' + til separado
    without_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", without_accents.upper()).split())


def tokens(text: str) -> list[str]:
    """Palavras do texto já normalizado."""
    return normalize_text(text).split()


def format_money(value: Decimal) -> str:
    """Decimal('29750.00') -> '29.750,00' (formato brasileiro, para os motivos)."""
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def format_percent(value: Decimal) -> str:
    """Decimal('0.8333') -> '0,83%'."""
    return f"{value:.2f}".replace(".", ",") + "%"


# ------------------------------------------------------------- oportunidade

# Formatos vistos: OP10245, OP-10245, REF 10252, REF OP10301.
# Só conta com prefixo OP ou REF: número solto não, porque "TED 341" (código do
# banco) e "AG 0912" (agência) não são oportunidade.
_OPPORTUNITY = re.compile(r"\b(?:OP|REF)[\s\-:]*(?:OP[\s\-]*)?(\d+)\b")


def extract_opportunity(text: str) -> str | None:
    """Número da oportunidade citado no texto, sem prefixo e sem zeros à esquerda.

    'TED 341 MARIANA C FERREIRA OP10245' -> '10245'
    'PIX RECEBIDO JOAO PEDRO SILVA'      -> None (a maioria das linhas não cita)
    Serve também para o CRM: 'OP-10245'  -> '10245'
    """
    found = _OPPORTUNITY.search(text.upper())
    return str(int(found.group(1))) if found else None


# --------------------------------------------------------------------- nome

# Não ajudam a identificar a pessoa/empresa.
_IGNORED_NAME_WORDS = {
    "DE", "DA", "DO", "DOS", "DAS", "E",              # ligação (pt)
    "OF", "THE", "AND",                                # ligação (en)
    "LTDA", "LLC", "INC", "SA", "ME", "EIRELI", "CO",  # sufixos de empresa
}


def name_words(text: str) -> list[str]:
    """Palavras que identificam a pessoa/empresa (sem ligação nem sufixo de empresa)."""
    return [w for w in tokens(text) if w not in _IGNORED_NAME_WORDS]


def name_matches(payer: str, description: str) -> bool:
    """O pagador do CRM aparece na descrição do extrato?

    Compara do CRM para a descrição (não é preciso cortar prefixos como
    "PIX RECEBIDO" ou "WIRE INCOMING ORG:"). Cada palavra do pagador pode
    aparecer inteira ("FERREIRA") ou como inicial solta ("C" para Costa).

    Bate se:
      - pelo menos 2 palavras do pagador aparecem inteiras
        (ou 1, se o pagador tiver uma palavra só), OU
      - 1 aparece inteira e todas as outras aparecem como inicial ("SILVA J P").

    Exemplos:
      'Mariana Costa Ferreira' x 'TED 341 MARIANA C FERREIRA OP10245' -> True
      'João Pedro Silva'       x 'PIX RECEBIDO SILVA J P'             -> True
      'Gustavo Rocha Pereira'  x 'PIX RECEBIDO BEATRIZ ROCHA'         -> False

    Limitação: a regra olha a descrição inteira. Um pagador cujo nome coincida
    com outro trecho da descrição (ex.: banco intermediário "VIA BANK OF AMERICA")
    bateria. Refinamento possível: no Chase, comparar só o trecho após "ORG:".
    """
    payer_words = name_words(payer)
    if not payer_words:
        return False
    description_words = tokens(description)
    full_words = set(description_words)
    # Counter: cada inicial da descrição só pode ser usada uma vez
    # ("J" sozinho não pode valer para JOAO e para JOSE ao mesmo tempo).
    initials = Counter(w for w in description_words if len(w) == 1)

    full_hits = [w for w in payer_words if w in full_words]
    if len(full_hits) >= min(2, len(payer_words)):
        return True

    remaining = [w for w in payer_words if w not in full_words]
    if len(full_hits) == 1 and remaining:
        for word in remaining:
            if initials[word[0]] == 0:
                return False
            initials[word[0]] -= 1
        return True
    return False


# -------------------------------------------------------- tipo de pagamento


class PaymentType(StrEnum):
    PIX = "PIX"
    TED = "TED"
    DEPOSIT = "Depósito"
    WIRE = "Wire"


# Palavra (já normalizada) -> tipo. Vale para a descrição do extrato e para a
# coluna "Tipo de Pagamento" do CRM. No Chase, a coluna Type (CREDIT/DEBIT) NÃO
# é tipo de pagamento; o tipo sai da descrição ("WIRE INCOMING", "FEDWIRE").
_PAYMENT_WORDS = {
    "PIX": PaymentType.PIX,
    "TED": PaymentType.TED,
    "DEP": PaymentType.DEPOSIT,
    "DEPOSITO": PaymentType.DEPOSIT,
    "WIRE": PaymentType.WIRE,
    "FEDWIRE": PaymentType.WIRE,
}


def parse_payment_type(text: str) -> PaymentType | None:
    """Tipo de pagamento citado no texto; None se não der para saber.

    Diferente do enum Bank, tipo desconhecido NÃO é erro: descrições variam e o
    CRM pode ter outros tipos (ex.: Boleto). Desconhecido só não ajuda no desempate.
    """
    for word in tokens(text):
        if word in _PAYMENT_WORDS:
            return _PAYMENT_WORDS[word]
    return None


# ----------------------------------------------------------- compatibilidade

# Moeda de cada conta. Os extratos não têm coluna de moeda: ela vem da conta.
ACCOUNT_CURRENCY = {Bank.ITAU: "BRL", Bank.CHASE: "USD"}

# Tarifa bancária só REDUZ o valor recebido: o extrato pode vir até 1% abaixo
# do CRM, nunca acima.  CRM x 0,99 <= extrato <= CRM.
TOLERANCE = Decimal("0.01")


def crm_amount_range(bank_amount: Decimal) -> tuple[Decimal, Decimal]:
    """Faixa de valores do CRM compatíveis com um crédito (para busca binária).

    Invertendo  CRM x 0,99 <= extrato <= CRM:   extrato <= CRM <= extrato / 0,99
    """
    return bank_amount, bank_amount / (1 - TOLERANCE)


def amount_in_range(bank_amount: Decimal, crm_amount: Decimal) -> bool:
    return crm_amount * (1 - TOLERANCE) <= bank_amount <= crm_amount


def check_compatibility(tx: BankTransaction, record: CrmRecord) -> str | None:
    """None se compatível; senão, o motivo (em português) da incompatibilidade.

    Regra 2 do enunciado: mesma moeda, mesmo mês/ano, valor dentro da tolerância.
    Regra 5 (um para um): registro e crédito precisam estar livres (is_used=False).
    O motivo alimenta a coluna "motivo" (ex.: Carla: mesmo valor, mas outro mês).
    """
    # Regra "um para um": quem já foi usado sai na hora, sem nenhum outro teste.
    if record.is_used:
        return f"registro do CRM {record.id} já usado por outro crédito"
    if tx.is_used:
        return "crédito do extrato já usado em outra conciliação"
    if tx.amount is None:
        return "lançamento sem valor"
    if tx.currency.upper() != record.currency.upper():
        return f"moeda diferente (extrato {tx.currency}, CRM {record.currency})"
    if (tx.date.year, tx.date.month) != (record.date.year, record.date.month):
        return f"recebimento no CRM em outro mês ({record.date:%m/%Y})"
    if tx.amount > record.amount:
        return (f"valor do extrato acima do CRM "
                f"({format_money(tx.amount)} x {format_money(record.amount)})")
    if not amount_in_range(tx.amount, record.amount):
        percent = (record.amount - tx.amount) / record.amount * 100
        return f"valor {format_percent(percent)} abaixo do CRM, acima da tolerância de 1%"
    return None


def is_compatible(tx: BankTransaction, record: CrmRecord) -> bool:
    return check_compatibility(tx, record) is None


# ----------------------------------------------------------------- evidência


@dataclass(slots=True, frozen=True)
class Evidence:
    """O que liga um crédito a um registro compatível do CRM."""

    opportunity: bool        # oportunidade citada no extrato = a do registro
    name: bool               # pagador do CRM aparece na descrição
    payment_type: bool       # mesmo tipo de pagamento (PIX, TED...)
    amount_diff: Decimal     # CRM - extrato (>= 0 quando compatível)
    date_diff: int           # dias entre as datas, nos dois sentidos (banco pode
                             # vir depois do CRM, ex.: Gustavo 21/10 -> 23/10)

    @property
    def is_strong(self) -> bool:
        """Regra 4 do enunciado: evidência forte = oportunidade ou nome do pagador."""
        return self.opportunity or self.name


def evidence(tx: BankTransaction, record: CrmRecord) -> Evidence:
    """Evidências entre um crédito e um registro (supõe que já são compatíveis)."""
    cited = extract_opportunity(tx.description)
    tx_type = parse_payment_type(tx.description)
    return Evidence(
        opportunity=cited is not None and cited == extract_opportunity(record.opportunity),
        name=name_matches(record.payer, tx.description),
        payment_type=tx_type is not None and tx_type == parse_payment_type(record.payment_type),
        amount_diff=abs(record.amount - (tx.amount or Decimal(0))),
        date_diff=abs((tx.date - record.date).days),
    )


# ------------------------------------------------------------------ triagem

# Palavras que indicam estorno na descrição (já normalizadas: sem acento, maiúsculas).
# Se alguma aparecer, o lançamento negativo é tratado como estorno e anula um crédito.
# Tarifas e débitos comuns também são negativos, mas NÃO anulam crédito nenhum.
REVERSAL_WORDS = ["ESTORNO", "DEVOLUCAO", "REVERSAL", "RETURN", "RETURNED"]


def is_reversal(tx: BankTransaction) -> bool:
    """Lançamento negativo com palavra de estorno na descrição."""
    if tx.amount is None or tx.amount >= 0:
        return False
    words = set(tokens(tx.description))
    return any(word in words for word in REVERSAL_WORDS)


def reversal_name_matches(reversal: BankTransaction, credit: BankTransaction) -> bool:
    """O nome citado no estorno aparece na descrição do crédito?

    'ESTORNO TED GUSTAVO R PEREIRA' x 'TED GUSTAVO R PEREIRA OP-10288' -> True
    Tira do estorno as palavras de estorno e de tipo de pagamento (não são nome)
    e reaproveita a mesma regra de nome por palavras.
    """
    ignored = set(REVERSAL_WORDS) | set(_PAYMENT_WORDS)
    name = " ".join(w for w in tokens(reversal.description) if w not in ignored)
    return name_matches(name, credit.description)


def same_payment_type(a: str, b: str) -> bool:
    type_a = parse_payment_type(a)
    return type_a is not None and type_a == parse_payment_type(b)


def is_repasse(record: CrmRecord) -> bool:
    """Regra 7: 'REPASSE' no nome do financeiro -> não é recebimento de cliente."""
    return "REPASSE" in tokens(record.finance_name)


# ------------------------------------------------------------------- filtros


def narrow(candidates: list[T], keep: Callable[[T], bool]) -> list[T]:
    """Aplica o filtro; se ele esvaziar a lista, ignora o filtro.

    É a regra "se retornar vazio, pega o próximo critério": a falta de uma
    evidência (ex.: nome) não elimina candidatos, só deixa de ajudar.
    """
    kept = [c for c in candidates if keep(c)]
    return kept or candidates
