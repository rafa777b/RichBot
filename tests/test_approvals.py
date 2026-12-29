import json
import re
import sqlite3

import pytest

from richbot import approvals
from richbot.audit import verify_chain
from richbot.util import now_ms

from .conftest import HOOK, PW

FEE = {"name": "fee_bps", "value": 7}


def fee(env):
    return env.ctx.settings.param("fee_bps")


def test_risk3_shows_diff_and_applies_only_after_approval(env):
    c = env.client("dona")
    _, r = c.act("set_param", FEE)
    a = r["approval"]
    assert a["before"] == {"fee_bps": 10} and a["after"] == {"fee_bps": 7} and fee(env) == 10
    assert c.approve(a["id"])[1]["status"] == "executed" and fee(env) == 7
    h = env.db.one("SELECT * FROM settings_history")
    assert h["actor"] == "dona" and h["reason"] == "teste automatizado" and h["at"]


def test_nonce_is_single_use_personal_and_channel_bound(env):
    env.add_user("adm", "admin", 1002)
    c, o = env.client("dona"), env.client("adm")
    aid = c.act("set_param", FEE)[1]["approval"]["id"]
    n = c.post(f"/api/approvals/{aid}/challenge")[1]["nonce"]
    assert o.post(f"/api/approvals/{aid}/approve", {"nonce": n})[0] == 403  # outra pessoa
    assert "inválido" in env.tg(1001, f"/approve {aid} {n}")  # outro canal
    assert c.post(f"/api/approvals/{aid}/approve", {"nonce": n})[0] == 200
    assert c.post(f"/api/approvals/{aid}/approve", {"nonce": n})[0] == 409  # replay
    aid = c.act("set_param", {**FEE, "value": 8})[1]["approval"]["id"]
    old = c.post(f"/api/approvals/{aid}/challenge")[1]["nonce"]
    c.post(f"/api/approvals/{aid}/challenge")
    assert c.post(f"/api/approvals/{aid}/approve", {"nonce": old})[0] == 403  # código substituído
    assert fee(env) == 7


def test_expiry(env):
    c = env.client("dona")
    aid = c.act("set_param", FEE)[1]["approval"]["id"]
    n = c.post(f"/api/approvals/{aid}/challenge")[1]["nonce"]
    env.db.run("UPDATE approvals SET expires_at=?", (now_ms() - 1,))
    assert c.post(f"/api/approvals/{aid}/approve", {"nonce": n})[0] == 409
    assert env.db.scalar("SELECT status FROM approvals") == "expired" and fee(env) == 10


@pytest.mark.parametrize("change", ["state", "payload"])
def test_invalidated_when_something_changed(env, change):
    c = env.client("dona")
    aid = c.act("set_param", FEE)[1]["approval"]["id"]
    if change == "state":
        env.ctx.settings.set("params", {"fee_bps": 50}, "x", "x")
    else:
        env.db.run("UPDATE approvals SET payload_json=?", (json.dumps({"name": "fee_bps", "value": 99}),))
    was = fee(env)
    assert c.approve(aid)[1]["status"] == "invalidated" and fee(env) == was


def test_risk4_needs_password_and_two_people(env):
    env.ctx.settings.set("paused", True, "t", "t")
    c = env.client("dona")
    aid = c.act("resume")[1]["approval"]["id"]
    assert c.approve(aid)[0] == 401 and c.approve(aid, "errada")[0] == 401
    assert c.approve(aid, PW)[1]["status"] == "executed" and not env.ctx.settings.get("paused")
    env.add_user("adm", "admin")
    env.ctx.settings.set("paused", True, "t", "t")
    aid = c.act("resume")[1]["approval"]["id"]
    assert c.approve(aid, PW)[1]["status"] == "waiting"
    assert c.approve(aid, PW)[1]["status"] == "waiting"  # a mesma pessoa não conta duas vezes
    assert env.ctx.settings.get("paused")
    assert env.client("adm").approve(aid, PW)[1]["status"] == "executed"


def test_adding_admin_after_request_raises_quorum(env):
    env.ctx.settings.set("paused", True, "t", "t")
    c = env.client("dona")
    aid = c.act("resume")[1]["approval"]["id"]
    env.add_user("adm", "admin")
    assert c.approve(aid, PW)[1]["status"] == "waiting"


def test_risk_floor_and_operating_level(env):
    c = env.client("dona")
    assert c.act("promote_model", {"version": "x"})[0] == 409  # nível padrão é 3
    env.ctx.settings.set("operating_level", 4, "t", "t")
    assert c.act("set_risk_matrix", {"action": "promote_model", "risk": 1})[0] == 400
    env.ctx.settings.set("risk_matrix", {"set_param": 1}, "t", "t")  # nem direto no banco
    assert c.act("set_param", FEE)[1]["status"] == "pending"
    env.ctx.settings.set("operating_level", 1, "t", "t")
    assert c.act("set_param", FEE)[0] == 409
    assert c.act("set_operating_level", {"level": 3})[1]["status"] == "pending"  # sempre há como subir de novo


def test_unknown_action_extra_fields_and_last_owner(env):
    env.ctx.settings.set("operating_level", 4, "t", "t")
    c = env.client("dona")
    assert c.act("place_order", {})[0] == 404
    assert c.act("set_param", {**FEE, "extra": 1})[0] == 400
    assert c.act("set_param", {"name": "fee_bps", "value": -1})[0] == 400
    assert c.act("upsert_user", {"username": "dona", "role": "viewer"})[0] == 400


