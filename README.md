# Pré-conciliação de recebimentos — TTW Group

Ferramenta que lê os extratos bancários (Itaú e Chase) e o relatório de recebimentos
do CRM e, para cada crédito do extrato, informa se encontrou o registro correspondente
no CRM, com que segurança (Sim / Parcial / Não) e por quê.

## Como rodar

Requisito: Python 3.11+ (testado no 3.13). A conciliação usa só a biblioteca padrão.

```bash
python3 -m conciliacao        # ou: make run
```

Lê os arquivos de `dados/` e grava em `saida/`:

| Arquivo | Conteúdo |
|---|---|
| `saida/conciliacao.csv` | uma linha por crédito: origem, data, descrição, valor, moeda, classificação, ID do CRM, motivo |
| `saida/crm_sem_recebimento.csv` | registros do CRM que nenhum crédito usou |
| `saida/alertas.csv` | alertas com gravidade (atenção / informativo) |

Os CSVs usam `;` e UTF-8 com BOM, para abrir direto no Excel em português.

Para outro mês, basta indicar os arquivos:

```bash
python3 -m conciliacao --itau itau_nov.csv --chase chase_nov.csv --crm crm_nov.csv --saida saida_nov
```

Testes (o pytest é a única dependência, só para testes):

```bash
make setup    # cria .venv e instala o pytest
make test
```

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

### Encoding dos arquivos

Não há padrão de encoding entre os sistemas. O leitor detecta o encoding de cada
arquivo: primeiro pelo BOM (UTF-8 com BOM, UTF-16) e, sem BOM, testando UTF-8,
cp1252 e latin-1, nesta ordem. UTF-8 vem primeiro porque é rígido: um arquivo
latin-1 com acentos falha como UTF-8, então não há risco de aceitar o encoding
errado. A verificação lê o arquivo em blocos de 64 KB (memória constante).
O encoding também pode ser informado manualmente; se estiver errado, o erro diz
qual arquivo e sugere a detecção automática.

Limitação: a detecção é heurística. Em produção, o ideal é fixar o encoding de
cada fonte em configuração.

### Linhas inválidas

Uma linha com data ou valor inválido, campo obrigatório vazio ou número errado de
colunas **é pulada e registrada nos alertas** (arquivo, linha, motivo e conteúdo
original). Assim uma linha ruim não bloqueia o processamento do mês inteiro, e o
financeiro vê exatamente o que não foi lido.

Já um erro no arquivo como um todo (cabeçalho sem as colunas esperadas, encoding
errado) recusa o arquivo, porque nenhuma linha dele é confiável.

### Datas em formato invertido

Itaú e CRM usam `dd/mm/aaaa`, e o Chase usa `mm/dd/aaaa`. Se uma data não for válida
no formato esperado mas for válida no invertido (ex.: `10/25/2026` num arquivo
`dd/mm`, porque não existe mês 25), ela é **corrigida e registrada como alerta**
"data corrigida", para o financeiro conferir.

Também é corrigida a data que, no formato esperado, cairia **no futuro**, desde que
no formato invertido caia no passado: extrato e recebimento não têm data futura.
Ex.: em 01/11/2026, `02/11/2026` num arquivo `dd/mm` seria 2 de novembro (futuro),
então é lida como 11 de fevereiro. Se a data for futura nos dois formatos, a linha
é ignorada e vira alerta. A data de referência é o dia da execução (pode ser
informada, o que deixa os testes reproduzíveis).

Ainda assim, uma data como `05/10/2026` (em novembro) é válida e passada nos dois
formatos, e não há como saber, olhando só a linha, se está invertida. Por isso há
uma margem de segurança: **se mais de 10% das linhas de um
arquivo vierem invertidas, o arquivo é recusado**, porque ele provavelmente está
todo no outro formato e as datas com dia até 12 já teriam sido lidas erradas sem
nenhum aviso. A verificação acontece ao final do arquivo, já que a leitura é feita
em fluxo e o total de linhas só é conhecido ali.

Efeito colateral conhecido: em arquivos muito pequenos, uma única inversão já passa
de 10% (ex.: 1 em 5 linhas = 20%).

### Triagem: o que entra e o que sai da conciliação

Antes do casamento, cada linha é separada. Nada é apagado: o que sai fica registrado
com o motivo e alimenta os alertas.

| Linha | Destino | Motivo registrado |
|---|---|---|
| Sem valor (`SALDO ANTERIOR`, `SALDO DO DIA`) | sai | linha de saldo |
| Valor negativo (tarifa, débito) | sai | débito/tarifa |
| Valor negativo **com palavra de estorno** | sai e anula um crédito | estorno; anula o crédito da linha N |
| Crédito anulado por estorno | sai (vai para os alertas) | crédito anulado pelo estorno da linha N |
| Chase com `Type` contrário ao sinal do valor | sai | inconsistência |
| Registro do CRM com a palavra REPASSE no nome do financeiro | sai | não é recebimento de cliente |

