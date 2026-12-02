# Pré-conciliação de recebimentos — TTW Group

Ferramenta que lê os extratos bancários (Itaú e Chase) e o relatório de recebimentos
do CRM e, para cada crédito do extrato, informa se encontrou o registro correspondente
no CRM, com que segurança (Sim / Parcial / Não) e por quê.

## Como rodar

_(em construção)_

## Decisões tomadas

### Biblioteca padrão do Python, sem pandas

A leitura de CSV custa O(n) em tempo e memória tanto com o módulo `csv` quanto com
pandas. O que domina o custo é o casamento entre extrato e CRM, que tem estado
(um registro do CRM não pode ser usado duas vezes, desempate, somas) e acabaria em
laço linha a linha mesmo no pandas. Além disso:

- pandas não tem `Decimal` vetorizado; valores monetários exigem precisão exata;
- colunas com campo vazio (linhas de saldo do Itaú) viram `NaN` e forçam `float`.

### Preparado para volume maior

- Leitores são geradores: processam uma linha por vez, sem carregar o arquivo inteiro.
- Modelos usam `dataclass(slots=True, frozen=True)`, que ocupa menos memória por objeto.
- Os registros do CRM são indexados por `(moeda, ano, mês)`. Como a regra de
  compatibilidade exige mesma moeda e mesmo mês, cada partição é independente.
  Assim cada crédito só é comparado com os candidatos da sua partição, e o custo
  total fica próximo de O(n + m) em vez de O(n × m).

### Limite de memória e quando usar banco de dados

Medição feita: cerca de 375 bytes por linha (objeto + índice). Considerando os índices
adicionais e o estado da conciliação, a estimativa conservadora é de ~1 KB por linha,
ou seja, ~1 GB de RAM por milhão de linhas.

**Acima de ~1 milhão de linhas por execução, recomenda-se usar um banco de dados**
(SQLite ou PostgreSQL com índices em moeda, data e valor) para a busca de candidatos,
em vez de manter tudo em memória. Alternativa intermediária: processar uma partição
`(moeda, ano, mês)` por vez, já que são independentes.

## O que faria diferente com mais tempo / em produção

_(em construção)_
