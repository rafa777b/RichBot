"""Pedidos e aprovações: nonce de uso único por pessoa, validade curta e invalidação se algo mudar."""

from __future__ import annotations

import json
import logging
import secrets
from typing import Any

from .actions import ACTIONS, Ctx, authorise, check_open, parse, risk_of
from .audit import audit
from .security import Actor
from .util import AppError, Forbidden, canonical, digest, now_ms, sha256

log = logging.getLogger("richbot.approvals")


def submit(c: Ctx, actor: Actor, channel: str, name: str, payload: Any, reason: str) -> dict[str, Any]:
    act, p = parse(name, payload)
    authorise(c, actor, act, p)
    reason = reason.strip()
    if not 3 <= len(reason) <= 300:
        raise AppError("Explique o motivo em 3 a 300 caracteres.")
    risk = risk_of(c, act)
    check_open(c, act, risk)
    before, after = act.state(c, p), act.after(c, p)
    if risk <= 2:
        result = act.execute(c, p, actor, reason)
        audit(c.db, actor, channel, f"action.{name}", {"risk": risk, "reason": reason, "result": result})
        return {"status": "executed", "risk": risk, "result": result}
    aid, now = secrets.token_hex(4), now_ms()
    expires = now + int(c.settings.param("approval_minutes") * 60_000)
    raw = canonical(p.model_dump())
    with c.db.tx():
        c.db.run("INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',NULL,NULL)",
                 (aid, name, raw, sha256(raw), canonical(before), digest(before), canonical(after), act.title, act.impact,
                  risk, _votes_needed(c, risk), actor.id, reason, channel, now, expires))
        audit(c.db, actor, channel, "approval.requested", {"id": aid, "action": name, "risk": risk, "before": before,
                                                           "after": after, "reason": reason})
    return {"status": "pending", "approval": view(c, aid)}


def _votes_needed(c: Ctx, risk: int) -> int:
    admins = c.db.scalar("SELECT COUNT(*) FROM users WHERE active=1 AND role IN ('admin','owner') "
                         "AND (password_hash IS NOT NULL OR telegram_id IS NOT NULL)")
    return 2 if risk == 4 and admins >= 2 else 1


def _row(c: Ctx, aid: str) -> dict[str, Any]:
    row = c.db.one("SELECT a.*, u.username requester FROM approvals a JOIN users u ON u.id=a.requester_id WHERE a.id=?", (aid,))
    if not row:
        raise AppError("Pedido não encontrado.", 404)
    return row


def view(c: Ctx, aid: str) -> dict[str, Any]:
    r = _row(c, aid)
    votes = c.db.all("SELECT u.username, v.at, v.channel FROM votes v JOIN users u ON u.id=v.user_id WHERE approval_id=?", (aid,))
    return {"id": r["id"], "action": r["action"], "title": r["summary"], "impact": r["impact"], "risk": r["risk"],
            "requester": r["requester"], "reason": r["reason"], "channel": r["channel"], "created_at": r["created_at"],
            "expires_at": r["expires_at"], "status": r["status"], "before": json.loads(r["before_json"]),
            "after": json.loads(r["after_json"]), "required_votes": max(r["required_votes"], _votes_needed(c, r["risk"]))
            if r["status"] == "pending" else r["required_votes"], "votes": votes, "decided_at": r["decided_at"],
            "result": json.loads(r["result_json"]) if r["result_json"] else None}


