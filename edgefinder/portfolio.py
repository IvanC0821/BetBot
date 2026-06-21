"""Portfolio view + archive operations for the bet tracker.

`/kalshireflect` and `/kalshidaily` both need to show bets grouped by
state (active vs archived vs settled) with the exact Kalshi question
text so the user can find each market on the Kalshi site.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, UTC
from pathlib import Path
from typing import Any

import httpx

from .db.store import get_connection, init_db, transaction
from .tracker import DEFAULT_DB

KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_WEB = "https://kalshi.com/markets"
USER_AGENT = "EdgeFinder/0.1 (portfolio sync)"


def archive_all_pending(
    *,
    db_path: Path = DEFAULT_DB,
    mode: str = "paper",
    keep_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Archive every pending bet in `mode`, optionally KEEPING a list of IDs active.

    Used by /kalshidaily to wipe yesterday's stale picks before logging today's
    top 5 — Ivan's workflow is 'one /kalshidaily = the active 5, everything
    else is archived.'
    """
    init_db(db_path)
    keep = set(keep_ids or [])
    with transaction(db_path) as conn:
        rows = conn.execute(
            "SELECT id FROM bets WHERE mode = ? AND status = 'pending' AND archived = 0",
            (mode,),
        ).fetchall()
        ids = [r["id"] for r in rows if r["id"] not in keep]
        if ids:
            placeholders = ",".join("?" * len(ids))
            conn.execute(
                f"UPDATE bets SET archived = 1 WHERE id IN ({placeholders})",
                ids,
            )
    return {"archived_count": len(ids), "archived_ids": sorted(ids), "kept_ids": sorted(keep)}


def archive_long_term(
    *,
    db_path: Path = DEFAULT_DB,
    days_threshold: int = 7,
    mode: str = "paper",
) -> dict[str, Any]:
    """Mark any pending bet whose close_time is more than `days_threshold`
    days out as archived=1. Returns counts + list of archived bets."""
    init_db(db_path)
    cutoff = (datetime.now(UTC) + timedelta(days=days_threshold)).isoformat()

    with transaction(db_path) as conn:
        # Pending bets with close_time beyond cutoff
        far = conn.execute(
            """SELECT id, event_id, category, title, close_time
                 FROM bets
                WHERE mode = ? AND status = 'pending' AND archived = 0
                  AND close_time IS NOT NULL AND close_time > ?""",
            (mode, cutoff),
        ).fetchall()
        # Also archive pending bets with NO close_time (they've been there
        # since before we started tracking close_time — usually long-dated).
        # ONLY if their event_id ticker pattern suggests a year ≥ 2027.
        no_close = conn.execute(
            """SELECT id, event_id, category, title, close_time
                 FROM bets
                WHERE mode = ? AND status = 'pending' AND archived = 0
                  AND close_time IS NULL""",
            (mode,),
        ).fetchall()

        ids_to_archive: list[int] = [r["id"] for r in far]
        for r in no_close:
            # Heuristic: Kalshi tickers usually contain a 2-digit year (e.g. 26, 27, 28, 30)
            tk = r["event_id"] or ""
            # If we see a year >= 27 in the ticker, archive it
            if any(f"-{y}" in tk or f"{y}JAN" in tk or f"{y}MAY" in tk for y in (27, 28, 29, 30, 31, 35, 40, 45, 50)):
                ids_to_archive.append(r["id"])

        if ids_to_archive:
            placeholders = ",".join("?" * len(ids_to_archive))
            conn.execute(
                f"UPDATE bets SET archived = 1 WHERE id IN ({placeholders})",
                ids_to_archive,
            )

    return {
        "archived_count": len(ids_to_archive),
        "cutoff_iso": cutoff,
        "days_threshold": days_threshold,
        "archived_ids": sorted(ids_to_archive),
    }


