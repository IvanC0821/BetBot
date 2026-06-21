"""SQLite store with connection management and idempotent init."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection with sane defaults."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate_add_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """SQLite has no ADD COLUMN IF NOT EXISTS — fall back to try/except."""
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    except sqlite3.OperationalError as e:
        if "duplicate column" not in str(e).lower():
            raise


def init_db(db_path: str | Path) -> None:
    """Apply schema.sql to the database (idempotent — CREATE TABLE IF NOT EXISTS).
    Also applies in-place ALTER TABLE migrations for columns added later.
    """
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text())
        # Migrations for new columns added after the initial schema.
        _migrate_add_column(conn, "bets", "title", "TEXT")
        _migrate_add_column(conn, "bets", "close_time", "TIMESTAMP")
        _migrate_add_column(conn, "bets", "archived", "INTEGER NOT NULL DEFAULT 0")
        _migrate_add_column(conn, "bets", "reflected_at", "TIMESTAMP")
        _migrate_add_column(conn, "bets", "external_url", "TEXT")
        _migrate_add_column(conn, "bets", "duplicate", "INTEGER NOT NULL DEFAULT 0")
        _migrate_add_column(conn, "bets", "tier", "TEXT NOT NULL DEFAULT 'conviction'")
        _migrate_add_column(conn, "bets", "hypothesis_id", "TEXT")
        _migrate_add_column(conn, "bets", "subtype", "TEXT")
        _migrate_add_column(conn, "bets", "true_p_band", "TEXT")
        _migrate_add_column(conn, "bets", "archive_reason", "TEXT")
        # archive_reason valid values:
        #   NULL         → legacy (backward-compat: treat same as 'display_bug')
        #   'display_bug'    → E-007 case: settled bet was accidentally archived, unarchive on settle
        #   'pre_settle_drop' → Phase 6.5 dropped this pick at decision time; keep archived even after settle
        _migrate_add_column(conn, "bets", "fee_est", "REAL")
        # fee_est: estimated venue trading fee in dollars (fees.estimate_fee —
        # kalshi 0.07·C·P·(1−P) ceil-to-cent; polymarket/push/void 0.0).
        # Populated at ingest, recomputed at settle, backfilled 2026-06-09.
        conn.commit()
    finally:
        conn.close()


@contextmanager
def transaction(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Context manager for transactional DB access. Auto-initializes schema."""
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
