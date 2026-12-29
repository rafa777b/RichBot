import datetime as dt

import numpy as np
import pytest

from richbot.analytics import analysis
from richbot.analytics import indicators as ind
from richbot.analytics.fii import FiiData, evaluate
from richbot.market import store
from richbot.market.providers import BancoCentral, Binance
from richbot.market.transport import SchemaError, SourceError
from richbot.util import INTERVAL_MS, now_ms

from .conftest import FakeTransport

SPOT, PERP = "binance_spot:BTCUSDT", "binance_usdm:BTCUSDT"


def test_ingest_paginates_is_idempotent_and_marks_open_candle(loaded):
    db = loaded.db
    n = db.scalar("SELECT COUNT(*) FROM candles WHERE instrument_id=? AND interval='4h'", (SPOT,))
    assert n > 1400  # mais de uma página de 1000
    assert db.scalar("SELECT COUNT(*) FROM candles WHERE instrument_id=? AND interval='4h' AND closed=0", (SPOT,)) == 1
    loaded.app.rt.ingestor.run()
    assert db.scalar("SELECT COUNT(*) FROM candles WHERE instrument_id=? AND interval='4h'", (SPOT,)) == n
    assert db.scalar("SELECT COUNT(*) FROM candle_revisions") == 0
    now = now_ms()
    b = store.bars(db, SPOT, "4h")
    assert (b["close_time"] < now).all()


def test_spot_and_perpetual_stay_separate(loaded):
    i = {r["id"]: r for r in loaded.db.all("SELECT * FROM instruments")}
    assert i[SPOT]["market_type"] == "SPOT" and i[PERP]["market_type"] == "PERPETUAL"
    assert not loaded.db.scalar("SELECT COUNT(*) FROM observations WHERE series_id LIKE 'binance_spot:%funding%'")
    assert loaded.db.scalar("SELECT COUNT(*) FROM observations WHERE series_id=?", (PERP + ":funding",)) == 20


def test_revision_keeps_old_value(loaded):
    r = loaded.db.one("SELECT * FROM candles WHERE instrument_id=? AND interval='1d' AND closed=1 ORDER BY open_time LIMIT 1", (SPOT,))
    from richbot.market.schema import Candle
    new = Candle(r["open_time"], r["close_time"], r["open"], r["high"] * 2, r["low"], r["close"], r["volume"])
    store.save_candles(loaded.db, SPOT, "1d", [new], "x", now_ms())
    assert str(r["high"]) in loaded.db.scalar("SELECT old_json FROM candle_revisions")


def test_source_failure_is_visible_isolated_and_never_fabricates(env):
    env.source.fail = SourceError("acesso recusado pela fonte ou pela região (HTTP 451)", permanent=True)
    env.app.rt.ingestor.run()
    assert env.db.scalar("SELECT COUNT(*) FROM candles") == 0
    calls = len(env.source.calls)
    env.app.rt.ingestor.run()
    assert len(env.source.calls) == calls  # circuito aberto
    o = env.client("dona").get("/api/overview")[1]
    assert {c["name"]: c["status"] for c in o["connectors"]}["binance_spot"] == "indisponível"
    assert o["watch"][0]["quality"][0]["status"] == "indisponível" and o["alerts"]
    assert "451" in env.tg(1001, "/status")
    env.source.fail = None
    env.db.run("UPDATE connectors SET blocked_until=0")
    env.app.rt.ingestor.run()
    assert not env.db.all("SELECT * FROM alerts WHERE resolved_at IS NULL")


@pytest.mark.parametrize("mutate", [
    lambda r: r[:5], lambda r: [r[0], "x", *r[2:]], lambda r: [*r[:2], "0.1", *r[3:]], lambda r: [*r[:6], r[6] + 99999, *r[7:]],
    lambda r: [*r[:4], "nan", *r[5:]]])
def test_schema_drift_is_error_not_zero(mutate):
    t = FakeTransport()
    real = t.klines
    t.klines = lambda *a: [mutate(x) for x in real(*a)]
    with pytest.raises(SchemaError):
        Binance(t, futures=False).candles("BTCUSDT", "4h", None)


def test_macro_and_bad_date(env):
    env.app.rt.ingestor.run_macro()
    m = env.client("dona").get("/api/macro")[1]
    assert m[0]["latest"]["value"] == 1.5 and m[0]["latest"]["source"] == "bcb_sgs"

    class Bad:
        def get(self, *a):
            return [{"data": "2026-01-01", "valor": "1"}]
    with pytest.raises(SchemaError):
        BancoCentral(Bad()).series(1, dt.date(2026, 12, 1))


def test_pause_blocks_changes_but_not_containment(env):
    c = env.client("dona")
    c.post("/api/pause", {"reason": "emergência"})
    env.app.rt.tick()
    assert env.source.calls == [] and c.act("run_backtest", {"instrument": SPOT})[0] == 409
    assert c.act("set_param", {"name": "fee_bps", "value": 3})[0] == 409
    assert c.act("resume")[1]["status"] == "pending" and c.get("/api/audit")[1]["chain_ok"]


