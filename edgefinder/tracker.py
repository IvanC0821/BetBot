"""EdgeFinder bet tracker — the spine of the system.

Every claim about edge must show up here with measurable CLV/ROI.
Built in Phase 0 so every subsequent phase justifies itself in CLV terms.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, UTC
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .clv import compute_clv
from .db.store import get_connection, init_db, transaction
from .fees import estimate_fee

console = Console()
DEFAULT_DB = Path(os.environ.get("EDGEFINDER_DB", "data/edgefinder.db"))


@dataclass
class Bet:
    id: int | None = None
    category: str = "sports"
    event_id: str = ""
    market_type: str = ""
    side: str = ""
    line: float | None = None
    stake: float = 10.0
    placed_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    price_decimal_at_entry: float = 0.0
    price_implied_p_at_entry: float = 0.0
    price_implied_p_at_close: float | None = None
    status: str = "pending"
    settled_at: datetime | None = None
    payout: float | None = None
    model_p: float | None = None
    market_p: float | None = None
    fair_p: float | None = None
    ev_pct: float | None = None
    clv_pct: float | None = None
    research_summary: str = ""
    mode: str = "paper"
    book: str = "kalshi"
    tier: str = "conviction"  # 'conviction' = Tier A, 'exploration' = Tier B
    hypothesis_id: str | None = None  # e.g., "HYP-001"; set when bet is a hypothesis test
    subtype: str | None = None  # near-lock subtype: live_obs_confirms / in_progress_resolved / stale_quote_gap / polymarket_pegged_extreme / narrow_bin_no / offset_bin
    true_p_band: str | None = None  # calibration bucket: '0-10','10-20',...'80-90','90-100' (HYP-006 + per-bucket calibration stratification)
    fee_est: float | None = None  # estimated venue trading fee ($); auto-computed by add_bet via fees.estimate_fee when None


def add_bet(bet: Bet, db_path: Path = DEFAULT_DB) -> int:
    """Insert a new bet. Returns row id."""
    # Estimate the venue trading fee at entry unless the caller already did.
    # Deterministic from (book, entry price, stake, status) — same rule as the
    # historical backfill (fees.backfill_fee_est), so old and new rows agree.
    fee_est = (
        bet.fee_est
        if bet.fee_est is not None
        else estimate_fee(
            bet.book, bet.price_implied_p_at_entry, bet.stake, bet.status
        )
    )
    with transaction(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO bets (
                category, event_id, market_type, side, line,
                stake, placed_at, price_decimal_at_entry, price_implied_p_at_entry,
                status, model_p, market_p, fair_p, ev_pct,
                research_summary, mode, book, tier, hypothesis_id,
                subtype, true_p_band, fee_est
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                bet.category, bet.event_id, bet.market_type, bet.side, bet.line,
                bet.stake, bet.placed_at.isoformat(),
                bet.price_decimal_at_entry, bet.price_implied_p_at_entry,
                bet.status, bet.model_p, bet.market_p, bet.fair_p, bet.ev_pct,
                bet.research_summary, bet.mode, bet.book, bet.tier, bet.hypothesis_id,
                bet.subtype, bet.true_p_band, fee_est,
            ),
        )
        return cursor.lastrowid


def settle_bet(
    bet_id: int,
    status: str,
    payout: float,
    price_implied_p_at_close: float | None = None,
    db_path: Path = DEFAULT_DB,
) -> None:
    """Settle a bet: set status, payout, settled_at. Computes and persists CLV
    if a closing implied probability is provided.
    """
    if status not in ("won", "lost", "push", "void", "missed"):
        raise ValueError(f"Invalid settle status: {status}")

    with transaction(db_path) as conn:
        row = conn.execute(
            "SELECT price_implied_p_at_entry, stake, book FROM bets WHERE id = ?",
            (bet_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Bet {bet_id} not found")

        clv_pct: float | None = None
        if price_implied_p_at_close is not None:
            clv_pct = compute_clv(
                row["price_implied_p_at_entry"], price_implied_p_at_close
            )

        # Recompute fee_est for the final status: push/void → 0.0; won/lost
        # keep the entry-time kalshi fee. Keeps every settled row consistent
        # with the deterministic backfill rule (fees.estimate_fee).
        fee_est = estimate_fee(
            row["book"], row["price_implied_p_at_entry"], row["stake"], status
        )

        # Only auto-unarchive on settle when archive_reason indicates a display
        # bug (E-007). Pre-settle drops (archive_reason='pre_settle_drop') stay
        # archived even after settle — we decided not to bet; settlement is
        # informational only. Legacy NULL treated as 'display_bug' for backward
        # compat with pre-migration rows. (sug-2026-05-27-05, 2026-05-27)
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
                status,
                datetime.now(UTC).isoformat(),
                payout,
                price_implied_p_at_close,
                clv_pct,
                fee_est,
                bet_id,
            ),
        )


def all_bets(
    db_path: Path = DEFAULT_DB,
    mode: str | None = None,
    category: str | None = None,
) -> list[sqlite3.Row]:
    """Return all bets, newest first. Optional mode/category filters."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        where = []
        params: list = []
        if mode:
            where.append("mode = ?")
            params.append(mode)
        if category:
            where.append("category = ?")
            params.append(category)
        sql = "SELECT * FROM bets"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY placed_at DESC"
        return list(conn.execute(sql, params).fetchall())
    finally:
        conn.close()


