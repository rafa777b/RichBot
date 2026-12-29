# Método e limites

Nada aqui é recomendação de investimento. Padrões históricos podem não se repetir.

## Análise

- Usa só velas fechadas. A decisão é em 4h (ou diário, se só houver dados diários), com estrutura semanal e diária de peso 2.
- Score = soma dos pontos ÷ máximo possível dos indicadores **disponíveis** × 100. A partir de 25% em módulo há viés; de 60%, viés forte.
- Vetos prevalecem sobre o score: dado atrasado, spread alto, símbolo parado, funding extremo contra a direção, contra a tendência diária sem CHoCH, retorno/risco líquido abaixo de 2 e venda em mercado à vista.
- A confiança nunca é "alta": os pesos seguem a regra pedida, mas não foram validados como estratégia.
- O plano é texto para conferência manual. Não sugere alavancagem.

Regras dos padrões, em `richbot/analytics/patterns.py`:

| Padrão | Regra | Quando pontua |
|---|---|---|
| Volume profile | 500 velas, 60 faixas, área de 70%; volume espalhado por igual em cada vela (aproximação) | Fora da área de valor |
| FVG | 3 velas sem sobreposição, corpo central ≥1 ATR; some quando preenchido | Toque com fechamento a favor |
| Order block | Última vela oposta antes de corpo ≥1 ATR que fecha além de pivô 3+3 confirmado | Toque com fechamento a favor |
| Fibonacci | Última perna entre pivôs confirmados, ≥3 ATR | Retração de 50% a 78,6% |
| Engolfo e pin bar | Corpo e pavios relativos ao ATR e à amplitude | Só junto a zona a favor |

Livro abaixo de `min_depth_quote` a até 1% do preço veta a análise. Se o livro recebido não alcança 1%, isso é dito, e não vira veto.

**Não disponível:** liquidações. A Binance encerrou a consulta REST e só as publica por WebSocket. O VWAP é móvel, de 20 velas, e não ancorado.

## Backtest

Sinal no fechamento, execução na abertura seguinte. O parâmetro de cada janela é escolhido só com dados anteriores a ela. Inclui taxa e slippage configuráveis, e funding onde houver histórico coletado. Não modela impacto de preço, liquidez nem gaps dentro da vela.

## Paper trading

Desligado por padrão (`paper_enabled`). Quando ligado, um plano hipotético sem veto, em 4h, abre uma posição fictícia na abertura da vela seguinte. Metade sai no alvo 1 e o stop vai para a entrada; o resto sai no alvo 2, no stop ou após 60 velas. Resultado em R, com taxa, slippage e funding coletado.

Escolhas conservadoras: se stop e alvo cabem na mesma vela, conta o stop; se o preço abre além do stop, sai na abertura. Como os vetos são exigentes, espere poucas posições: amostra pequena não prova nada.

## Casos e modelos

- Um caso por vela de 4h fechada. Features, qualidade e contexto são os conhecidos naquele momento. O resultado entra depois, como evento novo.
- O treino usa velas guardadas, com features recalculadas de forma causal. Isso é **reconstrução**, diferente dos casos registrados ao vivo, e o relatório do modelo diz isso.
- Validação em ordem temporal, com purga do tamanho do horizonte e holdout final de 15%. Quantas vezes o holdout já foi usado fica registrado: quanto mais candidatos, menos ele prova.
- Modelo: regressão logística contra a taxa-base. Redes neurais não se justificam com este volume de dados.
- Exemplos vizinhos se sobrepõem; a amostra efetiva é bem menor que o número de linhas.
- O modelo se abstém com dado atrasado, drift (PSI) ou baixa confiança.
- Sem volume persistente, a memória se perde a cada deploy, e o painel avisa.

## FIIs

Cotação, rendimentos, vacância e liquidez são informados por alguém, com fonte e data. O valor patrimonial por cota vem do informe mensal da CVM e aparece ao lado, com aviso se diferir mais de 2%. A ligação entre código e fundo usa o ISIN (`BRXXXXCTF…` = `XXXX11`); fundos fora dessa convenção ficam sem conferência. Sem mediana histórica de P/VP, rendimentos, regularidade, liquidez e vacância (exceto papel), ou com dados de mais de 45 dias, o fundo fica sem classificação.

## Teste ao vivo

`python -m richbot live-check` consulta todas as fontes de verdade, em banco temporário e sem credenciais.

| Fonte | 2026-12-29, servidor do GitHub |
|---|---|
| Binance Spot | OK: 1499 velas de 4h, sem lacunas |
| Binance USDⓈ-M | Recusada pela região (HTTP 451) |
| Banco Central, Fed, BCE | OK |
| CVM | OK: colunas conferidas com o arquivo real |

Recusa por região não se contorna com proxy ou VPN: rode de um lugar em que a Binance atenda, conforme os termos dela.

## Não verificado

- A Binance USDⓈ-M ainda não foi confirmada ao vivo.
- Não há conector de ações, índices ou cotação de FIIs: as fontes exigem contrato ou chave, e a escolha é sua. Até lá, use CSV.
- Comunicados do Banco Central do Brasil não são coletados, porque não confirmei um feed oficial.
