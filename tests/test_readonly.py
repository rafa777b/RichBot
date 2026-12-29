"""Garantia de que nenhum caminho do sistema envia ordem, assina requisição ou move dinheiro."""

import ast
import io
import json
import logging
import re
from pathlib import Path

import pytest
import requests

from richbot.actions import ACTIONS
from richbot.logs import JsonFormatter, Redactor, setup_logging
from richbot.market.transport import ALLOWED, ReadOnlyTransport, SchemaError, SourceError
from richbot.telegram import METHODS, TelegramClient

ROOT = Path(__file__).parents[1] / "richbot"
SOURCES = {p: p.read_text("utf-8") for p in ROOT.rglob("*.py")}


@pytest.mark.parametrize("host,path", [
    ("api.binance.com", "/api/v3/order"), ("fapi.binance.com", "/fapi/v1/order"), ("fapi.binance.com", "/fapi/v1/algoOrder"),
    ("fapi.binance.com", "/fapi/v1/leverage"), ("fapi.binance.com", "/fapi/v1/klines/../order"),
    ("data-api.binance.vision", "/api/v3/klines?x=/order"), ("169.254.169.254", "/"), ("api.bcb.gov.br", "/outra"),
    ("fapi.binance.com", "/fapi/v2/account"), ("api.telegram.org", "/")])
def test_transport_refuses(host, path):
    class Never:
        def get(self, *a, **k):
            raise AssertionError("saiu para a rede")
    with pytest.raises(SourceError, match="não permitido"):
        ReadOnlyTransport(Never()).get(host, path, {})


def test_only_two_modules_touch_the_network():
    net = {"requests", "urllib", "http", "socket", "aiohttp", "httpx", "websockets", "subprocess", "ccxt", "binance"}
    users = set()
    for p, src in SOURCES.items():
        for n in ast.walk(ast.parse(src)):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) and not n.level else []
            if any(x.split(".")[0] in net for x in names):
                users.add(p.relative_to(ROOT).as_posix())
    assert users == {"market/transport.py", "telegram.py"}


def test_transport_has_no_write_verb_or_signature():
    src = SOURCES[ROOT / "market/transport.py"]
    calls = {n.func.attr for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not calls & {"post", "put", "delete", "patch", "request", "send"}
    everything = "\n".join(SOURCES.values())
    assert not re.search(r"X-MBX-APIKEY|hmac\.new|listenKey|/order|/withdraw|/transfer|/leverage|batchOrders", everything)
    for rule in ALLOWED.values():
        assert not re.search(r"order|account|position|withdraw|transfer|leverage|margin", rule.pattern.replace("globalLongShortAccountRatio", ""), re.I)  # razão pública


def test_no_financial_action_or_dynamic_code():
    assert not [a for a in ACTIONS if re.search(r"order|trade|buy|sell|transfer|withdraw|position|swap", a)]
    assert METHODS == {"sendMessage", "setWebhook"}
    with pytest.raises(ValueError):
        TelegramClient("x").call("getFile", {})
    for p, src in SOURCES.items():
        for n in ast.walk(ast.parse(src)):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                assert n.func.id not in {"eval", "exec", "compile", "__import__"}, p


class FakeSession:
    def __init__(self, *responses):
        self.r, self.n = list(responses), 0

    def get(self, *a, **k):
        assert k["allow_redirects"] is False and k["timeout"]
        self.n += 1
        x = self.r.pop(0)
        if isinstance(x, Exception):
            raise x
        r = requests.Response()
        r.status_code, r.raw = x[0], io.BytesIO(x[1])
        r.headers.update(x[2] if len(x) > 2 else {})
        return r


URL = ("api.bcb.gov.br", "/dados/serie/bcdata.sgs.1/dados", {})


@pytest.fixture(autouse=True)
def _nosleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)


def test_retries_only_transient():
    s = FakeSession((503, b""), requests.ConnectionError("x"), (200, b"[1]"))
    assert ReadOnlyTransport(s).get(*URL) == [1] and s.n == 3
    for status in (400, 403, 451, 302):
        s = FakeSession((status, b""))
        with pytest.raises(SourceError) as e:
            ReadOnlyTransport(s).get(*URL)
        assert e.value.permanent and s.n == 1
    s = FakeSession((429, b"", {"Retry-After": "17"}))
    with pytest.raises(SourceError) as e:
        ReadOnlyTransport(s).get(*URL)
    assert e.value.retry_after == 17 and s.n == 1
    with pytest.raises(SchemaError):
        ReadOnlyTransport(FakeSession((200, b"<html>"))).get(*URL)


TOKEN = "987654321:" + "Zz9_-" * 7


def test_secrets_never_reach_logs(capsys, monkeypatch):
    root = logging.getLogger()
    old, lvl = root.handlers[:], root.level
    try:
        setup_logging([TOKEN, "segredo-do-webhook"])

        def boom(url, **k):
            raise requests.ConnectionError(f"falha em {url}")
        monkeypatch.setattr(requests, "post", boom)
        assert TelegramClient(TOKEN).send(1, "oi") is False
        log = logging.getLogger("t")
        log.warning("token=%s webhook segredo-do-webhook password: abc123", TOKEN, extra={"fields": {"u": f"/bot{TOKEN}/x"}})
        try:
            raise RuntimeError(f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        except RuntimeError:
            log.exception("erro")
        out = capsys.readouterr().out
    finally:
        root.handlers[:] = old
        root.setLevel(lvl)
    assert TOKEN not in out and "segredo-do-webhook" not in out and "abc123" not in out and "Zz9_" not in out
    assert all(json.loads(x) for x in out.splitlines())


def test_unknown_token_shape_redacted_and_config_repr():
    from richbot.config import Config
    f = JsonFormatter(Redactor())
    rec = logging.LogRecord("x", 20, "", 0, f"bot{TOKEN}", (), None)
    assert TOKEN not in f.format(rec)
    assert TOKEN not in repr(Config(telegram_bot_token=TOKEN, bootstrap_token="b" * 30)) and "bbbb" not in repr(Config(bootstrap_token="b" * 30))


def test_request_flow_logs_no_secret(env, caplog):
    caplog.set_level(logging.INFO)
    c = env.client("dona")
    aid = c.act("set_param", {"name": "fee_bps", "value": 7})[1]["approval"]["id"]
    n = c.post(f"/api/approvals/{aid}/challenge")[1]["nonce"]
    c.get(f"/api/me?token={n}")
    text = " ".join(str(r.__dict__) for r in caplog.records)
    stored = " ".join(str(r) for t in ("audit", "sessions", "challenges", "users") for r in env.db.all(f"SELECT * FROM {t}"))
    from .conftest import PW
    for secret in (PW, n, *c.cookies.values()):
        assert secret not in text and secret not in stored
