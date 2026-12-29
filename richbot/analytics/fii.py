"""FIIs: avaliação individual, só para longo prazo, a partir de dados informados com fonte e data."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class FiiData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=120)
    segment: str = Field(max_length=60)
    price: float = Field(gt=0)
    nav_per_share: float = Field(gt=0)
    pvp_min: float | None = Field(None, gt=0)
    pvp_median: float | None = Field(None, gt=0)
    pvp_max: float | None = Field(None, gt=0)
    distributions_12m: float | None = Field(None, ge=0)
    months_paid_12m: int | None = Field(None, ge=0, le=12)
    vacancy_pct: float | None = Field(None, ge=0, le=100)
    delinquency_pct: float | None = Field(None, ge=0, le=100)
    top_tenant_pct: float | None = Field(None, ge=0, le=100)
    daily_volume_brl: float | None = Field(None, ge=0)
    thesis_broken: str | None = Field(None, max_length=500)


def evaluate(ticker: str, d: FiiData, age_days: float) -> dict[str, Any]:
    pvp = d.price / d.nav_per_share
    dy = d.distributions_12m / d.price * 100 if d.distributions_12m is not None else None
    missing = [k for k, v in d.model_dump().items() if v is None and k != "thesis_broken"]
    essential: list[str] = [k for k in ("pvp_median", "distributions_12m", "months_paid_12m", "daily_volume_brl") if k in missing]
    paper = "papel" in d.segment.lower() or "cri" in d.segment.lower().split()
    if d.vacancy_pct is None and not paper:
        essential.append("vacancy_pct")
    risks = []
    if (d.vacancy_pct or 0) > 15:
        risks.append("vacância acima de 15%")
    if (d.delinquency_pct or 0) > 5:
        risks.append("inadimplência acima de 5%")
    if (d.top_tenant_pct or 0) > 40:
        risks.append("mais de 40% da receita em um inquilino ou ativo")
    if d.months_paid_12m is not None and d.months_paid_12m < 12:
        risks.append(f"pagou {d.months_paid_12m} de 12 meses")
    if d.daily_volume_brl is not None and d.daily_volume_brl < 500_000:
        risks.append("liquidez abaixo de R$ 500 mil por dia")
    ceiling = d.pvp_median * d.nav_per_share if d.pvp_median else None
    if d.thesis_broken:
        label = "VENDER"
    elif essential or age_days > 45:
        label = "SEM CLASSIFICAÇÃO"
    elif len(risks) >= 2:
        label = "EVITAR"
    elif risks:
        label = "MANTER"
    elif d.pvp_median and pvp <= d.pvp_median * 0.95:
        label = "COMPRAR LONGO PRAZO"
    elif d.pvp_median and pvp <= d.pvp_median:
        label = "ACUMULAR"
    else:
        label = "AGUARDAR MELHOR PREÇO"
    return {
        "ticker": ticker, "classification": label, "horizon": "mínimo de 12 meses; pensado para 3 a 5 anos",
        "pvp": round(pvp, 3), "pvp_history": [d.pvp_min, d.pvp_median, d.pvp_max],
        "dy_12m_pct": round(dy, 2) if dy is not None else None,
        "buy_ceiling": round(ceiling, 2) if ceiling else None,
        "buy_below": round(ceiling * 0.95, 2) if ceiling else None,
        "dy_at_ceiling_pct": round(d.distributions_12m / ceiling * 100, 2) if ceiling and d.distributions_12m else None,
        "risks": risks, "missing": missing, "stale": age_days > 45,
        "rule": "COMPRAR: P/VP ≥5% abaixo da mediana e sem alerta; ACUMULAR: até a mediana; 1 alerta: MANTER; 2+: EVITAR",
        "disclaimer": "Educacional, só longo prazo. Rendimentos passados não garantem os futuros.",
    }
