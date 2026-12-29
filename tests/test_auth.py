import pytest

from richbot.config import Config, ConfigError, load_config
from richbot.util import now_ms
from richbot.web.app import App

from .conftest import PW, SETUP, Client, Env

GETS = ["me", "overview", "candles", "analysis", "cases", "cases/x", "simulations", "paper", "models", "approvals", "settings", "context",
        "macro", "fiis", "audit", "users", "metrics"]
POSTS = ["logout", "password", "mfa/start", "mfa/confirm", "sessions/revoke", "users/1/revoke", "actions", "pause", "approvals/x/challenge", "approvals/x/approve", "approvals/x/reject", "users/1/invite",
         "context", "fiis", "cases/x/execution"]


def test_every_api_route_needs_session(env):
    c = env.client()
    paths = {r.path for r in env.app.asgi.routes if r.path.startswith("/api/")}
    public = {"/api/state", "/api/setup", "/api/login", "/api/accept-invite"}
    norm = {("/api/" + p).replace("/x", "/{id}").replace("/1/", "/{id:int}/") for p in GETS + POSTS}
    assert paths - public == norm  # rota nova sem teste quebra aqui
    assert all(c.get("/api/" + p)[0] == 401 for p in GETS)
    assert all(c.post("/api/" + p)[0] == 401 for p in POSTS)


def test_csrf_origin_and_content_type(env):
    c = env.client("dona")
    good, c.csrf = c.csrf, "errado"
    assert c.post("/api/pause", {"reason": "teste"})[0] == 403
    c.csrf = good
    assert c.post("/api/pause", {"reason": "teste"}, headers={"origin": "https://mal.example"})[0] == 403
    assert c.req("POST", "/api/pause", headers={"content-type": "text/plain"}, raw=b"{}")[0] == 415
    assert not env.ctx.settings.get("paused")
    assert c.post("/api/pause", {"reason": "teste"})[0] == 200


def test_role_matrix(env):
    for r in ("viewer", "operator", "admin"):
        env.add_user(r, r)
    v, o, a = (env.client(x) for x in ("viewer", "operator", "admin"))
    assert v.get("/api/overview")[0] == 200
    assert v.post("/api/pause", {"reason": "teste"})[0] == 403
    assert v.act("set_param", {"name": "fee_bps", "value": 5})[0] == 403
    assert o.act("set_param", {"name": "fee_bps", "value": 5})[0] == 200
    assert o.act("resume")[0] == 403 and o.get("/api/audit")[0] == 403 and o.get("/api/users")[0] == 403
    env.ctx.settings.set("operating_level", 4, "t", "t")
    assert a.act("upsert_user", {"username": "novo", "role": "viewer"})[0] == 200
    assert a.act("upsert_user", {"username": "novo", "role": "admin"})[0] == 403
    assert a.act("upsert_user", {"username": "dona", "role": "viewer"})[0] == 403


def test_setup_once_and_needs_token(tmp_path):
    e = Env(tmp_path)
    c = e.client()
    body = {"token": "x" * 30, "username": "dona", "password": PW}
    assert c.post("/api/setup", body)[0] == 403
    assert c.post("/api/setup", {**body, "token": SETUP, "password": "curta"})[0] == 400
    assert c.post("/api/setup", {**body, "token": SETUP})[0] == 200
    assert c.post("/api/setup", {**body, "token": SETUP, "username": "outra"})[0] == 403


def test_lockout_and_same_message(env):
    c = env.client()
    a = c.post("/api/login", {"username": "dona", "password": "errada"})
    b = c.post("/api/login", {"username": "ninguem", "password": "errada"})
    assert a == b and a[0] == 401
    for _ in range(4):
        c.post("/api/login", {"username": "dona", "password": "errada"})
    assert c.post("/api/login", {"username": "dona", "password": PW})[0] == 429


def test_invite_single_use_and_role_limits(env):
    env.add_user("adm", "admin")
    env.add_user("ver", "viewer")
    ids = {u["username"]: u["id"] for u in env.db.all("SELECT * FROM users")}
    a = env.client("adm")
    assert a.post(f"/api/users/{ids['dona']}/invite")[0] == 403
    s, inv = a.post(f"/api/users/{ids['ver']}/invite")
    assert s == 200
    new = "outra-senha-longa-1"
    assert env.client().post("/api/accept-invite", {"token": inv["token"], "password": new})[0] == 200
    assert env.client().post("/api/accept-invite", {"token": inv["token"], "password": new})[0] == 403
    env.client().login("ver", new)


def test_expired_session_and_logout(env):
    c = env.client("dona")
    env.db.run("UPDATE sessions SET expires_at=?", (now_ms() - 1,))
    assert c.get("/api/me")[0] == 401
    c = env.client("dona")
    old = dict(c.cookies)
    c.post("/api/logout")
    c.cookies = old
    assert c.get("/api/me")[0] == 401


def test_headers_host_and_body_limit(env):
    c = env.client()
    c.get("/")
    assert "script-src 'self'" in c.headers["content-security-policy"] and "unsafe" not in c.headers["content-security-policy"]
    assert c.headers["x-frame-options"] == "DENY" and "access-control-allow-origin" not in c.headers
    assert c.req("GET", "/", headers={"host": "mal.example"})[0] == 400
    assert c.req("POST", "/api/login", raw=b'"' + b"a" * 1_100_000 + b'"', headers={"content-type": "application/json"})[0] == 413


def test_production_cookie_flags(tmp_path):
    app = App(Config(database_path=str(tmp_path / "p.db"), environment="production", bootstrap_token=SETUP), background=False)
    c = Client(app)
    assert c.post("/api/setup", {"token": SETUP, "username": "dona", "password": PW})[0] == 200
    ck = c.headers["set-cookie"].lower()
    assert ck.startswith("__host-richbot=") and "secure" in ck and "httponly" in ck and "samesite=strict" in ck
    assert "strict-transport-security" in c.headers


@pytest.mark.parametrize("bad", [
    {"APP_ENV": "prod"}, {"DATA_ENCRYPTION_KEY": "x"},
    {"DATA_ENCRYPTION_KEY": "A" * 43 + "=", "BACKUP_ENCRYPTION_KEY": "A" * 43 + "="}, {"BOOTSTRAP_TOKEN": "curto"},
    {"APP_ENV": "production"}, {"PERSISTENT_STORAGE": "talvez"}])
def test_config_fails_closed(bad):
    with pytest.raises(ConfigError):
        load_config(bad)


def test_persistence_only_claimed_with_volume():
    assert not load_config({}).persistent_storage
    c = load_config({"RAILWAY_VOLUME_MOUNT_PATH": "/data"})
    assert c.persistent_storage and c.database_path == "/data/richbot.db"
