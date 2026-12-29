# Deploy na Railway

## 1. Proteger o `main` no GitHub (antes do primeiro merge)

Em Settings, Rules, Rulesets, crie uma regra para `main`:

- exigir pull request, com ao menos 1 aprovação e revisão de Code Owners;
- exigir os checks `test`, `security` e `image`;
- bloquear force push e exclusão, sem exceção para administradores;
- em Settings, Actions: exigir aprovação para workflows de forks.

Quem abre o PR não pode aprová-lo. Se você trabalha só, convide outra pessoa ou aceite conscientemente dispensar a aprovação. O auto-merge está desligado. Se for ligado, só depois dessas regras: sem elas, ele não protege nada.

## 2. Criar os serviços

Crie um projeto com os ambientes `staging` e `production`. Em cada um:

1. Conecte `rafa777b/RichBot`, branch `main`. O `Dockerfile` é detectado.
2. Ligue **Wait for CI**. Em produção, prefira desligar o deploy automático e promover depois de verificar o staging.
3. Anexe um volume em `/data` e ligue os backups diários.
4. Healthcheck: `/healthz`.
5. Gere um domínio.

Não use `railway.json`: foi descontinuado e serviços novos não o leem. Como alternativa ao painel, `.railway/railway.ts` descreve o mesmo; rode `railway config plan` e leia o resultado antes de `apply`. Esse arquivo não foi executado contra uma conta real.

## 3. Variáveis (valores só no painel)

| Nome | Obrigatória | Para quê |
|---|---|---|
| `APP_ENV` | sim | `staging` ou `production` |
| `BOOTSTRAP_TOKEN` | no primeiro acesso | Criar o owner. Remova depois |
| `RAILWAY_RUN_UID` | sim, com volume | `0`. O volume é montado como root; o entrypoint ajusta o dono e passa ao usuário 10001 |
| `TELEGRAM_BOT_TOKEN` | para o bot | Token do BotFather. Use um bot diferente por ambiente |
| `TELEGRAM_WEBHOOK_SECRET` | para o bot | 32 ou mais caracteres `A-Z a-z 0-9 _ -` |
| `ALLOWED_TELEGRAM_USER_IDS` | para o bot | IDs numéricos separados por vírgula |
| `BACKUP_ENCRYPTION_KEY` | recomendada | Chave Fernet. Guarde uma cópia fora da Railway: sem ela o backup não abre |
| `ALLOWED_HOSTS` | com domínio próprio | O domínio gerado já é aceito |
| `PUBLIC_URL` | com domínio próprio | Endereço `https://` usado no webhook |
| `INGEST_ENABLED` | não | `false` desliga a coleta |

`PORT`, `RAILWAY_PUBLIC_DOMAIN`, `RAILWAY_VOLUME_MOUNT_PATH` e `RAILWAY_GIT_COMMIT_SHA` vêm da plataforma.

## 4. Verificar

1. `https://SEU-DOMÍNIO/healthz` responde `{"status":"ok"}`.
2. Crie o owner e **remova** `BOOTSTRAP_TOKEN`.
3. Na tela Agora, confira o commit e que não há aviso de armazenamento durável.
4. Fontes devem ficar "conectado". `HTTP 451` ou `403` na Binance indica recusa pela região do servidor: troque a região do serviço, se os termos da Binance permitirem o seu uso ali. Não use proxy para contornar.
5. No Telegram, `/status` responde a você e não responde a outra conta.
6. Faça um novo deploy e confirme que os casos continuam lá.

## 5. Reverter

- **Código:** na Railway, abra um deploy anterior e use Rollback; depois reverta o PR no GitHub.
- **Banco:** faça backup, pause o sistema e rode `python -m richbot migrate N` com o código **novo**, que contém o `down`. Depois volte o código. A migração 1 → 0 apaga tudo.
- **Backup:** `python -m richbot restore-check ARQUIVO` decifra e valida. Pare o serviço, substitua `/data/richbot.db`, apague `richbot.db-wal` e `richbot.db-shm`, e inicie.
- **Modelo:** "Reverter modelo" volta à taxa-base.

## Rotação

Troque o token no BotFather e na Railway. O webhook é registrado de novo ao iniciar.
