import io
import sqlite3
import zipfile

import numpy as np
import pytest

from richbot import paper
from richbot.analytics import analysis, patterns
from richbot.market import store
from richbot.market.providers import Cvm, releases
from richbot.market.schema import Candle, Observation
from richbot.market.transport import SchemaError
from richbot.util import INTERVAL_MS, now_ms

from .conftest import FakeTransport
from .test_market import FII

SPOT, PERP, H4 = "binance_spot:BTCUSDT", "binance_usdm:BTCUSDT", INTERVAL_MS["4h"]


def bars(rows, vol=10.0):
    a = np.array(rows, float)
    t = np.arange(len(a)) * float(H4)
    return {"open_time": t, "close_time": t + H4 - 1, "open": a[:, 0], "high": a[:, 1], "low": a[:, 2], "close": a[:, 3],
            "volume": np.full(len(a), vol), "taker_buy": np.full(len(a), vol / 2)}


FLAT = [(100, 101, 99, 100)] * 30


# --- padrões ---
def test_volume_profile_finds_heavy_price():
    b = bars([(100, 101, 99, 100)] * 50 + [(120, 121, 119, 120)] * 10)
    vp = patterns.volume_profile(b)
    assert 99 <= vp["poc"] <= 101 and vp["val"] <= vp["poc"] <= vp["vah"] < 119
    b["volume"][:] = 0
    assert patterns.volume_profile(b) is None


def test_fvg_detected_then_removed_when_filled():
    gap = [*FLAT, (100, 106, 100, 106), (106, 108, 105, 107)]
    z = patterns.fair_value_gaps(bars(gap))
    assert [(x["side"], x["low"], x["high"]) for x in z] == [(1, 101, 105)]
    assert patterns.fair_value_gaps(bars([*gap, (107, 107, 103, 104)]))  # parcial continua
    assert not patterns.fair_value_gaps(bars([*gap, (107, 107, 100.5, 101)]))
    assert not patterns.fair_value_gaps(bars([*FLAT, (100, 101.5, 100, 101.4), (101.4, 103, 101.2, 102)]))  # sem deslocamento


def test_order_block_needs_break_of_confirmed_pivot():
    rows = [*FLAT, (100, 103, 99.5, 101), *[(100, 101, 99, 100)] * 5, (100, 100.5, 98.5, 99), (99, 106, 99, 105.5)]
    z = patterns.order_blocks(bars(rows))
    assert [(x["side"], x["low"], x["high"]) for x in z] == [(1, 98.5, 100.5)]
    after = patterns.order_blocks(bars([*rows, (105, 105, 97, 98)]))
    assert [x["side"] for x in after] == [-1]  # o comprador morre; a queda cria um vendedor
    assert patterns.zone_signal(z, 100, 102, 104)[0] == 1 and patterns.zone_signal(z, 103, 104, 105)[0] == 0


def test_candle_pattern_only_scores_at_zone():
    b = bars([*FLAT, (100, 100.5, 98.5, 99), (98.8, 101.5, 98.7, 101)])
    assert patterns.candle_pattern(b, True, False) == ("engolfo de alta", 2)
    assert patterns.candle_pattern(b, False, True) == ("engolfo de alta", 0)
    assert patterns.candle_pattern(bars([*FLAT, (100, 100.3, 97, 100.2)]), True, False) == ("pin bar de alta", 2)
    assert patterns.candle_pattern(bars(FLAT), True, True)[1] == 0


