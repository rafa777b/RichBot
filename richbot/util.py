"""Tempo, hashing e serialização canônica."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _brasilia() -> tzinfo:
    try:
        return ZoneInfo("America/Sao_Paulo")
    except ZoneInfoNotFoundError:  # o Windows não traz a base de fusos; sem horário de verão desde 2019, é UTC-3
        return timezone(timedelta(hours=-3), "Brasília")


BRT = _brasilia()

INTERVAL_MS: dict[str, int] = {
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def iso_utc(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_both(ms: int | None) -> str:
    """Horário em UTC e em Brasília, para textos lidos por pessoas."""
    if ms is None:
        return "não disponível"
    d = datetime.fromtimestamp(ms / 1000, UTC)
    return f"{d:%Y-%m-%d %H:%M} UTC / {d.astimezone(BRT):%Y-%m-%d %H:%M} Brasília"


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def digest(obj: Any) -> str:
    return sha256(canonical(obj))


class AppError(Exception):
    """Erro esperado: a mensagem pode ser mostrada à pessoa."""

    status = 400

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        if status is not None:
            self.status = status


class Forbidden(AppError):
    status = 403
