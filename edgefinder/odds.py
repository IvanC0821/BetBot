"""Odds conversions and expected-value math.

Conversions between American odds, decimal odds, and implied probability.
All implied probabilities returned here include the bookmaker's vig.
Use `novig.py` to strip vig and get fair probabilities.
"""

from __future__ import annotations


def american_to_decimal(american: int) -> float:
    """Convert American odds to decimal odds."""
    if american > 0:
        return 1.0 + american / 100.0
    if american < 0:
        return 1.0 + 100.0 / -american
    raise ValueError("American odds cannot be 0")


def decimal_to_american(decimal: float) -> int:
    """Convert decimal odds to American odds (rounded to int)."""
    if decimal <= 1.0:
        raise ValueError(f"Decimal odds must be > 1.0, got {decimal}")
    if decimal >= 2.0:
        return int(round((decimal - 1.0) * 100))
    return int(round(-100.0 / (decimal - 1.0)))


def american_to_prob(american: int) -> float:
    """American odds → implied probability (includes vig)."""
    if american > 0:
        return 100.0 / (american + 100.0)
    if american < 0:
        return -american / (-american + 100.0)
    raise ValueError("American odds cannot be 0")


def decimal_to_prob(decimal: float) -> float:
    """Decimal odds → implied probability (includes vig)."""
    if decimal <= 1.0:
        raise ValueError(f"Decimal odds must be > 1.0, got {decimal}")
    return 1.0 / decimal


def prob_to_decimal(prob: float) -> float:
    """Probability → fair decimal odds."""
    if not 0.0 < prob < 1.0:
        raise ValueError(f"Probability must be in (0, 1), got {prob}")
    return 1.0 / prob


def prob_to_american(prob: float) -> int:
    """Probability → fair American odds."""
    return decimal_to_american(prob_to_decimal(prob))


def compute_ev_pct(true_prob: float, decimal_odds: float) -> float:
    """Expected value as a percentage of stake.

    EV% = (true_prob * decimal_odds - 1) * 100

    A bet with EV > 0 has positive expected value.
    """
    if not 0.0 < true_prob < 1.0:
        raise ValueError(f"true_prob must be in (0, 1), got {true_prob}")
    if decimal_odds <= 1.0:
        raise ValueError(f"decimal_odds must be > 1.0, got {decimal_odds}")
    return (true_prob * decimal_odds - 1.0) * 100.0


def kalshi_price_to_prob(price_dollars: float) -> float:
    """Kalshi contract prices are $0.01 to $0.99 and equal the implied probability directly."""
    if not 0.01 <= price_dollars <= 0.99:
        raise ValueError(f"Kalshi price must be in [$0.01, $0.99], got {price_dollars}")
    return price_dollars


def kalshi_prob_to_decimal_yes(prob: float) -> float:
    """Implied prob → decimal odds for a Yes bet at Kalshi price = prob.

    A Yes contract at $p pays $1 if it resolves Yes. So decimal_odds = 1/p.
    """
    return prob_to_decimal(prob)
