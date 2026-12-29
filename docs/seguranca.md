# Segurança

## Por que não há como enviar uma ordem

- Só dois módulos acessam a rede: `market/transport.py` e `telegram.py`. Um teste falha se surgir um terceiro.
- O transporte de mercado só faz GET, para uma lista fechada de hosts e caminhos, sem seguir redirecionamento.
- Não existe chave de API de corretora, assinatura de requisição nem ação financeira no registro de ações.

## Papéis

| Papel | Pode |
|---|---|
| viewer | Ver telas e relatórios |
| operator | O anterior, mais: pausar, simular, registrar dados, pedir e confirmar os próprios pedidos de risco 3 |
| admin | O anterior, mais: responder a pedidos de outros, ações de risco 4, ver a auditoria, gerir viewers e operators |
| owner | Tudo, inclusive administradores |

## Níveis de risco

| Risco | Exemplos | Exigência |
|---|---|---|
| 1 | Ler dados e relatórios | Sessão |
| 2 | Backtest e cenário | Automático até o limite diário; depois vira risco 3 |
| 3 | Parâmetros, lista monitorada, CSV, treino | Código de uso único |
| 4 | Retomar, modelo, usuários, nível e matriz | Código mais senha (painel) ou dois códigos (Telegram); duas pessoas quando há mais de um administrador |

A matriz pode aumentar o risco de uma ação, nunca reduzi-lo abaixo do padrão. A pausa é imediata, porque só torna o sistema mais restrito.

Cada pedido mostra o antes e o depois. O código vale para uma pessoa, um canal e um uso. O pedido expira em 10 minutos e é cancelado se o conteúdo ou o estado mudar.

## Telegram

A pessoa precisa estar em `ALLOWED_TELEGRAM_USER_IDS` **e** ter um usuário ativo vinculado. Desconhecidos não recebem resposta. Grupos, mensagens encaminhadas e reentregas são ignorados. Mantenha painel e Telegram da mesma pessoa no mesmo usuário: dois usuários para uma pessoa enfraquecem a regra de duas pessoas.

## Painel

Cookie `__Host-`, HttpOnly, Secure e SameSite=Strict; CSRF e verificação de origem em toda escrita; senhas com scrypt; bloqueio progressivo por conta; sem CORS.

## Limites conhecidos

- O banco não é cifrado pela aplicação. Confirme a cifragem do volume com a Railway. Os backups são cifrados quando `BACKUP_ENCRYPTION_KEY` existe.
- Quem controla o servidor controla o banco: a cadeia de hash revela adulteração, mas não impede alguém de recalculá-la inteira.
- O limite de tentativas por IP pode ver o IP do proxy da plataforma. Por isso há também limite por conta e global.
- Todos os usuários veem o mesmo espaço de trabalho; não há separação por projeto.

## Retenção e exclusão

Velas de 15m e 1h são apagadas após 730 dias (configurável). Desativar um usuário apaga senha, sessões e vínculo com o Telegram; o nome continua na auditoria. Casos e auditoria não são apagados.
