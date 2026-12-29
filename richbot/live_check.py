"""Teste ao vivo das fontes, em banco temporário. Só leitura e sem credencial alguma.

Cada fonte é conferida pelo mesmo código da coleta. Nada é simulado: se a fonte recusar, o resultado diz.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .analytics.analysis import analyse, report_text
from .db import Database
from .market import store
from .market.ingest import Ingestor
from .market.providers import BCB_SERIES, FEEDS, BancoCentral, Cvm, releases
from .market.transport import ReadOnlyTransport, SourceError, Transport
from .settings import Settings
from .util import fmt_both, now_ms

FII_EXAMPLE = "HGLG11"


def run(transport: Transport | None = None, out: Callable[[str], None] = print) -> int:
    t = transport or ReadOnlyTransport()
    failed: list[str] = []

    def check(name: str, fn: Callable[[], str]) -> None:
        try:
            out(f"[OK]    {name}: {fn()}")
        except SourceError as exc:
            failed.append(name)
            out(f"[FALHA] {name}: {exc}")

    out(f"Teste ao vivo em {fmt_both(now_ms())}\n")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        db = Database(str(Path(folder) / "teste.db"))
        db.migrate()
        settings = Settings(db)
        ing = Ingestor(db, t, settings)
        working = []
        for provider, p in ing.binance.items():
            iid = f"{provider}:BTCUSDT"

            def binance(p=p, iid=iid) -> str:  # type: ignore[no-untyped-def]
                skew = int(t.get(p.host, f"{p.prefix}/time", {})["serverTime"]) - now_ms()
                ing._symbol(p, "BTCUSDT", settings.get("intervals"))
                q = store.quality(db, iid, "4h", 2)
                bid, ask = (store.latest(db, f"{iid}:{k}") for k in ("bid", "ask"))
                working.append(iid)
                return (f"{q['bars']} velas de 4h, {q['gaps']} lacunas, última fechada {fmt_both(q['last_close'])}; "
                        f"bid {bid['value'] if bid else '?'}, ask {ask['value'] if ask else '?'}; relógio {skew / 1000:+.1f} s")
            check(f"Binance {'USDⓈ-M' if p.futures else 'Spot'}", binance)

        def bcb() -> str:
            parts = []
            for code, (name, unit) in BCB_SERIES.items():
                last = BancoCentral(t).series(code, datetime.now(UTC).date())[-1]
                parts.append(f"{name} {last.value:g} {unit} ({datetime.fromtimestamp(last.event_time / 1000, UTC):%d/%m/%Y})")
            return "; ".join(parts)
        check("Banco Central", bcb)
        for feed, (_, _, source, _) in FEEDS.items():
            def feed_check(feed: str = feed) -> str:
                items = releases(t, feed)
                return f"{len(items)} comunicados, o mais recente de {fmt_both(max(i.published_at for i in items))}"
            check(source, feed_check)

        def cvm() -> str:
            obs = Cvm(t).nav({FII_EXAMPLE}, datetime.now(UTC).year)
            if not obs:
                raise SourceError(f"arquivo lido, mas {FII_EXAMPLE} não foi encontrado nele")
            last = max(obs, key=lambda o: o.event_time)
            return f"{FII_EXAMPLE}, R$ {last.value:.2f} por cota em {datetime.fromtimestamp(last.event_time / 1000, UTC):%m/%Y}"
        check("CVM", cvm)
        for iid in working:
            out("\n" + report_text(analyse(db, settings, iid)))
        db.close()
    out(f"\n{'Todas as fontes responderam.' if not failed else 'Falharam: ' + ', '.join(failed) + '.'}")
    return 1 if failed else 0
