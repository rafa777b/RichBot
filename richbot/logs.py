"""Logs JSON com remoção de segredos."""

from __future__ import annotations

import json
import logging
import re
import sys
import traceback
from collections.abc import Iterable

from .util import iso_utc, now_ms

_PATTERNS = [
    (re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}"), "[REMOVIDO]"),
    (
        re.compile(
            r"(?i)(password|senha|token|secret|authorization|cookie|nonce|api[_-]?key)"
            r"(\"?\s*[=:]\s*\"?)([^\s\",;&}]+)"
        ),
        r"\1\2[REMOVIDO]",
    ),
]


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets = sorted({s for s in secrets if len(s) >= 6}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for s in self._secrets:
            text = text.replace(s, "[REMOVIDO]")
        for pat, rep in _PATTERNS:
            text = pat.sub(rep, text)
        return text


class JsonFormatter(logging.Formatter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redact = redactor

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, object] = {
            "ts": iso_utc(now_ms()),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": self._redact(record.getMessage()),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            out.update({k: self._redact(str(v)) for k, v in fields.items()})
        if record.exc_info:
            out["exception"] = self._redact("".join(traceback.format_exception(*record.exc_info)))
        return json.dumps(out, ensure_ascii=False)


def setup_logging(secrets: Iterable[str] = ()) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(Redactor(secrets)))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # urllib3 em DEBUG registraria URLs; a do Telegram contém o token.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