def backfill_bet_meta(
    *,
    db_path: Path = DEFAULT_DB,
    only_missing: bool = True,
) -> dict[str, Any]:
    """Hit Kalshi's public API for each bet's event_id to fill in
    title + close_time on rows that don't have them yet."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        if only_missing:
            rows = conn.execute(
                "SELECT id, event_id, title, close_time FROM bets "
                "WHERE title IS NULL OR title = '' OR close_time IS NULL"
            ).fetchall()
        else:
            rows = conn.execute("SELECT id, event_id, title, close_time FROM bets").fetchall()
    finally:
        conn.close()

    if not rows:
        return {"fetched": 0, "updated": 0, "failed": 0}

    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    updated = 0
    failed = 0
    with httpx.Client(timeout=10.0, headers=headers) as client:
        for r in rows:
            try:
                resp = client.get(f"{KALSHI_API}/markets/{r['event_id']}")
                if resp.status_code != 200:
                    failed += 1
                    continue
                m = resp.json().get("market", {})
                title = m.get("title", "") or m.get("yes_sub_title", "")
                close_time = m.get("close_time")
                # Convert "2026-05-13T05:00:00Z" → ISO
                with transaction(db_path) as txconn:
                    txconn.execute(
                        "UPDATE bets SET title = ?, close_time = ? WHERE id = ?",
                        (title, close_time, r["id"]),
                    )
                updated += 1
            except Exception:
                failed += 1
    return {"fetched": len(rows), "updated": updated, "failed": failed}


def kalshi_search_url(event_id: str) -> str:
    """Best-effort Kalshi web URL — the search page with the ticker."""
    return f"https://kalshi.com/markets?search={event_id}"


def portfolio_view(
    *,
    db_path: Path = DEFAULT_DB,
    mode: str = "paper",
    include_duplicates: bool = False,
    include_hypothesis: bool = False,
) -> dict[str, Any]:
    """Return a structured view of the user's portfolio.

    Three groups:
    - active: pending, not archived, close_time within 7 days (or unknown)
    - inactive_archived: pending, archived=1 (long-dated)
    - settled: status in won/lost/push/void

    Each settled bet has W/L info + payout. Settled bets are also grouped
    by category and by win/loss for the reflection view.

    By default, rows flagged duplicate=1 (same event+side as an earlier bet)
    are excluded from settled stats so hit-rate / net reflect unique trials.
    Pass include_duplicates=True for the full audit view.

    By default, rows with `hypothesis_id IS NOT NULL` are excluded from ALL
    three groups so the main paper-sim stats reflect only main bets (Ivan
    2026-05-17: hypothesis tests should not pollute main P/L). Pass
    include_hypothesis=True for the combined audit view.
    """
    init_db(db_path)
    conn = get_connection(db_path)
    dup_filter = "" if include_duplicates else " AND duplicate = 0"
    hyp_filter = "" if include_hypothesis else " AND hypothesis_id IS NULL"
    try:
        active = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM bets WHERE mode = ? AND status = 'pending' AND archived = 0"
                f"{hyp_filter} "
                "ORDER BY close_time NULLS LAST, id",
                (mode,),
            ).fetchall()
        ]
        archived = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM bets WHERE mode = ? AND archived = 1{hyp_filter} ORDER BY id",
                (mode,),
            ).fetchall()
        ]
        settled = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM bets WHERE mode = ? AND status IN ('won','lost','push','void')"
                f"{dup_filter}{hyp_filter}"
                # E-028 (closes Issue 2026-06-08-01): exclude deliberately-
                # dropped bets settled for informational purposes only — the
                # SAME predicate as analytics.py::compute_analytics and
                # reflect.py::outcomes_summary, so portfolio, analytics, and
                # reflection report ONE settled-count definition. A
                # pre_settle_drop row must never enter settled stats
                # regardless of its `archived` flag.
                " AND COALESCE(archive_reason, '') != 'pre_settle_drop' "
                "ORDER BY settled_at DESC, id DESC",
                (mode,),
            ).fetchall()
        ]
    finally:
        conn.close()

    settled_wins = [s for s in settled if s["status"] == "won"]
    settled_losses = [s for s in settled if s["status"] == "lost"]
    settled_other = [s for s in settled if s["status"] in ("push", "void")]

    stake_settled = sum(s["stake"] for s in settled)
    payout_settled = sum((s["payout"] or 0.0) for s in settled)
    net_settled = payout_settled - stake_settled
    hit_rate = (
        len(settled_wins) / (len(settled_wins) + len(settled_losses)) * 100.0
        if (settled_wins or settled_losses)
        else 0.0
    )

    by_cat: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "wins": 0, "losses": 0, "stake": 0.0, "payout": 0.0}
    )
    for s in settled:
        c = s["category"]
        by_cat[c]["n"] += 1
        if s["status"] == "won":
            by_cat[c]["wins"] += 1
        elif s["status"] == "lost":
            by_cat[c]["losses"] += 1
        by_cat[c]["stake"] += s["stake"]
        by_cat[c]["payout"] += s["payout"] or 0.0

    return {
        "active": active,
        "inactive_archived": archived,
        "settled": settled,
        "settled_wins": settled_wins,
        "settled_losses": settled_losses,
        "settled_other": settled_other,
        "totals": {
            "active_count": len(active),
            "archived_count": len(archived),
            "settled_count": len(settled),
            "wins": len(settled_wins),
            "losses": len(settled_losses),
            "stake_settled": round(stake_settled, 2),
            "payout_settled": round(payout_settled, 2),
            "net_settled": round(net_settled, 2),
            "hit_rate_pct": round(hit_rate, 1),
        },
        "by_category": dict(by_cat),
    }
