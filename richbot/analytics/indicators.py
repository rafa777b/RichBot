"""Indicadores causais: o valor em t usa apenas dados até t."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

A = NDArray[np.float64]


def ema(x: A, n: int) -> A:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    k = 2 / (n + 1)
    out[n - 1] = x[:n].mean()
    for i in range(n, len(x)):
        out[i] = x[i] * k + out[i - 1] * (1 - k)
    return out


def _wilder(x: A, n: int) -> A:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = x[:n].mean()
    for i in range(n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def rsi(c: A, n: int = 14) -> A:
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    d = np.diff(c)
    up, dn = _wilder(np.maximum(d, 0), n), _wilder(np.maximum(-d, 0), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = 100 - 100 / (1 + up / dn)
    out[1:] = np.where(np.isnan(up), np.nan, np.where(dn == 0, np.where(up == 0, 50.0, 100.0), r))
    return out


def atr(h: A, lo: A, c: A, n: int = 14) -> A:
    if len(c) == 0:
        return np.array([])
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - lo, np.maximum(np.abs(h - prev), np.abs(lo - prev)))
    return _wilder(tr, n)


def macd(c: A, fast: int = 12, slow: int = 26, sig: int = 9) -> tuple[A, A, A]:
    line = ema(c, fast) - ema(c, slow)
    signal = np.full(len(c), np.nan)
    if len(c) >= slow:
        signal[slow - 1:] = ema(line[slow - 1:], sig)
    return line, signal, line - signal


def rolling(x: A, n: int, fn: str) -> A:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        w = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n - 1:] = getattr(w, fn)(axis=1)
    return out


def bollinger(c: A, n: int = 20, k: float = 2) -> tuple[A, A, A]:
    mid, sd = rolling(c, n, "mean"), rolling(c, n, "std")
    return mid - k * sd, mid, mid + k * sd


def stochastic(h: A, lo: A, c: A, n: int = 14, d: int = 3) -> tuple[A, A]:
    hh, ll = rolling(h, n, "max"), rolling(lo, n, "min")
    with np.errstate(divide="ignore", invalid="ignore"):
        k = np.where(hh > ll, 100 * (c - ll) / (hh - ll), np.where(np.isnan(hh), np.nan, 50.0))
    return k, rolling(k, d, "mean")


def pivots(h: A, lo: A, n: int = 3) -> list[tuple[int, str, float]]:
    """Pivôs n+n. Cada um só é conhecido n velas depois; quem usa deve respeitar isso."""
    out = []
    for i in range(n, len(h) - n):
        if h[i] == h[i - n:i + n + 1].max() and h[i] > h[i - 1]:
            out.append((i, "topo", float(h[i])))
        if lo[i] == lo[i - n:i + n + 1].min() and lo[i] < lo[i - 1]:
            out.append((i, "fundo", float(lo[i])))
    return out
