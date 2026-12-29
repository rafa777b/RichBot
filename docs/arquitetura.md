# Arquitetura

Um único serviço Python (Starlette + SQLite) atende o painel, a API, o webhook do Telegram e o ciclo de coleta.

```mermaid
flowchart LR
  B[Binance Spot e USDⓈ-M<br>endpoints públicos] --> T
  C[Banco Central SGS] --> T
  F[CVM, Fed e BCE] --> T
  T[transport.py<br>só GET, lista fechada] --> P[providers.py<br>valida e normaliza]
  P --> S[(SQLite no volume)]
  CSV[CSV aprovado] --> S
  S --> A[Análise e simulações]
  S --> M[Casos e modelos]
  A --> W[API e painel]
  M --> W
  G[Telegram] <--> X[Bot]
  W --> AP[Ações, risco e aprovações]
  X --> AP
  AP --> S
```

## Decisões

| Decisão | Motivo | Quando rever |
|---|---|---|
| SQLite em volume, em vez de Postgres | Um processo, poucos usuários, backup simples. Volumes da Railway não aceitam réplicas. | Mais de uma instância ou muita escrita simultânea |
| Tudo em um serviço | Menos segredos e menos superfície | Coleta pesada a ponto de atrasar o painel |
| Painel sem framework nem CDN | Permite uma política de conteúdo estrita (`script-src 'self'`) | Telas bem mais complexas |
| Coleta por REST a cada poucos minutos | A decisão usa velas fechadas de 4h | Necessidade de dado em tempo real |
| Parâmetros do modelo em JSON | Pickle executa código ao ser carregado | Nunca |

## Esquema de dados

| Tabela | Conteúdo |
|---|---|
| `instruments` | ID com provedor (`binance_usdm:BTCUSDT`), venue, tipo, moeda, unidade, fuso, status, tickSize, stepSize |
| `candles` | OHLCV, horário do evento e da coleta, fonte, base de ajuste, aberta ou fechada |
| `candle_revisions` | Valor anterior quando a fonte altera uma vela fechada |
| `observations` | Séries de um valor: funding, open interest, mark, index, macro |
| `cases` | Previsão imutável: corte, features, qualidade, contexto, modelo, código, hash |
| `case_events` | Eventos anexados: resultado de mercado, inválido, relato da pessoa |
| `models` | Candidatos, métricas, hash do dataset, aprovação |
| `paper_trades`, `paper_events` | Posições fictícias e seus eventos, estes imutáveis |
| `simulations` | Resultados hipotéticos, separados dos casos |
| `approvals`, `challenges`, `votes` | Pedidos, códigos de uso único e votos |
| `settings`, `settings_history` | Valor atual e histórico: quem, quando e por quê |
| `audit` | Trilha encadeada por hash; o banco recusa alteração e exclusão |
| `users`, `sessions`, `invites` | Acesso. Tokens são guardados só como hash |
| `context_events`, `fii_snapshots` | Eventos e dados de FII, com fonte e datas |

Horários ficam em milissegundos UTC; as telas mostram o horário de Brasília. Migrações ficam em `richbot/migrations`, sempre com `up` e `down`.
