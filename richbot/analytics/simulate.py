"""Backtest walk-forward e cenários por bootstrap. Tudo hipotético e desconectado de corretoras."""

from __future__ import annotations

import math
from itertools import product
from typing import Any

import numpy as np
from numpy.typing import NDArray

from ..market.store import Bars
from ..util import INTERVAL_MS, AppError
from . import indicators as ind

A = NDArray[np.float64]
GRIDS: dict[str, dict[str, tuple[int, ...]]] = {
    "ema_cross": {"fast": (9, 21), "slow": (50, 100)},
    "rsi_reversion": {"low": (25, 30, 35), "exit": (50, 60)},
}


def positions(strategy: str, b: Bars, p: dict[str, int], short: bool) -> A:
    """Posição decidida no fechamento de t. Será aplicada só a partir da abertura de t+1."""
    c = b["close"]
    if strategy == "ema_cross":
        f, s = ind.ema(c, p["fast"]), ind.ema(c, p["slow"])
        return np.where(np.isnan(s), 0.0, np.where(f > s, 1.0, -1.0 if short else 0.0))
    r, pos, out = ind.rsi(c), 0.0, np.zeros(len(c))
    for i, x in enumerate(r):
        if pos == 0 and x < p["low"]:
            pos = 1.0
        elif pos == 1 and x > p["exit"]:
            pos = 0.0
        out[i] = pos
    return out


def bar_returns(b: Bars, pos: A, cost: float, funding: A) -> tuple[A, A]:
    """Retorno da vela i (abertura i → abertura i+1), com a posição decidida em i-1."""
    o = b["open"]
    held = np.concatenate([[0.0], pos[:-1]])[:-1]
    gross = held * (o[1:] / o[:-1] - 1)
    turn = np.abs(np.diff(held, prepend=0.0))
    return gross - turn * cost - held * funding[:-1], held


def metrics(r: A, held: A, per_year: float) -> dict[str, Any]:
    eq = np.cumprod(1 + r)
    dd = float((eq / np.maximum.accumulate(np.maximum(eq, 1)) - 1).min()) if len(r) else 0.0
    trades, cur, side = [], 1.0, 0.0
    for x, h in zip(r, held, strict=True):
        if h != side:
            if side:
                trades.append(cur - 1)
            cur, side = 1.0, float(h)
        cur *= 1 + x
    if side:
        trades.append(cur - 1)
    t = np.array(trades)
    wins, losses = t[t > 0], t[t <= 0]
    sd = float(r.std())
    q = np.quantile(r, 0.05) if len(r) else 0.0
    return {
        "return_pct": round((float(eq[-1]) - 1) * 100, 2) if len(r) else 0.0, "max_drawdown_pct": round(dd * 100, 2),
        "sharpe_annualised": round(float(r.mean()) / sd * math.sqrt(per_year), 2) if sd > 0 else None,
        "trades": len(t), "win_rate_pct": round(len(wins) / len(t) * 100, 1) if len(t) else None,
        "payoff": round(float(wins.mean() / -losses.mean()), 2) if len(wins) and len(losses) and losses.mean() < 0 else None,
        "profit_factor": round(float(wins.sum() / -losses.sum()), 2) if len(wins) and len(losses) and losses.sum() < 0 else None,
        "expectancy_pct": round(float(t.mean()) * 100, 3) if len(t) else None,
        "exposure_pct": round(float((held != 0).mean()) * 100, 1) if len(r) else 0.0,
        "tail_mean_5pct": round(float(r[r <= q].mean()) * 100, 3) if len(r) else None,
    }