def test_step_failure_becomes_alert(env, monkeypatch):
    monkeypatch.setattr(env.app.rt, "learn", lambda: 1 / 0)
    env.app.rt.tick()
    assert env.db.scalar("SELECT severity FROM alerts WHERE key='step:casos'") == "critical"
    assert env.db.scalar("SELECT COUNT(*) FROM candles") > 0


# --- indicadores ---
def test_indicator_known_values():
    x = np.arange(1.0, 60)
    assert ind.rsi(x)[-1] == 100 and ind.rsi(np.full(40, 5.0))[-1] == 50
    assert ind.ema(np.array([1.0, 2, 3, 4]), 3).tolist()[2:] == [2.0, 3.0]
    assert ind.atr(x + 1, x - 1, x)[-1] == pytest.approx(2)
    lo, mid, up = ind.bollinger(np.array([1.0, 3] * 10))
    assert (lo[-1], mid[-1], up[-1]) == (0, 2, 4)
    # exemplo clássico de Wilder para RSI(14)
    c = np.array([44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28])
    assert ind.rsi(c)[-1] == pytest.approx(70.46, abs=0.1)


def test_analysis_full_and_honest(loaded):
    s, a = loaded.client("dona").get("/api/analysis?instrument=" + PERP)
    assert s == 200 and -100 <= a["score_pct"] <= 100
    num = sum(p["points"] for p in a["plugs"]) / sum(2 * p["weight"] for p in a["plugs"]) * 100
    assert a["score_pct"] == round(num, 1)
    assert all(-2 <= p["signal"] <= 2 and p["rule"] and p["value"] is not None for p in a["plugs"])
    assert {"Funding", "Open interest"} <= {p["plug"] for p in a["plugs"]} and "liquidações" in a["unavailable"]
    assert a["confidence"] != "alta" and a["zones"] and a["regimes"]["4h"]
    if a["vetoes"]:
        assert a["decision"] in ("AGUARDAR", "NÃO OPERAR")
    text = loaded.tg(1001, "/report " + PERP)
    assert "UTC" in text and "Brasília" in text and "hipotética" in text


def test_stale_wide_spread_and_halt_veto(loaded):
    s = loaded.ctx.settings
    late = analysis.analyse(loaded.db, s, SPOT, now=now_ms() + 3 * 86_400_000)
    assert late["decision"] == "NÃO OPERAR" and "velas de 4h atrasadas" in late["vetoes"] and "spread recente" in late["missing"]
    loaded.db.run("UPDATE observations SET value=110 WHERE series_id=?", (SPOT + ":ask",))
    loaded.db.run("UPDATE instruments SET status='HALT' WHERE id=?", (SPOT,))
    v = " ".join(analysis.analyse(loaded.db, s, SPOT)["vetoes"])
    assert "spread" in v and "HALT" in v


def test_point_in_time_analysis_ignores_future(loaded):
    s, t = loaded.ctx.settings, now_ms() - 200 * INTERVAL_MS["4h"]
    a = analysis.analyse(loaded.db, s, SPOT, now=t)
    loaded.db.run("UPDATE candles SET close=close*3, high=high*3 WHERE close_time>?", (t,))
    b = analysis.analyse(loaded.db, s, SPOT, now=t)
    assert a["score_pct"] == b["score_pct"] and a["zones"] == b["zones"]


def test_plan_sizing_never_levers_and_loss_matches_risk(loaded):
    b = store.bars(loaded.db, SPOT, "4h")
    inst = loaded.db.one("SELECT * FROM instruments WHERE id=?", (SPOT,))
    p = {**loaded.ctx.settings.get("params"), "hypothetical_bankroll": 1000}
    for side in ("compra", "venda"):
        pl = analysis.plan(side, b, analysis.zones(b), inst, p)
        z = pl["sizing"]
        assert z["notional"] <= 1000 and z["modelled_loss"] <= 1000 * 0.005 + 0.01
        assert (pl["stop"] < pl["reference_price"]) == (side == "compra")
        assert round(z["quantity"] / 0.001) == pytest.approx(z["quantity"] / 0.001, abs=1e-6)


def test_short_history_does_not_conclude(env):
    env.source.klines = lambda *a: FakeTransport().klines(*a)[-50:]
    env.app.rt.ingestor.run()
    a = analysis.analyse(env.db, env.ctx.settings, SPOT)
    assert a["decision"] == "NÃO OPERAR" and a["score_pct"] is None and "insuficiente" in a["vetoes"][0]


# --- CSV e FII ---
def csv_text(n=300, start=1_700_006_400_000):
    rng = np.random.default_rng(1)
    c = 30 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    return "open_time,open,high,low,close,volume\n" + "\n".join(f"{start + i * 86_400_000},{x},{x * 1.01},{x * 0.99},{x},10" for i, x in enumerate(c))


