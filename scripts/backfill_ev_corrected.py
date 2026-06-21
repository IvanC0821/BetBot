"""One-shot: backfill `ev_pct_corrected` on every historical NO-side bet.

The old `ev_pct` was computed using `entry_price = 1 - yes_ask`, which
ignored the bid/ask spread. The real Kalshi NO entry price is
`no_ask_dollars ≈ 1 - yes_ask + spread`. Without historical no_ask data
(Kalshi doesn't expose closed-market spreads), we use a flat $0.025
spread assumption — consistent with the 3 picks observed on 2026-05-17.

We add a new column `ev_pct_corrected` instead of overwriting `ev_pct`
so the audit trail of "what the system originally thought" stays intact.
Reflection + portfolio default to using `ev_pct_corrected` if present.

Idempotent — re-running just updates everything to current assumptions.

Usage:
    .venv/bin/python -m scripts.backfill_ev_corrected            # dry run
    .venv/bin/python -m scripts.backfill_ev_corrected --apply    # write changes
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edgefinder.db.store import get_connection, init_db, _migrate_add_column
from edgefinder.tracker import DEFAULT_DB

ASSUMED_SPREAD = 0.025


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="Write changes")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args()

    db_path = Path(args.db)
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        _migrate_add_column(conn, "bets", "ev_pct_corrected", "REAL")
        conn.commit()
    except Exception as e:
        print(f"Migration warning: {e}")

    rows = conn.execute(
        "SELECT id, side, price_implied_p_at_entry, fair_p, ev_pct "
        "FROM bets WHERE mode='paper'"
    ).fetchall()

    plan = []
    for r in rows:
        bid = r["id"]
        side = (r["side"] or "").lower()
        entry_p = r["price_implied_p_at_entry"]
        fair_p = r["fair_p"]
        old_ev = r["ev_pct"]
        if entry_p is None or fair_p is None:
            continue
        if side == "no":
            # Old entry_p was (1 - yes_ask). Real no_ask is ~entry_p + spread.
            new_entry = min(0.99, entry_p + ASSUMED_SPREAD)
        else:
            # YES side was correct; no change.
            new_entry = entry_p
        new_decimal = 1.0 / new_entry
        new_ev = (fair_p * new_decimal - 1.0) * 100.0
        delta = new_ev - (old_ev or 0)
        plan.append((bid, side, old_ev, new_ev, delta))

    print(f"Bets to backfill: {len(plan)}")
    no_count = sum(1 for p in plan if p[1] == "no")
    print(f"  NO side: {no_count}  (will shift downward)")
    print(f"  YES side: {len(plan) - no_count}  (unchanged)")

    no_deltas = [p[4] for p in plan if p[1] == "no"]
    if no_deltas:
        avg_shift = sum(no_deltas) / len(no_deltas)
        print(f"  Average NO-side shift: {avg_shift:+.2f}pp (negative = inflation removed)")
        print(f"  Max NO shift: {min(no_deltas):+.2f}pp (most-extreme inflated bet)")

    if not args.apply:
        print("\n[dry-run] use --apply to write.")
        return 0

    conn.execute("BEGIN")
    for bid, _side, _old, new_ev, _delta in plan:
        conn.execute("UPDATE bets SET ev_pct_corrected=? WHERE id=?", (new_ev, bid))
    conn.commit()
    conn.close()
    print(f"\nWrote ev_pct_corrected on {len(plan)} bets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
