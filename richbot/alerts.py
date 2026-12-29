"""Alertas deduplicados por chave."""

from __future__ import annotations

from .db import Database
from .util import now_ms


def raise_alert(db: Database, key: str, severity: str, message: str) -> bool:
    """Devolve True quando o alerta é novo ou ficou mais grave."""
    now = now_ms()
    with db.tx():
        row = db.one("SELECT * FROM alerts WHERE key=? AND resolved_at IS NULL", (key,))
        if row:
            db.run("UPDATE alerts SET last_at=?, count=count+1, severity=?, message=? WHERE id=?",
                   (now, severity, message, row["id"]))
            return bool(row["severity"] != "critical" and severity == "critical")
        db.run("INSERT INTO alerts(key,severity,message,first_at,last_at) VALUES (?,?,?,?,?)",
               (key, severity, message, now, now))
        return True


def resolve_alert(db: Database, key: str) -> None:
    db.run("UPDATE alerts SET resolved_at=? WHERE key=? AND resolved_at IS NULL", (now_ms(), key))
