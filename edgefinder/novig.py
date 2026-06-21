"""No-vig fair-line math.

Three standard methods to remove bookmaker vig and recover fair probabilities:
- multiplicative (default): divide each implied prob by the sum
- additive: subtract evenly distributed excess from each
- power: raise each prob to a common exponent k such that the sum is 1

All three should agree on symmetric markets (-110/-110). They diverge on
lopsided markets — multiplicative is the most widely cited default.
"""

from __future__ import annotations


def novig_multiplicative(implied_probs: list[float]) -> list[float]:
    """Multiplicative no-vig: each probability divided by the sum.

    Standard method, works for any number of outcomes.
    """
    if not implied_probs:
        raise ValueError("Empty probability list")
    for p in implied_probs:
        if not 0.0 < p < 1.0:
            raise ValueError(f"All probabilities must be in (0, 1): {implied_probs}")
    total = sum(implied_probs)
    if total <= 1.0:
        raise ValueError(
            f"Sum of vigged probabilities must exceed 1.0 to remove vig; got {total}"
        )
    return [p / total for p in implied_probs]


def novig_additive(implied_probs: list[float]) -> list[float]:
    """Additive no-vig: subtract evenly distributed excess from each."""
    if not implied_probs:
        raise ValueError("Empty probability list")
    for p in implied_probs:
        if not 0.0 < p < 1.0:
            raise ValueError(f"All probabilities must be in (0, 1): {implied_probs}")
    n = len(implied_probs)
    total = sum(implied_probs)
    if total <= 1.0:
        raise ValueError(
            f"Sum of vigged probabilities must exceed 1.0 to remove vig; got {total}"
        )
    excess_per = (total - 1.0) / n
    fair = [p - excess_per for p in implied_probs]
    if any(p <= 0.0 for p in fair):
        raise ValueError(f"Additive novig produced non-positive probability: {fair}")
    return fair


def novig_power(implied_probs: list[float], precision: float = 1e-9) -> list[float]:
    """Power no-vig: raise each probability to a common exponent k such that sum = 1.

    Uses bisection over k to find the value where sum(p_i ** k) = 1.
    """
    if not implied_probs:
        raise ValueError("Empty probability list")
    for p in implied_probs:
        if not 0.0 < p < 1.0:
            raise ValueError(f"All probabilities must be in (0, 1): {implied_probs}")
    total = sum(implied_probs)
    if total <= 1.0:
        raise ValueError(
            f"Sum of vigged probabilities must exceed 1.0 to remove vig; got {total}"
        )

    def total_at_k(k: float) -> float:
        return sum(p**k for p in implied_probs)

    lo, hi = 1.0, 10.0
    # If sum > 1, we need k > 1 to shrink probs. Expand hi until sum < 1.
    iterations = 0
    while total_at_k(hi) > 1.0:
        hi *= 2.0
        iterations += 1
        if iterations > 50:
            raise ValueError("Power novig failed to bracket solution")

    while hi - lo > precision:
        mid = (lo + hi) / 2.0
        if total_at_k(mid) > 1.0:
            lo = mid
        else:
            hi = mid

    k = (lo + hi) / 2.0
    return [p**k for p in implied_probs]
