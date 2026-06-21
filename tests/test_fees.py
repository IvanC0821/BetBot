"""Tests for the fee model (edgefinder/fees.py) — 2026-06-09 audit task.

Covers: ceil-to-cent rounding (incl. float-fuzz guard), the Kalshi fee
formula, the zero-fee conventions (polymarket / push / void / unknown book),
the deterministic historical backfill, and the live paths (add_bet populates
fee_est at insert; both settle paths recompute it for the final status).
"""

from __future__ import annotations

import pytest

from edgefinder.db.store import init_db
from edgefinder.fees import backfill_fee_est, ceil_to_cent, estimate_fee, kalshi_fee


class TestCeilToCent:
    def test_exact_cent_not_bumped(self):
        assert ceil_to_cent(0.28) == 0.28

    def test_fractional_cent_rounds_up(self):
        assert ceil_to_cent(0.315) == 0.32
        assert ceil_to_cent(0.021) == 0.03

    def test_float_fuzz_guard(self):
        # 0.07*20*0.5*0.5 floats to 0.35000000000000003 — a naive
        # ceil(x*100) would produce $0.36. Must stay $0.35.
        assert ceil_to_cent(0.07 * 20 * 0.5 * 0.5) == 0.35


class TestKalshiFee:
    def test_even_money(self):
        # C = 10/0.50 = 20 contracts; 0.07·20·0.5·0.5 = 0.35
        assert kalshi_fee(0.50, 10.0) == 0.35

    def test_ceil_applied(self):
        # C = 10/0.55; 0.07·C·0.55·0.45 = 0.315 → $0.32
        assert kalshi_fee(0.55, 10.0) == 0.32

    def test_near_lock_cheap(self):
        # C = 10/0.97; 0.07·C·0.97·0.03 = 0.021 → $0.03
        assert kalshi_fee(0.97, 10.0) == 0.03

    def test_longshot(self):
        # C = 10/0.10 = 100; 0.07·100·0.10·0.90 = 0.63
        assert kalshi_fee(0.10, 10.0) == 0.63

    def test_zero_stake_is_zero_fee(self):
        assert kalshi_fee(0.50, 0.0) == 0.0

    @pytest.mark.parametrize("bad_price", [0.0, 1.0, -0.2, 1.5])
    def test_price_out_of_range_raises(self, bad_price):
        with pytest.raises(ValueError):
            kalshi_fee(bad_price, 10.0)


class TestEstimateFee:
    def test_kalshi_settled_statuses_get_fee(self):
        for status in ("pending", "won", "lost"):
            assert estimate_fee("kalshi", 0.50, 10.0, status) == 0.35

    def test_polymarket_zero(self):
        assert estimate_fee("polymarket", 0.50, 10.0, "won") == 0.0

    def test_push_and_void_zero(self):
        assert estimate_fee("kalshi", 0.50, 10.0, "push") == 0.0
        assert estimate_fee("kalshi", 0.50, 10.0, "void") == 0.0

    def test_unknown_book_zero(self):
        assert estimate_fee("test", 0.50, 10.0, "won") == 0.0

    def test_none_book_treated_as_kalshi(self):
        assert estimate_fee(None, 0.50, 10.0, "won") == 0.35

    def test_degenerate_inputs_zero_not_raise(self):
        # Total function for the backfill sweep — never raises.
        assert estimate_fee("kalshi", None, 10.0, "won") == 0.0
        assert estimate_fee("kalshi", 1.0, 10.0, "won") == 0.0
        assert estimate_fee("kalshi", 0.50, None, "won") == 0.0


# ── backfill + live-path integration ─────────────────────────────────────────

import sqlite3


def _insert_raw(db_path, **ov):
    """Insert a row directly (bypassing add_bet) so fee_est stays NULL —
    simulates a pre-migration historical row."""
    d = dict(category="weather", event_id="KXHIGHCHI-26MAY20-B61.5",
             market_type="binary", side="no", stake=10.0,
             placed_at="2026-05-20T19:00:00+00:00",
             price_decimal_at_entry=2.0, price_implied_p_at_entry=0.50,
             status="won", payout=20.0, mode="paper", book="kalshi",
             duplicate=0)
    d.update(ov)
    conn = sqlite3.connect(db_path)
    cols = ",".join(d.keys())
    ph = ",".join("?" * len(d))
    conn.execute(f"INSERT INTO bets ({cols}) VALUES ({ph})", tuple(d.values()))
    conn.commit()
    conn.close()


