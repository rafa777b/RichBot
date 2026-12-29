"""Testes de aceitação de segurança. O número no nome corresponde ao item do documento de requisitos."""

import csv
import re
import sqlite3
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from richbot import mfa
from richbot.config import Config, load_config
from richbot.db import Database
from richbot.memory import model as mdl
from richbot.runtime import WATCH
from richbot.util import now_ms
from richbot.web.app import App

from .conftest import HOOK, PW, SETUP, Client, FakeTransport

ROOT = Path(__file__).parents[1]
TOK = "123456789:" + "A" * 35
GOOD = {"TELEGRAM_BOT_TOKEN": TOK, "TELEGRAM_WEBHOOK_SECRET": HOOK}


def msg(uid=1001, **m):
    return {"from": {"id": uid, "is_bot": False, "username": "dona", "first_name": "dona owner"}, "chat": {"id": uid, "type": "private"},
            "text": "/pause x", "date": now_ms() // 1000, **m}


def hook(app, update, secret=HOOK, raw=None):
    c = Client(app)
    return c.req("POST", "/telegram/webhook", update, raw=raw, headers={"x-telegram-bot-api-secret-token": secret,
                                                                        "content-type": "application/json"})[0]


# 1
def test_01_unlisted_id_runs_nothing_even_with_owner_names(env, monkeypatch):
    monkeypatch.setattr(env.app.bot, "command", lambda *a: pytest.fail("handler executado"))
    assert hook(env.app, {"update_id": 1, "message": msg(9999)}) == 200
    assert env.sent == [(9999, "Acesso não autorizado.")]


# 2
@pytest.mark.parametrize("ids", [None, "", "  ", ",", "abc", "1001,abc", "1001,,1002", "-5", "0", "1001;1002", "@dona", "1001 1002", "1e3"])
def test_02_bad_allowlist_disables_bot_but_not_the_panel(tmp_path, ids):
    e = {**GOOD, **({} if ids is None else {"ALLOWED_TELEGRAM_USER_IDS": ids}), "DATABASE_PATH": str(tmp_path / "x.db")}
    cfg = load_config(e)
    assert not cfg.telegram_enabled and cfg.allowed_telegram_user_ids == frozenset() and "ALLOWED" in cfg.telegram_problem
    sent = []
    app = App(cfg, FakeTransport(), lambda i, t: sent.append(t) is None, background=False)
    app.db.run("INSERT INTO users(username,role,telegram_id,created_at) VALUES ('dona','owner',1001,0)")
    assert hook(app, {"update_id": 1, "message": msg()}) == 404 and not app.ctx.settings.get("paused") and not sent
    assert Client(app).get("/healthz")[0] == 200


def test_02b_other_telegram_misconfigurations_and_valid_case():
    ids = {"ALLOWED_TELEGRAM_USER_IDS": "1001, 1002"}
    for bad in ({"TELEGRAM_BOT_TOKEN": TOK}, {"TELEGRAM_WEBHOOK_SECRET": HOOK}, {**GOOD, "TELEGRAM_WEBHOOK_SECRET": "curto"},
                {**GOOD, "TELEGRAM_BOT_TOKEN": "x"}):
        c = load_config({**bad, **ids})
        assert not c.telegram_enabled and c.telegram_problem and TOK not in c.telegram_problem and not c.allowed_telegram_user_ids
    ok = load_config({**GOOD, **ids})
    assert ok.telegram_enabled and ok.allowed_telegram_user_ids == {1001, 1002}


# 3
def test_03_webhook_rejections(env):
    app = env.app
    now = now_ms() // 1000
    assert hook(app, {"update_id": 1, "message": msg()}, "errado") == 404
    for i, m in enumerate([msg(chat={"id": -1, "type": "group"}), msg(chat={"id": -1, "type": "channel"}), msg(chat={"id": 77, "type": "private"}),
                           msg(date=now - 3600), msg(date=now + 3600), msg(date=None), msg(text=None), msg(text="x" * 5000),
                           msg(sender_chat={"id": 1}), msg(**{"from": {"id": "1001"}}), msg(**{"from": {"id": True}})], 10):
        assert hook(app, {"update_id": i, "message": m}) == 200
    assert hook(app, {"update_id": 40, "edited_message": msg()}) == 200
    assert hook(app, {"update_id": "41", "message": msg()}) == 200
    assert hook(app, None, raw=b"[" * 100) == 400 and hook(app, None, raw=b'"' + b"a" * 70_000 + b'"') == 413
    assert not env.ctx.settings.get("paused") and not env.sent
    assert hook(app, {"update_id": 50, "message": msg()}) == 200 and env.ctx.settings.get("paused")
    assert len(env.sent) == 1 and hook(app, {"update_id": 50, "message": msg()}) == 200 and len(env.sent) == 1


def test_03b_global_rate_limit(env):
    codes = [hook(env.app, {"update_id": i}) for i in range(130)]
    assert codes.count(200) == 120 and codes[-1] == 429


# 4 (logs e respostas: tests/test_readonly.py; histórico do Git: job security do CI)
def test_04_no_secret_material_in_repository():
    pat = re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b|gh[pousr]_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY")
    skip = {".git", ".venv", "data", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"}
    for p in ROOT.rglob("*"):
        if p.is_file() and not skip & set(p.relative_to(ROOT).parts):
            assert not pat.search(p.read_text("utf-8", "ignore")), p
    values = [x.split("=", 1) for x in (ROOT / ".env.example").read_text().splitlines() if "=" in x and not x.startswith("#")]
    assert all(not v for k, v in values if re.search("TOKEN|SECRET|KEY|IDS", k))


# 5
@pytest.mark.parametrize("sql", [
    "CREATE TABLE x(a)", "DROP TABLE users", "ALTER TABLE users ADD COLUMN x", "DROP TRIGGER audit_no_update", "CREATE TRIGGER t AFTER INSERT ON users BEGIN SELECT 1; END",
    "ATTACH DATABASE ':memory:' AS o", "PRAGMA writable_schema=ON", "PRAGMA foreign_keys=OFF", "UPDATE sqlite_master SET sql=''", "VACUUM INTO '/tmp/copia.db'",
    "UPDATE audit SET actor='x'", "DELETE FROM cases", "DELETE FROM settings_history", "UPDATE schema_version SET version=9", "SELECT load_extension('x')",
    "CREATE TEMP TABLE t(a)", "REINDEX"])
def test_05_runtime_connection_cannot_change_schema_or_history(env, sql):
    with pytest.raises(sqlite3.Error):
        env.db.run(sql)


# 6
@pytest.mark.parametrize("evil", ["' OR 1=1 --", "x'; DROP TABLE users; --", "<script>alert(1)</script>", "../../etc/passwd", "$(id)", "http://169.254.169.254/", "\x00", "{{7*7}}"])
def test_06_hostile_input_is_data(env, evil):
    from urllib.parse import quote
    c = env.client("dona")
    n = env.db.scalar("SELECT COUNT(*) FROM users")
    assert c.get(f"/api/analysis?instrument={quote(evil)}")[0] == 404
    assert c.get(f"/api/candles?instrument={quote(evil)}")[1]["candles"] == []
    assert c.get(f"/api/cases/{quote(evil, safe='')}")[0] == 404
    assert c.act("set_watchlist", {"instruments": [evil], "intervals": ["4h"]})[0] == 400
    assert env.client().post("/api/login", {"username": evil, "password": evil})[0] == 401
    env.tg(1001, f"/report {evil}")
    assert env.db.scalar("SELECT COUNT(*) FROM users") == n


def test_06b_panel_never_builds_html_from_text():
    for f in (ROOT / "richbot/web/static").glob("*.js"):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|localStorage|sessionStorage", f.read_text())
    assert not re.search(r"\son\w+=|style=|<script(?! type=\"module\" src=)", (ROOT / "richbot/web/static/index.html").read_text())


def test_06c_object_and_function_level_authorization(env):
    for r in ("operator", "admin"):
        env.add_user(r, r)
        env.add_user(r + "2", r)
    o, o2, a = env.client("operator"), env.client("operator2"), env.client("admin")
    ids = {u["username"]: u["id"] for u in env.db.all("SELECT id,username FROM users")}
    aid = o.act("set_param", {"name": "fee_bps", "value": 7})[1]["approval"]["id"]
    for path in ("challenge", "approve", "reject"):
        assert o2.post(f"/api/approvals/{aid}/{path}", {"nonce": "x"} if path == "approve" else {})[0] == 403
    assert o2.post(f"/api/users/{ids['operator']}/revoke")[0] == 403
    assert a.post(f"/api/users/{ids['admin2']}/revoke")[0] == 403 and a.post(f"/api/users/{ids['dona']}/revoke")[0] == 403
    assert a.post(f"/api/users/{ids['operator']}/revoke")[1]["revoked"] == 1 and o.get("/api/me")[0] == 401
    assert a.act("reset_mfa", {"username": "dona"})[0] == 403
    assert env.db.scalar("SELECT COUNT(*) FROM audit WHERE event='authz.denied'") >= 6


# 7
def test_07_telegram_identity_never_opens_the_panel(env):
    env.tg(1001, "/status")
    c = env.client()
    assert c.req("GET", "/api/overview", headers={"x-telegram-bot-api-secret-token": HOOK})[0] == 401
    env.db.run("INSERT INTO users(username,role,telegram_id,created_at) VALUES ('so_tg','admin',1002,0)")
    assert c.post("/api/login", {"username": "so_tg", "password": ""})[0] == 401


# 8
def test_08_backup_restores_into_isolated_app(loaded, tmp_path):
    loaded.client("dona").act("set_param", {"name": "fee_bps", "value": 7})
    out = loaded.app.rt.backup()
    target = tmp_path / "isolado" / "r.db"
    target.parent.mkdir()
    target.write_bytes(out.read_bytes())
    app = App(Config(database_path=str(target)), FakeTransport(), background=False)
    for t in ("candles", "audit", "users", "approvals"):
        assert app.db.scalar(f"SELECT COUNT(*) FROM {t}") == loaded.db.scalar(f"SELECT COUNT(*) FROM {t}")
    c = Client(app)
    c.login("dona")
    assert c.get("/api/audit")[1]["chain_ok"] and app.db.scalar("SELECT MAX(version) FROM schema_version") == 3


def test_08b_failed_migration_leaves_previous_schema(tmp_path, monkeypatch):
    from richbot import db as dbm
    for f in dbm.MIGRATIONS.glob("*.sql"):
        (tmp_path / f.name).write_bytes(f.read_bytes())
    (tmp_path / "0004_x.up.sql").write_text("CREATE TABLE novo(a); INSERT INTO inexistente VALUES (1);")
    monkeypatch.setattr(dbm, "MIGRATIONS", tmp_path)
    d = Database(str(tmp_path / "m.db"))
    with pytest.raises(sqlite3.Error):
        d.migrate()
    assert d.version() == 3 and not d.all("SELECT 1 FROM sqlite_master WHERE name='novo'")


# 9
def test_09_pause_blocks_sensitive_and_keeps_audit(loaded):
    env = loaded
    env.ctx.settings.set("operating_level", 4, "t", "t")
    c = env.client("dona")
    n = env.db.scalar("SELECT COUNT(*) FROM audit")
    pending = c.act("set_param", {"name": "fee_bps", "value": 7})[1]["approval"]["id"]
    c.post("/api/pause", {"reason": "incidente"})
    for act, p in (("set_param", {"name": "fee_bps", "value": 8}), ("run_backtest", {"instrument": "binance_spot:BTCUSDT"}), ("train_model", {}),
                   ("set_watchlist", {"instruments": ["binance_spot:BTCUSDT"], "intervals": ["4h"]})):
        assert c.act(act, p)[0] == 409
    assert c.approve(pending)[0] == 409 and env.ctx.settings.param("fee_bps") == 10  # nem o que já estava pendente
    for act, p in (("resume", {}), ("upsert_user", {"username": "dona2", "role": "viewer"}), ("rollback_model", {})):
        assert c.act(act, p)[1]["status"] == "pending"  # contenção segue disponível
    assert env.db.scalar("SELECT COUNT(*) FROM audit") > n and c.get("/api/audit")[1]["chain_ok"]


# 10
def test_10_ci_does_not_expose_secrets_to_untrusted_code():
    for f in (ROOT / ".github/workflows").glob("*.yml"):
        t = f.read_text()
        assert "pull_request_target" not in t and "secrets." not in t and "permissions:\n  contents: read" in t
        assert "write" not in re.sub(r"#.*", "", t) and "self-hosted" not in t
        assert all(re.search(r"@[0-9a-f]{40} ", x + " ") for x in re.findall(r"uses: (\S+.*)", t))
        assert t.count("persist-credentials: false") == t.count("actions/checkout@")
    rules = (ROOT / ".github/rulesets/main.json").read_text()
    assert all(f'"context": "{j}"' in rules for j in ("test", "security", "image")) and '"bypass_actors": []' in rules


# --- autenticação forte e sessões ---
def test_totp_matches_rfc6238_vectors():
    s = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    for t, code in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert mfa.code_at(s, t // 30) == code


def prod(tmp_path, key=None):
    app = App(Config(database_path=str(tmp_path / "p.db"), environment="production", bootstrap_token=SETUP,
                     data_encryption_key=Fernet.generate_key().decode() if key is None else key), FakeTransport(), background=False)
    c = Client(app)
    c.csrf = c.post("/api/setup", {"token": SETUP, "username": "dona", "password": PW})[1]["csrf"]
    return app, c


def test_admin_without_second_factor_can_only_contain(tmp_path):
    app, c = prod(tmp_path)
    assert c.get("/api/me")[1]["mfa_needed"] and c.act("set_param", {"name": "fee_bps", "value": 7})[0] == 403
    assert c.post("/api/pause", {"reason": "incidente"})[0] == 200
    s = c.post("/api/mfa/start", {"password": PW})[1]["secret"]
    assert c.post("/api/mfa/confirm", {"code": "000000"})[0] == 400
    step = int(time.time()) // 30
    assert c.post("/api/mfa/confirm", {"code": mfa.code_at(s, step)})[0] == 200
    assert c.act("resume")[1]["status"] == "pending"
    assert s not in str(app.db.all("SELECT * FROM users")) + str(app.db.all("SELECT * FROM audit"))
    d = Client(app)
    r = d.post("/api/login", {"username": "dona", "password": PW})
    assert r[0] == 401 and r[1]["mfa"] and d.get("/api/me")[0] == 401
    assert d.post("/api/login", {"username": "dona", "password": PW, "code": mfa.code_at(s, step)})[0] == 401  # já usado
    code = mfa.code_at(s, step + 1)
    assert d.post("/api/login", {"username": "dona", "password": PW, "code": code})[0] == 200
    assert Client(app).post("/api/login", {"username": "dona", "password": PW, "code": code})[0] == 401
    aid = c.act("resume")[1]["approval"]["id"]
    assert c.approve(aid, PW)[0] == 401  # risco 4 exige também o código


def test_missing_data_key_fails_closed(tmp_path):
    _, c = prod(tmp_path, "")
    assert c.post("/api/mfa/start", {"password": PW})[0] == 409 and c.act("set_param", {"name": "fee_bps", "value": 7})[0] == 403


def test_wrong_codes_lock_the_account(env):
    s = mfa.enrol(env.db, env.cfg.data_encryption_key, 1)
    assert mfa.confirm(env.db, env.cfg.data_encryption_key, 1, mfa.code_at(s, int(time.time()) // 30))
    c = env.client()
    codes = [c.post("/api/login", {"username": "dona", "password": PW, "code": "000000"})[0] for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_idle_timeout_and_polling_does_not_extend(env):
    c = env.client("dona")
    old = now_ms() - 50 * 60_000
    env.db.run("UPDATE sessions SET last_seen=?", (old,))
    assert c.req("GET", "/api/overview", headers={"x-poll": "1"})[0] == 200 and env.db.scalar("SELECT last_seen FROM sessions") == old
    c.get("/api/me")
    assert env.db.scalar("SELECT last_seen FROM sessions") > old
    env.db.run("UPDATE sessions SET last_seen=?", (now_ms() - 61 * 60_000,))
    assert c.get("/api/me")[0] == 401


def test_password_change_and_revocation(env):
    c, other = env.client("dona"), env.client("dona")
    new = "uma-frase-bem-comprida"
    assert c.post("/api/password", {"current": "errada", "new": new})[0] == 401
    for weak in ("curta", "richbot12345", "aaaaaaaaaaaa", "123456789012", "passwordpassword", "dona-richbot-1"):
        assert c.post("/api/password", {"current": PW, "new": weak})[0] == 400, weak
    assert c.post("/api/password", {"current": PW, "new": new})[0] == 200
    assert other.get("/api/me")[0] == 401 and c.get("/api/me")[0] == 200
    env.client().login("dona", new)
    assert c.post("/api/sessions/revoke")[1]["revoked"] == 1


# --- detecção e integridade ---
@pytest.mark.parametrize("event", list(WATCH))
def test_repeated_denials_raise_critical_alert(env, event):
    from richbot.audit import audit
    for _ in range(WATCH[event][0]):
        audit(env.db, None, "t", event, {})
    env.app.rt.watch()
    assert env.db.scalar("SELECT severity FROM alerts WHERE key=?", (f"security:{event}",)) == "critical"
    env.app.bot.notify_critical(0)
    assert any("auditoria" in t for _, t in env.sent)


def test_tampered_model_and_case_are_detected(loaded):
    from richbot.memory import cases
    c = loaded.client("dona")
    c.approve(c.act("train_model")[1]["approval"]["id"])
    loaded.db.run("UPDATE models SET status='active'")
    assert mdl.active(loaded.db, "4h", 6)
    loaded.db.run("UPDATE models SET params_json=replace(params_json,'\"intercept\":','\"intercept\":9')")
    assert mdl.active(loaded.db, "4h", 6) is None
    cases.create_case(loaded.db, loaded.ctx.settings, "binance_spot:BTCUSDT", "a")
    loaded.raw("DROP TRIGGER cases_no_update", "UPDATE cases SET body_json=replace(body_json,'p_up','p_xx')")
    loaded.app.rt.daily()
    keys = {a["key"] for a in loaded.db.all("SELECT key FROM alerts WHERE resolved_at IS NULL")}
    assert {"model_integrity", "case_integrity"} <= keys


# --- matriz de controles ---
def test_control_matrix_points_to_real_evidence():
    rows = list(csv.DictReader((ROOT / "docs/seguranca/matriz-controles.csv").open(encoding="utf-8"), delimiter=";"))
    assert len(rows) >= 50 and len({r["id"] for r in rows}) == len(rows)
    for r in rows:
        assert all(r[k].strip() for k in r if k != "evidencia"), r["id"]
        assert r["estado"] in {"implementado", "parcial", "não aplicável", "pendente"}
        refs = [e.strip() for e in r["evidencia"].split(",") if e.strip()]
        if r["estado"] in {"implementado", "parcial"}:
            assert refs, r["id"]
        for ref in refs:
            path, _, name = ref.partition("::")
            text = (ROOT / path).read_text("utf-8")
            assert not name or f"def {name}(" in text or name in text, f"{r['id']}: {ref}"
