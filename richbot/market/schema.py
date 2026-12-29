"""Esquema canônico. Um ticker sozinho nunca identifica um instrumento: o ID leva o provedor/venue."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .transport import SchemaError


@dataclass(frozen=True)
class Instrument:
    id: str
    provider: str
    provider_symbol: str
    venue: str
    market_type: str  # SPOT | PERPETUAL | CSV
    asset_class: str
    currency: str
    status: str
    base: str | None = None
    volume_unit: str = "base"
    timezone: str = "UTC"
    tick_size: str | None = None
    step_size: str | None = None
    min_notional: str | None = None


@dataclass(frozen=True)
class Candle:
    open_time: int
    close_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float | None = None
    trades: int | None = None
    taker_buy: float | None = None

    def validate(self) -> Candle:
        nums = [self.open, self.high, self.low, self.close, self.volume]
        ok = (
            all(math.isfinite(x) for x in nums)
            and self.low > 0
            and self.volume >= 0
            and self.high >= max(self.open, self.close)
            and self.low <= min(self.open, self.close)
            and self.close_time > self.open_time
        )
        if not ok:
            raise SchemaError(f"vela inconsistente em open_time={self.open_time}")
        return self


@dataclass(frozen=True)
class Observation:
    series_id: str
    event_time: int
    value: float
    unit: str
    source: str