def test_failed_action_rolls_back(env, monkeypatch):
    from richbot import actions
    act = actions.ACTIONS["set_param"]

    def boom(c, p, a, w):
        act.execute(c, p, a, w)
        raise RuntimeError("x")
    import dataclasses
    monkeypatch.setitem(actions.ACTIONS, "set_param", dataclasses.replace(act, execute=boom))
    c = env.client("dona")
    aid = c.act("set_param", FEE)[1]["approval"]["id"]
    assert c.approve(aid)[0] == 500 and fee(env) == 10
    assert env.db.scalar("SELECT status FROM approvals") == "failed"


def test_restart_never_reruns(env):
    c = env.client("dona")
    c.act("set_param", FEE)
    env.db.run("UPDATE approvals SET status='executing'")
    approvals.recover(env.ctx)
    assert env.db.scalar("SELECT status FROM approvals") == "failed" and fee(env) == 10


def test_audit_is_append_only_and_chained(env):
    c = env.client("dona")
    c.act("set_param", FEE)
    assert verify_chain(env.db)
    for sql in ("UPDATE audit SET actor='x'", "DELETE FROM audit"):
        with pytest.raises(sqlite3.Error):
            env.db.run(sql)
    env.raw("DROP TRIGGER audit_no_update", "UPDATE audit SET actor='x' WHERE id=1")
    assert not verify_chain(env.db)


# --- Telegram ---
def test_telegram_rejects_bad_secret(env):
    s, _ = env.client().post("/telegram/webhook", {"update_id": 1}, headers={"x-telegram-bot-api-secret-token": "x"})
    assert s == 404 and env.client().post("/telegram/webhook", {"update_id": 1})[0] == 404


def test_telegram_refuses_strangers_groups_and_forwards(env):
    assert env.tg(9999, "/status") == "Acesso não autorizado."
    assert env.tg(1002, "/status") == "Acesso não autorizado."  # está na variável, mas não tem usuário
    env.add_user("fora", "admin", 5555)
    assert env.tg(5555, "/status") == "Acesso não autorizado."  # tem usuário, mas não está na variável
    assert env.tg(1001, "/pause x", chat={"id": -5, "type": "group"}) is None
    assert env.tg(1001, "/pause x", forward_origin={"type": "user"}) is None
    assert not env.ctx.settings.get("paused")
    env.db.run("UPDATE users SET active=0 WHERE username='dona'")
    assert env.tg(1001, "/status") == "Acesso não autorizado."


def test_telegram_replay_ignored(env):
    env.tg(1001, "/pause teste")
    env.ctx.settings.set("paused", False, "t", "t")
    env.update -= 1
    assert env.tg(1001, "/pause teste") is None and not env.ctx.settings.get("paused")


def code(text):
    return re.search(r"/approve (\w+) (\w+)", text).groups()


def test_telegram_risk3_and_risk4_flow(env):
    t = env.tg(1001, "/param fee_bps 7 reduzir taxa")
    assert "Antes" in t and "fee_bps: 7" in t and "Expira" in t and "risco 3" in t
    aid, n = code(t)
    assert "Feito" in env.tg(1001, f"/approve {aid} {n}") and fee(env) == 7
    env.tg(1001, "/pause teste")
    aid, n = code(env.tg(1001, "/resume tudo certo"))
    second = env.tg(1001, f"/approve {aid} {n}")
    assert "CONFIRMAÇÃO FINAL" in second and env.ctx.settings.get("paused")
    assert "inválido" in env.tg(1001, f"/approve {aid} {n}")
    aid, n = code(second)
    assert "Feito" in env.tg(1001, f"/approve {aid} {n}") and not env.ctx.settings.get("paused")


def test_telegram_second_admin_gets_own_code(env):
    env.add_user("adm", "admin", 1002)
    env.tg(1001, "/pause teste")
    env.tg(1001, "/resume ok pode")
    other = [t for i, t in env.sent if i == 1002]
    assert len(other) == 1
    aid, n = code(other[0])
    assert "inválido" in env.tg(1001, f"/approve {aid} {n}")


def test_telegram_viewer_and_hostile_input(env):
    env.add_user("ver", "viewer", 1003)
    assert "operator" in env.tg(1003, "/pause teste")
    for t in ("/exec ls", "/sql DROP TABLE users", "; rm -rf /", "/approve", "/report ../../etc", "/param x 1 motivo", ""):
        env.tg(1001, t)
    assert env.db.scalar("SELECT COUNT(*) FROM users") == 2


def test_telegram_rate_limit(env):
    assert sum(env.tg(1001, "/help") is not None for _ in range(30)) == 20


def test_webhook_survives_garbage(env):
    c = env.client()
    h = {"x-telegram-bot-api-secret-token": HOOK, "content-type": "application/json"}
    for raw in (b"[]", b'{"update_id":"a"}', b'{"update_id":5,"message":{"from":null,"chat":null}}', b'{"update_id":6,"message":1}'):
        assert c.req("POST", "/telegram/webhook", raw=raw, headers=h)[0] == 200
    assert c.req("POST", "/telegram/webhook", raw=b"{", headers=h)[0] == 400