def _fee_by_event(db_path) -> dict:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    out = {r["event_id"]: r["fee_est"] for r in conn.execute(
        "SELECT event_id, fee_est FROM bets")}
    conn.close()
    return out


class TestBackfill:
    def test_backfill_deterministic_by_book_status(self, tmp_path):
        db = tmp_path / "t.db"
        init_db(db)
        _insert_raw(db, event_id="k-won", book="kalshi", status="won",
                    price_implied_p_at_entry=0.50)
        _insert_raw(db, event_id="k-push", book="kalshi", status="push",
                    payout=10.0)
        _insert_raw(db, event_id="k-pending", book="kalshi", status="pending",
                    payout=None)
        _insert_raw(db, event_id="pm-won", book="polymarket", status="won")
        result = backfill_fee_est(db)
        assert result["updated"] == 4
        fees = _fee_by_event(db)
        assert fees["k-won"] == 0.35
        assert fees["k-push"] == 0.0
        assert fees["k-pending"] == 0.35
        assert fees["pm-won"] == 0.0

    def test_only_missing_skips_populated(self, tmp_path):
        db = tmp_path / "t.db"
        init_db(db)
        _insert_raw(db, event_id="k-won", fee_est=9.99)  # already set
        _insert_raw(db, event_id="k-null")
        result = backfill_fee_est(db, only_missing=True)
        assert result["updated"] == 1
        fees = _fee_by_event(db)
        assert fees["k-won"] == 9.99  # untouched
        assert fees["k-null"] == 0.35


class TestLivePaths:
    def test_add_bet_populates_fee_est(self, tmp_path):
        from edgefinder.tracker import Bet, add_bet, all_bets
        db = tmp_path / "t.db"
        bid = add_bet(Bet(category="sports", event_id="e1", market_type="binary",
                          side="yes", stake=10.0, price_decimal_at_entry=2.0,
                          price_implied_p_at_entry=0.50, book="kalshi"),
                      db_path=db)
        row = [b for b in all_bets(db) if b["id"] == bid][0]
        assert row["fee_est"] == 0.35

    def test_add_bet_polymarket_zero_fee(self, tmp_path):
        from edgefinder.tracker import Bet, add_bet, all_bets
        db = tmp_path / "t.db"
        bid = add_bet(Bet(category="sports", event_id="e2", market_type="binary",
                          side="yes", stake=10.0, price_decimal_at_entry=2.0,
                          price_implied_p_at_entry=0.50, book="polymarket"),
                      db_path=db)
        row = [b for b in all_bets(db) if b["id"] == bid][0]
        assert row["fee_est"] == 0.0

    def test_settle_bet_push_zeroes_fee(self, tmp_path):
        from edgefinder.tracker import Bet, add_bet, all_bets, settle_bet
        db = tmp_path / "t.db"
        bid = add_bet(Bet(category="sports", event_id="e3", market_type="binary",
                          side="yes", stake=10.0, price_decimal_at_entry=2.0,
                          price_implied_p_at_entry=0.50, book="kalshi"),
                      db_path=db)
        settle_bet(bid, status="push", payout=10.0, db_path=db)
        row = [b for b in all_bets(db) if b["id"] == bid][0]
        assert row["fee_est"] == 0.0

    def test_settle_with_outcome_sets_fee(self, tmp_path):
        from edgefinder.reflect import settle_with_outcome
        from edgefinder.tracker import Bet, add_bet, all_bets
        db = tmp_path / "t.db"
        bid = add_bet(Bet(category="sports", event_id="e4", market_type="binary",
                          side="yes", stake=10.0, price_decimal_at_entry=2.0,
                          price_implied_p_at_entry=0.50, book="kalshi"),
                      db_path=db)
        result = settle_with_outcome(bid, "won", db_path=db)
        assert result["fee_est"] == 0.35
        row = [b for b in all_bets(db) if b["id"] == bid][0]
        assert row["fee_est"] == 0.35
        # Net P/L convention: net = payout − stake − fee_est
        assert row["payout"] - row["stake"] - row["fee_est"] == pytest.approx(9.65)
