# Teste técnico – Pré-conciliação de recebimentos (TTW Group)

Transcrição do PDF original (`docs/enunciado.pdf`).

## Contexto

O financeiro da TTW Group recebe pagamentos de clientes em várias contas e moedas. Todo mês, alguém precisa conferir cada crédito dos extratos bancários contra os registros de recebimento do CRM. O desafio é automatizar essa pré-conciliação.

A ferramenta lê dois extratos bancários e um relatório do CRM. Para cada crédito do extrato, diz se encontrou o registro correspondente no CRM, com que segurança e por quê.

O objetivo não é acertar 100% sozinho. É entregar ao financeiro uma lista em que ele confie: o que casou com certeza, o que precisa de olho humano e o motivo de cada decisão.

Todos os dados são fictícios. Linguagem e ferramentas livres (Python, Node.js, n8n...). Uso de IA permitido. Na conversa técnica, o candidato precisa explicar as decisões do código.

## Arquivos (outubro de 2026)

Vêm de sistemas diferentes e não seguem o mesmo padrão. Parte do teste é lidar com isso.

| Arquivo | Origem | Colunas |
|---|---|---|
| `extrato_itau_out2026.csv` | Conta no Brasil | Data, Lançamento, Valor (R$), Saldo (R$) |
| `extrato_chase_oct2026.csv` | Conta nos EUA | Posting Date, Description, Amount, Type, Balance |
| `crm_financeiros_zoho.csv` | Relatório de recebimentos do CRM | ID do Registro, Nome do Financeiro, Número da Oportunidade, Pagador, Data de Recebimento, Valor Recebido, Moeda, Tipo de Pagamento, Banco |

O CRM é a fonte da verdade. A conciliação sempre parte do extrato para o CRM.

Se algo parecer ambíguo, decida, siga em frente e registre a decisão no README. Não precisa perguntar.

## Regras de negócio

1. **Só créditos entram.** Débitos, tarifas, estornos e linhas de saldo não são recebimentos e não devem ser conciliados.
2. **Registro compatível.** Um registro do CRM só é compatível com um crédito se tiver a mesma moeda, o mesmo mês e ano de recebimento e o valor igual ou até 1% de diferença (tarifas bancárias). Não faça conversão de câmbio.
3. **Desempate.** Quando houver mais de um registro compatível para o mesmo crédito, decida qual usar e explique o critério no README.
4. **Classificação de cada crédito:**
   - **Sim:** há evidência forte (oportunidade ou nome do pagador) e nenhum outro registro compatível concorre.
   - **Parcial:** existe registro compatível, mas a evidência é fraca, há empate ou o caso depende de soma de valores.
   - **Não:** nenhum registro compatível.
5. **Um para um.** Um registro do CRM não pode ser usado por dois créditos diferentes.
6. **Somas.** Considere dois casos e marque como Parcial:
   - Split: um crédito corresponde à soma de dois registros do CRM do mesmo cliente.
   - Parcelamento: um registro do CRM corresponde à soma de dois créditos.
7. **REPASSE.** Registros do CRM com a palavra "REPASSE" no nome do financeiro não são recebimentos de cliente. Descarte-os antes de conciliar.
8. **Motivo sempre.** Toda linha precisa dizer por que recebeu aquela classificação. Ex.: "oportunidade 10245 citada no extrato, valor exato" ou "mesmo valor no CRM, mas em outro mês".

## Entrega

Prazo: 48 horas a partir do recebimento (até 03/12/2026 às 10:15). Pensado para cerca de 4 horas de trabalho.

Repositório (GitHub/GitLab) ou .zip com:

1. O código ou o fluxo exportado.
2. O resultado rodado sobre os três arquivos: planilha ou CSV com uma linha por crédito e as colunas **origem, data, descrição, valor, moeda, classificação (Sim/Parcial/Não), ID do CRM encontrado e motivo**.
3. Uma lista dos registros do CRM sem recebimento e dos alertas encontrados, como duplicidades.
4. Testes automatizados para as regras principais.
5. Um README curto com:
   - como rodar em um comando;
   - as decisões tomadas e por quê;
   - o que faria diferente com mais tempo ou para rodar em produção todo mês.

Quem avançar terá uma conversa técnica de 30 minutos para apresentar a solução.
