"""Casos imutáveis, ponto no tempo. Resultados entram depois, como eventos novos."""

from __future__ import annotations

import json
from typing import Any

import numpy as np

from .. import __version__
from ..alerts import raise_alert, resolve_alert
from ..db import Database
from ..market import store
from ..settings import Settings
from ..util import INTERVAL_MS, AppError, canonical, digest, now_ms
from . import model as mdl
from .features import FEATURE_VERSION, NAMES, matrix

SCHEMA_VERSION = 1
INTERVAL = "4h"


def _context(db: Database, cutoff: int, now: int) -> list[dict[str, Any]]:
    """Só o que já estava publicado no corte e registrado no sistema até agora."""
    return db.all("SELECT id,title,url,source,published_at,recorded_at,kind,verification FROM context_events "
                  "WHERE published_at<=? AND recorded_at<=? AND published_at>=? ORDER BY published_at DESC LIMIT 20",
                  (cutoff, now, cutoff - 7 * 86_400_000))


def create_case(db: Database, settings: Settings, iid: str, commit: str, now: int | None = None) -> str | None:
    """Um caso por vela de 4h fechada. Devolve None quando ela já tem caso ou não há histórico."""
    now = now or now_ms()
    horizon = int(settings.param("horizon_bars"))
    b = store.bars(db, iid, INTERVAL, 300, until=now)
    if len(b["close"]) < 80:
        return None
    x = matrix(b)[-1]
    q = store.quality(db, iid, INTERVAL, settings.param("stale_factor"), now)
    cutoff = int(b["close_time"][-1])
    m = mdl.active(db, INTERVAL, horizon)
    reasons = []
    drift: dict[str, float] | None = None
    if q["status"] != "atual":
        reasons.append("dados atrasados")
    if np.isnan(x).any():
        reasons.append("features incompletas")
    if m and not reasons:
        recent = matrix(b)
        recent = recent[~np.isnan(recent).any(axis=1)][-180:]
        drift = mdl.psi(m["params"], recent)
        worst = max(drift.values())
        if worst > settings.param("drift_psi_max"):
            reasons.append(f"drift: PSI {worst:.2f}")
            raise_alert(db, f"drift:{iid}", "critical", f"Drift em {iid} (PSI {worst:.2f}). O modelo está se abstendo.")
        else:
            resolve_alert(db, f"drift:{iid}")
        p, version, method = float(mdl.predict(m["params"], x[None, :])[0]), m["version"], "modelo ativo"
    else:
        past = b["close"][horizon:] > b["close"][:-horizon]
        p, version, method = float((past.sum() + 1) / (len(past) + 2)), mdl.BASELINE, "frequência histórica de alta (Laplace)"
    conf = settings.param("min_confidence")
    if abs(p - 0.5) < conf:
        reasons.append("baixa confiança")
    body = {
        "features": {k: (None if np.isnan(v) else float(v)) for k, v in zip(NAMES, x, strict=True)},
        "feature_version": FEATURE_VERSION, "quality": q, "reference_close": float(b["close"][-1]),
        "sources": [{"source": q["source"], "ingested_at": q["ingested_at"], "last_bar_open": int(b["open_time"][-1])}],
        "context": _context(db, cutoff, now), "objective": "direção do retorno no horizonte",
        "label": f"1 se fechamento em t+{horizon} velas de {INTERVAL} > fechamento em t", "method": method,
        "prediction": {"p_up": round(p, 5), "abstained": bool(reasons), "abstain_reasons": reasons},
        "uncertainty": "probabilidade sem garantia de calibração; ver métricas do modelo",
        "drift_psi": drift, "last_bar_open": int(b["open_time"][-1]), "matures_at": cutoff + horizon * INTERVAL_MS[INTERVAL],
        "invalidation": "vela do horizonte ausente ou revisão da vela de referência",
    }
    cid = "case_" + digest([iid, INTERVAL, cutoff, horizon, version])[:20]
    n = db.run("INSERT OR IGNORE INTO cases VALUES (?,'forecast',?,?,?,?,?,?,?,?,?,?)",
               (cid, SCHEMA_VERSION, now, cutoff, iid, INTERVAL, horizon, version, f"{__version__}+{commit}",
                canonical(body), digest(body)))
    return cid if n else None


def mature(db: Database, now: int | None = None) -> int:
    now, done = now or now_ms(), 0
    rows = db.all("SELECT * FROM cases c WHERE NOT EXISTS (SELECT 1 FROM case_events e WHERE e.case_id=c.case_id "
                  "AND e.kind IN ('matured','invalid')) ORDER BY cutoff LIMIT 2000")
    for r in rows:
        body, step = json.loads(r["body_json"]), INTERVAL_MS[r["interval"]]
        due = body["matures_at"]
        if due >= now:
            continue
        target = body["last_bar_open"] + r["horizon_bars"] * step
        c = db.one("SELECT * FROM candles WHERE instrument_id=? AND interval=? AND open_time=? AND closed=1",
                   (r["instrument_id"], r["interval"], target))
        if c:
            ret = c["close"] / body["reference_close"] - 1
            out: dict[str, Any] = {"kind_of_result": "resultado de mercado", "realised_return": ret, "label": int(ret > 0),
                                   "close": c["close"], "period": [r["cutoff"], c["close_time"]], "source": c["source"],
                                   "method": "fechamento/fechamento, sem custos"}
            kind = "matured"
        elif now > due + 6 * step:
            kind, out = "invalid", {"reason": "vela do horizonte não foi coletada"}
        else:
            continue
        done += db.run("INSERT OR IGNORE INTO case_events(case_id,at,kind,body_json,actor) VALUES (?,?,?,?,'sistema')",
                       (r["case_id"], now, kind, canonical(out)))
    return done


def report_execution(db: Database, case_id: str, text: str, actor: str) -> None:
    """Relato da pessoa sobre o que fez por conta própria. Fica separado de previsão, mercado e simulação."""
    if not db.scalar("SELECT 1 FROM cases WHERE case_id=?", (case_id,)):
        raise AppError("Caso não encontrado.", 404)
    db.run("INSERT INTO case_events(case_id,at,kind,body_json,actor) VALUES (?,?,'user_reported',?,?)",
           (case_id, now_ms(), canonical({"kind_of_result": "execução real informada pelo usuário", "text": text}), actor))


def evaluation(db: Database) -> dict[str, Any]:
    rows = db.all("SELECT c.model_version v, c.body_json b, e.body_json o FROM cases c JOIN case_events e "
                  "ON e.case_id=c.case_id AND e.kind='matured' ORDER BY c.cutoff DESC LIMIT 5000")
    groups: dict[str, list[tuple[float, float, bool]]] = {}
    for r in rows:
        pred = json.loads(r["b"])["prediction"]
        groups.setdefault(r["v"], []).append((pred["p_up"], json.loads(r["o"])["label"], pred["abstained"]))
    by = {}
    for v, g in groups.items():
        kept = [(p, y) for p, y, ab in g if not ab]
        by[v] = {"matured": len(g), "abstained": len(g) - len(kept)}
        if len(kept) >= 30:
            by[v].update(mdl.score(np.array([y for _, y in kept], float), np.array([p for p, _ in kept])))
    total = db.scalar("SELECT COUNT(*) FROM cases")
    settled = db.scalar("SELECT COUNT(*) FROM case_events WHERE kind IN ('matured','invalid')")
    return {"cases": total, "pending": total - settled, "matured": len(rows), "by_model": by}
