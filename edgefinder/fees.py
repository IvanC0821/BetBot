"""Venue fee model — estimated trading fees for paper bets.

The paper sim has tracked GROSS P/L since Phase 0; real-money Kalshi charges a
trading fee at order execution, so gross paper numbers overstate what the same
bets would have returned with real money. This module makes the fee drag
visible (2026-06-09 system audit, fee-model task).

Kalshi's published fee schedule (general markets):

    fee = ceil_to_cent(0.07 × C × P × (1 − P))

where C is the number of contracts and P is the OUR-SIDE price in dollars
(`price_implied_p_at_entry`). Paper convention: fractional contracts
C = stake / P (the whole stake is deployed at the entry price), so the formula
reduces to 0.07 × stake × (1 − P) — we keep the C·P·(1−P) form to mirror
Kalshi's schedule.

Modeling conventions (deterministic — backfill and live ingest agree):
- kalshi            → formula above, rounded UP to the next cent
- polymarket        → 0.0 (no taker fee modeled)
- push / void       → 0.0 (no fill kept, fee not modeled)
- any other book    → 0.0 (unknown venue, nothing to model)

Net P/L convention everywhere fees apply:
    net_after_fees = payout − stake − fee_est   (settled won/lost; lost ⇒ payout 0)
    pushes/voids net 0 with fee 0.
"""

from __future__ import annotations

import math
from pathlib import Path

KALSHI_FEE_RATE = 0.07


def ceil_to_cent(x: float) -> float:
    """Round UP to the next cent (Kalshi rounds fees up).

    Guards float fuzz: 0.07·20·0.5·0.5 floats to 0.35000000000000003, which a
    naive ceil(x·100) would push to $0.36. Round to micro-cents first.
    """
    return math.ceil(round(x * 100.0, 6)) / 100.0


def kalshi_fee(price: float, stake: float) -> float:
    """Kalshi trading fee for a paper bet entered at `price` with `stake` dollars.

    `price` is the OUR-SIDE entry price (`price_implied_p_at_entry`).
    Contracts are fractional (paper convention): C = stake / price.
    """
    if not 0.0 < price < 1.0:
        raise ValueError(f"price must be in (0, 1), got {price}")
    if stake <= 0:
        return 0.0
    contracts = stake / price
    return ceil_to_cent(KALSHI_FEE_RATE * contracts * price * (1.0 - price))


def estimate_fee(
    book: str | None,
    price: float | None,
    stake: float | None,
    status: str = "pending",
) -> float:
    """Deterministic `fee_est` for a bet row from book + entry price + stake + status.

    Total function — never raises — so the historical backfill can sweep every
    row. Live paths (ingest/settle) always pass ingest-clamped prices in
    [0.01, 0.99], so the degenerate-price → 0.0 branch is defensive only.
    """
    if status in ("push", "void"):
        return 0.0
    if (book or "kalshi").lower() != "kalshi":
        return 0.0
    if price is None or stake is None or not 0.0 < price < 1.0 or stake <= 0:
        return 0.0
    return kalshi_fee(price, stake)


def backfill_fee_est(db_path: Path | str, only_missing: bool = True) -> dict:
    """Populate `fee_est` on existing rows deterministically.

    Mirrors clv.backfill_clv's module-function pattern. Idempotent: the value
    is a pure function of (book, price_implied_p_at_entry, stake, status), so
    re-running with only_missing=False recomputes identical numbers.
    """
    import sqlite3

    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    where = "WHERE fee_est IS NULL" if only_missing else ""
    rows = cur.execute(
        f"SELECT id, book, price_implied_p_at_entry, stake, status FROM bets {where}"
    ).fetchall()
    updated = 0
    for r in rows:
        fee = estimate_fee(
            r["book"], r["price_implied_p_at_entry"], r["stake"], r["status"]
        )
        cur.execute("UPDATE bets SET fee_est = ? WHERE id = ?", (fee, r["id"]))
        updated += 1
    con.commit()
    con.close()
    return {"updated": updated}
