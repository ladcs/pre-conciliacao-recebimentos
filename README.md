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

## O que faria diferente com mais tempo / em produção

_(em construção)_
