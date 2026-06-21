"""One-shot: mark historical duplicate bets.

A duplicate is a settled bet sharing (event_id, side, book) with an earlier
settled bet — created by /betdaily runs that fired multiple times same-day
before the merge-and-rerank dedup landed in ingest_picks().

The earliest-placed row in each group keeps duplicate=0. All later rows
get duplicate=1 so portfolio / outcomes / hit-rate stats exclude them
without destroying the audit trail.

Idempotent — re-runs leave the existing flags as-is and only flip new
rows that weren't previously marked.

Usage:
    .venv/bin/python -m scripts.dedupe_history          # dry run, just report
    .venv/bin/python -m scripts.dedupe_history --apply  # write changes
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

# Make `edgefinder.*` importable when running this script directly.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edgefinder.db.store import get_connection, init_db
from edgefinder.tracker import DEFAULT_DB


def find_duplicates(db_path: Path) -> dict[tuple[str, str, str], list[dict]]:
    """Group settled bets by (event_id, side, book). Return groups with N > 1."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT id, event_id, side, book, status, placed_at, duplicate "
            "FROM bets "
            "WHERE mode = 'paper' AND status IN ('won','lost','push','void') "
            "ORDER BY placed_at"
        ).fetchall()
    finally:
        conn.close()

    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for r in rows:
        key = (r["event_id"], r["side"], r["book"])
        groups[key].append(dict(r))
    return {k: v for k, v in groups.items() if len(v) > 1}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="Write changes (default: dry run)")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args()

    db_path = Path(args.db)
    dup_groups = find_duplicates(db_path)

    total_extra = sum(len(v) - 1 for v in dup_groups.values())
    print(f"Found {len(dup_groups)} duplicate groups → {total_extra} extra rows to mark.\n")

    to_mark: list[int] = []
    for (event_id, side, book), rows in sorted(dup_groups.items()):
        keep = rows[0]
        dupes = rows[1:]
        print(f"  {event_id} {side} ({book}): keep #{keep['id']} placed={keep['placed_at']}")
        for d in dupes:
            marker = "(already marked)" if d.get("duplicate") else ""
            print(f"     ↳ mark #{d['id']} placed={d['placed_at']} as duplicate {marker}")
            if not d.get("duplicate"):
                to_mark.append(d["id"])

    if not args.apply:
        print(f"\n[dry-run] {len(to_mark)} new IDs would be marked. Re-run with --apply.")
        return 0

    if not to_mark:
        print("\nNothing to mark — already up to date.")
        return 0

    init_db(db_path)
    conn = get_connection(db_path)
    try:
        placeholders = ",".join("?" * len(to_mark))
        conn.execute(
            f"UPDATE bets SET duplicate = 1 WHERE id IN ({placeholders})",
            to_mark,
        )
        conn.commit()
    finally:
        conn.close()
    print(f"\nMarked {len(to_mark)} rows duplicate=1: {to_mark}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