def listing(c: Ctx, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    expire(c)
    rows = c.db.all("SELECT id FROM approvals WHERE ? IS NULL OR status=? ORDER BY created_at DESC LIMIT ?", (status, status, limit))
    return [view(c, r["id"]) for r in rows]


def expire(c: Ctx) -> int:
    n = 0
    for r in c.db.all("SELECT id FROM approvals WHERE status='pending' AND expires_at<=?", (now_ms(),)):
        with c.db.tx():
            if _finish(c, r["id"], "pending", "expired", None):
                audit(c.db, None, "sistema", "approval.expired", {"id": r["id"]})
                n += 1
    return n


def _finish(c: Ctx, aid: str, old: str, new: str, result: dict[str, Any] | None) -> bool:
    return c.db.run("UPDATE approvals SET status=?, result_json=?, decided_at=? WHERE id=? AND status=?",
                    (new, canonical(result) if result is not None else None, now_ms(), aid, old)) == 1


def _eligible(c: Ctx, r: dict[str, Any], actor: Actor) -> None:
    act = ACTIONS[r["action"]]
    _, p = parse(r["action"], json.loads(r["payload_json"]))
    authorise(c, actor, act, p)
    if r["risk"] >= 4 and not actor.at_least("admin"):
        raise Forbidden("Aprovações de risco 4 exigem administrador.")
    if r["risk"] == 3 and actor.id != r["requester_id"] and not actor.at_least("admin"):
        raise Forbidden("Só quem pediu ou um administrador responde a este pedido.")


def _pending(c: Ctx, aid: str) -> dict[str, Any]:
    expire(c)
    r = _row(c, aid)
    if r["status"] != "pending":
        raise AppError(f"Este pedido não está mais pendente ({r['status']}).", 409)
    return r


def challenge(c: Ctx, actor: Actor, aid: str, channel: str, stage: int = 1) -> str:
    """Emite um código só para esta pessoa, neste canal. Um novo código cancela o anterior."""
    r = _pending(c, aid)
    _eligible(c, r, actor)
    nonce = secrets.token_hex(4)
    with c.db.tx():
        c.db.run("UPDATE challenges SET used_at=? WHERE approval_id=? AND user_id=? AND channel=? AND used_at IS NULL",
                 (now_ms(), aid, actor.id, channel))
        c.db.run("INSERT INTO challenges VALUES (?,?,?,?,?,?,NULL)",
                 (sha256(f"{aid}:{actor.id}:{channel}:{nonce}"), aid, actor.id, channel, stage, r["expires_at"]))
    return nonce


def _consume(c: Ctx, actor: Actor, aid: str, channel: str, nonce: str) -> int:
    h = sha256(f"{aid}:{actor.id}:{channel}:{nonce.strip().lower()}")
    with c.db.tx():
        row = c.db.one("SELECT stage FROM challenges WHERE nonce_hash=? AND used_at IS NULL AND expires_at>?", (h, now_ms()))
        if row:
            c.db.run("UPDATE challenges SET used_at=? WHERE nonce_hash=?", (now_ms(), h))
            return int(row["stage"])
    audit(c.db, actor, channel, "approval.bad_nonce", {"id": aid})
    raise Forbidden("Código inválido, já usado ou expirado. Peça um novo código.")


def approve(c: Ctx, actor: Actor, aid: str, channel: str, nonce: str) -> dict[str, Any]:
    """Registra o voto. Em risco 4 pelo Telegram, o primeiro código só libera o segundo."""
    r = _pending(c, aid)
    _eligible(c, r, actor)
    stage = _consume(c, actor, aid, channel, nonce)
    if r["risk"] == 4 and channel == "telegram" and stage == 1:
        return {"status": "confirm", "nonce": challenge(c, actor, aid, channel, 2), "approval": view(c, aid)}
    act, p = parse(r["action"], json.loads(r["payload_json"]))
    with c.db.tx():
        c.db.run("INSERT OR IGNORE INTO votes VALUES (?,?,?,?)", (aid, actor.id, now_ms(), channel))
        audit(c.db, actor, channel, "approval.vote", {"id": aid, "payload_hash": r["payload_hash"]})
        needed = max(r["required_votes"], _votes_needed(c, r["risk"]))
        if c.db.scalar("SELECT COUNT(*) FROM votes WHERE approval_id=?", (aid,)) < needed:
            return {"status": "waiting", "approval": view(c, aid)}
        # O que foi mostrado precisa ser o que será feito, partindo do mesmo estado.
        try:
            same = (sha256(r["payload_json"]) == r["payload_hash"] and digest(act.state(c, p)) == r["before_hash"]
                    and canonical(act.after(c, p)) == r["after_json"])
        except AppError:
            same = False
        if not same:
            _finish(c, aid, "pending", "invalidated", None)
            audit(c.db, actor, channel, "approval.invalidated", {"id": aid})
            return {"status": "invalidated", "approval": view(c, aid)}
        requester = c.db.one("SELECT id,username,role FROM users WHERE id=? AND active=1", (r["requester_id"],))
        if not requester:
            _finish(c, aid, "pending", "invalidated", None)
            return {"status": "invalidated", "approval": view(c, aid)}
        check_open(c, act, r["risk"])
        if not _finish(c, aid, "pending", "executing", None):
            raise AppError("Este pedido já foi decidido.", 409)
    who = Actor(requester["id"], requester["username"], requester["role"])
    return _execute(c, who, actor, channel, aid, r, p)


def _execute(c: Ctx, who: Actor, approver: Actor, channel: str, aid: str, r: dict[str, Any], p: Any) -> dict[str, Any]:
    act = ACTIONS[r["action"]]

    def finish(status: str, event: str, result: dict[str, Any]) -> None:
        _finish(c, aid, "executing", status, result)
        audit(c.db, approver, channel, event, {"id": aid, "action": r["action"], "before": json.loads(r["before_json"]),
                                               "after": json.loads(r["after_json"]), "result": result})
    try:
        if act.slow:  # cálculo longo fora da transação
            result = act.execute(c, p, who, r["reason"])
            with c.db.tx():
                finish("executed", "approval.executed", result)
        else:
            with c.db.tx():
                result = act.execute(c, p, who, r["reason"])
                finish("executed", "approval.executed", result)
    except AppError as exc:
        with c.db.tx():
            finish("failed", "approval.failed", {"error": str(exc)})
        raise
    except Exception:
        log.exception("falha ao executar ação aprovada")
        with c.db.tx():
            finish("failed", "approval.failed", {"error": "erro interno"})
        raise AppError("A ação falhou e nada foi alterado. Veja os logs.", 500) from None
    return {"status": "executed", "approval": view(c, aid)}


def reject(c: Ctx, actor: Actor, aid: str, channel: str) -> dict[str, Any]:
    r = _pending(c, aid)
    _eligible(c, r, actor)
    with c.db.tx():
        if not _finish(c, aid, "pending", "rejected", None):
            raise AppError("Este pedido já foi decidido.", 409)
        audit(c.db, actor, channel, "approval.rejected", {"id": aid})
    return {"status": "rejected", "approval": view(c, aid)}


def recover(c: Ctx) -> None:
    """Após reinício, uma execução interrompida é marcada como falha, nunca repetida às cegas."""
    for r in c.db.all("SELECT id FROM approvals WHERE status='executing'"):
        with c.db.tx():
            _finish(c, r["id"], "executing", "failed", {"error": "processo reiniciado durante a execução"})
            audit(c.db, None, "sistema", "approval.failed", {"id": r["id"], "restart": True})
