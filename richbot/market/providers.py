"""Adaptadores: Binance Spot, Binance USDⓈ-M (dados públicos) e SGS do Banco Central."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from ..util import INTERVAL_MS
from .schema import Candle, Instrument, Observation
from .transport import SchemaError, Transport

BCB_SERIES = {
    1: ("USD/BRL venda", "BRL por USD"),
    12: ("CDI", "% ao dia"),
    432: ("Meta Selic", "% ao ano"),
    433: ("IPCA", "% no mês"),
}


def _num(v: Any, what: str) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        raise SchemaError(f"campo numérico inválido: {what}") from None


def _dict(v: Any, what: str) -> dict[str, Any]:
    if not isinstance(v, dict):
        raise SchemaError(f"formato inesperado: {what}")
    return v


def _list(v: Any, what: str) -> list[Any]:
    if not isinstance(v, list):
        raise SchemaError(f"formato inesperado: {what}")
    return v


def _field(d: dict[str, Any], key: str) -> Any:
    if key not in d:
        raise SchemaError(f"campo ausente: {key}")
    return d[key]


class Binance:
    PAGE = 1000

    def __init__(self, transport: Transport, *, futures: bool) -> None:
        self.t, self.futures = transport, futures
        self.name = "binance_usdm" if futures else "binance_spot"
        self.host = "fapi.binance.com" if futures else "data-api.binance.vision"
        self.prefix = "/fapi/v1" if futures else "/api/v3"

    def instrument(self, symbol: str) -> Instrument:
        params = {} if self.futures else {"symbol": symbol}
        info = _dict(self.t.get(self.host, f"{self.prefix}/exchangeInfo", params), "exchangeInfo")
        row = next((s for s in _list(_field(info, "symbols"), "symbols") if s.get("symbol") == symbol), None)
        if row is None:
            raise SchemaError(f"símbolo {symbol} não existe em {self.name}", permanent=True)
        filters = {f.get("filterType"): f for f in _list(row.get("filters", []), "filters")}
        notional = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
        return Instrument(
            id=f"{self.name}:{symbol}", provider=self.name, provider_symbol=symbol,
            venue="Binance USDⓈ-M" if self.futures else "Binance Spot",
            market_type=str(row.get("contractType", "PERPETUAL")) if self.futures else "SPOT",
            asset_class="cripto", base=row.get("baseAsset"), currency=str(_field(row, "quoteAsset")),
            status=str(_field(row, "status")),
            tick_size=filters.get("PRICE_FILTER", {}).get("tickSize"),
            step_size=filters.get("LOT_SIZE", {}).get("stepSize"),
            min_notional=notional.get("minNotional") or notional.get("notional"),
        )

    def candles(self, symbol: str, interval: str, start: int | None, end: int | None = None) -> list[Candle]:
        params: dict[str, str | int] = {"symbol": symbol, "interval": interval, "limit": self.PAGE}
        if start is not None:
            params["startTime"] = start
        if end is not None:
            params["endTime"] = end
        out: list[Candle] = []
        for r in _list(self.t.get(self.host, f"{self.prefix}/klines", params), "klines"):
            if not isinstance(r, list) or len(r) < 11:
                raise SchemaError("vela com número inesperado de campos")
            c = Candle(int(r[0]), int(r[6]), _num(r[1], "open"), _num(r[2], "high"), _num(r[3], "low"),
                       _num(r[4], "close"), _num(r[5], "volume"), _num(r[7], "quote"), int(r[8]),
                       _num(r[9], "taker")).validate()
            if abs(c.close_time + 1 - c.open_time - INTERVAL_MS[interval]) > 1000:
                raise SchemaError("duração da vela não corresponde ao intervalo")
            if out and c.open_time <= out[-1].open_time:
                raise SchemaError("velas duplicadas ou fora de ordem")
            out.append(c)
        return out

    def quote(self, symbol: str, received: int) -> list[Observation]:
        """Bid/ask (referência, não preço executável) e, em futuros, mark, index e funding."""
        iid = f"{self.name}:{symbol}"
        b = _dict(self.t.get(self.host, f"{self.prefix}/ticker/bookTicker", {"symbol": symbol}), "bookTicker")
        at = int(b.get("time") or received)
        out = [Observation(f"{iid}:{k}", at, _num(_field(b, f), f), "preço", self.name)
               for k, f in (("bid", "bidPrice"), ("ask", "askPrice"))]
        if self.futures:
            p = _dict(self.t.get(self.host, "/fapi/v1/premiumIndex", {"symbol": symbol}), "premiumIndex")
            at = int(_field(p, "time"))
            for k, f, unit in (("mark", "markPrice", "preço"), ("index", "indexPrice", "preço"),
                               ("funding_last", "lastFundingRate", "fração por período"),
                               ("funding_next_time", "nextFundingTime", "ms UTC")):
                out.append(Observation(f"{iid}:{k}", at, _num(_field(p, f), f), unit, self.name))
        return out

    def derivatives(self, symbol: str) -> list[Observation]:
        iid = f"{self.name}:{symbol}"
        out = []
        specs: tuple[tuple[str, dict[str, str | int], str, dict[str, str]], ...] = (
            ("/fapi/v1/fundingRate", {"limit": 1000}, "fundingTime", {"funding": "fundingRate"}),
            ("/futures/data/openInterestHist", {"period": "4h", "limit": 180}, "timestamp",
             {"oi": "sumOpenInterest", "oi_value": "sumOpenInterestValue"}),
            ("/futures/data/globalLongShortAccountRatio", {"period": "4h", "limit": 180}, "timestamp",
             {"long_short": "longShortRatio"}),
        )
        for path, params, tkey, fields in specs:
            for r in _list(self.t.get(self.host, path, {"symbol": symbol, **params}), path):
                row = _dict(r, path)
                for k, f in fields.items():
                    out.append(Observation(f"{iid}:{k}", int(_field(row, tkey)), _num(_field(row, f), f), k, self.name))
        return out


class BancoCentral:
    name = "bcb_sgs"

    def __init__(self, transport: Transport) -> None:
        self.t = transport

    def series(self, code: int, today: date) -> list[Observation]:
        # A API recusa janelas acima de 10 anos em séries diárias.
        params: dict[str, str | int] = {
            "formato": "json",
            "dataInicial": (today - timedelta(days=730)).strftime("%d/%m/%Y"),
            "dataFinal": today.strftime("%d/%m/%Y"),
        }
        rows = _list(self.t.get("api.bcb.gov.br", f"/dados/serie/bcdata.sgs.{code}/dados", params), "SGS")
        out = []
        for r in rows:
            row = _dict(r, "SGS")
            try:
                d = datetime.strptime(str(_field(row, "data")), "%d/%m/%Y").replace(tzinfo=UTC)
            except ValueError:
                raise SchemaError("data inválida no SGS") from None
            out.append(Observation(f"bcb:{code}", int(d.timestamp() * 1000), _num(_field(row, "valor"), "valor"),
                                   BCB_SERIES[code][1], self.name))
        return out
