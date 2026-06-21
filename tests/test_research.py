"""Tests for the research runner (no live API call)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

from edgefinder.research.runner import (
    ResearchResult,
    _clamp_adjustment,
    _extract_json,
    _cost_usd,
    research_candidate,
)
from edgefinder.scan import Candidate


@pytest.fixture
def make_candidate():
    def _make(**overrides) -> Candidate:
        defaults = dict(
            event_id="KXNBA-26-LAL",
            category="sports",
            title="Lakers ML",
            yes_mid=0.46,
            yes_bid=0.45,
            yes_ask=0.47,
            spread=0.02,
            liquidity_usd=2500.0,
            volume=1000,
            close_time=datetime(2026, 5, 13, 3, 0, tzinfo=timezone.utc),
            fair_p=0.46,
            ev_pct=0.0,
        )
        defaults.update(overrides)
        return Candidate(**defaults)
    return _make


class TestClampAdjustment:
    def test_within_bound(self):
        assert _clamp_adjustment(0.02) == 0.02
        assert _clamp_adjustment(-0.03) == -0.03

    def test_above_clamps(self):
        assert _clamp_adjustment(0.10) == 0.05

    def test_below_clamps(self):
        assert _clamp_adjustment(-0.20) == -0.05


class TestExtractJson:
    def test_pure_json(self):
        parsed = _extract_json('{"a": 1, "b": "x"}')
        assert parsed == {"a": 1, "b": "x"}

    def test_prefixed_prose(self):
        raw = 'Here is the analysis:\n\n{"true_probability": 0.55, "confidence": "medium"}\n\nDone.'
        parsed = _extract_json(raw)
        assert parsed is not None
        assert parsed["true_probability"] == 0.55

    def test_no_json_returns_none(self):
        assert _extract_json("no json here") is None

    def test_malformed_returns_none(self):
        assert _extract_json("{this is not valid}") is None


class TestCostUsd:
    def test_sonnet_cost(self):
        # 1000 input + 500 output tokens at Sonnet pricing ($3/M in, $15/M out)
        # = 0.003 + 0.0075 = 0.0105
        cost = _cost_usd("claude-sonnet-4-6", 1000, 500)
        assert cost == pytest.approx(0.0105)

    def test_haiku_cost(self):
        # 1000 input + 500 output at Haiku pricing ($1/M in, $5/M out)
        # = 0.001 + 0.0025 = 0.0035
        cost = _cost_usd("claude-haiku-4-5", 1000, 500)
        assert cost == pytest.approx(0.0035)


class TestResearchCandidateNoApiKey:
    def test_returns_pending_when_no_key(self, make_candidate, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        cand = make_candidate()
        result = research_candidate(cand)
        assert result.confidence == "pending"
        assert result.adjustment_from_market == 0.0
        assert result.true_probability == cand.yes_mid
        assert "ANTHROPIC_API_KEY" in result.reasoning
