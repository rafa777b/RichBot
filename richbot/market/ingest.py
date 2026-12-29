"""Coleta idempotente com estado por conector e circuit breaker."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from ..alerts import raise_alert, resolve_alert
from ..db import Database
from ..settings import Settings
from ..util import INTERVAL_MS, now_ms
from . import store
from .providers import BCB_SERIES, BancoCentral, Binance
from .transport import SourceError, Transport

log = logging.getLogger("richbot.ingest")
BACKFILL_BARS = {"15m": 1000, "1h": 1500, "4h": 1500, "1d": 1500, "1w": 500}


class Ingestor:
    def __init__(self, db: Database, transport: Transport, settings: Settings) -> None:
        self.db, self.settings = db, settings
        self.binance = {f"binance_{k}": Binance(transport, futures=k == "usdm") for k in ("spot", "usdm")}
        self.bcb = BancoCentral(transport)

    def _guard(self, name: str, fn: Callable[[], None]) -> bool:
        now = now_ms()
        st = self.db.one("SELECT * FROM connectors WHERE name=?", (name,))
        if st and st["blocked_until"] > now:
            return False
        try:
            fn()
        except SourceError as exc:
            failures = (st["failures"] if st else 0) + 1
            wait = exc.retry_after or (900 if exc.permanent else min(900, 15 * 2**failures))
            self.db.run(
                "INSERT INTO connectors(name,status,last_error,last_error_at,failures,blocked_until) "
                "VALUES (?,'indisponível',?,?,?,?) ON CONFLICT(name) DO UPDATE SET status='indisponível', "
                "last_error=excluded.last_error, last_error_at=excluded.last_error_at, failures=excluded.failures, "
                "blocked_until=excluded.blocked_until",
                (name, str(exc), now, failures, now + int(wait * 1000)))
            log.warning("fonte indisponível", extra={"fields": {"connector": name, "error": str(exc)}})
            raise_alert(self.db, f"connector:{name}", "critical" if failures >= 3 else "warning",
                        f"{name}: {exc}. Os dados desta fonte não estão sendo atualizados.")
            return False
        self.db.run(
            "INSERT INTO connectors(name,status,last_ok) VALUES (?,'conectado',?) ON CONFLICT(name) DO UPDATE SET "
            "status='conectado', last_ok=excluded.last_ok, failures=0, blocked_until=0", (name, now_ms()))
        resolve_alert(self.db, f"connector:{name}")
        return True

    def run(self) -> None:
        intervals = self.settings.get("intervals")
        for iid in self.settings.get("watchlist"):
            provider, _, symbol = iid.partition(":")
            p = self.binance.get(provider)
            # Uma falha interrompe só este conector; os outros seguem.
            if p is not None:
                self._guard(provider, lambda p=p, s=symbol: self._symbol(p, s, intervals))  # type: ignore[misc]

    def _symbol(self, p: Binance, symbol: str, intervals: list[str]) -> None:
        iid, now = f"{p.name}:{symbol}", now_ms()
        known = self.db.one("SELECT updated_at FROM instruments WHERE id=?", (iid,))
        if not known or now - known["updated_at"] > 3_600_000:
            store.save_instrument(self.db, p.instrument(symbol))
        for iv in intervals:
            last = self.db.scalar("SELECT MAX(open_time) FROM candles WHERE instrument_id=? AND interval=? AND closed=1",
                                  (iid, iv))
            start = last if last is not None else now - BACKFILL_BARS[iv] * INTERVAL_MS[iv]
            for _ in range(20):  # teto de paginação
                page = p.candles(symbol, iv, start)
                store.save_candles(self.db, iid, iv, page, p.name, now_ms())
                if len(page) < p.PAGE:
                    break
                start = page[-1].open_time + 1
        store.save_observations(self.db, p.quote(symbol, now_ms()), now_ms())
        if p.futures:
            store.save_observations(self.db, p.derivatives(symbol), now_ms())

    def run_macro(self) -> None:
        def work() -> None:
            for code in BCB_SERIES:
                store.save_observations(self.db, self.bcb.series(code, datetime.now(UTC).date()), now_ms())
        self._guard(self.bcb.name, work)