def test_fibonacci_levels():
    up = [(100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(20)]
    dn = [(119 - i, 120 - i, 118 - i, 118.5 - i) for i in range(12)]
    f = patterns.fibonacci(bars([(100 + (10 - i), 101 + (10 - i), 99 + (10 - i), 100 + (10 - i)) for i in range(10)] + FLAT[:1] + up + dn))
    assert f["side"] == 1 and f["signal"] == 1 and 0.5 <= f["retraced"] <= 0.786
    assert patterns.fibonacci(bars(FLAT)) is None


def test_new_plugs_and_depth_veto(loaded):
    loaded.ctx.settings.set("params", {"min_depth_quote": 1_000_000}, "t", "t")
    a = analysis.analyse(loaded.db, loaded.ctx.settings, PERP)
    names = {p["plug"] for p in a["plugs"]}
    assert {"Padrão de vela", "Volume profile (500 velas)", "FVG", "Order block"} <= names and set(a["unavailable"]) == {"liquidações"}
    assert any("livro raso" in v for v in a["vetoes"])  # 50 por nível × ~100 níveis × 100 = 500 mil
    loaded.db.run("UPDATE observations SET value=0.4 WHERE series_id LIKE '%depth_reach'")
    a = analysis.analyse(loaded.db, loaded.ctx.settings, PERP)
    assert not any("livro raso" in v for v in a["vetoes"]) and any("alcança 0,40%" in m for m in a["missing"])


# --- paper trading ---
@pytest.fixture
def desk(env):
    env.app.rt.ingestor.run()
    env.db.run("DELETE FROM candles WHERE instrument_id=? AND interval='4h'", (PERP,))
    env.db.run("DELETE FROM observations WHERE series_id=?", (PERP + ":funding",))
    env.ctx.settings.set("params", {"fee_bps": 0, "slippage_bps": 0}, "t", "t")
    env.t0 = now_ms() // H4 * H4 - 80 * H4

    def feed(rows, start=0):
        cs = [Candle(env.t0 + (start + i) * H4, env.t0 + (start + i + 1) * H4 - 1, *map(float, r), 1.0) for i, r in enumerate(rows)]
        store.save_candles(env.db, PERP, "4h", cs, "sintético", now_ms())
    env.feed = feed

    def signal(side="compra", stop=90, targets=(120, 130)):
        env.feed([(100, 101, 99, 100)])
        paper.open_signal(env.db, PERP, {"score_pct": 50, "quality": {"4h": {"last_close": env.t0 + H4 - 1}}, "plan": {
            "side": side, "stop": stop, "targets": [{"price": t} for t in targets]}})
    env.signal = signal
    env.trade = lambda: env.db.one("SELECT * FROM paper_trades")
    return env


def test_paper_partial_then_breakeven(desk):
    desk.signal()
    desk.feed([(100, 121, 99, 118), (118, 119, 99, 101)], 1)
    paper.step(desk.db, desk.ctx.settings)
    t = desk.trade()
    assert t["entry"] == 100 and t["status"] == "closed" and t["result_r"] == pytest.approx(1.0)  # 0,5 × 2R + 0,5 × 0
    kinds = [e["kind"] for e in desk.db.all("SELECT kind FROM paper_events ORDER BY id")]
    assert kinds == ["entrada", "alvo 1", "stop"]
    paper.step(desk.db, desk.ctx.settings)
    assert desk.trade() == t
    with pytest.raises(sqlite3.Error):
        desk.db.run("DELETE FROM paper_events")


def test_paper_ambiguous_bar_counts_stop_and_gap_is_worse(desk):
    desk.signal()
    desk.feed([(100, 125, 89, 120)], 1)
    paper.step(desk.db, desk.ctx.settings)
    assert desk.trade()["result_r"] == pytest.approx(-1)


def test_paper_gap_through_stop(desk):
    desk.signal()
    desk.feed([(100, 105, 95, 101), (80, 85, 79, 84)], 1)
    paper.step(desk.db, desk.ctx.settings)
    assert desk.trade()["result_r"] == pytest.approx(-2)


def test_paper_short_costs_and_funding_on_the_boundary(desk):
    desk.ctx.settings.set("params", {"fee_bps": 10, "slippage_bps": 0}, "t", "t")
    desk.signal("venda", 110, (80,))
    # um na entrada (não conta: a posição ainda não existia) e um exatamente na abertura seguinte
    store.save_observations(desk.db, [Observation(PERP + ":funding", desk.t0 + k * H4, 0.001, "f", "t") for k in (1, 2)], now_ms())
    desk.feed([(100, 105, 95, 100), (100, 101, 79, 85)], 1)
    paper.step(desk.db, desk.ctx.settings)
    assert desk.trade()["result_r"] == pytest.approx(2 - 0.01 - 0.008 + 0.01)  # custo de entrada, de saída, funding recebido


def test_paper_cancels_when_open_is_outside_plan_or_bar_missing(desk):
    desk.signal()
    desk.feed([(89, 91, 88, 90)], 1)
    paper.step(desk.db, desk.ctx.settings)
    assert desk.trade()["status"] == "cancelled" and desk.trade()["result_r"] == 0


def test_paper_missing_bar_cancels(desk):
    desk.signal()
    desk.feed([(100, 101, 99, 100)], 3)
    paper.step(desk.db, desk.ctx.settings)
    assert desk.trade()["status"] == "cancelled"


def test_paper_time_limit(desk):
    desk.signal()
    desk.feed([(100, 101, 99, 105)] * 70, 1)
    paper.step(desk.db, desk.ctx.settings)
    n = desk.db.one("SELECT MAX(bar_open) b FROM paper_events")["b"]
    assert desk.trade()["result_r"] == pytest.approx(0.5) and (n - desk.trade()["entry_time"]) // H4 == 59


def test_paper_is_off_by_default_opens_only_clean_plans_and_respects_pause(loaded, monkeypatch):
    s = loaded.ctx.settings
    real = analysis.analyse

    def clean(db, st, iid, now=None):
        a = real(db, st, iid, now)
        c = a["quality"]["4h"]
        return {**a, "decision": "COMPRA (hipotética)", "decision_timeframe": "4h", "quality": {"4h": c},
                "plan": {"side": "compra", "stop": 1.0, "targets": [{"price": 1e9}]}}
    paper.step(loaded.db, s)
    assert not loaded.db.scalar("SELECT COUNT(*) FROM paper_trades")
    s.set("params", {"paper_enabled": 1}, "t", "t")
    paper.step(loaded.db, s)  # análise real, com veto
    assert not loaded.db.scalar("SELECT COUNT(*) FROM paper_trades")
    monkeypatch.setattr(paper, "analyse", clean)
    s.set("paused", True, "t", "t")
    loaded.app.rt.tick()
    assert not loaded.db.scalar("SELECT COUNT(*) FROM paper_trades")
    s.set("paused", False, "t", "t")
    loaded.app.rt.tick()
    loaded.app.rt.tick()
    assert loaded.db.scalar("SELECT COUNT(*) FROM paper_trades") == 3  # um por instrumento, sem repetir
    v = loaded.client("dona").get("/api/paper")[1]
    assert v["enabled"] and v["label"] == "SIMULAÇÃO HIPOTÉTICA" and v["trades"][0]["status"] == "pending"


# --- fontes oficiais ---
def cvm_zip(col="CNPJ_Fundo_Classe", nav="Valor_Patrimonial_Cotas", isin="BRABCDCTF001"):
    g = f"{col};Data_Referencia;Versao;Nome;Codigo_ISIN\n1;2026-10-01;1;Fundo Ação;{isin}\n2;2026-10-01;1;Outro;BRZZZZCTF009\n"
    x = f"{col};Data_Referencia;Versao;{nav}\n1;2026-10-01;1;99.0\n1;2026-10-01;2;101.5\n1;2026-11-01;1;102.25\n2;2026-10-01;1;5\n"
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("inf_mensal_fii_geral_2026.csv", g.encode("latin-1"))
        z.writestr("inf_mensal_fii_complemento_2026.csv", x.encode("latin-1"))
        z.writestr("inf_mensal_fii_ativo_passivo_2026.csv", b"a;b\n")
    return f.getvalue()


CVM = "/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_2026.zip"


def test_cvm_uses_latest_version_and_both_layouts():
    t = FakeTransport()
    for col in ("CNPJ_Fundo_Classe", "CNPJ_Fundo"):
        t.files = {CVM: cvm_zip(col)}
        assert [o.value for o in Cvm(t).nav({"ABCD11"}, 2026)] == [101.5, 102.25]
    assert Cvm(t).nav({"NADA11"}, 2026) == []
    for bad in (cvm_zip(nav="Outra"), b"nao e zip"):
        t.files = {CVM: bad}
        with pytest.raises(SchemaError):
            Cvm(t).nav({"ABCD11"}, 2026)


def rss(host, *items):
    body = "".join(f"<item><title>{t}</title><link>{link}</link><pubDate>{d}</pubDate></item>" for t, link, d in items)
    return f'<?xml version="1.0"?><rss><channel>{body}</channel></rss>'.encode()


FED = "https://www.federalreserve.gov/x"
OK = "Wed, 09 Dec 2026 19:00:00 GMT"


def test_feeds_become_context_once_without_text(env):
    env.source.files = {"/feeds/press_monetary.xml": rss("", ("Decisão", FED, OK), ("De outro site", "https://mal.example/a", OK),
                                                         ("Script", "javascript:alert(1)", OK), ("Futuro", FED + "2", "Wed, 09 Dec 2099 19:00:00 GMT"))}
    env.app.rt.ingestor.run_official()
    env.db.run("UPDATE connectors SET blocked_until=0")
    env.app.rt.ingestor.run_official()
    rows = env.db.all("SELECT * FROM context_events")
    assert [r["title"] for r in rows] == ["Decisão"] and rows[0]["created_by"] == "coletor" and "não avaliado" in rows[0]["uncertainty"]
    st = {c["name"]: c["status"] for c in env.client("dona").get("/api/overview")[1]["connectors"]}
    assert st["feed_fed"] == "conectado" and st["feed_bce"] == "indisponível"


@pytest.mark.parametrize("raw", [b"<rss/>", b"<x", b'<!DOCTYPE a [<!ENTITY b "c">]><rss/>'])
def test_bad_feed_is_schema_error(raw):
    t = FakeTransport()
    t.files = {"/feeds/press_monetary.xml": raw}
    with pytest.raises(SchemaError):
        releases(t, "fed")


def test_fii_shows_cvm_value(env):
    c = env.client("dona")
    c.post("/api/fiis", {"ticker": "ABCD11", "as_of": now_ms() - 1000, "source": "relatório", "data": FII})
    y = __import__("datetime").datetime.now().year
    env.source.files = {CVM.replace("2026", str(k)): cvm_zip() for k in (y, y - 1)}
    env.app.rt.ingestor.run_official()
    assert c.get("/api/fiis")[1][0]["cvm"]["value"] == 102.25
