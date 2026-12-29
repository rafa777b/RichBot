# RichBot

Painel web e bot do Telegram para monitorar mercados, analisar ativos e rodar simulações. **O RichBot só lê dados.** Ele não envia, assina, altera nem cancela ordens, e uma aprovação dentro dele nunca autoriza uma transação financeira.

## O que faz

- Coleta velas, bid/ask, funding e open interest da Binance (Spot e USDⓈ-M) por endpoints públicos, sem chave de API.
- Coleta a profundidade do livro até 1% do preço.
- Registra comunicados de política monetária do Fed e comunicados do BCE (título, link e data).
- Coleta USD/BRL, CDI, Selic e IPCA do Banco Central (SGS).
- Aceita séries CSV de qualquer outro ativo, com a fonte declarada.
- Mostra análise hipotética com indicadores, zonas, regimes, conflitos e vetos.
- Roda backtests walk-forward, cenários e paper trading contínuo.
- Avalia FIIs para longo prazo, a partir de dados que você informa, com o valor patrimonial conferido na CVM.
- Registra cada previsão como caso imutável e treina modelos em lote, sem promoção automática.

## Rodar localmente

Requer Python 3.13.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
export BOOTSTRAP_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
echo "$BOOTSTRAP_TOKEN"
python -m richbot serve
```

Abra http://localhost:8000 e crie o owner com o token exibido. O programa lê variáveis do ambiente e não carrega `.env` sozinho.

## Testar as fontes reais

```bash
python -m richbot live-check
```

Só leitura, sem chave de API. Mostra o que cada fonte respondeu.

## Testes

```bash
pytest && mypy richbot && ruff check .
```

Os testes usam preços sintéticos e não acessam a rede.

## Documentação

- [Arquitetura e esquema de dados](docs/arquitetura.md)
- [Segurança: escopo, matriz, acesso e incidentes](docs/seguranca/README.md)
- [Deploy na Railway, verificação e rollback](docs/deploy.md)
- [Método de análise e limitações](docs/metodo-e-limites.md)
