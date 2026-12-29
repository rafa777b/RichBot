"""Configurações editáveis, com histórico de quem mudou, quando e por quê."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from .db import Database
from .util import canonical, now_ms

# (padrão, mínimo, máximo, descrição)
PARAMS: dict[str, tuple[float, float, float, str]] = {
    "ingest_minutes": (5, 1, 240, "Minutos entre coletas"),
    "horizon_bars": (6, 1, 60, "Horizonte da previsão, em velas de 4h"),
    "fee_bps": (10, 0, 100, "Taxa hipotética por lado, em pontos-base"),
    "slippage_bps": (5, 0, 200, "Slippage hipotético por lado, em pontos-base"),
    "stale_factor": (2, 1, 10, "Intervalos sem vela nova até marcar como atrasado"),
    "drift_psi_max": (0.25, 0.05, 2, "PSI a partir do qual o modelo se abstém"),
    "min_confidence": (0.05, 0, 0.4, "Distância mínima de 50% para não se abster"),
    "hypothetical_bankroll": (0, 0, 1e9, "Banca hipotética para dimensionamento (0 = não calcular)"),
    "risk_pct": (0.5, 0.05, 2, "Risco hipotético por ideia, em % da banca"),
    "max_spread_bps": (10, 0.1, 500, "Spread acima do qual a análise é vetada"),
    "funding_extreme_pct": (0.05, 0.01, 2, "Funding por período considerado extremo, em %"),
    "auto_sim_daily_limit": (20, 0, 500, "Simulações automáticas por dia antes de exigir aprovação"),
    "min_depth_quote": (100_000, 0, 1e9, "Valor mínimo no livro a até 1% do preço, por lado"),
    "paper_enabled": (0, 0, 1, "Paper trading contínuo (1 = ligado)"),
    "approval_minutes": (10, 2, 60, "Validade de uma aprovação, em minutos"),
    "retention_days_intraday": (730, 90, 3650, "Retenção de velas de 15m e 1h, em dias"),
}

# Risco padrão por ação. O piso impede rebaixar um controle por configuração.
RISK_DEFAULT: dict[str, int] = {
    "run_backtest": 2, "run_scenario": 2, "set_param": 3, "set_watchlist": 3, "import_series": 3, "train_model": 3,
    "resume": 4, "set_operating_level": 4, "set_risk_matrix": 4, "promote_model": 4, "rollback_model": 4,
    "upsert_user": 4, "reset_mfa": 4,
}
RISK_FLOOR = dict(RISK_DEFAULT)

DEFAULTS: dict[str, Any] = {
    "paused": False,
    "operating_level": 3,
    "risk_matrix": RISK_DEFAULT,
    "watchlist": ["binance_spot:BTCUSDT", "binance_spot:ETHUSDT", "binance_usdm:BTCUSDT"],
    "intervals": ["1h", "4h", "1d", "1w"],
    "params": {k: v[0] for k, v in PARAMS.items()},
}


class Settings:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, key: str) -> Any:
        raw = self.db.scalar("SELECT value_json FROM settings WHERE key=?", (key,))
        default = deepcopy(DEFAULTS[key])
        if raw is None:
            return default
        value = json.loads(raw)
        return {**default, **value} if isinstance(default, dict) else value

    def param(self, name: str) -> float:
        return float(self.get("params")[name])

    def set(self, key: str, value: Any, actor: str, reason: str) -> None:
        with self.db.tx():
            old, at = canonical(self.get(key)), now_ms()
            new = canonical(value)
            self.db.run(
                "INSERT INTO settings VALUES (?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,"
                "updated_by=excluded.updated_by, updated_at=excluded.updated_at, reason=excluded.reason",
                (key, new, actor, at, reason),
            )
            self.db.run(
                "INSERT INTO settings_history(key,old_json,new_json,actor,reason,at) VALUES (?,?,?,?,?,?)",
                (key, old, new, actor, reason, at),
            )
