"""Análise multi-timeframe auditável: indicadores, regimes, zonas, confluência, vetos e plano hipotético.

Toda saída é hipótese para revisão humana. Nada aqui gera ordem nem arquivo importável por corretora.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from typing import Any

import numpy as np

from ..db import Database
from ..market import store
from ..market.store import Bars
from ..settings import Settings
from ..util import AppError, fmt_both, now_ms
from . import indicators as ind
from . import patterns

MIN_BARS = 200
UNAVAILABLE = {
    "liquidações": "a Binance só as publica por WebSocket, que este sistema não usa",
}


def _r(x: float, n: int = 6) -> float:
    return float(f"{x:.{n}g}")


def structure(b: Bars, n: int = 3) -> dict[str, Any]:
    pv = ind.pivots(b["high"], b["low"], n)
    tops = [p for p in pv if p[1] == "topo"][-2:]
    bottoms = [p for p in pv if p[1] == "fundo"][-2:]
    if len(tops) < 2 or len(bottoms) < 2:
        return {"state": "indefinida", "signal": 0, "event": None, "rule": f"pivôs {n}+{n}"}
    hh, hl = tops[1][2] > tops[0][2], bottoms[1][2] > bottoms[0][2]
    state = "alta" if hh and hl else "baixa" if not hh and not hl else "lateral"
    c = b["close"][-1]
    event, signal = None, {"alta": 1, "baixa": -1, "lateral": 0}[state]
    if c > tops[1][2]:
        event = "BOS de alta" if state == "alta" else "CHoCH de alta"
        signal = 2 if state == "alta" else 1
    elif c < bottoms[1][2]:
        event = "BOS de baixa" if state == "baixa" else "CHoCH de baixa"
        signal = -2 if state == "baixa" else -1
    return {"state": state, "signal": signal, "event": event, "last_top": tops[1][2],
            "last_bottom": bottoms[1][2], "rule": f"pivôs {n}+{n}; rompimento por fechamento"}


def regimes(b: Bars, min_len: int = 10) -> list[dict[str, Any]]:
    """ALTA: EMA50>EMA200 com EMA50 subindo em 10 velas; BAIXA: o oposto; senão LATERAL."""
    c = b["close"]
    e50, e200, a = ind.ema(c, 50), ind.ema(c, 200), ind.atr(b["high"], b["low"], c)
    start = 199
    if len(c) <= start:
        return []
    label = []
    for i in range(start, len(c)):
        slope = e50[i] - e50[i - 10]
        label.append("ALTA" if e50[i] > e200[i] and slope > 0 else "BAIXA" if e50[i] < e200[i] and slope < 0
                     else "LATERAL")
    segs: list[list[Any]] = []
    for i, lb in enumerate(label, start):
        if segs and segs[-1][0] == lb:
            segs[-1][2] = i
        else:
            segs.append([lb, i, i])
    merged: list[list[Any]] = []
    for s in segs:
        if merged and (s[2] - s[1] + 1 < min_len or merged[-1][0] == s[0]):
            merged[-1][2] = s[2]
        else:
            merged.append(s)
    out = []
    for lb, i, j in merged:
        w = c[i:j + 1]
        dd = float((w / np.maximum.accumulate(w) - 1).min())
        out.append({"regime": lb, "start": int(b["open_time"][i]), "end": int(b["close_time"][j]),
                    "price_start": _r(c[i]), "price_end": _r(c[j]), "change_pct": round((c[j] / c[i] - 1) * 100, 2),
                    "bars": j - i + 1, "atr_mean": _r(float(np.nanmean(a[i:j + 1]))),
                    "max_drawdown_pct": round(dd * 100, 2)})
    return out


def zones(b: Bars, limit: int = 12) -> list[dict[str, Any]]:
    """Agrupa pivôs a até 1 ATR. A reação é medida nas 6 velas após cada toque."""
    h, lo, c = b["high"], b["low"], b["close"]
    a = float(ind.atr(h, lo, c)[-1])
    groups: list[list[tuple[int, str, float]]] = []
    for p in sorted(ind.pivots(h, lo), key=lambda q: q[2]):
        if groups and p[2] - np.mean([q[2] for q in groups[-1]]) <= a:
            groups[-1].append(p)
        else:
            groups.append([p])
    price, out = c[-1], []
    for g in groups:
        level = float(np.mean([q[2] for q in g]))
        reacts, rejected = [], 0
        for i, kind, lv in g:
            if i + 6 < len(c):
                move = (c[i + 6] / lv - 1) * (1 if kind == "fundo" else -1) * 100
                reacts.append(move)
                rejected += int(move > 0)
        last = max(q[0] for q in g)
        out.append({"level": _r(level), "type": "suporte" if level < price else "resistência", "touches": len(g),
                    "last_touch": int(b["open_time"][last]),
                    "mean_reaction_pct": round(float(np.mean(reacts)), 2) if reacts else None,
                    "rejection_rate": round(rejected / len(reacts), 2) if reacts else None,
                    "distance_pct": round((level / price - 1) * 100, 2), "distance_atr": round((level - price) / a, 2)})
    out.sort(key=lambda z: abs(z["distance_pct"]))
    return sorted(out[:limit], key=lambda z: -z["level"])


def plugs(b: Bars, tf: str, trend_lateral: bool) -> list[dict[str, Any]]:
    c, h, lo, v = b["close"], b["high"], b["low"], b["volume"]
    out: list[dict[str, Any]] = []

    def add(name: str, value: Any, state: str, signal: int, rule: str, weight: float = 1) -> None:
        out.append({"plug": name, "timeframe": tf, "value": value, "state": state, "signal": int(signal),
                    "weight": weight, "rule": rule})

    r = ind.rsi(c)[-1]
    add("RSI(14)", round(r, 1), "sobrecompra" if r > 70 else "sobrevenda" if r < 30 else "neutro",
        1 if 50 < r <= 70 else -1 if 30 <= r < 50 else 0,
        ">50 comprador, <50 vendedor; extremos não pontuam sozinhos")
    _, _, hist = ind.macd(c)
    exp = abs(hist[-1]) > abs(hist[-2])
    s = (1 if hist[-1] > 0 else -1) * (2 if exp else 1)
    add("MACD(12,26,9)", _r(hist[-1]), ("positivo" if hist[-1] > 0 else "negativo") + (", expandindo" if exp else ""),
        s, "sinal do histograma, dobrado se expande; peso 0,5 em mercado lateral", 0.5 if trend_lateral else 1)
    e = {n: ind.ema(c, n)[-1] for n in (9, 21, 50, 200)}
    up = sum(c[-1] > x for x in e.values())
    add("EMA 9/21/50/200", {str(k): _r(x) for k, x in e.items()}, f"preço acima de {up} de 4", up - 2,
        "número de médias abaixo do preço, menos 2")
    lb, mb, ub = (x[-1] for x in ind.bollinger(c))
    pb = (c[-1] - lb) / (ub - lb) if ub > lb else 0.5
    add("Bollinger(20,2)", {"%B": round(pb, 2), "largura %": round((ub - lb) / mb * 100, 2)},
        "acima da média" if pb > 0.5 else "abaixo da média", 1 if 0.5 < pb <= 1 else -1 if 0 <= pb < 0.5 else 0,
        "lado da média; fora das bandas não pontua")
    vol = v[-20:].sum()
    if vol > 0:
        vw = float((((h + lo + c) / 3)[-20:] * v[-20:]).sum() / vol)
        add("VWAP móvel (20 velas)", _r(vw), "acima" if c[-1] > vw else "abaixo", 1 if c[-1] > vw else -1,
            "preço contra VWAP de 20 velas")
    k, d = ind.stochastic(h, lo, c)
    add("Estocástico(14,3)", {"K": round(k[-1], 1), "D": round(d[-1], 1)}, "K acima de D" if k[-1] > d[-1] else
        "K abaixo de D", (1 if k[-1] > d[-1] and k[-1] < 80 else -1 if k[-1] < d[-1] and k[-1] > 20 else 0),
        "cruzamento K/D fora da zona extrema")
    tenkan = (h[-9:].max() + lo[-9:].min()) / 2
    kijun = (h[-26:].max() + lo[-26:].min()) / 2
    spanA = ((h[-35:-26].max() + lo[-35:-26].min()) / 2 + (h[-52:-26].max() + lo[-52:-26].min()) / 2) / 2
    spanB = (h[-78:-26].max() + lo[-78:-26].min()) / 2
    cloud = 1 if c[-1] > max(spanA, spanB) else -1 if c[-1] < min(spanA, spanB) else 0
    add("Ichimoku(9,26,52)", {"tenkan": _r(tenkan), "kijun": _r(kijun)},
        {1: "acima da nuvem", -1: "abaixo da nuvem", 0: "dentro da nuvem"}[cloud], cloud, "posição na nuvem")
    obv = np.cumsum(np.sign(np.diff(c, prepend=c[0])) * v)
    s = int(np.sign(obv[-1] - obv[-20:].mean()))
    add("OBV", _r(obv[-1] - obv[-20:].mean()), "acumulação" if s > 0 else "distribuição" if s < 0 else "neutro", s,
        "OBV contra a média de 20 velas")
    tb = b["taker_buy"][-20:]
    if not np.isnan(tb).any() and vol > 0:
        delta = float((2 * tb - v[-20:]).sum() / vol)
        add("CVD (20 velas)", round(delta, 4), "agressão compradora" if delta > 0 else "agressão vendedora",
            1 if delta > 0.02 else -1 if delta < -0.02 else 0, "delta/volume acima de 2% em módulo")
    a = ind.atr(h, lo, c)[-1]
    add("ATR(14)", {"valor": _r(a), "% do preço": round(a / c[-1] * 100, 2)}, "contexto", 0, "dimensiona o stop; não pontua", 0)
    ratio = v[-1] / v[-21:-1].mean() if v[-21:-1].mean() > 0 else 0
    direction = int(np.sign(c[-1] - b["open"][-1]))
    add("Volume", round(ratio, 2), "acima de 1,5× a média" if ratio >= 1.5 else "normal",
        direction if ratio >= 1.5 else 0, "direção da vela só com volume ≥1,5× a média de 20")
    return out


def pattern_rows(b: Bars, tf: str, near: list[dict[str, Any]]) -> list[dict[str, Any]]:
    c, h, lo = float(b["close"][-1]), float(b["high"][-1]), float(b["low"][-1])
    out: list[dict[str, Any]] = []

    def add(name: str, value: Any, state: str, signal: int, rule: str) -> None:
        out.append({"plug": name, "timeframe": tf, "value": value, "state": state, "signal": signal, "weight": 1, "rule": rule})

    name, s = patterns.candle_pattern(b, any(z["type"] == "suporte" for z in near), any(z["type"] == "resistência" for z in near))
    add("Padrão de vela", name, "junto a zona" if s else "sem peso", s, "engolfo ou pin bar; só pontua junto a zona a favor")
    vp = patterns.volume_profile(b)
    if vp:
        s = 1 if c > vp["vah"] else -1 if c < vp["val"] else 0
        add("Volume profile (500 velas)", {k.upper(): _r(v) for k, v in vp.items()},
            {1: "acima da área de valor", -1: "abaixo da área de valor", 0: "dentro da área de valor"}[s], s,
            "área com 70% do volume; aproximado por velas")
    for label, found in (("FVG", patterns.fair_value_gaps(b)), ("Order block", patterns.order_blocks(b))):
        s, hit = patterns.zone_signal(found, lo, c, h)
        add(label, f"{len(found)} abertas" if not hit else "; ".join(f"{_r(z['low'])} a {_r(z['high'])}" for z in hit[-3:]),
            "tocada e respeitada" if hit else "sem toque agora", s, "toque na zona com fechamento a favor")
    fib = patterns.fibonacci(b)
    if fib:
        add("Fibonacci", {"retração": fib["retraced"], **fib["levels"]}, "perna de alta" if fib["side"] > 0 else "perna de baixa",
            fib["signal"], "retração de 50% a 78,6% da última perna de 3 ATR ou mais")
    return out


def _round_down(x: float, step: str | None) -> float:
    if not step or Decimal(step) == 0:
        return x
    s = Decimal(step)
    return float((Decimal(str(x)) / s).to_integral_value(ROUND_DOWN) * s)


def plan(side: str, b: Bars, zs: list[dict[str, Any]], inst: dict[str, Any], params: dict[str, float]) -> dict[str, Any]:
    """Níveis hipotéticos. Sem alavancagem: dado de posição e liquidação não é coletado."""
    price = float(b["close"][-1])
    a = float(ind.atr(b["high"], b["low"], b["close"])[-1])
    sgn = 1 if side == "compra" else -1
    behind = [z["level"] for z in zs if (z["level"] - price) * sgn < 0]
    ahead = sorted((z["level"] for z in zs if (z["level"] - price) * sgn > 0), key=lambda x: abs(x - price))
    anchor = min(behind, key=lambda x: abs(x - price)) if behind else price - sgn * 1.5 * a
    stop = anchor - sgn * 0.5 * a
    if abs(price - stop) < 0.8 * a:
        stop = price - sgn * 0.8 * a
    cost = price * 2 * (params["fee_bps"] + params["slippage_bps"]) / 10_000
    risk = abs(price - stop)
    tps = []
    for t in ahead[:3]:
        gross = abs(t - price)
        tps.append({"price": _round_down(t, inst["tick_size"]), "rr_gross": round(gross / risk, 2),
                    "rr_net": round((gross - cost) / (risk + cost), 2)})
    out: dict[str, Any] = {
        "label": "PLANO HIPOTÉTICO, NÃO ENVIADO", "side": side, "reference_price": price,
        "stop": _round_down(stop, inst["tick_size"]), "targets": tps, "cost_assumption": _r(cost),
        "invalidation": f"fechamento de 4h {'abaixo' if sgn > 0 else 'acima'} de {_round_down(stop, inst['tick_size'])}",
        "rounding": "tickSize/stepSize da fonte" if inst["tick_size"] else "conferir tickSize/stepSize na tela",
    }
    bank = params["hypothetical_bankroll"]
    if bank > 0:
        qty = min(bank * params["risk_pct"] / 100 / (risk + cost), bank / price)  # nunca acima de 1x
        qty = _round_down(qty, inst["step_size"])
        out["sizing"] = {"hypothetical_bankroll": bank, "risk_pct": params["risk_pct"], "quantity": qty,
                         "notional": round(qty * price, 2), "modelled_loss": round(qty * (risk + cost), 2),
                         "note": "a perda real pode superar a modelada (gap, liquidez)"}
        if inst["min_notional"] and qty * price < float(inst["min_notional"]):
            out["sizing"]["warning"] = "abaixo do valor mínimo do símbolo"
    return out


def analyse(db: Database, settings: Settings, iid: str, now: int | None = None) -> dict[str, Any]:
    now = now or now_ms()
    inst = db.one("SELECT * FROM instruments WHERE id=?", (iid,))
    if not inst:
        raise AppError("Instrumento sem dados coletados ainda.", 404)
    params = {**settings.get("params")}
    crypto = inst["provider"].startswith("binance")
    tfs = ["1w", "1d", "4h", "1h"]
    data = {tf: store.bars(db, iid, tf, until=now) for tf in tfs}
    qual = {tf: store.quality(db, iid, tf, params["stale_factor"], now) for tf in tfs}
    missing = [f"velas de {tf}" for tf in tfs if qual[tf]["bars"] < 60]
    # Sem 4h (ex.: CSV diário), o timeframe de decisão passa a ser o diário.
    main = "4h" if qual["4h"]["bars"] >= MIN_BARS or qual["1d"]["bars"] < MIN_BARS else "1d"
    base: dict[str, Any] = {
        "instrument": inst, "generated_at": now, "generated_at_text": fmt_both(now), "decision_timeframe": main,
        "quality": qual, "disclaimer": "Análise hipotética para revisão humana. Não é recomendação nem previsão garantida.",
    }
    if qual[main]["bars"] < MIN_BARS:
        return {**base, "decision": "NÃO OPERAR", "confidence": "baixa", "score_pct": None,
                "vetoes": [f"histórico insuficiente: {qual[main]['bars']} de {MIN_BARS} velas de {main}"],
                "missing": missing, "timeframes": [], "plugs": [], "conflicts": [], "zones": [], "regimes": {}, "plan": None}
    b = data[main]
    st = {tf: structure(data[tf]) for tf in tfs if len(data[tf]["close"]) >= 30}
    tf_rows = [{"timeframe": tf, "structure": st[tf]["state"], "event": st[tf]["event"],
                "last_close": float(data[tf]["close"][-1]), "closed_at": int(data[tf]["close_time"][-1])} for tf in st]
    rows: list[dict[str, Any]] = []
    for tf, w in (("1w", 2), ("1d", 2), ("4h", 1)):
        if tf in st:
            rows.append({"plug": f"Estrutura {tf}", "timeframe": tf, "value": st[tf]["event"] or st[tf]["state"],
                         "state": st[tf]["state"], "signal": st[tf]["signal"], "weight": w, "rule": st[tf]["rule"]})
    zs = zones(b)
    near = [z for z in zs if abs(z["distance_atr"]) <= 1]
    zsig = 1 if any(z["type"] == "suporte" for z in near) else 0
    zsig -= 1 if any(z["type"] == "resistência" for z in near) else 0
    rows.append({"plug": "Zona histórica", "timeframe": main, "value": [z["level"] for z in near],
                 "state": "perto de zona" if near else "sem zona a 1 ATR", "signal": zsig, "weight": 1,
                 "rule": "suporte a até 1 ATR +1; resistência −1"})
    rows += pattern_rows(b, main, near)
    rows += plugs(b, main, st[main]["state"] == "lateral")

    vetoes: list[str] = []
    market: dict[str, Any] = {}
    if crypto:
        obs = {k: store.latest(db, f"{iid}:{k}") for k in
               ("bid", "ask", "depth_bid", "depth_ask", "depth_reach", "mark", "index",
                "funding_last", "funding_next_time", "oi", "oi_value", "long_short")}
        fresh = {k: o for k, o in obs.items() if o and now - o["event_time"] < 6 * 3_600_000}
        market = {k: ({"value": o["value"], "at": o["event_time"]} if o else None) for k, o in obs.items()}
        if "bid" in fresh and "ask" in fresh and now - fresh["bid"]["event_time"] < 1_800_000:
            bid, ask = fresh["bid"]["value"], fresh["ask"]["value"]
            spread = (ask - bid) / ((ask + bid) / 2) * 10_000
            market["spread_bps"] = round(spread, 3)
            if spread > params["max_spread_bps"]:
                vetoes.append(f"spread de {spread:.1f} bps acima do limite")
        else:
            missing.append("spread recente")
        if all(k in fresh for k in ("depth_bid", "depth_ask", "depth_reach")):
            thin = min(fresh["depth_bid"]["value"], fresh["depth_ask"]["value"])
            if thin < params["min_depth_quote"]:
                if fresh["depth_reach"]["value"] >= 1:
                    vetoes.append(f"livro raso: {thin:,.0f} {inst['currency']} a até 1% do preço".replace(",", "."))
                else:
                    reach = f"{fresh['depth_reach']['value']:.2f}".replace(".", ",")
                    missing.append(f"profundidade até 1% (o livro recebido alcança {reach}%)")
        else:
            missing.append("profundidade recente do livro")
        if inst["provider"] == "binance_usdm":
            if "funding_last" in fresh:
                f = fresh["funding_last"]["value"] * 100
                extreme = abs(f) >= params["funding_extreme_pct"]
                rows.append({"plug": "Funding", "timeframe": "período", "value": round(f, 4),
                             "state": "extremo" if extreme else "normal", "signal": -int(np.sign(f)) if extreme else 0,
                             "weight": 1, "rule": "só pontua no extremo, contra o lado que paga"})
                market["funding_pct"] = round(f, 4)
            else:
                missing.append("funding")
            hist = db.all("SELECT event_time, value FROM observations WHERE series_id=? ORDER BY event_time DESC LIMIT 7",
                          (f"{iid}:oi",))
            if len(hist) == 7 and "oi" in fresh:
                chg = hist[0]["value"] / hist[-1]["value"] - 1
                pchg = b["close"][-1] / b["close"][-7] - 1
                rows.append({"plug": "Open interest", "timeframe": "24h", "value": round(chg * 100, 2),
                             "state": ("subindo" if chg > 0 else "caindo") + (", preço subindo" if pchg > 0 else ", preço caindo"),
                             "signal": int(np.sign(pchg)) if chg > 0.01 else 0, "weight": 1,
                             "rule": "OI +1% ou mais confirma a direção do preço"})
            else:
                missing.append("open interest de 24h")
            if "long_short" in fresh:
                ls = fresh["long_short"]["value"]
                rows.append({"plug": "Long/short (contas)", "timeframe": "4h", "value": round(ls, 2), "state": "contexto",
                             "signal": 0, "weight": 0, "rule": "contexto; não pontua"})
        if inst["status"] != "TRADING":
            vetoes.append(f"símbolo com status {inst['status']}")
    else:
        missing.append("bid/ask e spread (fonte CSV)")

    maxp = sum(2 * r["weight"] for r in rows)
    for r in rows:
        r["points"] = r["signal"] * r["weight"]
    score = sum(r["points"] for r in rows) / maxp * 100
    view = ("comprador forte" if score >= 60 else "comprador moderado" if score >= 25 else "vendedor forte"
            if score <= -60 else "vendedor moderado" if score <= -25 else "indefinido")
    if qual[main]["status"] != "atual":
        vetoes.append(f"velas de {main} atrasadas")
    if qual[main]["gaps"]:
        missing.append(f"{qual[main]['gaps']} velas ausentes em {main}")
    side = "compra" if score >= 25 else "venda" if score <= -25 else None
    if side == "venda" and inst["market_type"] != "PERPETUAL":
        vetoes.append("viés vendedor em mercado à vista: não há venda a descoberto")
        side = None
    the_plan = None
    if side:
        sgn = 1 if side == "compra" else -1
        if st.get("1d", {}).get("state") == ("baixa" if sgn > 0 else "alta") and not (
                st[main]["event"] or "").startswith("CHoCH"):
            vetoes.append("contra a tendência diária, sem CHoCH confirmado")
        if market.get("funding_pct") and market["funding_pct"] * sgn >= params["funding_extreme_pct"]:
            vetoes.append("funding extremo contra a direção pretendida")
        the_plan = plan(side, b, zs, inst, params)
        if not the_plan["targets"]:
            vetoes.append("sem zona histórica à frente para definir alvo")
        elif the_plan["targets"][0]["rr_net"] < 2:
            rr = str(the_plan["targets"][0]["rr_net"]).replace(".", ",")
            vetoes.append(f"retorno/risco líquido até o primeiro alvo é {rr}, abaixo de 2")
    pos, neg = [r["plug"] for r in rows if r["points"] > 0], [r["plug"] for r in rows if r["points"] < 0]
    if vetoes:
        blocked = any("status" in v or "spread" in v or "atrasadas" in v or "livro raso" in v for v in vetoes)
        decision = "NÃO OPERAR" if blocked else "AGUARDAR"
    else:
        decision = {"compra": "COMPRA (hipotética)", "venda": "VENDA (hipotética)", None: "AGUARDAR"}[side]
    conf = "baixa" if vetoes or missing else "moderada"  # "alta" exigiria backtest validado para esta regra
    return {
        **base, "decision": decision, "view": view, "score_pct": round(score, 1), "confidence": conf, "vetoes": vetoes,
        "missing": missing, "market": market, "timeframes": tf_rows, "plugs": rows, "unavailable": UNAVAILABLE,
        "conflicts": {"buy": pos, "sell": neg} if pos and neg else None, "zones": zs,
        "window_high": float(b["high"].max()), "window_low": float(b["low"].min()),
        "regimes": {tf: regimes(data[tf])[-8:] for tf in ("1d", "4h")}, "plan": the_plan,
        "checklist": ["Símbolo e mercado conferem com a tela", "Última vela fechada confere com a análise",
                      "Spread atual dentro do limite", "tickSize, stepSize e valor mínimo conferidos",
                      "Taxas da sua conta conferidas"]
        + (["Modo de margem, alavancagem e preço de liquidação conferidos"] if inst["market_type"] == "PERPETUAL" else []),
    }


def report_text(a: dict[str, Any]) -> str:
    i = a["instrument"]
    q = a["quality"][a["decision_timeframe"]]
    lines = [f"{a['decision']}: {i['provider_symbol']} ({i['venue']}, {i['market_type']})",
             f"Confiança {a['confidence']}. Score {a['score_pct'] if a['score_pct'] is not None else 'não calculado'}%.",
             f"Última vela de {a['decision_timeframe']}: {fmt_both(q['last_close'])}, dado {q['status']}."]
    if a["vetoes"]:
        lines.append("Vetos: " + "; ".join(a["vetoes"]) + ".")
    if a["missing"]:
        lines.append("Dados faltantes: " + "; ".join(a["missing"]) + ".")
    p = a["plan"]
    if p and not a["vetoes"]:
        lines.append(f"{p['label']}: referência {p['reference_price']}, invalidação em {p['stop']}, alvos "
                     + ", ".join(f"{t['price']} (R:R líq. {t['rr_net']})" for t in p["targets"]) + ".")
    lines.append(a["disclaimer"])
    return "\n".join(lines)
