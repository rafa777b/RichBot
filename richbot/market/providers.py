"""Adaptadores: Binance Spot e USDⓈ-M, SGS do Banco Central, informes de FII da CVM e comunicados do Fed e do BCE."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree  # nosec B405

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
        out += self.depth(symbol, at)
        if self.futures:
            p = _dict(self.t.get(self.host, "/fapi/v1/premiumIndex", {"symbol": symbol}), "premiumIndex")
            at = int(_field(p, "time"))
            for k, f, unit in (("mark", "markPrice", "preço"), ("index", "indexPrice", "preço"),
                               ("funding_last", "lastFundingRate", "fração por período"),
                               ("funding_next_time", "nextFundingTime", "ms UTC")):
                out.append(Observation(f"{iid}:{k}", at, _num(_field(p, f), f), unit, self.name))
        return out

    def depth(self, symbol: str, at: int) -> list[Observation]:
        """Valor em ordens a até 1% do meio. `reach` diz até onde o livro recebido chega: abaixo de 1%, a soma é parcial."""
        d = _dict(self.t.get(self.host, f"{self.prefix}/depth", {"symbol": symbol, "limit": 500}), "depth")
        sides: list[list[tuple[float, float]]] = []
        for k in ("bids", "asks"):
            rows = [r for r in _list(_field(d, k), k) if isinstance(r, list) and len(r) >= 2]
            if not rows:
                raise SchemaError("livro vazio ou em formato inesperado")
            sides.append([(_num(r[0], "preço"), _num(r[1], "quantidade")) for r in rows])
        mid = (sides[0][0][0] + sides[1][0][0]) / 2
        out: list[Observation] = []
        reach: list[float] = []
        for name, levels in zip(("depth_bid", "depth_ask"), sides, strict=True):
            value = sum(p * q for p, q in levels if abs(p / mid - 1) <= 0.01)
            out.append(Observation(f"{self.name}:{symbol}:{name}", at, value, "moeda de cotação", self.name))
            reach.append(abs(levels[-1][0] / mid - 1) * 100)
        return [*out, Observation(f"{self.name}:{symbol}:depth_reach", at, min(reach), "% do preço", self.name)]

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


class Cvm:
    """Valor patrimonial por cota do Informe Mensal Estruturado. Colunas são achadas pelo nome; se faltarem, é erro."""

    name = "cvm_fii"
    HOST = "dados.cvm.gov.br"

    def __init__(self, transport: Transport) -> None:
        self.t = transport

    @staticmethod
    def _rows(z: zipfile.ZipFile, part: str) -> list[dict[str, str]]:
        info = next((i for i in z.infolist() if f"_{part}_" in i.filename and i.filename.endswith(".csv")), None)
        if info is None or info.file_size > 60_000_000:
            raise SchemaError(f"arquivo '{part}' ausente ou grande demais no informe da CVM")
        return list(csv.DictReader(io.StringIO(z.read(info).decode("latin-1")), delimiter=";"))

    @staticmethod
    def _col(row: dict[str, str], *names: str) -> str:
        for n in names:
            if n in row:
                return n
        raise SchemaError(f"coluna ausente no informe da CVM: {names[0]}")

    def nav(self, tickers: set[str], year: int) -> list[Observation]:
        raw = self.t.get_bytes(self.HOST, f"/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_{year}.zip")
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            raise SchemaError("o informe da CVM não é um ZIP válido") from None
        general, extra = self._rows(z, "geral"), self._rows(z, "complemento")
        if not general or not extra:
            return []
        gid, xid = (self._col(r[0], "CNPJ_Fundo_Classe", "CNPJ_Fundo") for r in (general, extra))
        isin, when, version = self._col(general[0], "Codigo_ISIN"), self._col(extra[0], "Data_Referencia"), self._col(extra[0], "Versao")
        value = self._col(extra[0], "Valor_Patrimonial_Cotas")
        # Convenção do ISIN de cotas: BR + 4 letras do código + CTF. Fundos fora dela não são associados.
        owner = {}
        for r in general:
            m = re.fullmatch(r"BR([A-Z]{4})CTF\w{3}", (r[isin] or "").strip())
            if m and f"{m[1]}11" in tickers:
                owner[r[gid]] = f"{m[1]}11"
        best: dict[tuple[str, str], tuple[int, float]] = {}
        for r in extra:
            t = owner.get(r[xid])
            if t and r[value]:
                key, v = (t, r[when]), int(_num(r[version], "Versao"))
                if key not in best or v > best[key][0]:
                    best[key] = (v, _num(r[value].replace(",", "."), "Valor_Patrimonial_Cotas"))
        out = []
        for (t, day), (_, nav) in best.items():
            try:
                at = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC).timestamp() * 1000)
            except ValueError:
                raise SchemaError("data inválida no informe da CVM") from None
            if nav > 0:
                out.append(Observation(f"cvm:{t}:nav", at, nav, "BRL por cota", self.name))
        return out


@dataclass(frozen=True)
class Release:
    title: str
    url: str
    published_at: int


FEEDS = {
    "fed": ("www.federalreserve.gov", "/feeds/press_monetary.xml", "Federal Reserve", "Estados Unidos"),
    "bce": ("www.ecb.europa.eu", "/rss/press.html", "Banco Central Europeu", "Zona do euro"),
}


def releases(transport: Transport, feed: str) -> list[Release]:
    """Só título, link e data. O texto do comunicado não é copiado."""
    host, path, _, _ = FEEDS[feed]
    raw = transport.get_bytes(host, path)
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise SchemaError("feed com DTD foi recusado")
    try:
        root = ElementTree.fromstring(raw)  # noqa: S314  # nosec B314
    except ElementTree.ParseError:
        raise SchemaError("o feed não é XML válido") from None
    out = []
    for item in root.iter("item"):
        title, link, pub = (" ".join((item.findtext(k) or "").split()) for k in ("title", "link", "pubDate"))
        link = re.sub(r"^http://", "https://", link)
        try:
            at = parsedate_to_datetime(pub)
        except ValueError:
            continue
        if title and at.tzinfo and re.match(rf"https://{re.escape(host)}/", link):
            out.append(Release(title[:300], link[:500], int(at.timestamp() * 1000)))
    if not out:
        raise SchemaError("o feed não trouxe itens reconhecíveis")
    return out
