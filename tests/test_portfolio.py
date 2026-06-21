"""portfolio_view settled-count unification (E-028 fix, closes Issue
2026-06-08-01): portfolio, analytics, and reflection must report ONE settled
definition — pre_settle_drop rows never count as settled anywhere."""

from __future__ import annotations

import sqlite3

from edgefinder.db.store import init_db
from edgefinder.portfolio import portfolio_view
from edgefinder.reflect import outcomes_summary


def _insert(db_path, **ov):
    d = dict(category="weather", event_id="evt", market_type="binary",
             side="no", stake=10.0, placed_at="2026-05-20T19:00:00+00:00",
             price_decimal_at_entry=2.0, price_implied_p_at_entry=0.50,
             status="won", payout=20.0, mode="paper", book="kalshi",
             duplicate=0, settled_at="2026-05-21T06:00:00+00:00")
    d.update(ov)
    conn = sqlite3.connect(db_path)
    cols = ",".join(d.keys())
    ph = ",".join("?" * len(d))
    conn.execute(f"INSERT INTO bets ({cols}) VALUES ({ph})", tuple(d.values()))
    conn.commit()
    conn.close()


def test_portfolio_view_excludes_pre_settle_drop(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    _insert(db, event_id="normal-win", status="won", payout=20.0)
    _insert(db, event_id="dropped-loss", status="lost", payout=0.0,
            archived=1, archive_reason="pre_settle_drop")
    pv = portfolio_view(db_path=db)
    assert pv["totals"]["settled_count"] == 1
    assert pv["totals"]["wins"] == 1
    assert pv["totals"]["losses"] == 0, "pre_settle_drop loss must not count"
    assert {s["event_id"] for s in pv["settled"]} == {"normal-win"}
    # Net must not be deflated by the dropped bet's stake.
    assert pv["totals"]["net_settled"] == 10.0


def test_portfolio_view_settled_matches_outcomes_summary(tmp_path):
    """The unified settled-count definition: portfolio == outcomes summary."""
    db = tmp_path / "t.db"
    init_db(db)
    _insert(db, event_id="w1", status="won")
    _insert(db, event_id="l1", status="lost", payout=0.0)
    _insert(db, event_id="p1", status="push", payout=10.0)
    _insert(db, event_id="drop1", status="won",
            archived=1, archive_reason="pre_settle_drop")
    _insert(db, event_id="drop2", status="lost", payout=0.0,
            archived=1, archive_reason="pre_settle_drop")
    pv = portfolio_view(db_path=db)["totals"]
    oc = outcomes_summary(db_path=db)
    assert pv["settled_count"] == oc["settled_count"] == 3
    assert pv["wins"] == oc["wins"] == 1
    assert pv["losses"] == oc["losses"] == 1


def test_portfolio_view_drop_still_visible_in_archived_group(tmp_path):
    """The dropped row stays auditable in inactive_archived — excluded from
    settled stats, not hidden from the audit view."""
    db = tmp_path / "t.db"
    init_db(db)
    _insert(db, event_id="dropped-loss", status="lost", payout=0.0,
            archived=1, archive_reason="pre_settle_drop")
    pv = portfolio_view(db_path=db)
    assert pv["totals"]["settled_count"] == 0
    assert {b["event_id"] for b in pv["inactive_archived"]} == {"dropped-loss"}