def backtest(b: Bars, strategy: str, interval: str, fee_bps: float, slip_bps: float, short: bool,
             funding: list[tuple[int, float]] | None, folds: int = 4) -> dict[str, Any]:
    n = len(b["close"])
    if n < 400:
        raise AppError(f"O backtest precisa de 400 velas fechadas; há {n}.")
    if np.any(np.diff(b["open_time"]) != INTERVAL_MS[interval]):
        gaps = int((np.diff(b["open_time"]) != INTERVAL_MS[interval]).sum())
    else:
        gaps = 0
    cost, per_year = (fee_bps + slip_bps) / 10_000, 365.25 * 86_400_000 / INTERVAL_MS[interval]
    fund = np.zeros(n)
    funding_note = "não se aplica (à vista)"
    if funding is not None:
        for at, rate in funding:
            i = int(np.searchsorted(b["open_time"], at, side="right")) - 1
            if 0 <= i < n:
                fund[i] += rate
        covered = [f for f in funding if f[0] >= b["open_time"][0]]
        share = (b["open_time"][-1] - min(f[0] for f in covered)) / (b["open_time"][-1] - b["open_time"][0]) if covered else 0
        funding_note = f"modelado em {min(1, share) * 100:.0f}% do período; ausente no restante"
    grid = [dict(zip(GRIDS[strategy], v, strict=True)) for v in product(*GRIDS[strategy].values())]
    runs = [bar_returns(b, positions(strategy, b, p, short), cost, fund) for p in grid]
    start = n // 3
    edges = np.linspace(start, n - 1, folds + 1).astype(int)
    oos_r: list[A] = []
    oos_h: list[A] = []
    chosen: list[dict[str, Any]] = []
    for a, z in zip(edges[:-1], edges[1:], strict=True):
        # Parâmetro escolhido só com o passado: retornos que terminam até a abertura de `a`.
        scores = [float(r[:a].mean() / (r[:a].std() + 1e-12)) for r, _ in runs]
        k = int(np.argmax(scores))
        chosen.append({"test_start": int(b["open_time"][a]), "test_end": int(b["open_time"][z]), "params": grid[k]})
        r, h = runs[k][0][a:z].copy(), runs[k][1][a:z]
        prev = oos_h[-1][-1] if oos_h else 0.0
        r[0] += abs(h[0] - (runs[k][1][a - 1])) * cost - abs(h[0] - prev) * cost  # custo da troca entre janelas
        oos_r.append(r)
        oos_h.append(h)
    r, h = np.concatenate(oos_r), np.concatenate(oos_h)
    o = b["open"]
    bh = o[start + 1:n] / o[start:n - 1] - 1
    bh[0] -= cost
    times = b["open_time"][start + 1:n]
    step = max(1, len(r) // 300)
    curve = [[int(t), round(float(x), 5), round(float(y), 5)] for t, x, y in
             zip(times[::step], np.cumprod(1 + r)[::step], np.cumprod(1 + bh)[::step], strict=True)]
    third = len(r) // 3
    return {
        "label": "SIMULAÇÃO HIPOTÉTICA", "strategy": strategy, "interval": interval, "bars": n, "gaps": gaps,
        "period": [int(b["open_time"][0]), int(b["close_time"][-1])],
        "out_of_sample": [int(b["open_time"][start]), int(b["open_time"][-1])], "folds": chosen,
        "metrics": metrics(r, h, per_year), "benchmark": {"name": "comprar e manter", **metrics(bh, np.ones(len(bh)), per_year)},
        "subperiods_return_pct": [round((float(np.prod(1 + r[i * third:(i + 1) * third])) - 1) * 100, 2) for i in range(3)],
        "assumptions": {"fee_bps_per_side": fee_bps, "slippage_bps_per_side": slip_bps, "short_allowed": short,
                        "funding": funding_note, "execution": "abertura da vela seguinte", "risk_free": 0,
                        "annualisation": round(per_year, 1), "configurations_tested": len(grid)},
        "limits": ["Desempenho passado não garante o futuro", "Liquidez e impacto de preço não são modelados",
                   "Um único ativo: há viés de seleção do próprio ativo"],
        "curve": curve,
    }


def scenario(b: Bars, horizon: int, paths: int, block: int, seed: int) -> dict[str, Any]:
    c = b["close"]
    if len(c) < 200:
        raise AppError("O cenário precisa de ao menos 200 velas fechadas.")
    lr = np.diff(np.log(c))
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, len(lr) - block + 1, size=(paths, math.ceil(horizon / block)))
    idx = (starts[:, :, None] + np.arange(block)).reshape(paths, -1)[:, :horizon]
    sims = c[-1] * np.exp(np.cumsum(lr[idx], axis=1))
    qs = np.quantile(sims, [0.05, 0.25, 0.5, 0.75, 0.95], axis=0)
    final = sims[:, -1] / c[-1] - 1
    var = float(np.quantile(final, 0.05))
    return {
        "label": "SIMULAÇÃO HIPOTÉTICA", "start_price": float(c[-1]), "cutoff": int(b["close_time"][-1]), "horizon": horizon,
        "paths": paths, "block": block, "seed": seed, "sample_bars": len(lr),
        "bands": [[i + 1, *(float(f"{x:.7g}") for x in qs[:, i])] for i in range(horizon)],
        "final_quantiles_pct": [round(float(x / c[-1] - 1) * 100, 2) for x in qs[:, -1]],
        "tail_loss_5pct": round(float(final[final <= var].mean()) * 100, 2),
        "method": "bootstrap de blocos dos retornos logarítmicos observados",
        "limits": ["Supõe que o futuro se pareça com a amostra", "Não inclui choques inéditos nem mudança de regime"],
    }
