"""Kalshi public market data client.

Reads market data without authentication. Public endpoints documented at
https://docs.kalshi.com/. Trading endpoints (auth-required) deferred to Phase 4.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterator

import httpx

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
DEFAULT_TIMEOUT = 15.0
USER_AGENT = "EdgeFinder/0.1 (personal research; +github)"


@dataclass
class KalshiMarket:
    ticker: str
    event_ticker: str
    series_ticker: str | None
    title: str
    subtitle: str
    market_type: str
    status: str
    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    last_price: float
    volume: int
    liquidity_usd: float
    open_time: datetime | None
    close_time: datetime | None
    expiration_time: datetime | None
    is_provisional: bool

    @property
    def yes_mid(self) -> float | None:
        """Midpoint of yes bid/ask — None if either side is missing."""
        if self.yes_bid > 0 and self.yes_ask > 0:
            return (self.yes_bid + self.yes_ask) / 2.0
        return None

    @property
    def spread(self) -> float | None:
        """Bid-ask spread in dollars. None if either side is missing."""
        if self.yes_bid > 0 and self.yes_ask > 0:
            return self.yes_ask - self.yes_bid
        return None

    @property
    def is_active(self) -> bool:
        return (
            self.status == "active"
            and self.yes_bid > 0
            and self.yes_ask > 0
            and self.yes_ask < 1.0
            and not self.is_provisional
        )


def _parse_dollar_str(value) -> float:
    """Kalshi sometimes returns prices as strings like '0.4500'."""
    if value is None or value == "":
        return 0.0
    return float(value)


def _parse_int(value) -> int:
    if value is None or value == "":
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(float(value))


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    # Kalshi uses RFC3339 with 'Z' suffix
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_market(raw: dict) -> KalshiMarket:
    """Parse one market record from the /markets endpoint into a typed object."""
    return KalshiMarket(
        ticker=raw.get("ticker", ""),
        event_ticker=raw.get("event_ticker", ""),
        series_ticker=raw.get("series_ticker"),
        title=raw.get("title", "") or raw.get("yes_sub_title", ""),
        subtitle=raw.get("subtitle", "") or raw.get("yes_sub_title", ""),
        market_type=raw.get("market_type", "binary"),
        status=raw.get("status", "unknown"),
        yes_bid=_parse_dollar_str(raw.get("yes_bid_dollars") or raw.get("yes_bid")),
        yes_ask=_parse_dollar_str(raw.get("yes_ask_dollars") or raw.get("yes_ask")),
        no_bid=_parse_dollar_str(raw.get("no_bid_dollars") or raw.get("no_bid")),
        no_ask=_parse_dollar_str(raw.get("no_ask_dollars") or raw.get("no_ask")),
        last_price=_parse_dollar_str(
            raw.get("last_price_dollars") or raw.get("last_price")
        ),
        volume=_parse_int(raw.get("volume")),
        liquidity_usd=_parse_dollar_str(
            raw.get("liquidity_dollars") or raw.get("liquidity")
        ),
        open_time=_parse_dt(raw.get("open_time")),
        close_time=_parse_dt(raw.get("close_time")),
        expiration_time=_parse_dt(raw.get("expiration_time")),
        is_provisional=bool(raw.get("is_provisional", False)),
    )


def list_markets(
    *,
    limit: int = 100,
    status: str = "open",
    cursor: str | None = None,
    series_ticker: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    client: httpx.Client | None = None,
) -> tuple[list[KalshiMarket], str | None]:
    """Single page of markets. Returns (markets, next_cursor).

    Optionally filter by `series_ticker` — needed because Kalshi's
    /events endpoint buries the per-game sports markets (KXNBAGAME etc.)
    behind multi-event parlays. Fetching by series surfaces them.
    """
    params: dict = {"limit": min(limit, 1000), "status": status}
    if cursor:
        params["cursor"] = cursor
    if series_ticker:
        params["series_ticker"] = series_ticker

    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}

    own_client = client is None
    cli = client or httpx.Client(timeout=timeout, headers=headers)
    try:
        resp = cli.get(f"{BASE_URL}/markets", params=params)
        resp.raise_for_status()
        body = resp.json()
        markets = [parse_market(m) for m in body.get("markets", [])]
        next_cursor = body.get("cursor") or None
        return markets, next_cursor
    finally:
        if own_client:
            cli.close()


def iter_markets(
    *,
    status: str = "open",
    series_ticker: str | None = None,
    max_pages: int = 20,
    page_size: int = 200,
    timeout: float = DEFAULT_TIMEOUT,
) -> Iterator[KalshiMarket]:
    """Paginate through all open markets up to max_pages * page_size.

    With `series_ticker`, filters to that specific series (e.g., KXNBAGAME).
    """
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    cursor: str | None = None
    with httpx.Client(timeout=timeout, headers=headers) as cli:
        for _ in range(max_pages):
            markets, cursor = list_markets(
                limit=page_size, status=status, cursor=cursor,
                series_ticker=series_ticker, client=cli,
            )
            for m in markets:
                yield m
            if not cursor:
                return


@dataclass
class KalshiEvent:
    """Kalshi event — groups one or more markets under a category."""
    event_ticker: str
    series_ticker: str | None
    title: str
    sub_title: str
    category: str  # Kalshi's native category (e.g. "Sports", "Economics", "Politics")
    mutually_exclusive: bool


def parse_event(raw: dict) -> KalshiEvent:
    return KalshiEvent(
        event_ticker=raw.get("event_ticker", ""),
        series_ticker=raw.get("series_ticker"),
        title=raw.get("title", "") or raw.get("sub_title", ""),
        sub_title=raw.get("sub_title", ""),
        category=raw.get("category", "") or "Other",
        mutually_exclusive=bool(raw.get("mutually_exclusive", False)),
    )


def list_events(
    *,
    limit: int = 200,
    status: str = "open",
    cursor: str | None = None,
    with_nested_markets: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    client: httpx.Client | None = None,
) -> tuple[list[KalshiEvent], list[list[KalshiMarket]], str | None]:
    """Single page of events. Returns (events, markets_per_event, next_cursor).
    markets_per_event[i] is the nested markets for events[i] (empty if not requested).
    """
    params: dict = {"limit": min(limit, 200), "status": status}
    if cursor:
        params["cursor"] = cursor
    if with_nested_markets:
        params["with_nested_markets"] = "true"

    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}

    own_client = client is None
    cli = client or httpx.Client(timeout=timeout, headers=headers)
    try:
        resp = cli.get(f"{BASE_URL}/events", params=params)
        resp.raise_for_status()
        body = resp.json()
        events: list[KalshiEvent] = []
        nested: list[list[KalshiMarket]] = []
        for e in body.get("events", []):
            events.append(parse_event(e))
            if with_nested_markets:
                nested.append([parse_market(m) for m in e.get("markets", [])])
            else:
                nested.append([])
        next_cursor = body.get("cursor") or None
        return events, nested, next_cursor
    finally:
        if own_client:
            cli.close()


def iter_events_with_markets(
    *,
    status: str = "open",
    max_pages: int = 10,
    page_size: int = 100,
    timeout: float = DEFAULT_TIMEOUT,
) -> Iterator[tuple[KalshiEvent, list[KalshiMarket]]]:
    """Paginate events with their nested markets."""
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    cursor: str | None = None
    with httpx.Client(timeout=timeout, headers=headers) as cli:
        for _ in range(max_pages):
            events, nested, cursor = list_events(
                limit=page_size,
                status=status,
                cursor=cursor,
                with_nested_markets=True,
                client=cli,
            )
            for ev, mkts in zip(events, nested):
                yield ev, mkts
            if not cursor:
                return
