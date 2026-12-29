"""Regras objetivas para volume profile, FVG, order block, Fibonacci e padrões de vela.

Tudo é causal: um pivô 3+3 só é usado depois de confirmado, e nenhuma zona usa velas posteriores.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..market.store import Bars
from . import indicators as ind


def volume_profile(b: Bars, lookback: int = 500, bins: int = 60) -> dict[str, float] | None:
    """Aproximação por velas: o volume de cada uma é espalhado por igual entre mínima e máxima."""
    h, lo, v = b["high"][-lookback:], b["low"][-lookback:], b["volume"][-lookback:]
    if v.sum() <= 0 or h.max() <= lo.min():
        return None
    edges = np.linspace(lo.min(), h.max(), bins + 1)
    overlap = np.minimum(h[:, None], edges[1:]) - np.maximum(lo[:, None], edges[:-1])
    hist = (np.clip(overlap, 0, None) / np.maximum(h - lo, 1e-12)[:, None] * v[:, None]).sum(axis=0)
    i = j = int(np.argmax(hist))
    total = hist.sum()
    while hist[i:j + 1].sum() < 0.7 * total:
        down, up = hist[i - 1] if i > 0 else -1.0, hist[j + 1] if j < bins - 1 else -1.0
        if up >= down:
            j += 1
        else:
            i -= 1
    k = int(np.argmax(hist))
    return {"poc": float((edges[k] + edges[k + 1]) / 2), "val": float(edges[i]), "vah": float(edges[j + 1])}


def _displacement(b: Bars) -> Any:
    a = ind.atr(b["high"], b["low"], b["close"])
    prev = np.concatenate([[np.nan], a[:-1]])  # ATR conhecido antes da vela
    with np.errstate(invalid="ignore"):
        return np.abs(b["close"] - b["open"]) >= prev


def fair_value_gaps(b: Bars, lookback: int = 200) -> list[dict[str, Any]]:
    """Três velas sem sobreposição, com corpo central ≥1 ATR. Sai da lista quando totalmente preenchido."""
    h, lo, big = b["high"], b["low"], _displacement(b)
    n, out = len(h), []
    for i in range(max(2, n - lookback), n):
        if not big[i - 1]:
            continue
        if lo[i] > h[i - 2]:
            low, high, side = h[i - 2], lo[i], 1
            filled = bool((lo[i + 1:] <= low).any())
        elif h[i] < lo[i - 2]:
            low, high, side = h[i], lo[i - 2], -1
            filled = bool((h[i + 1:] >= high).any())
        else:
            continue
        if not filled:
            out.append({"side": side, "low": float(low), "high": float(high), "open_time": int(b["open_time"][i])})
    return out


def order_blocks(b: Bars, lookback: int = 200, n: int = 3) -> list[dict[str, Any]]:
    """Última vela oposta antes de um deslocamento que fecha além do último pivô confirmado. Morre se o fechamento a atravessa."""
    o, h, lo, c, big = b["open"], b["high"], b["low"], b["close"], _displacement(b)
    pv, out = ind.pivots(h, lo, n), []
    for i in range(max(n + 2, len(c) - lookback), len(c)):
        if not big[i]:
            continue
        side = 1 if c[i] > o[i] else -1
        known = [p for p in pv if p[0] + n < i and p[1] == ("topo" if side > 0 else "fundo")]
        if not known or (c[i] - known[-1][2]) * side <= 0 or (c[i - 1] - known[-1][2]) * side > 0:
            continue
        for j in range(i - 1, max(-1, i - 11), -1):
            if (c[j] - o[j]) * side < 0:
                dead = (c[i + 1:] < lo[j]).any() if side > 0 else (c[i + 1:] > h[j]).any()
                if not dead:
                    out.append({"side": side, "low": float(lo[j]), "high": float(h[j]), "open_time": int(b["open_time"][j])})
                break
    return out


def zone_signal(zones: list[dict[str, Any]], low: float, close: float, high: float) -> tuple[int, list[dict[str, Any]]]:
    """A última vela tocou a zona e fechou do lado que a respeita."""
    hit = [z for z in zones if low <= z["high"] and high >= z["low"] and (
        close >= z["low"] if z["side"] > 0 else close <= z["high"])]
    return int(np.sign(sum(z["side"] for z in hit))), hit


def fibonacci(b: Bars, n: int = 3) -> dict[str, Any] | None:
    """Retração da última perna entre pivôs opostos confirmados, com ao menos 3 ATR."""
    pv = ind.pivots(b["high"], b["low"], n)
    a = float(ind.atr(b["high"], b["low"], b["close"])[-1])
    end = pv[-1] if pv else None
    start = next((p for p in reversed(pv) if end and p[1] != end[1] and p[0] < end[0]), None)
    if not end or not start or abs(end[2] - start[2]) < 3 * a:
        return None
    leg = end[2] - start[2]
    depth = float((end[2] - b["close"][-1]) / leg)
    side = 1 if leg > 0 else -1
    levels = {str(k): float(f"{end[2] - k * leg:.6g}") for k in (0.382, 0.5, 0.618, 0.786)}
    return {"side": side, "retraced": round(depth, 3), "levels": levels,
            "extension_1.618": float(f"{start[2] + 1.618 * leg:.6g}"), "signal": side if 0.5 <= depth <= 0.786 else 0}


def candle_pattern(b: Bars, near_support: bool, near_resistance: bool) -> tuple[str, int]:
    """Engolfo ou pin bar na última vela fechada. Só pontua junto a zona a favor."""
    o, h, lo, c = (b[k][-2:] for k in ("open", "high", "low", "close"))
    a = float(ind.atr(b["high"], b["low"], b["close"])[-2])
    body, prev, rng = c[1] - o[1], c[0] - o[0], h[1] - lo[1]
    name, side = "nenhum", 0
    covers = max(o[1], c[1]) >= max(o[0], c[0]) and min(o[1], c[1]) <= min(o[0], c[0])
    if abs(body) >= 0.5 * a and body * prev < 0 and covers:
        name, side = "engolfo", int(np.sign(body))
    elif rng >= 0.8 * a and abs(body) <= rng / 3:
        lower, upper = min(o[1], c[1]) - lo[1], h[1] - max(o[1], c[1])
        if lower >= 0.6 * rng:
            name, side = "pin bar de alta", 1
        elif upper >= 0.6 * rng:
            name, side = "pin bar de baixa", -1
    if name == "engolfo":
        name += " de alta" if side > 0 else " de baixa"
    ok = (side > 0 and near_support) or (side < 0 and near_resistance)
    return name, side * 2 if ok else 0
