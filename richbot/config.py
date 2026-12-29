"""Configuração por variáveis de ambiente. Valores secretos nunca aparecem em repr nem em erros."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    database_path: str = "./data/richbot.db"
    environment: str = "development"
    public_url: str = ""
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1")
    persistent_storage: bool = False
    ingest_enabled: bool = True
    allowed_telegram_user_ids: frozenset[int] = frozenset()
    git_commit: str = "desconhecido"
    telegram_bot_token: str = field(default="", repr=False)
    telegram_webhook_secret: str = field(default="", repr=False)
    bootstrap_token: str = field(default="", repr=False)
    backup_encryption_key: str = field(default="", repr=False)
    data_encryption_key: str = field(default="", repr=False)
    telegram_problem: str = ""

    @property
    def secure_cookies(self) -> bool:
        return self.environment != "development"

    @property
    def telegram_enabled(self) -> bool:
        """Falha fechado: sem token, segredo e lista de IDs válidos, nenhum comando é atendido."""
        return not self.telegram_problem and bool(
            self.telegram_bot_token and self.telegram_webhook_secret and self.allowed_telegram_user_ids)

    @property
    def require_mfa(self) -> bool:
        return self.environment != "development"

    def secrets(self) -> list[str]:
        values = (
            self.telegram_bot_token,
            self.telegram_webhook_secret,
            self.bootstrap_token,
            self.backup_encryption_key,
            self.data_encryption_key,
        )
        return [v for v in values if v]


def _flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes"}:
        return True
    if raw in {"0", "false", "no"}:
        return False
    raise ConfigError(f"{name} deve ser true ou false")


def _telegram(e: Mapping[str, str]) -> tuple[str, str, frozenset[int], str]:
    """Devolve token, segredo, IDs e o motivo de o bot estar desligado. O motivo nunca contém valores."""
    token, secret, raw = (e.get(k, "").strip() for k in
                          ("TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET", "ALLOWED_TELEGRAM_USER_IDS"))
    parts = [p.strip() for p in raw.split(",")] if raw else []
    if not token and not secret:
        problem = "TELEGRAM_BOT_TOKEN não definido"
    elif not token or not secret:
        problem = "TELEGRAM_BOT_TOKEN e TELEGRAM_WEBHOOK_SECRET precisam ser definidos juntos"
    elif not re.fullmatch(r"\d{6,}:[A-Za-z0-9_-]{30,}", token):
        problem = "TELEGRAM_BOT_TOKEN tem formato inválido"
    elif not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret):
        problem = "TELEGRAM_WEBHOOK_SECRET deve ter de 32 a 256 caracteres A-Z a-z 0-9 _ -"
    elif not parts:
        problem = "ALLOWED_TELEGRAM_USER_IDS ausente ou vazia"
    elif not all(re.fullmatch(r"[1-9][0-9]{0,15}", p) for p in parts):
        problem = "ALLOWED_TELEGRAM_USER_IDS contém entrada inválida; use só IDs numéricos separados por vírgula"
    else:
        return token, secret, frozenset(int(p) for p in parts), ""
    return token, secret, frozenset(), problem  # uma entrada ruim invalida a lista inteira


def load_config(env: Mapping[str, str] | None = None) -> Config:
    e = os.environ if env is None else env
    environment = e.get("APP_ENV", "development")
    if environment not in {"development", "staging", "production"}:
        raise ConfigError("APP_ENV deve ser development, staging ou production")
    token, secret, ids, problem = _telegram(e)
    for name in ("DATA_ENCRYPTION_KEY", "BACKUP_ENCRYPTION_KEY"):
        if e.get(name) and not re.fullmatch(r"[A-Za-z0-9_-]{43}=", e[name]):
            raise ConfigError(f"{name} deve ser uma chave Fernet")
    if e.get("DATA_ENCRYPTION_KEY") and e.get("DATA_ENCRYPTION_KEY") == e.get("BACKUP_ENCRYPTION_KEY"):
        raise ConfigError("DATA_ENCRYPTION_KEY e BACKUP_ENCRYPTION_KEY devem ser diferentes")
    bootstrap = e.get("BOOTSTRAP_TOKEN", "")
    if bootstrap and len(bootstrap) < 24:
        raise ConfigError("BOOTSTRAP_TOKEN deve ter ao menos 24 caracteres")
    hosts = [h.strip() for h in e.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    if e.get("RAILWAY_PUBLIC_DOMAIN"):
        hosts.append(e["RAILWAY_PUBLIC_DOMAIN"])
    if environment != "development" and not hosts:
        raise ConfigError("ALLOWED_HOSTS é obrigatório fora de development")
    if environment == "development" or hosts:
        hosts += ["localhost", "127.0.0.1"]
    if e.get("RAILWAY_ENVIRONMENT_NAME"):
        # Host usado pelo healthcheck da plataforma.
        hosts.append("healthcheck.railway.app")
    public_url = e.get("PUBLIC_URL", "")
    if not public_url and e.get("RAILWAY_PUBLIC_DOMAIN"):
        public_url = "https://" + e["RAILWAY_PUBLIC_DOMAIN"]
    # Persistência só é afirmada quando alguém a declara ou quando há volume montado.
    persistent = _flag(e, "PERSISTENT_STORAGE", bool(e.get("RAILWAY_VOLUME_MOUNT_PATH")))
    volume = e.get("RAILWAY_VOLUME_MOUNT_PATH")
    default_db = f"{volume}/richbot.db" if volume else "./data/richbot.db"
    return Config(
        database_path=e.get("DATABASE_PATH") or default_db,
        environment=environment,
        public_url=public_url.rstrip("/"),
        allowed_hosts=tuple(dict.fromkeys(hosts)),
        persistent_storage=persistent,
        ingest_enabled=_flag(e, "INGEST_ENABLED", True),
        allowed_telegram_user_ids=ids,
        git_commit=e.get("RAILWAY_GIT_COMMIT_SHA", "desconhecido")[:12],
        telegram_bot_token=token,
        telegram_webhook_secret=secret,
        bootstrap_token=bootstrap,
        backup_encryption_key=e.get("BACKUP_ENCRYPTION_KEY", ""),
        data_encryption_key=e.get("DATA_ENCRYPTION_KEY", ""),
        telegram_problem=problem,
    )
