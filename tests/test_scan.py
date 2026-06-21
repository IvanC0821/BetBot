"""Tests for the scan / candidate-filter logic."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from edgefinder.ingest.kalshi import KalshiMarket
from edgefinder.scan import (
    Candidate,
    is_research_worthy,
    market_to_candidate,
    summarize_by_category,
)


def make_market(**overrides) -> KalshiMarket:
    """Test fixture — close_time defaults to 12 hours in the future from NOW
    so the near-term filter in is_research_worthy always treats the bet as
    active regardless of wall-clock time when tests run."""
    now = datetime.now(timezone.utc)
    defaults = dict(
        ticker="KXNBA-26-LAL",
        event_ticker="KXNBA-26",
        series_ticker="KXNBA",
        title="Lakers ML",
        subtitle="Lakers win",
        market_type="binary",
        status="active",
        yes_bid=0.45,
        yes_ask=0.47,
        no_bid=0.53,
        no_ask=0.55,
        last_price=0.46,
        volume=1000,
        liquidity_usd=2500.0,
        open_time=now - timedelta(hours=2),
        close_time=now + timedelta(hours=12),
        expiration_time=now + timedelta(hours=14),
        is_provisional=False,
    )
    defaults.update(overrides)
    return KalshiMarket(**defaults)


class TestIsResearchWorthy:
    def test_normal_market_qualifies(self):
        assert is_research_worthy(make_market()) is True

    def test_inactive_disqualifies(self):
        assert is_research_worthy(make_market(status="closed")) is False

    def test_provisional_disqualifies(self):
        assert is_research_worthy(make_market(is_provisional=True)) is False

    def test_wide_spread_disqualifies(self):
        assert is_research_worthy(make_market(yes_bid=0.40, yes_ask=0.55)) is False

    def test_zero_liquidity_still_qualifies(self):
        # Kalshi reports liquidity for resting orders only, not bid/ask depth.
        # Real markets often show liquidity_usd=0 yet have valid bid/ask.
        assert is_research_worthy(make_market(liquidity_usd=0.0)) is True

    def test_extreme_price_low_disqualifies(self):
        assert is_research_worthy(make_market(yes_bid=0.01, yes_ask=0.02)) is False

    def test_extreme_price_high_disqualifies(self):
        assert is_research_worthy(make_market(yes_bid=0.98, yes_ask=0.99)) is False

    def test_multi_event_prefix_disqualifies(self):
        assert is_research_worthy(make_market(ticker="KXMVESPORTSMULTIGAME-S2026")) is False


class TestMarketToCandidate:
    def test_basic_conversion(self):
        m = make_market()
        c = market_to_candidate(m)
        assert c.event_id == m.ticker
        assert c.category == "sports"  # KXNBA prefix
        assert c.yes_mid == pytest.approx(0.46)
        assert c.fair_p == pytest.approx(0.46)  # placeholder until Phase 2
        assert c.ev_pct == 0.0


class TestSummarizeByCategory:
    def test_empty(self):
        assert summarize_by_category([]) == {}

    def test_counts(self):
        candidates = [
            Candidate(
                event_id=f"x{i}",
                category=cat,
                title="t",
                yes_mid=0.5,
                yes_bid=0.49,
                yes_ask=0.51,
                spread=0.02,
                liquidity_usd=500.0,
                volume=100,
                close_time=None,
                fair_p=0.5,
                ev_pct=0.0,
            )
            for i, cat in enumerate(
                ["sports", "sports", "politics", "economics", "weather", "weather", "weather"]
            )
        ]
        counts = summarize_by_category(candidates)
        assert counts["sports"] == 2
        assert counts["politics"] == 1
        assert counts["economics"] == 1
        assert counts["weather"] == 3
