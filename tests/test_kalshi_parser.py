"""Tests for the Kalshi JSON-response parser."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from edgefinder.ingest.kalshi import KalshiMarket, parse_market


SAMPLE_BINARY_MARKET = {
    "ticker": "KXNBA-26MAY12LALBOS-LAL",
    "event_ticker": "KXNBA-26MAY12LALBOS",
    "series_ticker": "KXNBA",
    "title": "Will the Lakers beat the Celtics on May 12?",
    "subtitle": "Lakers ML",
    "market_type": "binary",
    "status": "active",
    "yes_bid_dollars": "0.4500",
    "yes_ask_dollars": "0.4700",
    "no_bid_dollars": "0.5300",
    "no_ask_dollars": "0.5500",
    "last_price_dollars": "0.4600",
    "volume": "12500",
    "liquidity_dollars": "2500.0000",
    "open_time": "2026-05-12T14:00:00Z",
    "close_time": "2026-05-13T03:00:00Z",
    "expiration_time": "2026-05-13T05:00:00Z",
    "is_provisional": False,
}


class TestParseMarket:
    def test_basic_fields(self):
        m = parse_market(SAMPLE_BINARY_MARKET)
        assert m.ticker == "KXNBA-26MAY12LALBOS-LAL"
        assert m.event_ticker == "KXNBA-26MAY12LALBOS"
        assert m.series_ticker == "KXNBA"
        assert m.title.startswith("Will the Lakers")
        assert m.market_type == "binary"
        assert m.status == "active"
        assert m.is_provisional is False

    def test_prices_parsed(self):
        m = parse_market(SAMPLE_BINARY_MARKET)
        assert m.yes_bid == 0.45
        assert m.yes_ask == 0.47
        assert m.no_bid == 0.53
        assert m.no_ask == 0.55
        assert m.last_price == 0.46

    def test_volume_and_liquidity(self):
        m = parse_market(SAMPLE_BINARY_MARKET)
        assert m.volume == 12500
        assert m.liquidity_usd == 2500.0

    def test_datetimes(self):
        m = parse_market(SAMPLE_BINARY_MARKET)
        assert m.open_time == datetime(2026, 5, 12, 14, 0, 0, tzinfo=timezone.utc)
        assert m.close_time == datetime(2026, 5, 13, 3, 0, 0, tzinfo=timezone.utc)
        assert m.expiration_time == datetime(2026, 5, 13, 5, 0, 0, tzinfo=timezone.utc)

    def test_yes_mid_computed(self):
        m = parse_market(SAMPLE_BINARY_MARKET)
        assert m.yes_mid == pytest.approx(0.46)

    def test_spread_computed(self):
        m = parse_market(SAMPLE_BINARY_MARKET)
        assert abs(m.spread - 0.02) < 1e-9

    def test_is_active(self):
        m = parse_market(SAMPLE_BINARY_MARKET)
        assert m.is_active is True


class TestParseInactive:
    def test_provisional_not_active(self):
        raw = dict(SAMPLE_BINARY_MARKET)
        raw["is_provisional"] = True
        assert parse_market(raw).is_active is False

    def test_no_bids_not_active(self):
        raw = dict(SAMPLE_BINARY_MARKET)
        raw["yes_bid_dollars"] = "0.0000"
        assert parse_market(raw).is_active is False

    def test_status_not_active(self):
        raw = dict(SAMPLE_BINARY_MARKET)
        raw["status"] = "closed"
        assert parse_market(raw).is_active is False


class TestParseMissingFields:
    def test_missing_prices_default_to_zero(self):
        m = parse_market({"ticker": "TEST", "event_ticker": "TEST", "title": "x"})
        assert m.yes_bid == 0.0
        assert m.yes_ask == 0.0
        assert m.yes_mid is None
        assert m.spread is None
        assert m.is_active is False

    def test_missing_dates_are_none(self):
        m = parse_market({"ticker": "TEST", "event_ticker": "TEST", "title": "x"})
        assert m.open_time is None
        assert m.close_time is None


class TestParseFallbackToOldFieldNames:
    """Some Kalshi responses use the older un-suffixed fields."""

    def test_yes_bid_without_dollars_suffix(self):
        raw = dict(SAMPLE_BINARY_MARKET)
        del raw["yes_bid_dollars"]
        raw["yes_bid"] = "0.42"
        m = parse_market(raw)
        assert m.yes_bid == 0.42
