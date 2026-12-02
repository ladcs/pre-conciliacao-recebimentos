# CLAUDE.md — Pré-conciliação de recebimentos (teste técnico TTW Group)

## O que é este projeto

Teste técnico para a vaga de Analista de Desenvolvimento em TI na TTW Group.
Enunciado completo: `docs/enunciado.md` (leia antes de qualquer coisa).
Prazo de entrega: **03/12/2026 às 10:15**.

Depois da entrega há uma **conversa técnica de 30 minutos** em que eu (Luciano) preciso
explicar cada decisão do código. Por isso o objetivo não é só funcionar: eu preciso
entender e conseguir defender tudo.

## Como trabalhar comigo

- Trabalhe em etapas pequenas. Antes de cada etapa, diga o que vai fazer e por quê.
- Não escreva o projeto inteiro de uma vez. Uma etapa, eu reviso, depois a próxima.
- Quando houver uma decisão de negócio ambígua, **me pergunte** e apresente as opções
  com prós e contras. Não decida sozinho. A decisão final vai para o README.
- Explique trechos não óbvios em linguagem simples quando eu pedir.
- Faça commits pequenos com mensagem em português ao fim de cada etapa.
- Nunca faça push nem crie repositório remoto sem eu pedir.
- README, mensagens de commit, nomes de motivos e saída em **português (pt-BR)**.
- **Identificadores do código em inglês** (funções, classes, variáveis, campos).
  Comentários/docstrings e mensagens ao usuário em português.

## Stack

- Python 3, **somente biblioteca padrão** (`csv`, `dataclasses`, `decimal`, `datetime`, `re`).
  Motivo: a conciliação é lógica com estado (um para um, somas, motivo por linha),
  não operação vetorizada. Sem pandas.
- `decimal.Decimal` para todo valor monetário. Nunca float.
- `pytest` para testes (única dependência, em `requirements-dev.txt`).
- Rodar tudo com um comando: `python -m conciliacao` (ou `make run`).

## Estrutura planejada

```
dados/                  CSVs de entrada (não editar)
docs/                   enunciado
conciliacao/
  __main__.py           ponto de entrada
  reader.py.            parsers de cada CSV -> modelo comum
  models.py            só modelos dos arquivos de entrada: BankTransaction, CrmRecord, Bank (enum)
  rules.py             compatibilidade, evidência, classificação
  triage.py             triagem: créditos x descartados (saldo, tarifa, estorno, REPASSE)
  alerts.py             alertas com gravidade (atenção / informativo)
  conciliator.py        casamento 1:1, desempate, split, parcelamento; define Result
  report.py         escreve as saídas
saida/
  conciliacao.csv       uma linha por crédito (colunas do enunciado)
  crm_sem_recebimento.csv
  alertas.csv
tests/
README.md
```

## Particularidades dos dados (já verificadas)

- **Itaú:** separador `;`, data `dd/mm/aaaa`, valor `12.500,00`, débitos negativos,
  linhas `SALDO ANTERIOR` e `SALDO DO DIA` sem valor.
- **Chase:** separador `,`, data **`mm/dd/aaaa`**, valor `"25,000.00"` entre aspas,
  coluna `Type` com CREDIT/DEBIT.
- **CRM:** data `dd/mm/aaaa`, valor `12500.00`, oportunidade no formato `OP-10245`.
  No extrato a oportunidade pode aparecer como `OP10245`, `OP-10245` ou `REF 10252`.
- Nomes no extrato vêm em maiúsculas, sem acento e às vezes abreviados
  (`MARIANA C FERREIRA`, `SILVA J P`). Normalizar (remover acento, maiúsculas)
  antes de comparar.

## Casos especiais a tratar (cada um precisa de decisão + teste)

- Estorno no Itaú: crédito, estorno do mesmo valor e novo crédito (Gustavo).
  Não basta filtrar `valor > 0`: parear o estorno com o crédito anulado.
- Crédito do CRM em outro mês (mesmo valor): é "Não", com motivo explicando.
- Diferença de valor até 1% (tarifas) e acima de 1%.
- Split (1 crédito = 2 registros do mesmo cliente) e parcelamento
  (2 créditos = 1 registro) → Parcial.
- Empate entre registros compatíveis sem nome (depósito em dinheiro).
- Registros duplicados no CRM → alerta.
- Crédito de pessoa cujo único registro é REPASSE → alerta.
- Moeda divergente entre CRM e banco (sem conversão de câmbio) → alerta.
- Itens descartados (tarifas, estornos, saldos, REPASSE) não são apagados:
  ficam registrados com motivo para alimentar os alertas.

