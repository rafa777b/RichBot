import json
import sqlite3

import numpy as np
import pytest

from richbot.__main__ import main
from richbot.analytics import simulate
from richbot.db import Database
from richbot.market import store
from richbot.memory import cases, features
from richbot.memory import model as mdl
from richbot.util import INTERVAL_MS, digest, now_ms

from .conftest import PW

SPOT, PERP, H4 = "binance_spot:BTCUSDT", "binance_usdm:BTCUSDT", INTERVAL_MS["4h"]


def cut(b, n):
    return {k: v[:n].copy() for k, v in b.items()}


def test_features_and_positions_are_causal(loaded):
    b = store.bars(loaded.db, SPOT, "4h")
    n = 700
    fut = {k: v.copy() for k, v in b.items()}
    for k in ("open", "high", "low", "close", "volume"):
        fut[k][n:] *= 5
    np.testing.assert_allclose(features.matrix(b)[:n], features.matrix(fut)[:n])
    np.testing.assert_allclose(features.matrix(cut(b, n)), features.matrix(b)[:n])
    for st, p in (("ema_cross", {"fast": 9, "slow": 50}), ("rsi_reversion", {"low": 30, "exit": 50})):
        np.testing.assert_array_equal(simulate.positions(st, b, p, True)[:n], simulate.positions(st, fut, p, True)[:n])


def bars_of(o):
    o = np.array(o, float)
    t = np.arange(len(o)) * H4 * 1.0
    return {"open_time": t, "close_time": t + H4 - 1, "open": o, "high": o * 1.01, "low": o * .99, "close": o, "volume": o, "taker_buy": o}


def test_execution_lag_cost_and_funding_by_hand():
    b = bars_of([100, 110, 121, 121])
    r, held = simulate.bar_returns(b, np.array([1.0, 1, 0, 0]), 0.01, np.array([0, 0.001, 0, 0]))
    assert held.tolist() == [0, 1, 1]  # sinal na vela 0 só vale na abertura da vela 1
    np.testing.assert_allclose(r, [0, 0.1 - 0.01 - 0.001, 0])
    r, _ = simulate.bar_returns(b, np.array([-1.0, -1, 0, 0]), 0, np.array([0, 0.001, 0, 0]))
    assert r[1] == pytest.approx(-0.1 + 0.001)  # vendido recebe funding positivo


def test_backtest_choice_ignores_test_window_and_reports_costs(loaded):
    b = store.bars(loaded.db, SPOT, "4h", 900)
    a = simulate.backtest(b, "ema_cross", "4h", 10, 5, False, None)
    first_end = a["folds"][0]["test_start"]
    fut = {k: v.copy() for k, v in b.items()}
    m = b["open_time"] > first_end
    fut["open"][m] *= np.linspace(1, 4, m.sum())
    fut["close"][m] *= np.linspace(1, 4, m.sum())
    assert simulate.backtest(fut, "ema_cross", "4h", 10, 5, False, None)["folds"][0] == a["folds"][0]
    free = simulate.backtest(b, "ema_cross", "4h", 0, 0, False, None)
    assert free["metrics"]["return_pct"] >= a["metrics"]["return_pct"] or free["folds"] != a["folds"]
    assert a["label"] == "SIMULAÇÃO HIPOTÉTICA" and a["assumptions"]["fee_bps_per_side"] == 10


def test_metrics_trades():
    r, h = np.array([0.1, 0.1, -0.05, 0.0, 0.02]), np.array([1, 1, -1, 0, 1.0])
    m = simulate.metrics(r, h, 100)
    assert m["trades"] == 3 and m["win_rate_pct"] == 66.7 and m["max_drawdown_pct"] == -5.0
    assert m["return_pct"] == pytest.approx((1.21 * .95 * 1.02 - 1) * 100, abs=.01)


def test_simulations_run_automatically_then_escalate(loaded):
    c = loaded.client("dona")
    for body in ({"action": "run_backtest", "payload": {"instrument": PERP}}, {"action": "run_scenario", "payload": {"instrument": SPOT}}):
        assert c.act(body["action"], body["payload"])[1]["status"] == "executed"
    sims = c.get("/api/simulations")[1]
    assert all(s["result"]["label"] == "SIMULAÇÃO HIPOTÉTICA" for s in sims)
    assert "modelado em" in next(s for s in sims if s["kind"] == "backtest")["result"]["assumptions"]["funding"]
    sc = next(s for s in sims if s["kind"] == "scenario")["result"]
    assert all(b[1] <= b[3] <= b[5] for b in sc["bands"])
    loaded.ctx.settings.set("params", {"auto_sim_daily_limit": 2}, "t", "t")
    assert c.act("run_backtest", {"instrument": SPOT})[1]["status"] == "pending"
    assert "SIMULAÇÃO" not in (loaded.tg(1001, f"/backtest {SPOT}") or "") and loaded.db.scalar("SELECT COUNT(*) FROM cases") == 0


