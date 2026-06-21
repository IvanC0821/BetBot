"""Tests for Closing Line Value math."""

from __future__ import annotations

import math

import pytest

from edgefinder.clv import compute_clv


class TestComputeClv:
    def test_positive_clv(self):
        # Bet at 40%, close at 50% — market moved toward our entry, +CLV
        assert math.isclose(compute_clv(0.40, 0.50), 0.25)

    def test_negative_clv(self):
        # Bet at 50%, close at 40% — market moved against us
        assert math.isclose(compute_clv(0.50, 0.40), -0.20)

    def test_zero_clv(self):
        assert math.isclose(compute_clv(0.50, 0.50), 0.0)

    def test_invalid_entry_raises(self):
        with pytest.raises(ValueError):
            compute_clv(0.0, 0.5)
        with pytest.raises(ValueError):
            compute_clv(1.0, 0.5)

    def test_invalid_close_raises(self):
        with pytest.raises(ValueError):
            compute_clv(0.5, 0.0)
        with pytest.raises(ValueError):
            compute_clv(0.5, 1.0)

    def test_kalshi_yes_better_entry(self):
        # Bought Yes at $0.40, market closed at $0.50: +CLV
        assert compute_clv(0.40, 0.50) > 0

    def test_kalshi_no_better_entry(self):
        # Bought No at $0.60 (= shorted Yes at 60%), close at Yes 50%
        # The OUTCOME we bet on (No) has prob 1-p. So p_at_entry for No = 0.40,
        # p_at_close for No = 0.50. CLV = +25%.
        # i.e., we frame the bet from the side we took.
        # Caller is responsible for the prob-of-our-side framing.
        clv = compute_clv(0.40, 0.50)
        assert clv > 0
