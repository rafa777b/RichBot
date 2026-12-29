"""Única porta de saída para dados de mercado. Só GET, só hosts e caminhos desta lista.

Não existe assinatura, chave de API nem outro verbo HTTP: sem isso, nenhuma ordem pode ser enviada.
"""

from __future__ import annotations

import json
import random
import re
import time
from collections.abc import Mapping
from typing import Any, Protocol

import requests

MAX_BYTES = 12_000_000
ALLOWED: dict[str, re.Pattern[str]] = {
    "data-api.binance.vision": re.compile(r"/api/v3/(time|exchangeInfo|klines|depth|ticker/bookTicker)"),
    "fapi.binance.com": re.compile(
        r"/fapi/v1/(time|exchangeInfo|klines|depth|premiumIndex|fundingRate|ticker/bookTicker)"
        r"|/futures/data/(openInterestHist|globalLongShortAccountRatio)"
    ),
    "api.bcb.gov.br": re.compile(r"/dados/serie/bcdata\.sgs\.\d{1,6}/dados"),
    "dados.cvm.gov.br": re.compile(r"/dados/FII/DOC/INF_MENSAL/DADOS/inf_mensal_fii_20\d\d\.zip"),
    "www.federalreserve.gov": re.compile(r"/feeds/press_monetary\.xml"),
    "www.ecb.europa.eu": re.compile(r"/rss/press\.html"),
}


class SourceError(Exception):
    """Fonte indisponível. O dado é marcado como tal, nunca substituído."""

    def __init__(self, message: str, *, retry_after: float | None = None, permanent: bool = False) -> None:
        super().__init__(message)
        self.retry_after, self.permanent = retry_after, permanent


class SchemaError(SourceError):
    """A resposta não tem o formato documentado."""


class Transport(Protocol):
    def get(self, host: str, path: str, params: Mapping[str, str | int]) -> Any: ...
    def get_bytes(self, host: str, path: str) -> bytes: ...


class ReadOnlyTransport:
    def __init__(self, session: requests.Session | None = None, attempts: int = 3) -> None:
        self._s = session or requests.Session()
        self._attempts = attempts

    def get(self, host: str, path: str, params: Mapping[str, str | int]) -> Any:
        try:
            return json.loads(self._fetch(host, path, params))
        except ValueError:
            raise SchemaError("resposta não é JSON") from None

    def get_bytes(self, host: str, path: str) -> bytes:
        return self._fetch(host, path, {})

    def _fetch(self, host: str, path: str, params: Mapping[str, str | int]) -> bytes:
        rule = ALLOWED.get(host)
        if rule is None or not rule.fullmatch(path):
            raise SourceError(f"destino não permitido: {host}{path}", permanent=True)
        for attempt in range(self._attempts):
            try:
                return self._once(host, path, params)
            except SourceError as exc:
                last_try = attempt == self._attempts - 1
                if exc.permanent or exc.retry_after is not None or isinstance(exc, SchemaError) or last_try:
                    raise
            time.sleep(2**attempt * 0.5 + random.random() * 0.5)  # noqa: S311  # nosec B311
        raise AssertionError("inalcançável")

    def _once(self, host: str, path: str, params: Mapping[str, str | int]) -> bytes:
        try:
            with self._s.get(
                f"https://{host}{path}", params=dict(params), timeout=(5, 20), allow_redirects=False, stream=True
            ) as r:
                body = b""
                for chunk in r.iter_content(65536):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise SourceError("resposta maior que o limite", permanent=True)
                status, headers = r.status_code, r.headers
        except requests.RequestException as exc:
            raise SourceError(f"falha de rede ({type(exc).__name__})") from None
        if status in (429, 418):
            raw = headers.get("Retry-After", "60")
            raise SourceError(f"limite de requisições (HTTP {status})", retry_after=float(raw) if raw.isdigit() else 60)
        if status in (403, 451):
            raise SourceError(f"acesso recusado pela fonte ou pela região (HTTP {status})", permanent=True)
        if status >= 500:
            raise SourceError(f"erro da fonte (HTTP {status})")
        if status != 200:
            raise SourceError(f"requisição recusada (HTTP {status})", permanent=True)
        return body