def weekly_report(
    db_path: Path = DEFAULT_DB,
    mode: str | None = None,
    category: str | None = None,
) -> dict:
    """Aggregate stats: bet counts, ROI, CLV, hit rate."""
    bets = all_bets(db_path, mode=mode, category=category)
    settled = [b for b in bets if b["status"] in ("won", "lost")]

    total_stake = sum(b["stake"] for b in settled)
    total_payout = sum((b["payout"] or 0.0) for b in settled)
    net = total_payout - total_stake
    roi_pct = (net / total_stake * 100.0) if total_stake > 0 else 0.0

    wins = sum(1 for b in settled if b["status"] == "won")
    losses = len(settled) - wins
    hit_rate = (wins / len(settled) * 100.0) if settled else 0.0

    clv_vals = [b["clv_pct"] for b in settled if b["clv_pct"] is not None]
    avg_clv_pct = (sum(clv_vals) / len(clv_vals) * 100.0) if clv_vals else 0.0

    return {
        "total_bets": len(bets),
        "settled_bets": len(settled),
        "total_stake_usd": round(total_stake, 2),
        "total_payout_usd": round(total_payout, 2),
        "net_usd": round(net, 2),
        "roi_pct": round(roi_pct, 3),
        "hit_rate_pct": round(hit_rate, 1),
        "wins": wins,
        "losses": losses,
        "avg_clv_pct": round(avg_clv_pct, 3),
    }


def print_report(
    db_path: Path = DEFAULT_DB,
    mode: str | None = None,
    category: str | None = None,
) -> None:
    """Render the report as Rich tables to stdout."""
    stats = weekly_report(db_path, mode=mode, category=category)
    bets = all_bets(db_path, mode=mode, category=category)

    suffix_parts = []
    if mode:
        suffix_parts.append(f"mode={mode}")
    if category:
        suffix_parts.append(f"category={category}")
    suffix = f" ({', '.join(suffix_parts)})" if suffix_parts else ""

    summary = Table(title=f"EdgeFinder — Performance Summary{suffix}")
    summary.add_column("Metric", style="cyan")
    summary.add_column("Value", style="bold")

    net_color = "green" if stats["net_usd"] >= 0 else "red"
    roi_color = "green" if stats["roi_pct"] >= 0 else "red"
    clv_color = "green" if stats["avg_clv_pct"] >= 0 else "red"

    summary.add_row("Total bets logged", str(stats["total_bets"]))
    summary.add_row("Settled bets", str(stats["settled_bets"]))
    summary.add_row("Total stake", f"${stats['total_stake_usd']:.2f}")
    summary.add_row("Total payout", f"${stats['total_payout_usd']:.2f}")
    summary.add_row("Net P/L", f"[{net_color}]${stats['net_usd']:+.2f}[/]")
    summary.add_row("ROI", f"[{roi_color}]{stats['roi_pct']:+.2f}%[/]")
    summary.add_row(
        "Hit rate",
        f"{stats['hit_rate_pct']:.1f}% ({stats['wins']}W / {stats['losses']}L)",
    )
    summary.add_row("Avg CLV", f"[{clv_color}]{stats['avg_clv_pct']:+.2f}%[/]")

    console.print(summary)

    if bets:
        detail = Table(title="Recent bets (newest first)")
        detail.add_column("ID", style="dim", width=4)
        detail.add_column("Date", width=10)
        detail.add_column("Cat", width=9)
        detail.add_column("Event", width=28)
        detail.add_column("Side", width=18)
        detail.add_column("Stake", justify="right", width=7)
        detail.add_column("Dec", justify="right", width=6)
        detail.add_column("Status", width=8)
        detail.add_column("Payout", justify="right", width=8)
        detail.add_column("CLV%", justify="right", width=8)

        for b in bets[:25]:
            placed = (b["placed_at"] or "")[:10]
            status_color = {
                "won": "green",
                "lost": "red",
                "pending": "yellow",
            }.get(b["status"], "white")
            clv_str = (
                f"{b['clv_pct'] * 100:+.2f}" if b["clv_pct"] is not None else "—"
            )
            detail.add_row(
                str(b["id"]),
                placed,
                b["category"][:9],
                (b["event_id"] or "—")[:28],
                (b["side"] or "")[:18],
                f"${b['stake']:.0f}",
                f"{b['price_decimal_at_entry']:.2f}",
                f"[{status_color}]{b['status']}[/]",
                f"${b['payout']:.2f}" if b["payout"] is not None else "—",
                clv_str,
            )
        console.print(detail)
