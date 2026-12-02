# Pré-conciliação de recebimentos — TTW Group

Lê os extratos do Itaú e do Chase e o relatório de recebimentos do CRM e, para cada
crédito do extrato, diz se encontrou o registro correspondente no CRM, com que
segurança (Sim / Parcial / Não) e por quê.

## Como rodar

Requisito: Python 3.11+ (testado no 3.13). Só biblioteca padrão.

```bash
python3 -m conciliacao
```

Lê `dados/` e grava em `saida/` (CSV com `;` e UTF-8 com BOM, para abrir no Excel):

| Arquivo | Conteúdo |
|---|---|
| `conciliacao.csv` | uma linha por crédito: origem, data, descrição, valor, moeda, classificação, ID do CRM, motivo |
| `crm_sem_recebimento.csv` | registros do CRM que nenhum crédito usou |
| `alertas.csv` | alertas com gravidade (atenção / informativo) |

Outro mês: `python3 -m conciliacao --itau A.csv --chase B.csv --crm C.csv --saida pasta`

Testes: `make setup && make test` (pytest é a única dependência, só para testes).

## Decisões tomadas

**Stack.** Python puro com a leitura sendo O(n), o custo real
está no casamento, que tem estado (um para um, desempate, somas). Se usasse DF aqui viraria laço linha
a linha de qualquer forma. Todo valor monetário em `Decimal`, nunca float.

**Leitura**
- Encoding detectado por arquivo (BOM → UTF-8 → cp1252 → latin-1), em blocos de 64 KB.
- Linha inválida (data, valor, colunas) é ignorada e vira alerta; não trava o mês.
  Erro no arquivo inteiro (cabeçalho, encoding) recusa o arquivo e nada é gravado.
- Data em formato invertido (dd/mm × mm/dd) é corrigida com alerta quando detectável:
  dia > 12, ou data que cairia no futuro. Se mais de 10% das linhas de um arquivo
  vierem invertidas, ele é recusado (as datas ambíguas, como 05/10, estariam erradas).

**Triagem (regras 1 e 7)**
- Saem: linhas de saldo, débitos, tarifas e registros com REPASSE, todos registrados
  nos alertas com o motivo.
- Estorno é o negativo cuja descrição tem uma palavra da lista (`ESTORNO`, `DEVOLUCAO`,
  `REVERSAL`...). Tarifa também é negativa, mas não anula crédito.
- *Interpretação além do enunciado:* o estorno é pareado com o crédito que devolveu
  (mesmo banco, valor exato, **antes dele na ordem do extrato**), e os dois saem. Sem
  isso, no caso do Gustavo o crédito devolvido viraria "Sim" e o novo um "Não" falso.

**Compatibilidade (regra 2)**
- Mesma moeda, mesmo mês/ano e valor com até **1% para baixo** do CRM
  (`CRM × 0,99 ≤ extrato ≤ CRM`): tarifa só reduz o valor. Extrato acima do CRM não
  casa e gera alerta.
- Mês/ano e não data exata: o banco às vezes credita dias depois (Gustavo 21→23/10).

**Evidência e desempate (regras 3 e 4)**
- Evidência forte: **oportunidade** citada na descrição (`OP10245`, `OP-10245`,
  `REF 10252`; só com prefixo, para `TED 341` não contar) ou **nome do pagador**
  (por palavras, inteiras ou iniciais, sem acento: `SILVA J P` = João Pedro Silva;
  `BEATRIZ ROCHA` não bate com Gustavo Rocha Pereira).
- Desempate por filtros em sequência: oportunidade → nome → tipo de pagamento →
  valor mais próximo → data mais próxima. Filtro que esvaziaria a lista é ignorado.
- **Sim**: evidência forte e nenhum outro candidato com evidência tão forte.
  **Parcial**: evidência fraca, concorrente tão forte, empate (ninguém é marcado) ou
  soma. **Não**: nenhum compatível; o motivo cita o registro mais parecido e por que
  não serve.

**Um para um, somas e ordem (regras 5 e 6)**
- Registro e crédito usados ficam marcados e não casam de novo.
- Split (1 crédito = 2 registros do mesmo cliente) e parcelamento (2 créditos = 1
  registro, os dois com o nome do pagador), com a mesma tolerância de 1% sobre o total.
- Passadas por força da evidência, para um crédito fraco não "roubar" o registro de
  outro: oportunidade → nome → somas → sem evidência. Valor exato antes de soma.

**Alertas**
- Duplicidade = todas as colunas iguais exceto o ID (F005/F006 do Lucas, hotel e
  aéreo, não são duplicados).
- Moeda do registro diferente da conta do banco (F014 em EUR no Itaú), sem câmbio.
- Crédito cujo único registro é REPASSE; estornos; linhas com problema na leitura.

**Escala.** Leitores são geradores; o CRM fica particionado por (moeda, ano, mês) e
ordenado por valor, com busca binária pela faixa de 1%; pares das somas por busca
binária; índice de palavras do nome. Custo próximo de O(n + m). Medido: ~375 bytes
por linha; **acima de ~1 milhão de linhas por execução, recomenda-se banco de dados**.

## O que faria diferente com mais tempo / em produção

- **Banco de dados** (SQLite/PostgreSQL com índices em moeda, data e valor) acima de
  ~1 milhão de linhas, ou processar uma partição (moeda, mês) por vez.
- **Configuração por fonte** (encoding, separador, formato de data, colunas), para
  incluir um banco novo sem mexer no código e sem depender da detecção de encoding.
- **Nome só no trecho do pagador**: no Chase, comparar apenas o que vem depois de
  `ORG:`, evitando coincidências com o banco intermediário (`VIA BANK OF AMERICA`).
- **Atribuição ótima global** (algoritmo húngaro) no lugar das passadas gulosas, se o
  volume de empates justificar.
- **Somas com mais de duas partes** (parcelamento em 3x ou mais).
- **Tela para o financeiro** resolver empates e Parciais, com a decisão gravada para o
  mês seguinte (ex.: aprender que certo pagador usa outro nome no banco).
- **Execução agendada** todo mês, com histórico das conciliações e acompanhamento dos
  registros que ficaram sem recebimento de um mês para o outro.
