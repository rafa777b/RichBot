"""Persistência e consulta de dados de mercado, com frescor, lacunas e revisões."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from typing import Any

import numpy as np
from numpy.typing import NDArray

from ..db import Database
from ..util import INTERVAL_MS, AppError, canonical, now_ms
from .schema import Candle, Instrument, Observation

Bars = dict[str, NDArray[np.float64]]
COLS = ("open_time", "close_time", "open", "high", "low", "close", "volume", "taker_buy")


def save_instrument(db: Database, i: Instrument) -> None:
    db.run(
        "INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "status=excluded.status, tick_size=excluded.tick_size, step_size=excluded.step_size, "
        "min_notional=excluded.min_notional, updated_at=excluded.updated_at",
        (i.id, i.provider, i.provider_symbol, i.venue, i.market_type, i.asset_class, i.base, i.currency,
         i.volume_unit, i.timezone, i.status, i.tick_size, i.step_size, i.min_notional, now_ms()),
    )


def save_candles(db: Database, iid: str, interval: str, candles: list[Candle], source: str, now: int,
                 adjustment: str = "bruto") -> int:
    """Idempotente. Se a fonte alterar uma vela já fechada, o valor antigo é preservado em candle_revisions."""
    with db.tx():
        for c in candles:
            old = db.one("SELECT * FROM candles WHERE instrument_id=? AND interval=? AND open_time=?",
                         (iid, interval, c.open_time))
            if old and old["closed"]:
                if (old["open"], old["high"], old["low"], old["close"], old["volume"]) == (
                        c.open, c.high, c.low, c.close, c.volume):
                    continue
                db.run("INSERT INTO candle_revisions(instrument_id,interval,open_time,old_json,at) VALUES (?,?,?,?,?)",
                       (iid, interval, c.open_time, canonical(old), now))
            db.run("INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (iid, interval, c.open_time, c.close_time, c.open, c.high, c.low, c.close, c.volume,
                    c.quote_volume, c.trades, c.taker_buy, int(c.close_time < now), now, source, adjustment))
    return len(candles)


def save_observations(db: Database, obs: list[Observation], now: int) -> None:
    with db.tx():
        for o in obs:
            db.run("INSERT INTO observations VALUES (?,?,?,?,?,?) ON CONFLICT(series_id,event_time) DO UPDATE SET "
                   "value=excluded.value, ingested_at=excluded.ingested_at WHERE value<>excluded.value",
                   (o.series_id, o.event_time, o.value, o.unit, o.source, now))


def latest(db: Database, series_id: str) -> dict[str, Any] | None:
    return db.one("SELECT * FROM observations WHERE series_id=? ORDER BY event_time DESC LIMIT 1", (series_id,))


def bars(db: Database, iid: str, interval: str, limit: int = 1500, until: int | None = None) -> Bars:
    """Só velas fechadas, em ordem crescente. `until` limita pelo fechamento (ponto no tempo)."""
    rows = db.all(
        f"SELECT {','.join(COLS)} FROM candles WHERE instrument_id=? AND interval=? AND closed=1 AND close_time<=? "  # noqa: S608  # nosec B608
        "ORDER BY open_time DESC LIMIT ?", (iid, interval, until if until is not None else 2**62, limit))[::-1]
    return {c: np.array([np.nan if r[c] is None else r[c] for r in rows], dtype=float) for c in COLS}


def quality(db: Database, iid: str, interval: str, stale_factor: float, now: int | None = None) -> dict[str, Any]:
    now = now or now_ms()
    r = db.one(
        "SELECT COUNT(*) n, MIN(open_time) first, MAX(open_time) last, MAX(close_time) last_close, "
        "MAX(ingested_at) ingested, MAX(source) source, MAX(adjustment) adjustment FROM candles "
        "WHERE instrument_id=? AND interval=? AND closed=1", (iid, interval)) or {}
    if not r.get("n"):
        return {"interval": interval, "status": "indisponível", "bars": 0, "gaps": 0, "first_open": None,
                "last_close": None, "ingested_at": None, "age_ms": None, "source": None, "adjustment": None}
    step = INTERVAL_MS[interval]
    expected = (r["last"] - r["first"]) // step + 1
    age = now - r["last_close"]
    return {"interval": interval, "status": "atrasado" if age > step * stale_factor else "atual", "bars": r["n"],
            "gaps": max(0, expected - r["n"]), "first_open": r["first"], "last_close": r["last_close"],
            "ingested_at": r["ingested"], "age_ms": age, "source": r["source"], "adjustment": r["adjustment"]}


def parse_csv(text: str, interval: str) -> list[Candle]:
    """CSV com open_time (ms UTC ou ISO 8601 com fuso), open, high, low, close, volume."""
    reader = csv.DictReader(io.StringIO(text))
    need = {"open_time", "open", "high", "low", "close", "volume"}
    if not need <= set(reader.fieldnames or []):
        raise AppError("O CSV precisa das colunas: " + ", ".join(sorted(need)))
    out: list[Candle] = []
    for n, row in enumerate(reader, 2):
        try:
            raw = row["open_time"].strip()
            if raw.isdigit():
                ot = int(raw)
            else:
                d = datetime.fromisoformat(raw)
                if d.tzinfo is None:
                    raise AppError(f"Linha {n}: a data precisa ter fuso horário.")
                ot = int(d.astimezone(UTC).timestamp() * 1000)
            c = Candle(ot, ot + INTERVAL_MS[interval] - 1, float(row["open"]), float(row["high"]), float(row["low"]),
                       float(row["close"]), float(row["volume"])).validate()
        except AppError:
            raise
        except Exception:
            raise AppError(f"Linha {n} do CSV é inválida.") from None
        if out and ot <= out[-1].open_time:
            raise AppError(f"Linha {n}: datas repetidas ou fora de ordem.")
        out.append(c)
    if not out:
        raise AppError("O CSV não tem linhas.")
    return out
