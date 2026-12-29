# Segurança: escopo, inventário e estado

Autoavaliação de 2026-12-29, feita por quem escreveu o código. **Não é certificação nem prova de conformidade**, e não cobre todos os requisitos dos frameworks: cobre os que se aplicam a este sistema, com o estado real de cada um na [matriz de controles](matriz-controles.csv). Um teste do CI confere que cada controle dado como implementado ou parcial aponta para um arquivo ou teste existente.

- [Papéis, risco e aprovações](acesso.md)
- [Segredos, incidentes, backup e testes executados](operacao.md)

## Fontes usadas (consulta em 2026-12-29)

| Fonte | Versão | De onde veio |
|---|---|---|
| MITRE ATT&CK Enterprise | 20.2, de 2026-12-23 | github.com/mitre-attack/attack-stix-data |
| OWASP ASVS | 5.0.0 | github.com/OWASP/ASVS |
| OWASP API Security Top 10 | 2023 | github.com/OWASP/API-Security |
| NIST CSF | 2.0 | github.com/usnistgov/oscal-content |
| NIST SP 800-53 | Rev. 5, release 5.2.0 | github.com/usnistgov/oscal-content |
| Railway | Página "Security" | docs.railway.com/enterprise/security |

Os IDs da matriz foram conferidos por script contra esses dados. O ATT&CK foi usado para pensar em ameaças, não como lista de controles.

**Alvo escolhido:** ASVS nível 2 como referência. Capítulos sem uso aqui: V9 (tokens autocontidos), V10 (OAuth), V17 (WebRTC), e V5 em grande parte (o único arquivo aceito é CSV, lido como texto e nunca gravado em disco com nome do usuário).

## Fronteiras de confiança

```mermaid
flowchart LR
  subgraph NC[Internet, não confiável]
    U[Navegador]
    TG[Servidores do Telegram]
    EXT[Binance, BCB, CVM, Fed, BCE]
  end
  subgraph RW[Railway]
    B[Borda TLS]
    subgraph APP[Processo do RichBot, usuário 10001]
      W[API: sessão, CSRF, papel, MFA]
      H[Webhook: segredo, ID, idade, repetição]
      T[Transporte: só GET, lista fechada]
      N[Ações e aprovações]
    end
    V[(Volume: SQLite e backups)]
    S[Variáveis protegidas]
  end
  subgraph GH[GitHub]
    PR[PR e CI sem segredos] --> MAIN[main protegido]
  end
  U --> B --> W --> N
  TG --> B --> H --> N
  T --> EXT
  N --> V
  S -.-> APP
  MAIN -.deploy.-> RW
```

## Inventário

| Componente | Exposto? | Identidade | Dados |
|---|---|---|---|
| Painel e API `/api/*` | Internet | Usuário, senha e TOTP | Tudo o que o papel permite ver |
| `/telegram/webhook` | Internet | Segredo do cabeçalho e `from.id` | Comandos |
| `/healthz`, `/api/state`, `/` e `/static` | Internet, sem login | Nenhuma | Só se está no ar e se falta configurar |
| SQLite | Não | Processo do app | Ver abaixo |
| Saída de rede | n/a | Nenhuma credencial, exceto o token do Telegram | Consultas públicas |
| CI | Código de PRs | Token de leitura do GitHub | Código |

| Dado | Sensibilidade | Proteção | Retenção |
|---|---|---|---|
| Senhas | Alta | scrypt; irreversível | Até desativar o usuário |
| Segredo TOTP | Alta | Fernet, chave fora do banco | Até remover o fator |
| Sessões, convites e códigos | Alta | Só o hash é guardado | Até expirar |
| ID do Telegram | Pessoal | Papel admin para ver | Até desativar o usuário |
| Auditoria | Interna | Só inclusão, encadeada | Permanente |
| Velas, casos, modelos, simulações | Interna | Papel e hash | 730 dias para velas curtas; o resto, permanente |
| Relatos de execução | Pode ser pessoal | Aviso para não incluir dados de conta | Permanente |

Não há cartão, conta bancária, chave de corretora nem IA generativa no sistema.

## Railway: o que foi confirmado na documentação

| Tema | O que a documentação diz | O que fazer |
|---|---|---|
| Repouso | Volumes, backups e variáveis cifrados com AES-256 | Nada; é declaração do fornecedor |
| Trânsito | TLS na borda; rede privada cifrada | Conferir o certificado do domínio |
| Variáveis seladas | Não podem ser lidas de volta | Selar todos os segredos |
| Volume | Montado como root; sem réplicas | Já tratado no `entrypoint.py` |
| Logs | Retenção limitada conforme o plano | Exportar, se precisar de histórico |
| Saída de rede | Nenhum bloqueio confirmado | O controle é a lista no código |

## Maiores riscos que continuam

1. **Um administrador só.** Quem tomar o Telegram do owner aprova risco 4, porque os dois códigos chegam ao mesmo chat. Ative a senha em duas etapas do próprio Telegram, ou não vincule o owner ao bot.
2. **Banco e backup local no mesmo volume.** Perder o volume leva os dois. Ligue os backups da Railway e guarde uma cópia fora.
3. **Quem controla o servidor controla tudo,** inclusive a auditoria. Não há cópia externa de logs.
4. **Nenhum teste de invasão** nem revisão independente foi feito.
5. **Repositório privado em plano gratuito** desliga a proteção do `main`.
