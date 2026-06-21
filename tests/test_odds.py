"""Tests for odds conversions and EV math."""

from __future__ import annotations

import math

import pytest

from edgefinder.odds import (
    american_to_decimal,
    american_to_prob,
    compute_ev_pct,
    decimal_to_american,
    decimal_to_prob,
    kalshi_price_to_prob,
    prob_to_american,
    prob_to_decimal,
)


class TestAmericanToDecimal:
    def test_plus_money(self):
        assert math.isclose(american_to_decimal(100), 2.0)
        assert math.isclose(american_to_decimal(200), 3.0)
        assert math.isclose(american_to_decimal(150), 2.5)

    def test_minus_money(self):
        assert math.isclose(american_to_decimal(-100), 2.0)
        assert math.isclose(american_to_decimal(-200), 1.5)
        assert math.isclose(american_to_decimal(-110), 1.9090909, abs_tol=1e-5)

    def test_zero_raises(self):
        with pytest.raises(ValueError):
            american_to_decimal(0)


class TestDecimalToAmerican:
    def test_plus_money(self):
        assert decimal_to_american(2.0) == 100
        assert decimal_to_american(3.0) == 200
        assert decimal_to_american(2.5) == 150

    def test_minus_money(self):
        assert decimal_to_american(1.5) == -200
        assert decimal_to_american(1.9090909) == -110

    def test_invalid_raises(self):
        with pytest.raises(ValueError):
            decimal_to_american(1.0)
        with pytest.raises(ValueError):
            decimal_to_american(0.5)


class TestAmericanToProb:
    def test_plus_money(self):
        assert math.isclose(american_to_prob(100), 0.5)
        assert math.isclose(american_to_prob(200), 1 / 3)

    def test_minus_money(self):
        assert math.isclose(american_to_prob(-100), 0.5)
        assert math.isclose(american_to_prob(-110), 0.5238095, abs_tol=1e-5)
        assert math.isclose(american_to_prob(-200), 2 / 3)


class TestRoundTrip:
    def test_prob_decimal_roundtrip(self):
        for prob in [0.1, 0.25, 0.5, 0.75, 0.9]:
            assert math.isclose(decimal_to_prob(prob_to_decimal(prob)), prob, abs_tol=1e-12)

    def test_prob_american_roundtrip_for_clean_values(self):
        # +100, +200, -200 roundtrip cleanly
        for american in [100, 200, -200, 150, -150]:
            p = american_to_prob(american)
            assert prob_to_american(p) == american


class TestComputeEvPct:
    def test_positive_ev(self):
        # Bet at decimal 2.0 (50% implied) when true prob is 60%
        # EV% = (0.6 * 2.0 - 1) * 100 = 20%
        assert math.isclose(compute_ev_pct(0.60, 2.0), 20.0)

    def test_negative_ev(self):
        # Bet at decimal 2.0 when true prob is 40%
        # EV% = -20%
        assert math.isclose(compute_ev_pct(0.40, 2.0), -20.0)

    def test_zero_ev_at_fair(self):
        assert math.isclose(compute_ev_pct(0.50, 2.0), 0.0)

    def test_invalid_prob_raises(self):
        with pytest.raises(ValueError):
            compute_ev_pct(0.0, 2.0)
        with pytest.raises(ValueError):
            compute_ev_pct(1.0, 2.0)

    def test_invalid_decimal_raises(self):
        with pytest.raises(ValueError):
            compute_ev_pct(0.5, 1.0)


class TestKalshi:
    def test_price_equals_prob(self):
        assert kalshi_price_to_prob(0.40) == 0.40
        assert kalshi_price_to_prob(0.99) == 0.99

    def test_out_of_range_raises(self):
        with pytest.raises(ValueError):
            kalshi_price_to_prob(0.0)
        with pytest.raises(ValueError):
            kalshi_price_to_prob(1.0)
