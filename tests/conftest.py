"""Infraestrutura de teste. Todos os preços aqui são SINTÉTICOS."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from http.cookies import SimpleCookie
from typing import Any

import numpy as np
import pytest

from richbot.config import Config
from richbot.market.transport import SourceError
from richbot.util import INTERVAL_MS, now_ms
from richbot.web.app import App

PW = "senha-de-teste-123"
SETUP = "token-de-teste-para-setup-000000"
KEY = "A" * 43 + "="
HOOK = "segredo-de-webhook-de-teste-00000000"


class FakeTransport:
    """Imita os formatos documentados da Binance e do SGS com passeio aleatório determinístico."""

    def __init__(self) -> None:
        self.fail: SourceError | None = None
        self.calls: list[tuple[str, str]] = []
        self.anchor = now_ms()

    def klines(self, symbol: str, iv: str, start: int, limit: int) -> list[list[Any]]:
        step = INTERVAL_MS[iv]
        n = 1600
        end = self.anchor // step * step  # vela aberta
        rng = np.random.default_rng(sum(map(ord, symbol + iv)))
        c = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
        o = np.concatenate([[100.0], c[:-1]])
        hi, lo = np.maximum(o, c) * 1.004, np.minimum(o, c) * 0.996
        v = rng.uniform(50, 150, n)
        rows = []
        for i in range(n):
            t = end - (n - 1 - i) * step
            if t >= start and len(rows) < limit:
                rows.append([t, str(o[i]), str(hi[i]), str(lo[i]), str(c[i]), str(v[i]), t + step - 1, str(v[i] * c[i]), 10,
                             str(v[i] * 0.52), "0", "0"])
        return rows

    def get(self, host: str, path: str, params: Any) -> Any:
        self.calls.append((host, path))
        if self.fail:
            raise self.fail
        t = self.anchor
        if path.endswith("/time"):
            return {"serverTime": now_ms()}
        if path.endswith("exchangeInfo"):
            names = [params["symbol"]] if "symbol" in params else ["BTCUSDT", "ETHUSDT"]
            return {"symbols": [{"symbol": s, "status": "TRADING", "baseAsset": s[:-4], "quoteAsset": "USDT",
                                 "contractType": "PERPETUAL", "filters": [
                                     {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                                     {"filterType": "LOT_SIZE", "stepSize": "0.001"},
                                     {"filterType": "NOTIONAL", "minNotional": "5"}]} for s in names]}
        if path.endswith("klines"):
            return self.klines(params["symbol"], params["interval"], params.get("startTime", 0), params["limit"])
        if path.endswith("depth"):
            return {"bids": [[str(100 - i * .01), "50"] for i in range(200)], "asks": [[str(100.01 + i * .01), "50"] for i in range(200)]}
        if path.endswith("bookTicker"):
            return {"symbol": params["symbol"], "bidPrice": "100.00", "askPrice": "100.01", "time": t}
        if path.endswith("premiumIndex"):
            return {"markPrice": "100", "indexPrice": "100", "lastFundingRate": "0.0001", "nextFundingTime": t + 1, "time": t}
        if path.endswith("fundingRate"):
            return [{"fundingTime": t - i * 28_800_000, "fundingRate": "0.0001"} for i in range(20)]
        if path.endswith("openInterestHist"):
            return [{"timestamp": t - i * 14_400_000, "sumOpenInterest": str(100 - i), "sumOpenInterestValue": "1"} for i in range(10)]
        if path.endswith("globalLongShortAccountRatio"):
            return [{"timestamp": t, "longShortRatio": "1.1"}]
        if "bcdata" in path:
            return [{"data": "01/12/2026", "valor": "1.5"}]
        raise AssertionError(path)

    files: dict[str, bytes] = {}

    def get_bytes(self, host: str, path: str) -> bytes:
        self.calls.append((host, path))
        if self.fail:
            raise self.fail
        if path in self.files:
            return self.files[path]
        raise SourceError("requisição recusada (HTTP 404)", permanent=True)


class Client:
    """Cliente ASGI mínimo, com cookies e CSRF."""

    def __init__(self, app: App) -> None:
        self.app, self.cookies, self.csrf = app, {}, ""
        self.headers: dict[str, str] = {}

    def req(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None, raw: bytes | None = None):
        p, _, q = path.partition("?")
        h = {"host": "localhost", "cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items()), "x-csrf-token": self.csrf}
        if body is not None:
            h["content-type"] = "application/json"
        h.update(headers or {})
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else b""
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": p,
                 "raw_path": p.encode(), "query_string": q.encode(), "scheme": "http", "server": ("localhost", 80),
                 "client": ("127.0.0.1", 1), "root_path": "", "headers": [(k.encode(), v.encode()) for k, v in h.items()]}
        sent: list[dict[str, Any]] = []

        async def run() -> None:
            done = False

            async def receive() -> dict[str, Any]:
                nonlocal done
                if done:
                    await asyncio.sleep(3600)
                done = True
                return {"type": "http.request", "body": data, "more_body": False}

            async def send(m: dict[str, Any]) -> None:
                sent.append(m)
            await self.app.asgi(scope, receive, send)
        asyncio.run(run())
        self.headers = {}
        for k, v in sent[0]["headers"]:
            self.headers[k.decode()] = v.decode()
            if k == b"set-cookie":
                for name, m in SimpleCookie(v.decode()).items():
                    self.cookies[name] = m.value
        out = b"".join(m.get("body", b"") for m in sent[1:])
        try:
            return sent[0]["status"], json.loads(out)
        except ValueError:
            return sent[0]["status"], out

    def get(self, path: str):
        return self.req("GET", path)

    def post(self, path: str, body: Any = None, **kw: Any):
        return self.req("POST", path, {} if body is None else body, **kw)

    def login(self, name: str, pw: str = PW) -> None:
        s, b = self.post("/api/login", {"username": name, "password": pw})
        assert s == 200, b
        self.csrf = b["csrf"]

    def act(self, action: str, payload: Any = None, reason: str = "teste automatizado"):
        return self.post("/api/actions", {"action": action, "payload": payload or {}, "reason": reason})

    def approve(self, aid: str, password: str | None = None):
        _, c = self.post(f"/api/approvals/{aid}/challenge")
        return self.post(f"/api/approvals/{aid}/approve", {"nonce": c["nonce"], **({"password": password} if password else {})})


class Env:
    def __init__(self, tmp: Any) -> None:
        self.cfg = Config(database_path=str(tmp / "t.db"), bootstrap_token=SETUP, telegram_bot_token="123456789:" + "A" * 35,
                          telegram_webhook_secret=HOOK, allowed_telegram_user_ids=frozenset({1001, 1002, 1003}), data_encryption_key=KEY)
        self.source = FakeTransport()
        self.sent: list[tuple[int, str]] = []
        self.app = App(self.cfg, self.source, lambda i, t: self.sent.append((i, t)) is None, background=False)
        self.db, self.ctx = self.app.db, self.app.ctx
        self.update = 0

    def raw(self, *sql: str) -> None:
        """Conexão sem as travas de runtime, para simular adulteração por fora."""
        db = sqlite3.connect(self.cfg.database_path)
        for q in sql:
            db.execute(q)
        db.commit()
        db.close()

    def client(self, name: str | None = None) -> Client:
        c = Client(self.app)
        if name:
            c.login(name)
        return c

    def add_user(self, name: str, role: str, tg: int | None = None) -> None:
        from richbot.security import hash_password
        self.db.run("INSERT INTO users(username,role,telegram_id,password_hash,created_at) VALUES (?,?,?,?,0)",
                    (name, role, tg, hash_password(PW)))

    def tg(self, uid: int, text: str, **msg: Any) -> str | None:
        self.update += 1
        n = len(self.sent)
        m = {"from": {"id": uid, "is_bot": False}, "chat": {"id": uid, "type": "private"}, "text": text,
             "date": now_ms() // 1000, **msg}
        s, _ = Client(self.app).post("/telegram/webhook", {"update_id": self.update, "message": m},
                                     headers={"x-telegram-bot-api-secret-token": HOOK})
        assert s == 200
        mine = [t for i, t in self.sent[n:] if i == uid]
        return mine[-1] if mine else None


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.add_user("dona", "owner", 1001)
    yield e
    e.db.close()


@pytest.fixture
def loaded(env):
    env.app.rt.ingestor.run()
    return env