**Estorno: interpretação além do enunciado.** A regra 1 diz apenas que estornos não
devem ser conciliados; não fala do crédito que o estorno anula. Se só a linha do
estorno saísse, no caso do Gustavo os dois créditos de 9.100 disputariam o mesmo
registro do CRM: o crédito devolvido ficaria como "Sim" e o novo como "Não" (registro
já usado), mandando o financeiro procurar um registro que não falta. Por isso o
estorno é pareado com o crédito que ele devolve, e **os dois saem** da conciliação
(ficam nos alertas). O resultado reflete o dinheiro que de fato ficou na conta.

Nem todo valor negativo é estorno: tarifas também são negativas e não
podem anular um PIX de mesmo valor. Só é estorno o negativo cuja descrição contém
uma das palavras da lista `REVERSAL_WORDS` (ESTORNO, DEVOLUCAO, REVERSAL, RETURN,
RETURNED). O crédito anulado é procurado no mesmo extrato, com o mesmo valor exato
(estorno devolve o valor inteiro, sem tolerância) e **antes do estorno na ordem do
extrato**. Entre esses, os filtros são: nome citado no estorno, tipo de pagamento e,
por fim, o mais recente.

A ordem das linhas importa no caso do Gustavo: o crédito de 21/10 é estornado em
23/10, e no mesmo dia 23/10, depois do estorno, entra um novo crédito igual. Pela
data mais próxima, o estorno anularia o crédito novo; pela ordem do extrato, anula
corretamente o de 21/10, e o novo segue para a conciliação.

O crédito anulado não aparece no `conciliacao.csv` como "Não" (o registro existe no
CRM, só foi pago de novo); ele aparece nos alertas, junto com o estorno.

### Compatibilidade entre crédito e registro do CRM

Um registro é compatível com um crédito quando tem a mesma moeda, o mesmo mês e ano
e o valor dentro da tolerância.

- **Tolerância de 1% só para baixo, com base no valor do CRM:**
  `CRM × 0,99 ≤ extrato ≤ CRM`. A tolerância existe por causa de tarifas bancárias,
  e tarifa só reduz o valor recebido. Um extrato acima do CRM, mesmo por centavos,
  é incompatível e gera alerta (pode ser juros, IOF ou erro de digitação no CRM).
  O limite é inclusivo: exatamente 1% abaixo é aceito.
- **Mês e ano, não a data exata**, como define o enunciado. A data exata quebraria
  casos reais: o novo crédito do Gustavo (23/10) contra o registro de 21/10 e a
  segunda parcela da Fernanda (22/10) contra o registro de 15/10. A data completa é
  usada no desempate.
- Para volume grande, o CRM fica ordenado por valor dentro de cada partição
  `(moeda, ano, mês)`, e a faixa compatível `[extrato, extrato ÷ 0,99]` é encontrada
  por busca binária.

### Evidências e desempate

O que liga um crédito a um registro é tirado da **descrição da própria linha** do
extrato:

- **Oportunidade:** número do negócio no CRM (`OP-10245`) citado na descrição como
  `OP10245`, `OP-10245`, `REF 10252` ou `REF OP10301`. Só conta com prefixo OP/REF,
  porque números soltos como `TED 341` (código do banco) e `AG 0912` (agência) não
  são oportunidade. A maioria das linhas não cita oportunidade; a ausência não pesa
  contra, só deixa de ajudar.
- **Nome do pagador:** as palavras do pagador no CRM são procuradas na descrição,
  inteiras ou como inicial solta (`C` para Costa). Bate com pelo menos 2 palavras
  inteiras, ou 1 inteira e as demais como iniciais (`SILVA J P` = João Pedro Silva).
  Ignora acentos, palavras de ligação e sufixos de empresa (LTDA, LLC). Assim
  `BEATRIZ ROCHA` não bate com Gustavo Rocha Pereira (só um sobrenome em comum).
  Limitação: a regra olha a descrição inteira; um pagador cujo nome coincida com
  outro trecho (ex.: banco intermediário "VIA BANK OF AMERICA") bateria.
- **Tipo de pagamento:** PIX, TED, depósito ou wire, tirado da descrição do extrato e
  da coluna do CRM. No Chase, a coluna `Type` indica só CREDIT/DEBIT, então o tipo
  também vem da descrição. Tipo desconhecido não é erro, só não ajuda.

Evidência **forte** (necessária para "Sim") é oportunidade ou nome, como pede o
enunciado.

### Desempate

Para cada crédito, os candidatos passam por filtros em sequência:

1. registros ainda não usados (`is_used = False`);
2. compatíveis (moeda, mês/ano, faixa de 1% para baixo);
3. oportunidade citada igual à do registro;
4. nome do pagador;
5. tipo de pagamento;
6. valor mais próximo;
7. data mais próxima (distância em dias, em qualquer sentido: nos dados, o banco às
   vezes credita dias depois da data do CRM).

