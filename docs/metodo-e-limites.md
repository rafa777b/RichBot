# Método e limites

Nada aqui é recomendação de investimento. Padrões históricos podem não se repetir.

## Análise

- Usa só velas fechadas. A decisão é em 4h (ou diário, se só houver dados diários), com estrutura semanal e diária de peso 2.
- Score = soma dos pontos ÷ máximo possível dos indicadores **disponíveis** × 100. A partir de 25% em módulo há viés; de 60%, viés forte.
- Vetos prevalecem sobre o score: dado atrasado, spread alto, símbolo parado, funding extremo contra a direção, contra a tendência diária sem CHoCH, retorno/risco líquido abaixo de 2 e venda em mercado à vista.
- A confiança nunca é "alta": os pesos seguem a regra pedida, mas não foram validados como estratégia.
- O plano é texto para conferência manual. Não sugere alavancagem.

**Não disponíveis nesta versão:** liquidações, profundidade do livro, volume profile, order blocks/FVG, Fibonacci. Aparecem como ausentes, nunca com valor inventado. O VWAP é móvel, de 20 velas, e não ancorado.

## Backtest

Sinal no fechamento, execução na abertura seguinte. O parâmetro de cada janela é escolhido só com dados anteriores a ela. Inclui taxa e slippage configuráveis, e funding onde houver histórico coletado. Não modela impacto de preço, liquidez nem gaps dentro da vela.

## Casos e modelos

- Um caso por vela de 4h fechada. Features, qualidade e contexto são os conhecidos naquele momento. O resultado entra depois, como evento novo.
- O treino usa velas guardadas, com features recalculadas de forma causal. Isso é **reconstrução**, diferente dos casos registrados ao vivo, e o relatório do modelo diz isso.
- Validação em ordem temporal, com purga do tamanho do horizonte e holdout final de 15%. Quantas vezes o holdout já foi usado fica registrado: quanto mais candidatos, menos ele prova.
- Modelo: regressão logística contra a taxa-base. Redes neurais não se justificam com este volume de dados.
- Exemplos vizinhos se sobrepõem; a amostra efetiva é bem menor que o número de linhas.
- O modelo se abstém com dado atrasado, drift (PSI) ou baixa confiança.
- Sem volume persistente, a memória se perde a cada deploy, e o painel avisa.

## FIIs

Não há conector: os dados são informados por alguém, com fonte e data. Sem mediana histórica de P/VP, rendimentos, regularidade, liquidez e vacância (exceto papel), ou com dados de mais de 45 dias, o fundo fica sem classificação.

## Não verificado

- Os conectores foram testados com respostas sintéticas no formato documentado, não com as APIs ao vivo.
- Os códigos 12 (CDI) e 433 (IPCA) do SGS devem ser conferidos no portal do Banco Central.
- Paper trading contínuo, notícias automáticas e conectores de bolsas não foram implementados.
