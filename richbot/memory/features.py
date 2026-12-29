"""Features causais e versionadas."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from ..analytics import indicators as ind
from ..market.store import Bars

FEATURE_VERSION = "f1"
NAMES = ("rsi14", "macd_hist_atr", "dist_ema21_atr", "dist_ema50_atr", "bb_pct", "atr_pct", "ret_1", "ret_6",
         "vol_ratio", "stoch_k")
WARMUP = 60


def matrix(b: Bars) -> NDArray[np.float64]:
    """Uma linha por vela; NaN onde ainda não há histórico. A linha t usa só dados até t."""
    c, h, lo, v = b["close"], b["high"], b["low"], b["volume"]
    n = len(c)
    if n < WARMUP:
        return np.full((n, len(NAMES)), np.nan)
    a = ind.atr(h, lo, c)
    _, _, hist = ind.macd(c)
    low, _, up = ind.bollinger(c)
    k, _ = ind.stochastic(h, lo, c)

    def ret(p: int) -> NDArray[np.float64]:
        out = np.full(n, np.nan)
        out[p:] = c[p:] / c[:-p] - 1
        return out

    with np.errstate(divide="ignore", invalid="ignore"):
        x = np.column_stack([
            ind.rsi(c) / 100, hist / a, (c - ind.ema(c, 21)) / a, (c - ind.ema(c, 50)) / a, (c - low) / (up - low),
            a / c, ret(1), ret(6), v / ind.rolling(v, 20, "mean"), k / 100])
    x[~np.isfinite(x)] = np.nan
    return x