## Decisões tomadas

(Preencher conforme formos decidindo. Isto vira a seção de decisões do README.)

- **Biblioteca padrão, sem pandas, mesmo pensando em volume maior.** Leitura é O(n)
  nos dois; o gargalo é o casamento (com estado), que viraria laço em pandas de
  qualquer forma. pandas não tem Decimal vetorizado e converte vazio em NaN/float.
- **Preparado para escala:** leitores como geradores (`yield`), dataclasses com
  `slots=True, frozen=True`, CRM indexado por `(moeda, ano, mês)` (partições
  independentes), `bisect` para a faixa de 1%, two-sum com hash para split/parcelamento.
  Custo alvo ≈ O(n + m) em tempo e memória.
- **Limite em memória:** medido ~375 bytes/linha (objeto + índice); estimativa
  conservadora ~1 KB/linha com estado do conciliador. Acima de ~1 milhão de linhas
  por execução, recomendar banco de dados (SQLite/Postgres com índices) no README.
- **Encoding:** detectado por arquivo (BOM → utf-8 → cp1252 → latin-1), lendo em
  blocos de 64 KB; pode ser informado manualmente. Encoding errado → ReadError claro.
- **Linha inválida é pulada e vira alerta** (`ReadIssue`: arquivo, linha, motivo,
  conteúdo). Erro de arquivo (cabeçalho/encoding) recusa o arquivo inteiro. Sem lista
  `issues`, o leitor é estrito (levanta erro) para nunca perder linha em silêncio.
- **Data invertida (dd/mm x mm/dd) é corrigida** e vira alerta "data corrigida".
  Detectável quando o formato esperado é inválido (dia > 12) ou cairia no futuro
  e o invertido no passado (referência = hoje, injetável via `today`). Futura nos
  dois formatos → linha ignorada. Se > 10% das linhas do arquivo vierem invertidas,
  o arquivo é recusado (provavelmente todo no outro formato; datas com dia ≤ 12
  teriam sido lidas erradas em silêncio). Checagem no fim do arquivo (streaming).
- **models.py só tem modelos dos arquivos de entrada** (sem regra/conciliação, só
  validação que lança erro). `ReadIssue`/`IssueAction` ficam em reader.py; `Result`
  ficará em conciliator.py.
- **Banco é enum `Bank` (ITAU, CHASE)**: `Bank.parse` aceita acento/maiúsculas
  ("Itaú", "itau"); banco desconhecido → erro (linha do CRM ignorada com alerta).
- **Moeda fica `str`** (não enum): moeda inesperada (ex.: EUR no Itaú) precisa
  chegar à conciliação para virar alerta de moeda divergente, não ser descartada.
- **Tolerância só para baixo:** CRM × 0,99 ≤ extrato ≤ CRM (tarifa só reduz). Base = CRM.
  Extrato acima do CRM → incompatível + alerta. Limite de 1% inclusivo.
- **Compatibilidade por mês/ano** (enunciado). Data exata quebraria Gustavo (21→23/10)
  e a 2ª parcela da Fernanda (22/10). Data completa entra só no desempate.
- **Oportunidade:** só com prefixo OP/REF (`OP10245`, `OP-10245`, `REF 10252`,
  `REF OP10301`); número solto não (TED 341, AG 0912). Só 5 das 15 linhas de crédito
  citam; ausência não pesa contra, só deixa de ajudar.
- **Nome (regra por palavras, CRM → descrição):** ≥ 2 palavras inteiras (ou 1 se o
  pagador tem uma só), ou 1 inteira + demais como iniciais ("SILVA J P"). Ignora acento,
  ligação (DE, DA, OF...) e sufixo de empresa (LTDA, LLC...). Limitação: olha a
  descrição inteira (ex.: "VIA BANK OF AMERICA").
- **Tipo de pagamento** (enum PaymentType em rules.py): da descrição (Itaú e Chase; a
  coluna Type do Chase é CREDIT/DEBIT, não tipo) e da coluna do CRM. Desconhecido = None.
- **Desempate (filtros em sequência no conciliator):** livres (is_used=False) →
  compatíveis → oportunidade → nome → tipo de pagamento → valor mais próximo → data
  mais próxima. Filtro que esvazia a lista é ignorado ("se vazio, pega o próximo").
  Sobrou 1 → is_used=True. Sobrou > 1 → Parcial (empate), ninguém é marcado.
  Evidência forte = oportunidade ou nome.
