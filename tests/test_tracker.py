"""Tests for the bet tracker (add, settle, report aggregation)."""

from __future__ import annotations

from datetime import datetime, UTC

import pytest

from edgefinder.db.store import init_db
from edgefinder.tracker import (
    Bet,
    add_bet,
    all_bets,
    settle_bet,
    weekly_report,
)


@pytest.fixture
def temp_db(tmp_path):
    return tmp_path / "test_edgefinder.db"


def make_bet(**kwargs) -> Bet:
    """Helper: produce a valid Bet with defaults; override via kwargs."""
    defaults = dict(
        category="sports",
        event_id="evt-1",
        market_type="moneyline",
        side="Lakers",
        stake=10.0,
        price_decimal_at_entry=2.0,
        price_implied_p_at_entry=0.5,
        mode="paper",
        book="test",
    )
    defaults.update(kwargs)
    return Bet(**defaults)


class TestAddBet:
    def test_returns_id(self, temp_db):
        bid = add_bet(make_bet(), db_path=temp_db)
        assert isinstance(bid, int) and bid > 0

    def test_multiple_distinct_ids(self, temp_db):
        id1 = add_bet(make_bet(), db_path=temp_db)
        id2 = add_bet(make_bet(), db_path=temp_db)
        assert id1 != id2


class TestSettleBet:
    def test_won_with_clv(self, temp_db):
        bid = add_bet(
            make_bet(price_decimal_at_entry=2.5, price_implied_p_at_entry=0.40),
            db_path=temp_db,
        )
        settle_bet(bid, status="won", payout=25.0, price_implied_p_at_close=0.50, db_path=temp_db)
        bets = all_bets(temp_db)
        b = bets[0]
        assert b["status"] == "won"
        assert b["payout"] == 25.0
        assert b["price_implied_p_at_close"] == 0.50
        assert b["clv_pct"] == pytest.approx(0.25)

    def test_lost_no_clv(self, temp_db):
        bid = add_bet(make_bet(), db_path=temp_db)
        settle_bet(bid, status="lost", payout=0.0, db_path=temp_db)
        b = all_bets(temp_db)[0]
        assert b["status"] == "lost"
        assert b["payout"] == 0.0
        assert b["clv_pct"] is None

    def test_invalid_status_raises(self, temp_db):
        bid = add_bet(make_bet(), db_path=temp_db)
        with pytest.raises(ValueError):
            settle_bet(bid, status="bogus", payout=0.0, db_path=temp_db)

    def test_nonexistent_bet_raises(self, temp_db):
        init_db(temp_db)
        with pytest.raises(ValueError):
            settle_bet(99999, status="won", payout=10.0, db_path=temp_db)


class TestAllBets:
    def test_filter_by_mode(self, temp_db):
        add_bet(make_bet(mode="paper"), db_path=temp_db)
        add_bet(make_bet(mode="real"), db_path=temp_db)
        add_bet(make_bet(mode="paper"), db_path=temp_db)
        assert len(all_bets(temp_db, mode="paper")) == 2
        assert len(all_bets(temp_db, mode="real")) == 1

    def test_filter_by_category(self, temp_db):
        add_bet(make_bet(category="sports"), db_path=temp_db)
        add_bet(make_bet(category="politics"), db_path=temp_db)
        add_bet(make_bet(category="weather"), db_path=temp_db)
        assert len(all_bets(temp_db, category="politics")) == 1
        assert len(all_bets(temp_db)) == 3


class TestWeeklyReport:
    def test_empty(self, temp_db):
        init_db(temp_db)
        stats = weekly_report(temp_db)
        assert stats["total_bets"] == 0
        assert stats["settled_bets"] == 0
        assert stats["total_stake_usd"] == 0
        assert stats["roi_pct"] == 0.0

    def test_two_wins_one_loss(self, temp_db):
        # Each bet: $10 at decimal 2.0 → payout 20 on win
        for outcome, payout in [("won", 20.0), ("won", 20.0), ("lost", 0.0)]:
            bid = add_bet(make_bet(event_id=f"e-{outcome}"), db_path=temp_db)
            settle_bet(bid, status=outcome, payout=payout, db_path=temp_db)
        stats = weekly_report(temp_db)
        assert stats["settled_bets"] == 3
        assert stats["total_stake_usd"] == 30.0
        assert stats["total_payout_usd"] == 40.0
        assert stats["net_usd"] == 10.0
        assert stats["roi_pct"] == pytest.approx(33.333, abs=0.01)
        assert stats["wins"] == 2
        assert stats["losses"] == 1
        assert stats["hit_rate_pct"] == pytest.approx(66.7, abs=0.1)

    def test_pending_excluded_from_settled(self, temp_db):
        bid_pending = add_bet(make_bet(event_id="pending"), db_path=temp_db)
        bid_won = add_bet(make_bet(event_id="won"), db_path=temp_db)
        settle_bet(bid_won, status="won", payout=20.0, db_path=temp_db)
        stats = weekly_report(temp_db)
        assert stats["total_bets"] == 2
        assert stats["settled_bets"] == 1


class TestMarkReflectedGuard:
    """E-052 regression: mark_bets_reflected must NOT stamp pending bets.

    Bet #300 (2026-06-18) was stamped reflected_at two days before it settled,
    so the ``--only-unreflected`` filter silently excluded a winning bet from its
    reflection. Guard: pending ids are skipped (returned in ``skipped_pending``),
    only settled (won/lost/push) ids get reflected_at.
    """

    @staticmethod
    def _reflected_at(db_path, bid):
        import sqlite3

        con = sqlite3.connect(db_path)
        try:
            row = con.execute("SELECT reflected_at FROM bets WHERE id=?", (bid,)).fetchone()
            return row[0] if row else None
        finally:
            con.close()

    def test_pending_bet_is_skipped_not_stamped(self, temp_db):
        from edgefinder.reflect import mark_bets_reflected

        bid_settled = add_bet(make_bet(event_id="settled"), db_path=temp_db)
        settle_bet(bid_settled, status="won", payout=20.0, db_path=temp_db)
        bid_pending = add_bet(make_bet(event_id="still-pending"), db_path=temp_db)  # never settled

        result = mark_bets_reflected([bid_settled, bid_pending], db_path=temp_db)

        assert result["marked"] == 1
        assert result["ids"] == [bid_settled]
        assert result["skipped_pending"] == [bid_pending]
        # DB truth: settled bet stamped, pending bet still NULL (the #300 failure mode)
        assert self._reflected_at(temp_db, bid_settled) is not None
        assert self._reflected_at(temp_db, bid_pending) is None

    def test_settled_bet_is_stamped(self, temp_db):
        from edgefinder.reflect import mark_bets_reflected

        bid = add_bet(make_bet(event_id="lost-1"), db_path=temp_db)
        settle_bet(bid, status="lost", payout=0.0, db_path=temp_db)
        result = mark_bets_reflected([bid], db_path=temp_db)
        assert result["marked"] == 1 and result["skipped_pending"] == []
        assert self._reflected_at(temp_db, bid) is not None

    def test_empty_ids_safe(self, temp_db):
        from edgefinder.reflect import mark_bets_reflected

        result = mark_bets_reflected([], db_path=temp_db)
        assert result == {"marked": 0, "ids": [], "skipped_pending": [], "at": None}
