"""Reflection helpers — settle pending bets and compute outcome stats.

Used by the /kalshireflect slash command to:
1. List pending paper bets that the user can score after Kalshi resolves them.
2. Settle each bet with the actual outcome (won / lost / push / void),
   auto-computing payout from the decimal odds we logged at entry.
3. Aggregate hit rate / ROI / CLV across dimensions (category, confidence,
   side, agent) so the reflection agent has structured signal to learn from.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from .clv import compute_clv
from .db.store import get_connection, init_db, transaction
from .fees import estimate_fee
from .tracker import DEFAULT_DB


def list_pending(
    *,
    db_path: Path = DEFAULT_DB,
    mode: str = "paper",
) -> list[dict[str, Any]]:
    """Return pending bets as JSON-friendly dicts."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM bets WHERE mode = ? AND status = 'pending' ORDER BY id",
            (mode,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def settle_with_outcome(
    bet_id: int,
    outcome: str,
    *,
    price_implied_p_at_close: float | None = None,
    db_path: Path = DEFAULT_DB,
) -> dict[str, Any]:
    """Settle a bet by outcome and auto-compute payout from the logged decimal odds.

    Payout rules (Kalshi-style):
    - won  → payout = stake × decimal_at_entry
    - lost → payout = 0
    - push → payout = stake (refund)
    - void → payout = stake (refund)
    """
    if outcome not in ("won", "lost", "push", "void"):
        raise ValueError(f"Invalid outcome: {outcome}")

    with transaction(db_path) as conn:
        row = conn.execute("SELECT * FROM bets WHERE id = ?", (bet_id,)).fetchone()
        if row is None:
            raise ValueError(f"Bet {bet_id} not found")

        stake = row["stake"]
        decimal_at_entry = row["price_decimal_at_entry"]
        entry_p = row["price_implied_p_at_entry"]

        if outcome == "won":
            payout = stake * decimal_at_entry
        elif outcome == "lost":
            payout = 0.0
        else:  # push or void
            payout = stake

        clv_pct = None
        if price_implied_p_at_close is not None:
            clv_pct = compute_clv(entry_p, price_implied_p_at_close)

        # Recompute fee_est for the final status: push/void → 0.0; won/lost
        # keep the entry-time kalshi fee. Mirrors tracker.py::settle_bet so
        # both settle paths stay consistent with fees.backfill_fee_est.
        fee_est = estimate_fee(row["book"], entry_p, stake, outcome)

        # Only auto-unarchive on settle when archive_reason indicates a display
        # bug (E-007). Pre-settle drops (archive_reason='pre_settle_drop') stay
        # archived even after settle — we decided NOT to bet; settlement is
        # informational only and must not re-surface the row into the Ledger or
        # analytics. Legacy NULL treated as 'display_bug' for backward compat.
        # This mirrors tracker.py::settle_bet (change-2026-05-27-03); the cron's
        # check-resolved path + the manual `settle` CLI both route here, so the
        # conditional MUST live on this path too (E-028 fix, 2026-05-28).
        conn.execute(
            """UPDATE bets SET
                status = ?, settled_at = ?, payout = ?,
                price_implied_p_at_close = ?, clv_pct = ?, fee_est = ?,
                archived = CASE
                    WHEN archive_reason = 'pre_settle_drop' THEN archived
                    ELSE 0
                END
                WHERE id = ?""",
            (
                outcome,
                datetime.now(UTC).isoformat(),
                payout,
                price_implied_p_at_close,
                clv_pct,
                fee_est,
                bet_id,
            ),
        )

        result = {
            "bet_id": bet_id,
            "outcome": outcome,
            "stake": stake,
            "payout": payout,
            "net": payout - stake,
            "clv_pct": clv_pct,
            "fee_est": fee_est,
        }
    # Sync the vault ledger after settling (best-effort).
    try:
        from .vault import vault_sync_from_db
        vault_sync_from_db(db_path)
    except Exception as e:
        print(f"[warn] vault sync failed after settle: {e}")
    return result


def outcomes_summary(
    *,
    db_path: Path = DEFAULT_DB,
    mode: str = "paper",
    since_id: int | None = None,
    only_unreflected: bool = False,
    include_duplicates: bool = False,
    include_hypothesis: bool = False,
    hypothesis_only: bool = False,
) -> dict[str, Any]:
    """Aggregate settled-bet outcomes for reflection analysis.

    Returns counts and P/L broken down by category, confidence (from
    research_summary heuristic), side, and overall.

    If only_unreflected=True, only includes bets where reflected_at IS NULL
    (haven't been processed by /kalshireflect yet).

    By default, rows flagged duplicate=1 (same event+side as an earlier bet)
    are excluded so stats reflect unique trials, not pile-up. Pass
    include_duplicates=True for audit views.

    By default, rows with `hypothesis_id IS NOT NULL` are excluded so main
    stats reflect only main paper bets (Ivan 2026-05-17 — hypothesis tests
    have their own ledger). Pass include_hypothesis=True for combined view,
    or hypothesis_only=True for hypothesis-only stats (used by /betreflect
    when reflecting on the hypothesis pool separately).
    """
    if include_hypothesis and hypothesis_only:
        raise ValueError("include_hypothesis and hypothesis_only are mutually exclusive")
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        sql = (
            "SELECT * FROM bets WHERE mode = ? AND status IN "
            "('won', 'lost', 'push', 'void')"
            # Exclude deliberately-dropped bets settled for informational
            # purposes only. pre_settle_drop rows must not enter outcomes
            # stats regardless of their `archived` flag (E-028 fix,
            # 2026-05-28 — mirrors the analytics.py filter).
            " AND COALESCE(archive_reason, '') != 'pre_settle_drop'"
        )
        params: list = [mode]
        if not include_duplicates:
            sql += " AND duplicate = 0"
        if hypothesis_only:
            sql += " AND hypothesis_id IS NOT NULL"
        elif not include_hypothesis:
            sql += " AND hypothesis_id IS NULL"
        if only_unreflected:
            sql += " AND (reflected_at IS NULL OR reflected_at = '')"
        if since_id is not None:
            sql += " AND id >= ?"
            params.append(since_id)
        sql += " ORDER BY id"
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()

    overall_settled = len(rows)
    wins = sum(1 for r in rows if r["status"] == "won")
    losses = sum(1 for r in rows if r["status"] == "lost")
    pushes = sum(1 for r in rows if r["status"] in ("push", "void"))
    stake_total = sum(r["stake"] for r in rows)
    payout_total = sum((r["payout"] or 0.0) for r in rows)
    net = payout_total - stake_total
    roi_pct = (net / stake_total * 100.0) if stake_total > 0 else 0.0
    hit_rate = (wins / (wins + losses) * 100.0) if (wins + losses) > 0 else 0.0

    by_category: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "wins": 0, "losses": 0, "stake": 0.0, "payout": 0.0}
    )
    by_side: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "wins": 0, "losses": 0, "stake": 0.0, "payout": 0.0}
    )
    for r in rows:
        cat = r["category"]
        side = r["side"]
        for bucket, key in [(by_category, cat), (by_side, side)]:
            bucket[key]["n"] += 1
            if r["status"] == "won":
                bucket[key]["wins"] += 1
            elif r["status"] == "lost":
                bucket[key]["losses"] += 1
            bucket[key]["stake"] += r["stake"]
            bucket[key]["payout"] += r["payout"] or 0.0

    return {
        "settled_count": overall_settled,
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "stake_total": round(stake_total, 2),
        "payout_total": round(payout_total, 2),
        "net": round(net, 2),
        "roi_pct": round(roi_pct, 3),
        "hit_rate_pct": round(hit_rate, 1),
        "by_category": dict(by_category),
        "by_side": dict(by_side),
        "settled_bets": rows,
    }