Se um filtro esvaziaria a lista, ele é ignorado e o próximo decide: a falta de
oportunidade ou de nome não elimina candidatos, só deixa de ajudar. Se sobrar um
registro, ele é marcado como usado. Se sobrar mais de um (ex.: depósito em dinheiro
de 3.500,00 com dois registros de mesmo valor e data, sem nome), o crédito fica como
Parcial por empate e nenhum registro é marcado.

**Ordem de processamento dos créditos:** marcar o registro como usado assim que ele é
escolhido é uma estratégia gulosa: um crédito sem nome poderia "tomar" o registro de
um crédito posterior que cita o nome. Para evitar isso, os créditos são processados
em passadas por força da evidência: primeiro os que casam por oportunidade, depois
por nome, por fim os demais. Uma atribuição ótima global (algoritmo húngaro, O(n³))
resolveria o caso geral, mas seria desproporcional aqui.

### Classificação

| Classificação | Quando |
|---|---|
| **Sim** | Um registro venceu com evidência forte (oportunidade ou nome) e nenhum outro candidato compatível tem evidência tão forte quanto a dele. |
| **Parcial** | Venceu com evidência fraca (só valor/tipo/data); ou outro candidato tem evidência tão forte; ou empate total; ou split/parcelamento. |
| **Não** | Nenhum registro compatível. O motivo cita o registro mais parecido (mesmo nome ou mesmo valor) e por que ele não serve. |

**Concorrente mais fraco não impede o "Sim".** O enunciado diz que "Sim" exige que
nenhum outro registro compatível concorra. Interpretamos que só concorre quem tem
evidência tão forte quanto o escolhido: se a oportunidade ou o nome já resolveram a
dúvida, o outro registro não disputa de fato. O motivo cita o candidato mais fraco,
para transparência.

**Empate total:** nenhum registro é marcado e a coluna de ID fica vazia; os candidatos
aparecem no motivo, para o financeiro decidir.

### Somas: split e parcelamento (sempre Parcial)

Usam a mesma tolerância de 1% para baixo, aplicada sobre o total:

- **Split** (1 crédito = 2 registros do mesmo cliente):
  `soma dos registros × 0,99 ≤ crédito ≤ soma dos registros`.
- **Parcelamento** (2 créditos = 1 registro): `registro × 0,99 ≤ soma dos créditos ≤ registro`.
  Exige o nome do pagador nos **dois** créditos (o enunciado não pede, mas sem isso
  dois pagamentos de pessoas diferentes poderiam somar o valor de um registro por
  coincidência). Os dois créditos precisam ser do mesmo mês do registro.

Os pares são achados ordenando o grupo por valor e buscando o complemento por busca
binária (O(k log k)), dentro do grupo de um cliente num mês.

### Ordem das passadas

1. casamento simples com oportunidade;
2. casamento simples com nome;
3. somas (split e parcelamento);
4. casamento simples sem evidência forte.

**Valor exato antes de soma:** se um crédito de 6.000 tem um registro de 6.000 e
também dois de 3.000 do mesmo cliente, o valor exato é a explicação mais provável
(as somas são sempre Parcial pelo próprio enunciado). É também a prática comum de
conciliação: um para um primeiro, somas só com o que sobrou.

**Somas antes dos casamentos fracos:** um depósito de 3.000 sem nome não pode "roubar"
um dos registros de 3.000 do split do Lucas só pelo valor.

### Alertas

Todos os alertas ficam em `alertas.csv`, com uma coluna de **gravidade**, para o
financeiro filtrar:

| Gravidade | Tipo | Exemplo nos dados |
|---|---|---|
| atenção | registro duplicado no CRM | F018 idêntico a F017 (Andes Travel) |
| atenção | moeda divergente entre CRM e banco | F014 em EUR numa conta Itaú (BRL) |
| atenção | crédito cujo único registro é REPASSE | Beatriz (F008) |
| atenção | valor do extrato acima do CRM | — |
| atenção | estorno (pareado, sem par, crédito estornado) | Gustavo, linhas 12 e 14 |
| atenção | inconsistência no extrato (Type do Chase x sinal) | — |
| atenção | linha ignorada ou data corrigida na leitura | — |
| informativo | descarte de rotina (saldo, tarifa, REPASSE descartado) | saldos, tarifas, F008 |

**Duplicidade = todas as colunas iguais, exceto o ID.** Critérios mais curtos geram
falso positivo: F005 e F006 (Lucas) têm a mesma oportunidade, pagador, valor e data,
mas são hotel e aéreo, itens diferentes do mesmo pedido. O que os diferencia é o
"Nome do Financeiro". A detecção agrupa os registros por essa chave num dicionário,
em O(n).

**Moeda divergente** compara a moeda do registro com a moeda da conta do banco
indicado nele (Itaú em BRL, Chase em USD), sem conversão de câmbio, como pede o
enunciado. O alerta cita o crédito do mesmo pagador que ficou sem conciliação.

## O que faria diferente com mais tempo / em produção

_(em construção)_
