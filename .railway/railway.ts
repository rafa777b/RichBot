// Infraestrutura como código da Railway (substitui railway.json, descontinuado).
// Rode `railway config plan` antes de `railway config apply`: nada é aplicado só por este arquivo existir.
// preserve() mantém o valor definido no painel. Nenhum segredo fica aqui.
import { defineRailway, github, preserve, project, service, volume } from "railway/iac";

export default defineRailway((ctx) => {
  const production = ctx.isEnvironment("production");
  const data = volume("richbot-data", { sizeMB: 1024 });

  const web = service("richbot", {
    source: github("rafa777b/RichBot", { branch: "main" }),
    build: { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" },
    healthcheck: "/healthz",
    healthcheckTimeout: 60,
    volumeMounts: { "/data": data },
    env: {
      APP_ENV: production ? "production" : "staging",
      RAILWAY_RUN_UID: "0",
      BOOTSTRAP_TOKEN: preserve(),
      TELEGRAM_BOT_TOKEN: preserve(),
      TELEGRAM_WEBHOOK_SECRET: preserve(),
      ALLOWED_TELEGRAM_USER_IDS: preserve(),
      DATA_ENCRYPTION_KEY: preserve(),
      BACKUP_ENCRYPTION_KEY: preserve(),
    },
  });

  return project("richbot", { resources: [web, data] });
});
