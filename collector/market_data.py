"""Public Kraken Futures market-data client."""
from __future__ import annotations

import time
from typing import Any
from urllib.parse import quote

import requests

from config import (CHARTS_BASE, DERIVATIVES_BASE, MAX_RETRIES,
                    REQUEST_PAUSE_SECONDS, REQUEST_TIMEOUT, USER_AGENT)


class NonRetryableAPIError(RuntimeError):
    pass


class KrakenFuturesClient:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": USER_AGENT})
        self._last_request = 0.0

    def get(self, url: str, params: dict | None = None) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            wait = REQUEST_PAUSE_SECONDS - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            try:
                response = self.session.get(url, params=params, timeout=REQUEST_TIMEOUT)
                self._last_request = time.monotonic()
                if 400 <= response.status_code < 500 and response.status_code != 429:
                    raise NonRetryableAPIError(
                        f"HTTP {response.status_code} for {response.url}: {response.text[:300]}"
                    )
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("Kraken returned non-object JSON")
                if data.get("result") == "error" or data.get("error"):
                    raise RuntimeError(f"Kraken API error: {data.get('error') or data.get('errors')}")
                return data
            except NonRetryableAPIError:
                raise
            except (requests.RequestException, ValueError, RuntimeError) as exc:
                last_error = exc
                if attempt >= MAX_RETRIES:
                    break
                time.sleep(min(2 ** attempt, 8))
        raise RuntimeError(f"GET {url} failed after retries: {last_error}") from last_error

    def get_instruments(self) -> dict[str, Any]:
        return self.get(f"{DERIVATIVES_BASE}/instruments")

    def get_tickers(self) -> dict[str, Any]:
        return self.get(f"{DERIVATIVES_BASE}/tickers")

    def get_candles(self, symbol: str, timeframe: str) -> dict[str, Any]:
        url = f"{CHARTS_BASE}/trade/{quote(symbol, safe='')}/{quote(timeframe, safe='')}"
        return self.get(url)

    def get_orderbook(self, symbol: str) -> dict[str, Any]:
        return self.get(f"{DERIVATIVES_BASE}/orderbook", {"symbol": symbol})

    def get_trade_history(self, symbol: str) -> dict[str, Any]:
        return self.get(f"{DERIVATIVES_BASE}/history", {"symbol": symbol})

    def close(self) -> None:
        self.session.close()
