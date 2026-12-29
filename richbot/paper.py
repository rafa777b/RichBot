"""Paper trading: acompanha no tempo os planos hipotéticos da análise. Não fala com corretora alguma.

Resultados em múltiplos de R (1R = distância da entrada ao stop inicial), para não sugerir valores em dinheiro.
"""

from __future__ import annotations

import json
import secrets
from typing import Any

from .analytics.analysis import analyse
from .db import Database
from .market import store
from .settings import Settings
from .util import INTERVAL_MS, canonical, now_ms

IV = "4h"
MAX_BARS = 60


def _event(db: Database, t: dict[str, Any], bar: int, kind: str, price: float | None, fraction: float, r: float) -> None:
    db.run("INSERT INTO paper_events(trade_id,bar_open,kind,price,fraction,r,at) VALUES (?,?,?,?,?,?,?)",
           (t["id"], bar, kind, price, fraction, r, now_ms()))
    t["result_r"] += r


def _exit(db: Database, t: dict[str, Any], bar: int, kind: str, price: float, fraction: float, cost: float) -> None:
    sgn, risk = 1 if t["side"] == "compra" else -1, abs(t["entry"] - t["initial_stop"])
    _event(db, t, bar, kind, price, fraction, fraction * ((price - t["entry"]) * sgn - price * cost) / risk)
    t["remaining"] = round(t["remaining"] - fraction, 6)
    if t["remaining"] <= 0:
        t["status"], t["closed_at"] = "closed", now_ms()


def _bar(db: Database, t: dict[str, Any], c: dict[str, Any], cost: float) -> None:
    """Uma vela fechada. Se stop e alvo cabem na mesma vela, vale o stop: a ordem real é desconhecida."""
    sgn, at = 1 if t["side"] == "compra" else -1, c["open_time"]
    if t["status"] == "pending":
        gap = at != t["signal_open"] + INTERVAL_MS[IV]
        if gap or (c["open"] - t["initial_stop"]) * sgn <= 0 or (t["tp1"] - c["open"]) * sgn <= 0:
            t["status"], t["closed_at"] = "cancelled", now_ms()
            _event(db, t, at, "cancelado: vela ausente ou abertura fora do plano", c["open"], 0, 0)
            return
        t["status"], t["entry"], t["entry_time"] = "open", c["open"], at
        _event(db, t, at, "entrada", c["open"], 1, -c["open"] * cost / abs(c["open"] - t["initial_stop"]))
    fund = db.scalar("SELECT SUM(value) FROM observations WHERE series_id=? AND event_time>=? AND event_time>? AND event_time<=?",
                     (f"{t['instrument_id']}:funding", at, t["entry_time"], c["close_time"]))
    if fund:
        _event(db, t, at, "funding", None, 0, -sgn * fund * t["entry"] * t["remaining"] / abs(t["entry"] - t["initial_stop"]))
    worst, best = (c["low"], c["high"]) if sgn > 0 else (c["high"], c["low"])
    if (worst - t["stop"]) * sgn <= 0:
        price = c["open"] if (c["open"] - t["stop"]) * sgn < 0 else t["stop"]  # gap: sai na abertura, pior que o stop
        _exit(db, t, at, "stop", price, t["remaining"], cost)
        return
    if t["remaining"] == 1 and (best - t["tp1"]) * sgn >= 0:
        _exit(db, t, at, "alvo 1", t["tp1"], 0.5 if t["tp2"] else 1, cost)
        t["stop"] = t["entry"]  # vale a partir da próxima vela
    if t["status"] == "open" and t["remaining"] < 1 and t["tp2"] and (best - t["tp2"]) * sgn >= 0:
        _exit(db, t, at, "alvo 2", t["tp2"], t["remaining"], cost)
    if t["status"] == "open" and at - t["entry_time"] >= (MAX_BARS - 1) * INTERVAL_MS[IV]:
        _exit(db, t, at, "prazo máximo", c["close"], t["remaining"], cost)


def step(db: Database, settings: Settings, now: int | None = None) -> None:
    now = now or now_ms()
    prm = settings.get("params")
    cost = (prm["fee_bps"] + prm["slippage_bps"]) / 10_000
    for t in db.all("SELECT * FROM paper_trades WHERE status IN ('pending','open')"):
        with db.tx():
            for c in db.all("SELECT * FROM candles WHERE instrument_id=? AND interval=? AND closed=1 AND open_time>? AND close_time<? "
                            "ORDER BY open_time", (t["instrument_id"], IV, t["last_bar"], now)):
                _bar(db, t, c, cost)
                t["last_bar"] = c["open_time"]
                if t["status"] not in ("pending", "open"):
                    break
            db.run("UPDATE paper_trades SET status=?,stop=?,entry=?,entry_time=?,remaining=?,result_r=?,last_bar=?,closed_at=? WHERE id=?",
                   (t["status"], t["stop"], t["entry"], t["entry_time"], t["remaining"], t["result_r"], t["last_bar"],
                    t["closed_at"], t["id"]))
    if not prm["paper_enabled"]:
        return  # desligado: só acompanha até o fim o que já estava aberto
    for iid in settings.get("watchlist"):
        busy = db.scalar("SELECT 1 FROM paper_trades WHERE instrument_id=? AND status IN ('pending','open')", (iid,))
        if busy or store.quality(db, iid, IV, prm["stale_factor"], now)["status"] != "atual":
            continue
        a = analyse(db, settings, iid, now)
        if a["decision_timeframe"] == IV and a["decision"].endswith("(hipotética)"):
            open_signal(db, iid, a)


def open_signal(db: Database, iid: str, a: dict[str, Any]) -> None:
    p = a["plan"]
    bar = db.scalar("SELECT MAX(open_time) FROM candles WHERE instrument_id=? AND interval=? AND closed=1 AND close_time<=?",
                    (iid, IV, a["quality"][IV]["last_close"]))
    tps = [t["price"] for t in p["targets"]]
    db.run("INSERT OR IGNORE INTO paper_trades(id,instrument_id,side,signal_open,created_at,status,signal_json,"
           "initial_stop,stop,tp1,tp2,last_bar) VALUES (?,?,?,?,?,'pending',?,?,?,?,?,?)",
           ("paper_" + secrets.token_hex(6), iid, p["side"], bar, now_ms(), canonical({"score_pct": a["score_pct"], "plan": p}),
            p["stop"], p["stop"], tps[0], tps[1] if len(tps) > 1 else None, bar))


def summary(db: Database) -> dict[str, Any]:
    rows = db.all("SELECT * FROM paper_trades ORDER BY created_at DESC LIMIT 50")
    for r in rows:
        r["signal"] = json.loads(r.pop("signal_json"))
        r["events"] = db.all("SELECT bar_open,kind,price,fraction,r FROM paper_events WHERE trade_id=? ORDER BY id", (r["id"],))
    done = [r["result_r"] for r in db.all("SELECT result_r FROM paper_trades WHERE status='closed' ORDER BY closed_at")]
    peak = total = dd = 0.0
    for x in done:
        total += x
        peak = max(peak, total)
        dd = min(dd, total - peak)
    return {"label": "SIMULAÇÃO HIPOTÉTICA", "trades": rows, "closed": len(done), "total_r": round(total, 3),
            "mean_r": round(total / len(done), 3) if done else None, "wins": sum(x > 0 for x in done), "max_drawdown_r": round(dd, 3)}