- **Data sem direção:** distância em dias nos dois sentidos. Nos dados o banco vem
  depois do CRM (Gustavo 21→23, Fernanda 15→22); exigir banco antes quebraria esses.
- **Passadas por força da evidência** (contra o problema do guloso): primeiro os
  créditos que casam por oportunidade, depois por nome, depois o resto.
- **Triagem (triage.py):** sem valor → saldo; Type do Chase inconsistente com o sinal →
  alerta; valor zero → sai; negativo → débito/tarifa, salvo se tiver palavra de
  `REVERSAL_WORDS` (lista em rules.py: ESTORNO, DEVOLUCAO, REVERSAL, RETURN, RETURNED),
  aí é estorno e anula um crédito. REPASSE = palavra inteira no nome do financeiro.
- **Pareamento do estorno:** mesmo banco, valor exato, crédito ANTES do estorno na
  ordem do extrato (Gustavo: o crédito igual do mesmo dia, depois do estorno, não
  pode ser o anulado) → nome → tipo de pagamento → o mais recente. Índice por
  (banco, valor): O(1) por estorno, uma passada só.
- **Somas com a mesma tolerância (1% só para baixo):** split: soma dos 2 registros
  × 0,99 ≤ crédito ≤ soma; parcelamento: registro × 0,99 ≤ soma dos 2 créditos ≤ registro.
- **Ordem das passadas no conciliador:** 1) simples com oportunidade, 2) simples com
  nome, 3) somas (split/parcelamento, exigindo nome), 4) simples sem evidência.
  Valor exato é prova mais forte que soma; somas antes dos casamentos fracos para um
  crédito sem nome não "roubar" registro de um split.
- **Parcelamento exige o nome do pagador nos dois créditos** (evita coincidência de
  soma entre pessoas diferentes). Split exige mesmo cliente (enunciado).
- **Concorrente mais fraco não impede "Sim"**: Sim se nenhum outro candidato tiver
  evidência tão forte quanto o escolhido (motivo cita o outro). Empate de mesma força
  → Parcial.
- **Duplicidade no CRM = todas as colunas iguais exceto o ID** (normalizadas). Incluir
  o nome do financeiro evita acusar F005/F006 do Lucas (hotel x aéreo, mesma OP/valor/
  data). Agrupamento por chave em dict: O(n).
- **Alertas num só arquivo com gravidade:** "atenção" (duplicidade, moeda divergente,
  REPASSE único, extrato acima do CRM, estornos, inconsistências, linhas lidas com
  problema) e "informativo" (saldo, tarifa, registro REPASSE descartado).
- **Moeda divergente:** registro do CRM em moeda diferente da conta do seu banco
  (`ACCOUNT_CURRENCY` em rules.py: Itaú BRL, Chase USD); cita crédito do mesmo pagador
  que ficou sem conciliação.
- **Saídas para Excel pt-BR:** separador `;`, `utf-8-sig` (BOM), valores `12.500,00`,
  datas dd/mm/aaaa. `saida/` é versionada (enunciado pede o resultado rodado).
- **Erro de arquivo inteiro não grava nada** (código de saída 1): tudo é lido e
  processado antes de escrever, sem relatório pela metade.
- **Caminhos por argumento** (`--itau`, `--chase`, `--crm`, `--saida`, `--hoje`) com
  padrão nos arquivos de dados/: rodar outro mês sem mexer no código.
- **CLAUDE.md vai para o repositório** (decisão do Luciano).
- **conciliacao.csv só com as colunas do enunciado** (sem coluna de linha).
- **is_used nunca aparece nas saídas:** é controle interno da regra um para um
  (teste `test_is_used_never_appears_in_outputs` garante).
- **Parear estorno + crédito anulado é interpretação nossa** (enunciado só diz que
  estorno não é conciliado). Escolhido pelo Luciano (opção A): sem isso, o crédito
  devolvido viraria "Sim" e o novo um "Não" falso.
- **Crédito anulado por estorno vai só para os alertas** (não aparece no
  conciliacao.csv como "Não", porque o registro do CRM existe).
- **`is_used: bool = False`** em CrmRecord e BankTransaction (marcado pela conciliação;
  `compare=False`). Por isso os modelos não são `frozen` (só `slots`).
  Só é compatível quem tem `is_used=False` (registro e crédito), checado em
  `check_compatibility` **primeiro**: usado sai na hora, sem nenhum outro teste.
