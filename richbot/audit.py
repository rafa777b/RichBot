"""Trilha de auditoria encadeada por hash. O banco recusa UPDATE e DELETE."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .db import Database
from .util import canonical, now_ms, sha256

if TYPE_CHECKING:
    from .security import Actor

GENESIS = "0" * 64


def _hash(prev: str, at: int, actor: str, channel: str, event: str, detail: str) -> str:
    return sha256(canonical([prev, at, actor, channel, event, detail]))


def audit(db: Database, actor: Actor | None, channel: str, event: str, detail: dict[str, Any]) -> None:
    body, name, at = canonical(detail), actor.username if actor else "sistema/anônimo", now_ms()
    with db.tx():
        prev = db.scalar("SELECT hash FROM audit ORDER BY id DESC LIMIT 1") or GENESIS
        db.run(
            "INSERT INTO audit(at,actor_id,actor,channel,event,detail_json,prev_hash,hash) VALUES (?,?,?,?,?,?,?,?)",
            (at, actor.id if actor else None, name, channel, event, body, prev,
             _hash(prev, at, name, channel, event, body)),
        )


def verify_chain(db: Database) -> bool:
    prev = GENESIS
    for r in db.all("SELECT * FROM audit ORDER BY id"):
        if r["prev_hash"] != prev:
            return False
        if r["hash"] != _hash(prev, r["at"], r["actor"], r["channel"], r["event"], r["detail_json"]):
            return False
        prev = r["hash"]
    return True
