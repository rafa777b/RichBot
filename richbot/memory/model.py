"""Treino offline em lote: regressão logística interpretável contra a taxa-base, com walk-forward e purga."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
from numpy.typing import NDArray

from ..alerts import raise_alert
from ..db import Database
from ..market import store
from ..util import INTERVAL_MS, AppError, canonical, digest, now_ms
from .features import FEATURE_VERSION, NAMES, matrix

A = NDArray[np.float64]
SEED = 7
MIN_SAMPLES = 800
BASELINE = "baseline-taxa-base"


def dataset(db: Database, instruments: list[str], interval: str, horizon: int) -> tuple[A, A, A, A, dict[str, Any]]:
    """Reconstruído das velas guardadas. Devolve X, y, retorno e instante da decisão, ordenados no tempo."""
    step = INTERVAL_MS[interval]
    xs, rs, ts = [], [], []
    coverage: dict[str, Any] = {}
    for iid in instruments:
        b = store.bars(db, iid, interval, limit=20_000)
        x = matrix(b)
        n = len(x)
        if n <= horizon:
            continue
        r = b["close"][horizon:] / b["close"][:-horizon] - 1
        whole = b["open_time"][horizon:] - b["open_time"][:-horizon] == horizon * step  # rótulo sobre lacuna é inválido
        ok = whole & ~np.isnan(x[:-horizon]).any(axis=1)
        xs.append(x[:-horizon][ok])
        rs.append(r[ok])
        ts.append(b["close_time"][:-horizon][ok])
        coverage[iid] = {"samples": int(ok.sum()), "discarded": int((~ok).sum())}
    if not xs:
        raise AppError("Não há velas suficientes para montar o dataset.")
    xa, ra, ta = np.vstack(xs), np.concatenate(rs), np.concatenate(ts)
    order = np.argsort(ta, kind="stable")
    xa, ra, ta = xa[order], ra[order], ta[order]
    return xa, (ra > 0).astype(float), ra, ta, coverage


def fit(x: A, y: A) -> dict[str, Any]:
    from sklearn.linear_model import LogisticRegression  # importação tardia: só o treino precisa

    mean, scale = x.mean(axis=0), x.std(axis=0)
    scale[scale == 0] = 1
    m = LogisticRegression(C=0.1, max_iter=1000, random_state=SEED).fit((x - mean) / scale, y)
    edges = [np.unique(np.quantile(x[:, j], np.linspace(0.1, 0.9, 9))).tolist() for j in range(x.shape[1])]
    fracs = [_fractions(x[:, j], edges[j]) for j in range(x.shape[1])]
    return {"kind": "logistic_l2", "features": list(NAMES), "feature_version": FEATURE_VERSION, "mean": mean.tolist(),
            "scale": scale.tolist(), "coef": m.coef_[0].tolist(), "intercept": float(m.intercept_[0]),
            "base_rate": float(y.mean()), "drift_edges": edges, "drift_fractions": fracs}


def predict(params: dict[str, Any], x: A) -> A:
    z = (x - np.array(params["mean"])) / np.array(params["scale"])
    return np.asarray(1 / (1 + np.exp(-(z @ np.array(params["coef"]) + params["intercept"]))))


def _fractions(v: A, edges: list[float]) -> list[float]:
    counts = np.bincount(np.searchsorted(edges, v), minlength=len(edges) + 1)
    return [float(f) for f in counts / max(1, len(v))]


def psi(params: dict[str, Any], x: A) -> dict[str, float]:
    out = {}
    for j, name in enumerate(params["features"]):
        p = np.clip(params["drift_fractions"][j], 1e-3, None)
        q = np.clip(_fractions(x[:, j], params["drift_edges"][j]), 1e-3, None)
        out[name] = round(float(((q - p) * np.log(q / p)).sum()), 4)
    return out


def score(y: A, p: A) -> dict[str, Any]:
    pc = np.clip(p, 1e-6, 1 - 1e-6)
    bins = []
    for lo in np.arange(0, 1, 0.1):
        m = (p >= lo) & (p < lo + 0.1)
        if m.sum() >= 20:
            bins.append({"predicted": round(float(p[m].mean()), 3), "observed": round(float(y[m].mean()), 3),
                         "n": int(m.sum())})
    return {"n": len(y), "brier": round(float(((p - y) ** 2).mean()), 5),
            "log_loss": round(float(-(y * np.log(pc) + (1 - y) * np.log(1 - pc)).mean()), 5),
            "accuracy": round(float(((p > 0.5) == (y > 0.5)).mean()), 4), "calibration": bins}


def train(db: Database, instruments: list[str], interval: str, horizon: int, cost: float, trained_by: str) -> dict[str, Any]:
    x, y, r, t, coverage = dataset(db, instruments, interval, horizon)
    n = len(y)
    if n < MIN_SAMPLES:
        raise AppError(f"O treino precisa de {MIN_SAMPLES} exemplos com resultado conhecido; há {n}.")
    purge = horizon * INTERVAL_MS[interval]  # rótulos de treino precisam ter amadurecido antes do teste
    hold_start = t[int(n * 0.85)]
    dev = t + purge < hold_start
    hold = t >= hold_start
    cuts = np.quantile(t[dev], np.linspace(0.4, 1, 6))
    folds: list[dict[str, Any]] = []
    for a, z in zip(cuts[:-1], cuts[1:], strict=True):
        tr, te = dev & (t + purge < a), dev & (t >= a) & ((t < z) | (z == cuts[-1]))
        if tr.sum() < 200 or te.sum() < 30 or len(np.unique(y[tr])) < 2:
            continue
        m = fit(x[tr], y[tr])
        folds.append({"train_until": int(t[tr].max()), "test_start": int(a), "test_end": int(t[te].max()),
                      "model": score(y[te], predict(m, x[te])),
                      "baseline": score(y[te], np.full(te.sum(), y[tr].mean()))})
    if not folds or len(np.unique(y[dev])) < 2:
        raise AppError("Os dados não permitem uma validação temporal.")
    params = fit(x[dev], y[dev])
    p = predict(params, x[hold])
    model_h, base_h = score(y[hold], p), score(y[hold], np.full(hold.sum(), y[dev].mean()))
    vol = x[:, NAMES.index("atr_pct")]
    q1, q2 = np.quantile(vol[dev], [1 / 3, 2 / 3])
    regimes = {}
    for name, m in (("volatilidade baixa", vol[hold] <= q1), ("volatilidade média", (vol[hold] > q1) & (vol[hold] <= q2)),
                    ("volatilidade alta", vol[hold] > q2)):
        if m.sum() >= 30:
            regimes[name] = {"n": int(m.sum()), "brier": score(y[hold][m], p[m])["brier"],
                             "baseline_brier": score(y[hold][m], np.full(m.sum(), y[dev].mean()))["brier"]}
    # Janelas de resultado se sobrepõem; por isso média por sinal, e não curva de capital.
    sig = p > 0.55
    net = r[hold][sig] - 2 * cost
    wins = sum(f["model"]["brier"] < f["baseline"]["brier"] for f in folds)
    dhash = digest([x.round(12).tolist(), y.tolist(), t.tolist()])
    used = db.scalar("SELECT COUNT(*) FROM models WHERE interval=? AND horizon_bars=?", (interval, horizon))
    gate = bool(model_h["brier"] < base_h["brier"] and wins > len(folds) / 2)
    holdout = {"start": int(hold_start), "model": model_h, "baseline": base_h}
    metrics = {
        "dataset": {"kind": "reconstruído de velas guardadas", "coverage": coverage, "samples": n,
                    "period": [int(t[0]), int(t[-1])], "effective_samples_approx": n // horizon},
        "folds": folds, "folds_won": wins, "holdout": holdout,
        "holdout_uses_before": used, "regimes": regimes,
        "hypothetical_net": {"signals": int(sig.sum()), "cost_round_trip": 2 * cost,
                             "mean_return_pct": round(float(net.mean()) * 100, 4) if len(net) else None,
                             "worst_5pct_mean_pct": round(float(np.sort(net)[:max(1, len(net) // 20)].mean()) * 100, 3)
                             if len(net) else None},
        "gate_rule": "Brier menor que a taxa-base no holdout e na maioria das janelas", "seed": SEED,
        "purge_bars": horizon,
    }
    now = now_ms()
    version = f"logit-{interval}-h{horizon}-{digest([params, now])[:8]}"
    db.run("INSERT INTO models(version,created_at,interval,horizon_bars,dataset_hash,params_json,metrics_json,gate_passed,"
           "status,trained_by,params_hash) VALUES (?,?,?,?,?,?,?,?,'candidate',?,?)",
           (version, now, interval, horizon, dhash, canonical(params), canonical(metrics), int(gate), trained_by, digest(params)))
    return {"version": version, "gate_passed": gate, "holdout": holdout, "folds_won": f"{wins} de {len(folds)}"}


def active(db: Database, interval: str, horizon: int) -> dict[str, Any] | None:
    m = db.one("SELECT * FROM models WHERE status='active' AND interval=? AND horizon_bars=?", (interval, horizon))
    if m:
        m["params"] = json.loads(m.pop("params_json"))
        if digest(m["params"]) != m["params_hash"]:
            raise_alert(db, "model_integrity", "critical", f"O modelo {m['version']} foi alterado fora do treino e não será usado.")
            return None
    return m
