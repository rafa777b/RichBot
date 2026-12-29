# Operação segura

## Configuração por ambiente

| | development | staging | production |
|---|---|---|---|
| Dados | Sintéticos | Públicos de mercado | Públicos de mercado |
| Segundo fator de admin | Opcional | Obrigatório | Obrigatório |
| Cookie Secure e HSTS | Não | Sim | Sim |
| Bot do Telegram | Nenhum | Um bot só dele | Outro bot |
| Chaves, banco e volume | Próprios | Próprios | Próprios |

Nunca copie banco, backup ou segredo de produção para outro ambiente.

## Segredos

| Nome | Como criar | Como trocar | Efeito da troca |
|---|---|---|---|
| `BOOTSTRAP_TOKEN` | `secrets.token_urlsafe(32)` | Remova após o primeiro acesso | Nenhum |
| `TELEGRAM_BOT_TOKEN` | BotFather | `/revoke` no BotFather, depois Railway | Bot para até o deploy |
| `TELEGRAM_WEBHOOK_SECRET` | `secrets.token_urlsafe(48)` | Railway | Registrado de novo ao iniciar |
| `ALLOWED_TELEGRAM_USER_IDS` | IDs numéricos | Railway | Uma entrada errada desliga o bot |
| `DATA_ENCRYPTION_KEY` | `Fernet.generate_key()` | Railway | Todos recadastram o segundo fator |
| `BACKUP_ENCRYPTION_KEY` | `Fernet.generate_key()`, diferente da anterior | Railway | Guarde a antiga para os backups antigos |

Gere no seu computador, cole direto no painel da Railway e sele a variável. Nunca passe segredos por Telegram, issue, PR ou chat. Troque a cada 12 meses, e na hora se houver suspeita ou saída de alguém.

**GitHub:** o Claude GitHub App deve ter acesso só a este repositório. Quando não houver trabalho em andamento, suspenda-o em Settings, Applications.

## Dependências

Edite `requirements.in` ou `requirements-dev.in`; os `.txt` são gerados por `pip-compile` com hashes, e o CI recusa se não corresponderem:

```bash
pip-compile --generate-hashes --allow-unsafe --strip-extras --no-header -o requirements.txt requirements.in
```

Actions são fixadas por SHA e imagens por digest. O Dependabot propõe as atualizações, menos as das imagens do gitleaks e do grype, que são trocadas à mão.

## Incidentes

Quem age: **owner** decide, troca segredos e restaura; **admin** pausa, encerra sessões e desativa usuários; **operator** pausa. Hoje o owner é também o responsável por comunicar as pessoas afetadas.

Em todos os casos:

1. **Conter.** "Pausar tudo" no painel ou `/pause`.
2. **Preservar.** Antes de mudar algo, faça um backup (`python -m richbot backup`), copie-o para fora e exporte os logs da Railway, que expiram.
3. **Corrigir** conforme o caso abaixo.
4. **Validar.** `python -m richbot verify-audit`, testes no CI, login e `/status`.
5. **Retomar** e registrar: o que houve, quando, o que foi afetado e o que muda.

| Caso | O que fazer |
|---|---|
| Token do Telegram vazou | `/revoke` no BotFather; troque token e segredo do webhook na Railway; confira na auditoria os eventos do canal telegram |
| Conta de Telegram de alguém foi tomada | Desative o usuário no painel; retire o ID da variável; revise o que foi aprovado |
| Conta do painel foi tomada | Encerre as sessões e desative o usuário; ao reativar, novo convite e novo segundo fator |
| Conta do GitHub foi tomada | Troque a senha e o segundo fator; encerre sessões e tokens; revise commits, workflows, regras e apps; reverta por PR |
| Conta da Railway foi tomada | Troque a senha e o segundo fator; troque **todos** os segredos; compare o commit implantado com o `main` |
| Suspeita de acesso ao banco | Troque todos os segredos; encerre todas as sessões; todos trocam a senha; avalie avisar as pessoas (nome e ID do Telegram são dados pessoais; consulte um advogado sobre a LGPD) |
| Vulnerabilidade crítica | Pause se for explorável; atualize por PR; prazo de 48 h para crítica, 7 dias para alta, 30 para as demais |
| Segredo no Git | Troque primeiro, limpe o histórico depois; considere vazado mesmo após apagar |
| Dataset ou modelo adulterado | Reverta para a taxa-base; restaure um backup anterior; treine de novo |
| Fora do ar | Veja `/healthz` e os logs; use Rollback na Railway |
| Owner perdeu o segundo fator | Com acesso ao servidor: `python -m richbot reset-mfa USUÁRIO`. Fica na auditoria |

## Backup e restauração

- **Frequência:** diária, 7 cópias em `/data/backups`, mais os backups do volume na Railway.
- **Objetivos propostos, a confirmar pelo owner:** perder no máximo 24 h de dados e voltar em até 4 h.
- **Testar uma vez por mês, em pasta isolada:** `python -m richbot restore-check ARQUIVO`, depois suba o app local com `DATABASE_PATH` apontando para a cópia restaurada e `INGEST_ENABLED=false`.
- O CI testa a restauração com dados sintéticos. Um backup real ainda não foi testado, porque não há ambiente implantado.

## Exceções

Uma falha crítica só pode ir para produção com registro em issue: risco, motivo, mitigação, responsável e prazo. **Hoje não há exceções registradas.**

## Testes executados

Ambiente: contêiner Linux de desenvolvimento, Python 3.13, dados sintéticos; repetidos no GitHub Actions a cada PR. Nenhum teste foi feito contra terceiros. A evidência de cada execução fica na aba Actions, por commit.

| Item | Teste em `tests/test_security_acceptance.py` |
|---|---|
| 1. ID não listado | `test_01_…` |
| 2. Lista ausente, vazia ou inválida | `test_02_…` (13 variações) e `test_02b_…` |
| 3. Grupo, segredo, adulteração, repetição, excesso | `test_03_…` e `test_03b_…` |
| 4. Segredos | `test_04_…`, `tests/test_readonly.py` e job `security` |
| 5. Privilégio SQL | `test_05_…` (17 comandos) |
| 6. Entradas maliciosas, BOLA, XSS | `test_06_…`, `test_06b_…`, `test_06c_…`; SSRF e CSRF em `test_readonly.py` e `test_auth.py` |
| 7. Painel não confia no Telegram | `test_07_…` |
| 8. Backup e migração | `test_08_…` e `test_08b_…` |
| 9. Pausa | `test_09_…` |
| 10. CI | `test_10_…`; bloqueio de merge pela regra ativa no GitHub |

Sobre o item 5: o SQLite não tem usuários nem GRANT. O teste mostra que a conexão da aplicação não altera o esquema nem o histórico. Se o projeto passar a Postgres, crie usuários separados para migração e execução.