def test_csv_import_flow_and_provenance(env):
    c = env.client("dona")
    p = {"symbol": "ABCD3", "venue": "B3", "asset_class": "ação", "currency": "BRL", "interval": "1d", "adjustment": "ajustado",
         "source": "planilha de teste", "csv": csv_text()}
    s, r = c.act("import_series", p)
    assert r["approval"]["after"]["candles"] == 300 and "csv" not in r["approval"]["after"]
    assert c.approve(r["approval"]["id"])[1]["status"] == "executed"
    k = c.get("/api/candles?instrument=csv:ABCD3&interval=1d")[1]
    assert k["quality"]["source"] == "CSV: planilha de teste" and k["quality"]["adjustment"] == "ajustado"
    a = c.get("/api/analysis?instrument=csv:ABCD3")[1]
    assert a["decision_timeframe"] == "1d" and "velas de 1d atrasadas" in a["vetoes"]
    for bad in ("a,b\n1,2", csv_text(3).replace("open_time", "x"), csv_text(3) + "\n1,1,1,1,1,1",
                "open_time,open,high,low,close,volume\n2024-01-01T00:00:00,1,1,1,1,1", "open_time,open,high,low,close,volume"):
        assert c.act("import_series", {**p, "csv": bad})[0] == 400
    aid = c.act("import_series", {**p, "currency": "USD"})[1]["approval"]["id"]
    assert c.approve(aid)[0] == 400  # não mistura moedas sob o mesmo código


FII = {"name": "Fundo Teste", "segment": "logística", "price": 90, "nav_per_share": 100, "pvp_median": 1.0, "distributions_12m": 9,
       "months_paid_12m": 12, "vacancy_pct": 3, "daily_volume_brl": 2e6}


@pytest.mark.parametrize("chg,age,want", [
    ({}, 1, "COMPRAR LONGO PRAZO"), ({"price": 98}, 1, "ACUMULAR"), ({"price": 120}, 1, "AGUARDAR MELHOR PREÇO"),
    ({"vacancy_pct": 30}, 1, "MANTER"), ({"vacancy_pct": 30, "months_paid_12m": 8}, 1, "EVITAR"),
    ({"thesis_broken": "gestora trocada"}, 1, "VENDER"), ({"pvp_median": None}, 1, "SEM CLASSIFICAÇÃO"),
    ({"vacancy_pct": None}, 1, "SEM CLASSIFICAÇÃO"), ({}, 90, "SEM CLASSIFICAÇÃO")])
def test_fii_rules(chg, age, want):
    r = evaluate("ABCD11", FiiData(**{**FII, **chg}), age)
    assert r["classification"] == want
    if not chg:
        assert r["dy_12m_pct"] == 10 and r["pvp"] == 0.9 and r["buy_ceiling"] == 100


def test_fii_and_context_api(env):
    c = env.client("dona")
    now = now_ms()
    assert c.post("/api/fiis", {"ticker": "ABCD11", "as_of": now - 1000, "source": "relatório", "data": FII})[0] == 200
    assert c.get("/api/fiis")[1][0]["result"]["classification"] == "COMPRAR LONGO PRAZO"
    assert c.post("/api/fiis", {"ticker": "ABCD11", "as_of": now + 10**9, "source": "relatório", "data": FII})[0] == 400
    ev = {"title": "Evento de teste", "url": "https://exemplo.org/a", "source": "Teste", "published_at": now - 5000, "consulted_at": now,
          "region": "Brasil", "kind": "fact", "verification": "não verificado", "channels": "", "uncertainty": "tudo"}
    assert c.post("/api/context", ev)[0] == 200
    assert c.post("/api/context", {**ev, "url": "javascript:alert(1)"})[0] == 400
    assert c.post("/api/context", {**ev, "published_at": now + 10**7})[0] == 400


def test_live_check_reports_success_and_failure():
    from richbot.live_check import run
    lines = []
    t = FakeTransport()
    assert run(t, lines.append) == 1  # o FakeTransport não tem Fed, BCE nem CVM
    text = "\n".join(lines)
    assert "[OK]    Binance Spot" in text and "[OK]    Binance USDⓈ-M" in text and "[FALHA] CVM" in text and "hipotética" in text
    t.fail = SourceError("acesso recusado pela fonte ou pela região (HTTP 451)", permanent=True)
    lines.clear()
    assert run(t, lines.append) == 1 and "[FALHA] Binance Spot: acesso recusado" in "\n".join(lines)


def test_works_without_timezone_database():
    """Como no Windows, que não traz a base de fusos."""
    import os
    import subprocess
    import sys
    code = ("import sys; sys.modules['tzdata']=None; import richbot.util as u; "
            "print(u.fmt_both(1767225600000), type(u.BRT).__name__)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONTZPATH": ""}, check=True)
    assert "2025-12-31 21:00 Brasília" in r.stdout and "timezone" in r.stdout
