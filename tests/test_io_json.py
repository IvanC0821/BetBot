"""Tests for io_json.py — focused on the E-040 convention-mismatch guard.

E-040 bug: when a judge writes true_probability = P(NO-wins) instead of P(YES),
ingest_picks sees, e.g., true_probability=0.72 for a NO pick, then computes
win_p = 1 − 0.72 = 0.28 (badly wrong) instead of win_p = 0.72 (correct).
The guard at io_json.py ~L219 detects this by comparing win_p vs
our_side_implied_prob: if win_p < 0.20 AND our_side_ip > 0.40, recover by
setting win_p = true_p_yes (i.e. "the specialist meant P(NO wins) directly").
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

from edgefinder.tracker import all_bets


def _write_picks(tmp_path: Path, picks: list) -> Path:
    """Write a minimal judge final-picks JSON that ingest_picks can consume."""
    payload = {
        "judged_at": "2026-06-08T10:00:00Z",
        "picks": picks,
    }
    p = tmp_path / "final-picks.json"
    p.write_text(json.dumps(payload))
    return p


def _base_no_pick(**overrides) -> dict:
    """Return a minimal valid NO pick. Override any field via kwargs."""
    base = {
        "event_id": "KXHIGHTEST-E040",
        "category": "weather",
        "side": "no",
        "title": "Will test high be in range?",
        "yes_ask": 0.27,
        "yes_mid": 0.28,
        "no_ask": 0.70,
        "true_probability": 0.72,          # P(YES) convention — correct
        "our_side_implied_prob": 0.70,
        "confidence": "medium",
        "adjustment_from_market": 0.02,
        "reasoning": "test",
        "key_factors_for_yes": [],
        "key_factors_for_no": [],
        "sources": ["https://example.com"],
        "agent": "kalshi-weather-analyst",
        "recommended_venue": "kalshi",
        "close_time": "2026-06-09T12:00:00Z",
    }
    base.update(overrides)
    return base


class TestE040ConventionGuard:
    """E-040 io_json guard: double-flip auto-recovery on NO picks."""

    def test_normal_no_pick_not_triggered(self, tmp_path):
        """A normal NO pick where win_p = 1 - 0.72 = 0.28 — guard should NOT fire.
        Guard condition: win_p < 0.20 AND our_side_ip > 0.40.
        Here win_p = 1 - 0.72 = 0.28 >= 0.20 → condition false → no recovery."""
        from edgefinder.io_json import ingest_picks

        picks_file = _write_picks(tmp_path, [_base_no_pick()])
        db_path = tmp_path / "test.db"

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = ingest_picks(picks_file, db_path=db_path, validate_with_kalshi=False)

        e040_warns = [w for w in caught if "E-040" in str(w.message)]
        assert len(e040_warns) == 0, "Guard should NOT fire when win_p=0.28 (≥0.20)"

        bets = all_bets(db_path=db_path)
        assert len(bets) == 1
        stored = bets[0]
        # win_p = 1 - 0.72 = 0.28; ev = (1/0.70 * 0.28 - 1)*100 ≈ -60%  (the bet is bad)
        # The guard SHOULD NOT recover here — fair_p should be the computed 0.28
        assert abs(stored["fair_p"] - 0.28) < 0.01, (
            f"fair_p should be 0.28 (no recovery triggered), got {stored['fair_p']}"
        )

    def test_e040_bug_signature_triggers_guard_and_recovers(self, tmp_path):
        """Core E-040 test: specialist writes true_probability = P(NO-wins) = 0.72.
        Ingest normally computes win_p = 1 - 0.72 = 0.28 (wrong), but our_side_ip=0.72.
        Guard detects win_p(0.28) < 0.20? No — 0.28 >= 0.20, so let's use a stronger
        convention mismatch: true_probability = 0.82 → win_p = 0.18 < 0.20, our_side=0.82.
        Guard fires, recovers win_p = 0.82. Stored fair_p should be ~0.82 (positive EV)."""
        from edgefinder.io_json import ingest_picks

        # true_probability=0.82 means specialist wrote P(NO-wins)=82%.
        # Ingest computes win_p = 1 - 0.82 = 0.18 < 0.20 → guard condition met.
        # our_side_implied_prob = 0.82 > 0.40 → guard fires, win_p recovered to 0.82.
        pick = _base_no_pick(
            event_id="KXHIGHTEST-E040-BUG",
            true_probability=0.82,           # specialist wrote P(NO wins) = 82%
            our_side_implied_prob=0.82,       # market also agrees ~82% NO wins
            no_ask=0.15,                      # market NO ask (our entry price)
            yes_ask=0.82,
            yes_mid=0.82,
        )
        picks_file = _write_picks(tmp_path, [pick])
        db_path = tmp_path / "test.db"

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = ingest_picks(picks_file, db_path=db_path, validate_with_kalshi=False)

        # Guard must have fired
        e040_warns = [w for w in caught if "E-040" in str(w.message)]
        assert len(e040_warns) == 1, (
            f"E-040 guard should have fired exactly once; got {len(e040_warns)} warnings"
        )

        bets = all_bets(db_path=db_path)
        assert len(bets) == 1
        stored = bets[0]

        # After recovery: win_p = 0.82 (true_p_yes, which the specialist intended as
        # P(NO-wins)). entry_price = no_ask = 0.15. decimal = 1/0.15 ≈ 6.667.
        # ev_pct = (6.667 * 0.82 - 1) * 100 ≈ +446.7% — massively positive EV pick.
        # Key assertion: fair_p > 0.50 (the bet is POSITIVE, not double-flipped negative).
        assert stored["fair_p"] > 0.50, (
            f"After E-040 recovery, fair_p should be ~0.82 (positive EV); "
            f"got fair_p={stored['fair_p']}, ev_pct={stored['ev_pct']}"
        )
        assert stored["ev_pct"] > 0, (
            f"After E-040 recovery, ev_pct should be positive; got {stored['ev_pct']}"
        )
        # Without the guard, win_p would have been 0.18, giving:
        # ev = (6.667 * 0.18 - 1) * 100 = (1.2 - 1)*100 = +20% — actually positive here
        # because no_ask=0.15 is cheap. The real test is that fair_p is ~0.82 not ~0.18.
        assert abs(stored["fair_p"] - 0.82) < 0.01, (
            f"fair_p should be recovered to 0.82; got {stored['fair_p']}"
        )

    def test_e040_guard_canonical_example(self, tmp_path):
        """Replicates the exact E-040 discovery scenario from run 2026-06-07T203309.
        Specialist emits true_probability=0.956 (P(NO-wins)) for a weather NO.
        Without guard: win_p = 1 - 0.956 = 0.044 → ev ≈ -63.9% (catastrophic).
        With guard: win_p recovered to 0.956 → ev positive (bet is sound)."""
        from edgefinder.io_json import ingest_picks

        # Entry: no_ask = 0.04 (matches the original incident where our price was ~$0.04).
        # decimal = 1/0.04 = 25.  Without guard: ev = (25*0.044-1)*100 = +10% — wait,
        # that's actually positive at this price level. Let's use no_ask=0.25 to replicate
        # the -63.9% scenario: decimal=4.0, win_p_wrong=0.044 → ev=(4*0.044-1)*100=-82.4%.
        pick = _base_no_pick(
            event_id="KXHIGHTEST-E040-CANON",
            true_probability=0.956,          # specialist wrote P(NO wins) = 95.6%
            our_side_implied_prob=0.956,      # market also ~95.6% NO
            no_ask=0.25,                      # entry price for NO side
            yes_ask=0.73,
            yes_mid=0.73,
        )
        picks_file = _write_picks(tmp_path, [pick])
        db_path = tmp_path / "test.db"

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = ingest_picks(picks_file, db_path=db_path, validate_with_kalshi=False)

        e040_warns = [w for w in caught if "E-040" in str(w.message)]
        assert len(e040_warns) == 1, "E-040 guard must fire for win_p=0.044 / our_side_ip=0.956"

        bets = all_bets(db_path=db_path)
        assert len(bets) == 1
        stored = bets[0]

        # Recovered: win_p = 0.956, decimal = 1/0.25 = 4.0
        # ev = (4.0 * 0.956 - 1) * 100 = +282.4%
        assert stored["fair_p"] > 0.90, (
            f"Recovered fair_p should be ~0.956; got {stored['fair_p']}"
        )
        assert stored["ev_pct"] > 0, (
            f"Recovered ev_pct should be positive; got {stored['ev_pct']}"
        )

    def test_guard_does_not_fire_for_yes_picks(self, tmp_path):
        """Guard is NO-side only. A YES pick with low true_probability is not touched."""
        from edgefinder.io_json import ingest_picks

        pick = _base_no_pick(
            event_id="KXHIGHTEST-YES",
            side="yes",
            true_probability=0.15,    # low true_p for YES — not a convention mismatch
            our_side_implied_prob=0.15,
            yes_ask=0.18,
        )
        picks_file = _write_picks(tmp_path, [pick])
        db_path = tmp_path / "test.db"

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = ingest_picks(picks_file, db_path=db_path, validate_with_kalshi=False)

        e040_warns = [w for w in caught if "E-040" in str(w.message)]
        assert len(e040_warns) == 0, "Guard must NOT fire for YES-side picks"

    def test_guard_does_not_fire_when_our_side_ip_low(self, tmp_path):
        """Guard requires our_side_implied_prob > 0.40. If market also prices NO low,
        no mismatch — a genuinely bad NO pick, do not recover."""
        from edgefinder.io_json import ingest_picks

        pick = _base_no_pick(
            event_id="KXHIGHTEST-LOWIP",
            true_probability=0.88,    # win_p = 1-0.88 = 0.12 < 0.20 ...
            our_side_implied_prob=0.12,  # ... but market also says 12% — no mismatch
            no_ask=0.85,
            yes_ask=0.12,
            yes_mid=0.12,
        )
        picks_file = _write_picks(tmp_path, [pick])
        db_path = tmp_path / "test.db"

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = ingest_picks(picks_file, db_path=db_path, validate_with_kalshi=False)

        e040_warns = [w for w in caught if "E-040" in str(w.message)]
        assert len(e040_warns) == 0, (
            "Guard must NOT fire when our_side_implied_prob is also low (no mismatch)"
        )
