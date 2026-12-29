"""API e painel. Sessão por cookie, CSRF em toda escrita, mesma origem apenas."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import approvals, mfa, paper, security
from ..actions import ACTIONS, Ctx, pause
from ..analytics.analysis import analyse
from ..analytics.fii import FiiData, evaluate
from ..audit import audit, verify_chain
from ..config import Config
from ..db import Database
from ..market import store
from ..market.providers import BCB_SERIES
from ..market.transport import ReadOnlyTransport, Transport
from ..memory import cases
from ..runtime import Runtime, overview
from ..security import Actor, RateLimiter
from ..settings import PARAMS, Settings
from ..telegram import Bot, TelegramClient
from ..telegram import Send as TgSend
from ..util import INTERVAL_MS, AppError, Forbidden, canonical, now_ms, sha256

log = logging.getLogger("richbot.web")
STATIC = Path(__file__).parent / "static"
MAX_BODY = 1_000_000
MAX_WEBHOOK = 65_536
# O que um administrador ainda sem segundo fator pode fazer: ativá-lo, conter um incidente e sair.
NO_MFA_NEEDED = {"/api/mfa/start", "/api/mfa/confirm", "/api/logout", "/api/pause", "/api/sessions/revoke", "/api/password"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
HEADERS = {
    "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY", "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
}


class Guard:
    """Limite de corpo, cabeçalhos de segurança e log de acesso sem query string."""

    def __init__(self, app: ASGIApp, secure: bool, metrics: Counter[str]) -> None:
        self.app, self.secure, self.metrics = app, secure, metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        t0, status, size = time.monotonic(), 500, 0

        async def limited() -> Message:
            nonlocal size
            m = await receive()
            size += len(m.get("body", b""))
            if size > MAX_BODY:
                raise AppError("Conteúdo grande demais.", 413)
            return m

        async def out(m: Message) -> None:
            nonlocal status
            if m["type"] == "http.response.start":
                status = m["status"]
                extra = dict(HEADERS)
                if self.secure:
                    extra["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
                if scope["path"].startswith("/api") or scope["path"] == "/":
                    extra["Cache-Control"] = "no-store"
                m["headers"] = [*m["headers"], *((k.lower().encode(), v.encode()) for k, v in extra.items())]
            await send(m)

        try:
            await self.app(scope, limited, out)
        finally:
            self.metrics[f"http_{status // 100}xx"] += 1
            if scope["path"] != "/healthz":
                log.info("http", extra={"fields": {"method": scope["method"], "path": scope["path"], "status": status,
                                                   "ms": round((time.monotonic() - t0) * 1000)}})


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetupIn(Body):
    token: str = Field(max_length=300)
    username: str = Field(pattern=r"^[A-Za-z0-9._-]{3,32}$")
    password: str = Field(max_length=256)
    telegram_id: int | None = Field(None, gt=0)


class LoginIn(Body):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)
    code: str | None = Field(None, max_length=10)


class PasswordIn(Body):
    current: str = Field(max_length=256)
    new: str = Field(max_length=256)
    code: str | None = Field(None, max_length=10)


class ReauthIn(Body):
    password: str = Field(max_length=256)
    code: str | None = Field(None, max_length=10)


class CodeIn(Body):
    code: str = Field(max_length=10)


class InviteIn(Body):
    token: str = Field(max_length=200)
    password: str = Field(max_length=256)


class ActionIn(Body):
    action: str = Field(max_length=40)
    payload: dict[str, Any] = {}
    reason: str = Field(max_length=300)


class ApproveIn(Body):
    nonce: str = Field(max_length=32)
    password: str | None = Field(None, max_length=256)
    code: str | None = Field(None, max_length=10)


class ReasonIn(Body):
    reason: str = Field(min_length=3, max_length=300)


class ContextIn(Body):
    title: str = Field(min_length=5, max_length=300)
    url: str = Field(pattern=r"^https://[^\s]{4,500}$")
    source: str = Field(min_length=2, max_length=120)
    published_at: int = Field(gt=0)
    consulted_at: int = Field(gt=0)
    region: str = Field(min_length=2, max_length=80)
    kind: Literal["fact", "estimate", "scenario"]
    verification: Literal["confirmado em fonte primária", "relatado pela imprensa", "contestado", "não verificado"]
    channels: str = Field(max_length=300)
    uncertainty: str = Field(min_length=3, max_length=500)


class FiiIn(Body):
    ticker: str = Field(pattern=r"^[A-Z]{4}11B?$")
    as_of: int = Field(gt=0)
    source: str = Field(min_length=3, max_length=300)
    data: FiiData


class ReportIn(Body):
    text: str = Field(min_length=3, max_length=1000)


Handler = Callable[[Request, Actor], Any]


class App:
    def __init__(self, config: Config, transport: Transport | None = None, tg_send: TgSend | None = None,
                 background: bool = True) -> None:
        self.config = config
        security.common_passwords()  # falha já na partida se a lista não estiver no pacote
        self.db = Database(config.database_path)
        self.db.migrate()
        self.db.restrict()
        self.ctx = Ctx(self.db, Settings(self.db), config)
        approvals.recover(self.ctx)
        self.rt = Runtime(self.ctx, transport or ReadOnlyTransport())
        self.tg = TelegramClient(config.telegram_bot_token) if config.telegram_enabled else None
        self.bot = Bot(self.ctx, self.rt, tg_send or (self.tg.send if self.tg else lambda _i, _t: False))
        self.background = background
        self.metrics: Counter[str] = Counter()
        self.login_ip, self.login_all = RateLimiter(10, 60), RateLimiter(100, 60)
        self.writes = RateLimiter(60, 60)
        self.reads = RateLimiter(600, 60)
        self.denials = RateLimiter(20, 60)
        self.cookie = "__Host-richbot" if config.secure_cookies else "richbot_dev"
        self.asgi = Starlette(
            routes=self._routes(), lifespan=self._lifespan,
            middleware=[Middleware(Guard, secure=config.secure_cookies, metrics=self.metrics),
                        Middleware(TrustedHostMiddleware, allowed_hosts=list(config.allowed_hosts), www_redirect=False)],
            exception_handlers={AppError: self._app_error, Exception: self._crash})

    @asynccontextmanager
    async def _lifespan(self, _: Starlette) -> AsyncIterator[None]:
        tasks = []
        if self.background:
            tasks.append(asyncio.create_task(self.rt.loop()))
            if self.tg:
                tasks.append(asyncio.create_task(self._telegram_loop()))
        yield
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.db.close()

    async def _telegram_loop(self) -> None:
        if self.tg and self.config.public_url.startswith("https://"):
            await asyncio.to_thread(self.tg.call, "setWebhook", {
                "url": self.config.public_url + "/telegram/webhook", "secret_token": self.config.telegram_webhook_secret,
                "allowed_updates": ["message"], "max_connections": 5})
        since = now_ms()
        while True:
            await asyncio.sleep(30)
            try:
                since = await asyncio.to_thread(self.bot.notify_critical, since)
            except Exception:
                log.exception("falha ao notificar alertas")

    async def _app_error(self, _: Request, exc: Exception) -> Response:
        return JSONResponse({"error": str(exc), **({"mfa": True} if isinstance(exc, security.MfaRequired) else {})},
                            status_code=getattr(exc, "status", 400))

    async def _crash(self, _: Request, exc: Exception) -> Response:
        log.error("erro não tratado", exc_info=exc)
        return JSONResponse({"error": "Erro interno. O detalhe está nos logs do servidor."}, status_code=500)

    # --- autenticação das rotas ---
    def guard(self, fn: Handler, role: str = "viewer") -> Callable[[Request], Awaitable[Response]]:
        async def route(req: Request) -> Response:
            write = req.method != "GET"
            body = await self._json(req) if write else None

            def work() -> Any:
                found = security.session_actor(self.db, req.cookies.get(self.cookie), touch="x-poll" not in req.headers)
                if not found:
                    raise AppError("Entre para continuar.", 401)
                actor, csrf = found
                if write:
                    self._origin(req)
                    if not hmac.compare_digest(req.headers.get("x-csrf-token", "").encode(), csrf.encode()):
                        raise Forbidden("Sessão desatualizada. Recarregue a página.")
                if not (self.writes if write else self.reads).allow(str(actor.id)):
                    raise AppError("Muitas requisições. Aguarde um minuto.", 429)
                req.state.body, req.state.csrf = body, csrf
                try:
                    if not actor.at_least(role):
                        raise Forbidden(f"Esta área exige o papel {role}.")
                    if write and req.url.path not in NO_MFA_NEEDED and self.needs_mfa(actor):
                        raise Forbidden("Ative a verificação em duas etapas antes de alterar algo.")
                    return fn(req, actor)
                except Forbidden:
                    if self.denials.allow(str(actor.id)):
                        audit(self.db, actor, "gui", "authz.denied", {"method": req.method, "path": req.url.path[:80]})
                    raise
            out = await run_in_threadpool(work)
            return out if isinstance(out, Response) else JSONResponse(out)
        return route

    def needs_mfa(self, actor: Actor) -> bool:
        return bool(self.config.require_mfa and actor.at_least("admin")
                    and not self.db.scalar("SELECT mfa_secret IS NOT NULL FROM users WHERE id=?", (actor.id,)))

    def public(self, fn: Callable[[Request], Any]) -> Callable[[Request], Awaitable[Response]]:
        async def route(req: Request) -> Response:
            req.state.body = await self._json(req)

            def work() -> Any:
                self._origin(req)
                ip = req.client.host if req.client else "?"
                if not self.login_all.allow("all") or not self.login_ip.allow(ip):
                    raise AppError("Muitas tentativas. Aguarde um minuto.", 429)
                return fn(req)
            out = await run_in_threadpool(work)
            return out if isinstance(out, Response) else JSONResponse(out)
        return route

    @staticmethod
    async def _json(req: Request) -> Any:
        if req.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise AppError("Envie JSON.", 415)
        try:
            return json.loads(await req.body())
        except ValueError:
            raise AppError("JSON inválido.") from None

    @staticmethod
    def _origin(req: Request) -> None:
        origin = req.headers.get("origin")
        if origin and re.sub(r"^https?://", "", origin) != req.headers.get("host"):
            raise Forbidden("Origem não permitida.")

    @staticmethod
    def parse[T: BaseModel](model: type[T], req: Request) -> T:
        try:
            return model.model_validate(req.state.body)
        except ValidationError as exc:
            e = exc.errors(include_url=False, include_input=False, include_context=False)[0]
            raise AppError(f"Valor inválido em {'.'.join(map(str, e['loc'])) or 'dados'}: {e['msg']}") from None

    # --- rotas públicas ---
    def _session(self, actor: Actor) -> Response:
        token, csrf = security.create_session(self.db, actor)
        res = JSONResponse({"username": actor.username, "role": actor.role, "csrf": csrf})
        res.set_cookie(self.cookie, token, max_age=security.SESSION_MS // 1000, httponly=True, samesite="strict",
                       secure=self.config.secure_cookies, path="/")
        return res

    def setup(self, req: Request) -> Response:
        p = self.parse(SetupIn, req)
        if p.telegram_id and p.telegram_id not in self.config.allowed_telegram_user_ids:
            raise AppError("Este ID do Telegram não está em ALLOWED_TELEGRAM_USER_IDS.")
        return self._session(security.bootstrap_owner(self.db, self.config.bootstrap_token, p.token, p.username,
                                                      p.password, p.telegram_id))

    def login(self, req: Request) -> Response:
        p = self.parse(LoginIn, req)
        actor = security.check_password(self.db, p.username, p.password, "gui", self.config.data_encryption_key, p.code)
        audit(self.db, actor, "gui", "auth.login", {})
        return self._session(actor)

    def accept_invite(self, req: Request) -> dict[str, Any]:
        p = self.parse(InviteIn, req)
        security.accept_invite(self.db, p.token, p.password)
        return {"ok": True}

    async def state(self, _: Request) -> Response:
        return JSONResponse({"needs_setup": not self.db.scalar("SELECT COUNT(*) FROM users")})

    async def health(self, _: Request) -> Response:
        """Vida do processo e do banco. Fonte externa fora do ar não derruba o deploy."""
        try:
            self.db.scalar("SELECT 1")
        except Exception:
            return JSONResponse({"status": "erro"}, status_code=503)
        last = self.rt.last_cycle or self.rt.started_at
        if self.background and now_ms() - last > 1_800_000:
            return JSONResponse({"status": "ciclo parado"}, status_code=503)
        return JSONResponse({"status": "ok"})

    async def webhook(self, req: Request) -> Response:
        given = req.headers.get("x-telegram-bot-api-secret-token", "")
        if not await run_in_threadpool(self.bot.check_secret, given):
            return Response(status_code=404)
        if not self.bot.global_limit.allow("all"):
            return Response(status_code=429)
        body = await req.body()
        if len(body) > MAX_WEBHOOK:
            return Response(status_code=413)
        try:
            update = json.loads(body)
        except ValueError:
            return Response(status_code=400)
        await run_in_threadpool(self.bot.handle, update)
        return Response(status_code=200)

    # --- leitura ---
    def me(self, req: Request, a: Actor) -> dict[str, Any]:
        return {"username": a.username, "role": a.role, "csrf": req.state.csrf, "mfa_needed": self.needs_mfa(a),
                "mfa": bool(self.db.scalar("SELECT mfa_secret IS NOT NULL FROM users WHERE id=?", (a.id,)))}

    def overview(self, _: Request, a: Actor) -> dict[str, Any]:
        return overview(self.rt)

    def _interval(self, req: Request) -> str:
        iv = req.query_params.get("interval", "4h")
        if iv not in INTERVAL_MS:
            raise AppError("Intervalo inválido.")
        return iv

    def candles(self, req: Request, a: Actor) -> dict[str, Any]:
        iid, iv = req.query_params.get("instrument", ""), self._interval(req)
        rows = self.db.all("SELECT open_time,close_time,open,high,low,close,volume,closed FROM candles WHERE instrument_id=? "
                           "AND interval=? ORDER BY open_time DESC LIMIT 180", (iid, iv))[::-1]
        return {"instrument": self.db.one("SELECT * FROM instruments WHERE id=?", (iid,)), "candles": rows,
                "quality": store.quality(self.db, iid, iv, self.ctx.settings.param("stale_factor")), "data_kind": "real"}

    def analysis(self, req: Request, a: Actor) -> dict[str, Any]:
        return analyse(self.db, self.ctx.settings, req.query_params.get("instrument", ""))

    def case_list(self, _: Request, a: Actor) -> dict[str, Any]:
        rows = self.db.all(
            "SELECT c.case_id,c.instrument_id,c.cutoff,c.horizon_bars,c.interval,c.model_version,c.body_json,"
            "(SELECT e.kind||'|'||e.body_json FROM case_events e WHERE e.case_id=c.case_id AND e.kind IN ('matured','invalid')) o "
            "FROM cases c ORDER BY c.cutoff DESC LIMIT 100")
        for r in rows:
            r["prediction"] = json.loads(r.pop("body_json"))["prediction"]
            kind, _sep, body = (r.pop("o") or "pending|").partition("|")
            r["status"], r["outcome"] = kind, json.loads(body) if body else None
        return {"cases": rows, "evaluation": cases.evaluation(self.db)}

    def case(self, req: Request, a: Actor) -> dict[str, Any]:
        r = self.db.one("SELECT * FROM cases WHERE case_id=?", (req.path_params["id"],))
        if not r:
            raise AppError("Caso não encontrado.", 404)
        r["body"] = json.loads(r.pop("body_json"))
        ev = self.db.all("SELECT at,kind,body_json,actor FROM case_events WHERE case_id=? ORDER BY id", (r["case_id"],))
        return {**r, "events": [{**e, "body": json.loads(e.pop("body_json"))} for e in ev]}

    def simulations(self, _: Request, a: Actor) -> list[dict[str, Any]]:
        rows = self.db.all("SELECT * FROM simulations ORDER BY created_at DESC LIMIT 20")
        return [{**r, "params": json.loads(r.pop("params_json")), "result": json.loads(r.pop("result_json"))} for r in rows]

    def paper_view(self, _: Request, a: Actor) -> dict[str, Any]:
        return {**paper.summary(self.db), "enabled": bool(self.ctx.settings.param("paper_enabled"))}

    def models(self, _: Request, a: Actor) -> list[dict[str, Any]]:
        rows = self.db.all("SELECT version,created_at,status,gate_passed,trained_by,promoted_by,promoted_at,metrics_json "
                           "FROM models ORDER BY created_at DESC LIMIT 30")
        return [{**r, "metrics": json.loads(r.pop("metrics_json"))} for r in rows]

    def approval_list(self, _: Request, a: Actor) -> list[dict[str, Any]]:
        return approvals.listing(self.ctx)

    def settings(self, _: Request, a: Actor) -> dict[str, Any]:
        s = self.ctx.settings
        vals, matrix = s.get("params"), s.get("risk_matrix")
        return {"params": [{"name": k, "value": vals[k], "min": v[1], "max": v[2], "description": v[3]} for k, v in PARAMS.items()],
                "actions": [{"name": k, "title": x.title, "risk": matrix[k], "role": x.role} for k, x in ACTIONS.items()],
                "watchlist": s.get("watchlist"), "intervals": s.get("intervals"), "operating_level": s.get("operating_level"),
                "history": self.db.all("SELECT key,old_json,new_json,actor,reason,at FROM settings_history ORDER BY id DESC LIMIT 30")}

    def context(self, _: Request, a: Actor) -> list[dict[str, Any]]:
        return self.db.all("SELECT * FROM context_events ORDER BY published_at DESC LIMIT 50")

    def macro(self, _: Request, a: Actor) -> list[dict[str, Any]]:
        return [{"code": k, "name": n, "unit": u, "latest": store.latest(self.db, f"bcb:{k}")} for k, (n, u) in BCB_SERIES.items()]

    def fiis(self, _: Request, a: Actor) -> list[dict[str, Any]]:
        rows = self.db.all("SELECT * FROM fii_snapshots f WHERE id=(SELECT id FROM fii_snapshots g WHERE g.ticker=f.ticker "
                           "ORDER BY as_of DESC, id DESC LIMIT 1) ORDER BY ticker")
        return [{"as_of": r["as_of"], "source": r["source"], "data": json.loads(r["data_json"]),
                 "result": evaluate(r["ticker"], FiiData(**json.loads(r["data_json"])), (now_ms() - r["as_of"]) / 86_400_000),
                 "cvm": store.latest(self.db, f"cvm:{r['ticker'].removesuffix('B')}:nav")}
                for r in rows]

    def audit_log(self, _: Request, a: Actor) -> dict[str, Any]:
        rows = self.db.all("SELECT id,at,actor,channel,event,detail_json FROM audit ORDER BY id DESC LIMIT 100")
        return {"chain_ok": verify_chain(self.db), "events": [{**r, "detail": json.loads(r.pop("detail_json"))} for r in rows]}

    def users(self, _: Request, a: Actor) -> list[dict[str, Any]]:
        return self.db.all("SELECT id,username,role,telegram_id,active,password_hash IS NOT NULL has_password,"
                           "mfa_secret IS NOT NULL mfa FROM users ORDER BY username")

    def metric_view(self, _: Request, a: Actor) -> dict[str, Any]:
        return {"uptime_ms": now_ms() - self.rt.started_at, "last_cycle": self.rt.last_cycle, **self.metrics,
                "candles": self.db.scalar("SELECT COUNT(*) FROM candles"),
                "revisions": self.db.scalar("SELECT COUNT(*) FROM candle_revisions")}

    # --- escrita ---
    def logout(self, req: Request, a: Actor) -> Response:
        self.db.run("DELETE FROM sessions WHERE token_hash=?", (sha256(req.cookies.get(self.cookie, "")),))
        audit(self.db, a, "gui", "auth.logout", {})
        res = JSONResponse({"ok": True}, headers={"Clear-Site-Data": '"cache", "storage"'})
        res.delete_cookie(self.cookie, path="/", secure=self.config.secure_cookies, httponly=True, samesite="strict")
        return res

    def _reauth(self, a: Actor, password: str, code: str | None) -> None:
        security.check_password(self.db, a.username, password, "gui", self.config.data_encryption_key, code)

    def do_password(self, req: Request, a: Actor) -> dict[str, Any]:
        p = self.parse(PasswordIn, req)
        self._reauth(a, p.current, p.code)
        security.change_password(self.db, a, p.new, req.cookies.get(self.cookie, ""))
        return {"ok": True}

    def mfa_start(self, req: Request, a: Actor) -> dict[str, Any]:
        p = self.parse(ReauthIn, req)
        self._reauth(a, p.password, p.code)
        secret = mfa.enrol(self.db, self.config.data_encryption_key, a.id)
        return {"secret": secret, "uri": f"otpauth://totp/RichBot:{a.username}?secret={secret}&issuer=RichBot"}

    def mfa_confirm(self, req: Request, a: Actor) -> dict[str, Any]:
        if not mfa.confirm(self.db, self.config.data_encryption_key, a.id, self.parse(CodeIn, req).code):
            raise AppError("Código incorreto. Confira o horário do celular e tente o próximo código.")
        audit(self.db, a, "gui", "user.mfa_enabled", {})
        security.revoke_sessions(self.db, a, a.id, req.cookies.get(self.cookie, ""))
        return {"ok": True}

    def do_revoke(self, req: Request, a: Actor) -> dict[str, Any]:
        uid = req.path_params.get("id", a.id)
        return {"revoked": security.revoke_sessions(self.db, a, uid, req.cookies.get(self.cookie) if uid == a.id else None)}

    def act(self, req: Request, a: Actor) -> dict[str, Any]:
        p = self.parse(ActionIn, req)
        out = approvals.submit(self.ctx, a, "gui", p.action, p.payload, p.reason)
        if out["status"] == "pending":
            self.bot.notify_approvers(out["approval"]["id"], skip=a.id)
        return out

    def do_pause(self, req: Request, a: Actor) -> dict[str, Any]:
        pause(self.ctx, a, "gui", self.parse(ReasonIn, req).reason)
        return {"paused": True}

    def do_challenge(self, req: Request, a: Actor) -> dict[str, Any]:
        aid = req.path_params["id"]
        return {"nonce": approvals.challenge(self.ctx, a, aid, "gui"), "approval": approvals.view(self.ctx, aid)}

    def do_approve(self, req: Request, a: Actor) -> dict[str, Any]:
        aid, p = req.path_params["id"], self.parse(ApproveIn, req)
        if approvals.view(self.ctx, aid)["risk"] == 4:  # confirmação reforçada
            self._reauth(a, p.password or "", p.code)
        return approvals.approve(self.ctx, a, aid, "gui", p.nonce)

    def do_reject(self, req: Request, a: Actor) -> dict[str, Any]:
        return approvals.reject(self.ctx, a, req.path_params["id"], "gui")

    def do_invite(self, req: Request, a: Actor) -> dict[str, Any]:
        return {"token": security.create_invite(self.db, a, req.path_params["id"]), "valid_hours": 24}

    def add_context(self, req: Request, a: Actor) -> dict[str, Any]:
        p, now = self.parse(ContextIn, req), now_ms()
        if p.published_at > now or p.consulted_at > now + 60_000 or p.published_at > p.consulted_at:
            raise AppError("As datas precisam estar no passado, e a publicação antes da consulta.")
        i = self.db.insert(
            "INSERT INTO context_events(title,url,source,published_at,consulted_at,recorded_at,region,kind,verification,"
            "channels,uncertainty,created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (p.title, p.url, p.source, p.published_at, p.consulted_at, now, p.region, p.kind, p.verification, p.channels,
             p.uncertainty, a.username))
        audit(self.db, a, "gui", "context.added", {"id": i})
        return {"id": i}

    def add_fii(self, req: Request, a: Actor) -> dict[str, Any]:
        p = self.parse(FiiIn, req)
        if p.as_of > now_ms():
            raise AppError("A data dos dados não pode estar no futuro.")
        self.db.run("INSERT INTO fii_snapshots(ticker,as_of,source,data_json,created_by,recorded_at) VALUES (?,?,?,?,?,?)",
                    (p.ticker, p.as_of, p.source, canonical(p.data.model_dump()), a.username, now_ms()))
        audit(self.db, a, "gui", "fii.added", {"ticker": p.ticker})
        return evaluate(p.ticker, p.data, (now_ms() - p.as_of) / 86_400_000)

    def add_execution(self, req: Request, a: Actor) -> dict[str, Any]:
        cases.report_execution(self.db, req.path_params["id"], self.parse(ReportIn, req).text, a.username)
        return {"ok": True}

    async def index(self, _: Request) -> Response:
        return FileResponse(STATIC / "index.html")

    def _routes(self) -> list[Route | Mount]:
        g = self.guard

        def get(path: str, fn: Handler, role: str = "viewer") -> Route:
            return Route(path, g(fn, role), methods=["GET"])

        def post(path: str, fn: Handler, role: str = "viewer") -> Route:
            return Route(path, g(fn, role), methods=["POST"])

        return [
            Route("/", self.index), Route("/healthz", self.health), Route("/api/state", self.state),
            Route("/telegram/webhook", self.webhook, methods=["POST"]),
            Route("/api/setup", self.public(self.setup), methods=["POST"]),
            Route("/api/login", self.public(self.login), methods=["POST"]),
            Route("/api/accept-invite", self.public(self.accept_invite), methods=["POST"]),
            get("/api/me", self.me), get("/api/overview", self.overview), get("/api/candles", self.candles),
            get("/api/analysis", self.analysis), get("/api/cases", self.case_list), get("/api/cases/{id}", self.case),
            get("/api/simulations", self.simulations), get("/api/paper", self.paper_view), get("/api/models", self.models),
            get("/api/approvals", self.approval_list), get("/api/settings", self.settings),
            get("/api/context", self.context), get("/api/macro", self.macro), get("/api/fiis", self.fiis),
            get("/api/audit", self.audit_log, "admin"), get("/api/users", self.users, "admin"),
            get("/api/metrics", self.metric_view, "admin"),
            post("/api/logout", self.logout), post("/api/password", self.do_password), post("/api/mfa/start", self.mfa_start),
            post("/api/mfa/confirm", self.mfa_confirm), post("/api/sessions/revoke", self.do_revoke),
            post("/api/users/{id:int}/revoke", self.do_revoke, "admin"),
            post("/api/actions", self.act), post("/api/pause", self.do_pause, "operator"),
            post("/api/approvals/{id}/challenge", self.do_challenge), post("/api/approvals/{id}/approve", self.do_approve),
            post("/api/approvals/{id}/reject", self.do_reject), post("/api/users/{id:int}/invite", self.do_invite, "admin"),
            post("/api/context", self.add_context, "operator"), post("/api/fiis", self.add_fii, "operator"),
            post("/api/cases/{id}/execution", self.add_execution, "operator"),
            Mount("/static", StaticFiles(directory=STATIC)),
        ]
