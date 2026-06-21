"""Tests for no-vig fair-line math."""

from __future__ import annotations

import math

import pytest

from edgefinder.novig import novig_additive, novig_multiplicative, novig_power
from edgefinder.odds import american_to_prob


class TestNovigMultiplicative:
    def test_symmetric_minus_110(self):
        # -110 / -110 → 0.5238 each, total 1.0476 (vig of 4.76%)
        # After novig: 0.5 / 0.5
        p = american_to_prob(-110)
        fair = novig_multiplicative([p, p])
        assert math.isclose(fair[0], 0.5)
        assert math.isclose(fair[1], 0.5)
        assert math.isclose(sum(fair), 1.0)

    def test_lopsided(self):
        # -200 / +180 → 0.6667 / 0.3571, total 1.0238
        p_fav = american_to_prob(-200)
        p_dog = american_to_prob(180)
        fair = novig_multiplicative([p_fav, p_dog])
        assert math.isclose(sum(fair), 1.0)
        assert fair[0] > fair[1]
        assert fair[0] < p_fav  # vig is removed from favorite too

    def test_three_way(self):
        # 3-way soccer-style market with 5% vig
        probs = [0.50, 0.30, 0.25]
        fair = novig_multiplicative(probs)
        assert math.isclose(sum(fair), 1.0)
        # Proportions preserved
        assert math.isclose(fair[0] / fair[1], probs[0] / probs[1])

    def test_low_sum_raises(self):
        # If implied sum is ≤ 1, no vig to remove
        with pytest.raises(ValueError):
            novig_multiplicative([0.4, 0.4])

    def test_invalid_prob_raises(self):
        with pytest.raises(ValueError):
            novig_multiplicative([0.0, 0.6])
        with pytest.raises(ValueError):
            novig_multiplicative([0.5, 1.0])


class TestNovigAdditive:
    def test_symmetric_minus_110(self):
        p = american_to_prob(-110)
        fair = novig_additive([p, p])
        assert math.isclose(fair[0], 0.5)
        assert math.isclose(sum(fair), 1.0)

    def test_three_way(self):
        probs = [0.50, 0.30, 0.25]
        fair = novig_additive(probs)
        assert math.isclose(sum(fair), 1.0)


class TestNovigPower:
    def test_symmetric_minus_110(self):
        p = american_to_prob(-110)
        fair = novig_power([p, p])
        assert math.isclose(sum(fair), 1.0, abs_tol=1e-6)
        assert math.isclose(fair[0], 0.5, abs_tol=1e-4)

    def test_lopsided(self):
        p_fav = american_to_prob(-200)
        p_dog = american_to_prob(180)
        fair = novig_power([p_fav, p_dog])
        assert math.isclose(sum(fair), 1.0, abs_tol=1e-6)


class TestNovigMethodsAgreeOnSymmetric:
    def test_all_three_agree_at_minus_110(self):
        p = american_to_prob(-110)
        m = novig_multiplicative([p, p])
        a = novig_additive([p, p])
        pw = novig_power([p, p])
        assert math.isclose(m[0], 0.5)
        assert math.isclose(a[0], 0.5)
        assert math.isclose(pw[0], 0.5, abs_tol=1e-4)