def pending_as_json(*, db_path: Path = DEFAULT_DB, mode: str = "paper") -> str:
    return json.dumps(list_pending(db_path=db_path, mode=mode), indent=2, default=str)


def mark_bets_reflected(
    bet_ids: list[int],
    *,
    db_path: Path = DEFAULT_DB,
) -> dict[str, Any]:
    """Mark a batch of bets as 'reflected_at = now' so future /betreflect
    runs skip them. Idempotent — re-running won't double-count.

    Guard (E-052, 2026-06-18): only SETTLED bets (status in won/lost/push) may be
    stamped reflected_at. A pending bet passed in here is SKIPPED, not stamped, and
    returned in ``skipped_pending``. Stamping a still-pending bet (bet #300 was
    reflected 2026-06-16, two days before its 2026-06-18 settle) silently excludes
    it from the --only-unreflected filter, so when it finally settles it never gets
    its real reflection — a winning bet vanished from /betreflect undetected.
    """
    if not bet_ids:
        return {"marked": 0, "ids": [], "skipped_pending": [], "at": None}
    with transaction(db_path) as conn:
        placeholders = ",".join("?" * len(bet_ids))
        rows = conn.execute(
            f"SELECT id, status FROM bets WHERE id IN ({placeholders})",
            list(bet_ids),
        ).fetchall()
        settled = sorted(r[0] for r in rows if r[1] in ("won", "lost", "push"))
        skipped_pending = sorted(r[0] for r in rows if r[1] not in ("won", "lost", "push"))
        now = datetime.now(UTC).isoformat()
        if settled:
            s_ph = ",".join("?" * len(settled))
            conn.execute(
                f"UPDATE bets SET reflected_at = ? WHERE id IN ({s_ph})",
                [now, *settled],
            )
    return {"marked": len(settled), "ids": settled, "skipped_pending": skipped_pending, "at": now}