def test_case_is_point_in_time_immutable_and_unique(loaded):
    db, s = loaded.db, loaded.ctx.settings
    now = now_ms()
    past = now - 20 * H4
    ins = ("INSERT INTO context_events(title,url,source,published_at,consulted_at,recorded_at,region,kind,verification,channels,"
           "uncertainty,created_by) VALUES (?,'https://x','s',?,?,?,'BR','fact','não verificado','','u','t')")
    db.run(ins, ("conhecido", past - 9 * H4 // 4, past, past - 1000))
    db.run(ins, ("registrado depois", past - 9 * H4 // 4, now, now))
    cid = cases.create_case(db, s, SPOT, "abc", now=past)
    assert cid and cases.create_case(db, s, SPOT, "abc", now=past) is None
    row = db.one("SELECT * FROM cases")
    b = json.loads(row["body_json"])
    assert row["cutoff"] <= past and [e["title"] for e in b["context"]] == ["conhecido"]
    assert b["quality"]["last_close"] <= now and "abc" in row["code_version"]
    for sql in ("UPDATE cases SET body_json='{}'", "DELETE FROM cases"):
        with pytest.raises(sqlite3.Error):
            db.run(sql)


def test_maturation_appends_and_keeps_prediction(loaded):
    db, s = loaded.db, loaded.ctx.settings
    past = now_ms() - 20 * H4
    cid = cases.create_case(db, s, SPOT, "abc", now=past)
    before = db.one("SELECT * FROM cases")
    assert cases.mature(db, now=past + H4) == 0  # ainda no horizonte
    assert cases.mature(db) == 1 and cases.mature(db) == 0
    b, e = json.loads(before["body_json"]), db.one("SELECT * FROM case_events")
    close = db.scalar("SELECT close FROM candles WHERE instrument_id=? AND interval='4h' AND open_time=?", (SPOT, b["last_bar_open"] + 6 * H4))
    assert json.loads(e["body_json"])["realised_return"] == pytest.approx(close / b["reference_close"] - 1)
    assert db.one("SELECT * FROM cases") == before
    c = loaded.client("dona")
    c.post(f"/api/cases/{cid}/execution", {"text": "não operei"})
    kinds = [x["body"]["kind_of_result"] for x in c.get("/api/cases/" + cid)[1]["events"]]
    assert kinds == ["resultado de mercado", "execução real informada pelo usuário"]


def test_missing_outcome_is_invalid_not_zero(loaded):
    db = loaded.db
    past = now_ms() - 40 * H4
    cases.create_case(db, loaded.ctx.settings, SPOT, "a", now=past)
    b = json.loads(db.scalar("SELECT body_json FROM cases"))
    db.run("DELETE FROM candles WHERE instrument_id=? AND interval='4h' AND open_time=?", (SPOT, b["last_bar_open"] + 6 * H4))
    cases.mature(db)
    assert db.scalar("SELECT kind FROM case_events") == "invalid" and cases.evaluation(db)["matured"] == 0


def test_stale_data_makes_case_abstain(loaded):
    loaded.db.run("DELETE FROM candles WHERE instrument_id=? AND open_time>?", (SPOT, now_ms() - 10 * H4))
    cases.create_case(loaded.db, loaded.ctx.settings, SPOT, "a")
    p = json.loads(loaded.db.scalar("SELECT body_json FROM cases"))["prediction"]
    assert p["abstained"] and "dados atrasados" in p["abstain_reasons"]


def test_gap_labels_are_dropped(loaded):
    _, _, _, t0, c0 = mdl.dataset(loaded.db, [SPOT], "4h", 6)
    b = store.bars(loaded.db, SPOT, "4h")
    loaded.db.run("DELETE FROM candles WHERE instrument_id=? AND interval='4h' AND open_time=?", (SPOT, b["open_time"][800]))
    _, _, _, t1, _ = mdl.dataset(loaded.db, [SPOT], "4h", 6)
    assert len(t0) - len(t1) == 7  # a vela e as 6 decisões cujo horizonte a atravessa


def test_training_is_temporal_and_never_auto_promotes(loaded):
    c = loaded.client("dona")
    aid = c.act("train_model")[1]["approval"]["id"]
    s, r = c.approve(aid)
    assert s == 200, r
    m = c.get("/api/models")[1][0]
    assert m["status"] == "candidate" and mdl.active(loaded.db, "4h", 6) is None
    gap = 6 * H4
    for f in m["metrics"]["folds"]:
        assert f["train_until"] + gap < f["test_start"]
    assert m["metrics"]["folds"][-1]["test_end"] + gap < m["metrics"]["holdout"]["start"]
    loaded.ctx.settings.set("operating_level", 4, "t", "t")
    loaded.db.run("UPDATE models SET gate_passed=0")
    assert c.act("promote_model", {"version": m["version"]})[0] == 400


def _promote(loaded):
    c = loaded.client("dona")
    c.approve(c.act("train_model")[1]["approval"]["id"])
    loaded.db.run("UPDATE models SET gate_passed=1")
    loaded.ctx.settings.set("operating_level", 4, "t", "t")
    v = c.get("/api/models")[1][0]["version"]
    aid = c.act("promote_model", {"version": v})[1]["approval"]["id"]
    assert c.approve(aid, PW)[1]["status"] == "executed"
    return c, v


def test_promote_drift_and_rollback(loaded):
    c, v = _promote(loaded)
    s = loaded.ctx.settings
    cases.create_case(loaded.db, s, SPOT, "a")
    assert loaded.db.scalar("SELECT model_version FROM cases") == v
    p = json.loads(loaded.db.scalar("SELECT params_json FROM models"))
    p["drift_edges"] = [[-9e9, -8e9] for _ in p["drift_edges"]]
    p["drift_fractions"] = [[.98, .01, .01] for _ in p["drift_edges"]]
    loaded.db.run("UPDATE models SET params_json=?, params_hash=?", (json.dumps(p), digest(p)))
    cases.create_case(loaded.db, s, "binance_spot:ETHUSDT", "a")
    b = json.loads(loaded.db.scalar("SELECT body_json FROM cases WHERE instrument_id='binance_spot:ETHUSDT'"))
    assert any("drift" in x for x in b["prediction"]["abstain_reasons"])
    loaded.app.bot.notify_critical(0)
    assert any("Drift" in t for _, t in loaded.sent)
    assert c.approve(c.act("rollback_model")[1]["approval"]["id"], PW)[1]["status"] == "executed"
    assert mdl.active(loaded.db, "4h", 6) is None


def test_model_finds_planted_signal_and_rejects_noise():
    rng = np.random.default_rng(3)
    x = rng.normal(size=(3000, len(features.NAMES)))
    y = (rng.random(3000) < 1 / (1 + np.exp(-1.5 * x[:, 0]))).astype(float)
    m = mdl.fit(x[:2000], y[:2000])
    base = mdl.score(y[2000:], np.full(1000, y[:2000].mean()))["brier"]
    assert mdl.score(y[2000:], mdl.predict(m, x[2000:]))["brier"] < base - .03
    noise = rng.integers(0, 2, 3000).astype(float)
    m = mdl.fit(x[:2000], noise[:2000])
    assert mdl.score(noise[2000:], mdl.predict(m, x[2000:]))["brier"] > .245


def test_migrations_reverse_and_backup_restores(loaded, monkeypatch, capsys):
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    object.__setattr__(loaded.cfg, "backup_encryption_key", key)
    out = loaded.app.rt.backup()
    assert out.suffix == ".enc" and b"SQLite" not in out.read_bytes()[:50] and out.stat().st_mode & 0o77 == 0
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", key)
    import logging
    root = logging.getLogger(); old = root.handlers[:]
    try:
        assert main(["restore-check", str(out)]) == 0
    finally:
        root.handlers[:] = old
    assert "íntegro" in capsys.readouterr().out
    db = Database(":memory:")
    assert db.migrate() == 3 and db.migrate(1) == 1 and db.migrate(0) == 0
    left = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert left == {"schema_version"} and db.migrate() == 3


def test_overview_states_persistence_limit(env):
    assert env.client("dona").get("/api/overview")[1]["persistent_storage"] is False
    assert "sem armazenamento durável" in env.tg(1001, "/status")


def test_healthz(env):
    assert env.client().get("/healthz") == (200, {"status": "ok"})
