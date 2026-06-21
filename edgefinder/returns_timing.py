"""Returns & entry-timing analysis (binding 2026-06-01, Ivan directive).

The dual objective (Rules §4) is win-rate AND return. CLV (clv.py) measures whether
we beat the closing line, but it collapses the whole intraday price PATH into one
number. This module keeps the path and asks the return questions:

  - WHEN was our side cheapest (best entry) vs when we actually entered?
  - How much return did we leave on the table by mis-timing entry?
  - When does each market-type sit at 50-50 (max two-sided uncertainty) vs converge?
  - For the wins we were "sure" about, was the convergence early enough to enter late
    and near-certain, or did the edge only exist early when it was still a coin flip?

Two data paths, mirroring clv.py:
  - BACKFILL (Kalshi): candlesticks persist ~5 days, so we can reconstruct curves for
    recently-settled Kalshi bets after the fact.
  - FORWARD SNAPSHOT (both venues): the 30-min cron appends the live our-side price of
    every active bet into price_snapshots — the ONLY way to get Polymarket curves,
    since the CLOB purges price-history at resolution (Rules §11).

The reflect-side `returns-timing-analyst` agent reads `analyze_cycle()` output and turns
it into best-time-to-bet hypotheses for the Hypothesis Register.
"""

from __future__ import annotations

import datetime
import sqlite3

from .clv import _ourside_series_kalshi, _ourside_series_polymarket

UNCERTAIN_LO, UNCERTAIN_HI = 0.05, 0.95
FIFTY_LO, FIFTY_HI = 0.45, 0.55


def ensure_table(con: sqlite3.Connection) -> None:
    con.execute(
        """CREATE TABLE IF NOT EXISTS price_snapshots (
               bet_id     INTEGER NOT NULL,
               ts         INTEGER NOT NULL,   -- unix seconds (UTC)
               our_side_p REAL    NOT NULL,   -- implied prob of OUR bet's outcome
               source     TEXT    NOT NULL,   -- 'kalshi_candle' | 'pm_clob' | 'live_snapshot'
               PRIMARY KEY (bet_id, ts)
           )"""
    )
    con.commit()


def load_series(con: sqlite3.Connection, bet_id: int) -> list[tuple[int, float]]:
    rows = con.execute(
        "SELECT ts, our_side_p FROM price_snapshots WHERE bet_id=? ORDER BY ts", (bet_id,)
    ).fetchall()
    return [(int(t), float(p)) for t, p in rows]


def _store_series(con: sqlite3.Connection, bet_id: int, series, source: str) -> int:
    n = 0
    for ts, p in series:
        if not (0.0 < p < 1.0):
            continue
        con.execute(
            "INSERT OR IGNORE INTO price_snapshots (bet_id, ts, our_side_p, source) VALUES (?,?,?,?)",
            (bet_id, int(ts), float(p), source),
        )
        n += 1
    con.commit()
    return n


def persist_series_for_bet(con: sqlite3.Connection, bet: dict) -> int:
    """Backfill the historical hourly curve for one bet from the venue API."""
    if bet["book"] == "kalshi":
        series = _ourside_series_kalshi(bet["event_id"], bet["close_time"], bet["side"])
        return _store_series(con, bet["id"], series, "kalshi_candle")
    if bet["book"] == "polymarket":
        series = _ourside_series_polymarket(bet["event_id"], bet["side"])
        return _store_series(con, bet["id"], series, "pm_clob")
    return 0


def snapshot_current(con: sqlite3.Connection, bet_id: int, our_side_p: float, ts: int) -> None:
    """Append one live price point (forward capture from the cron)."""
    if 0.0 < our_side_p < 1.0:
        con.execute(
            "INSERT OR IGNORE INTO price_snapshots (bet_id, ts, our_side_p, source) VALUES (?,?,?,?)",
            (bet_id, int(ts), float(our_side_p), "live_snapshot"),
        )
        con.commit()


def _interp(series: list[tuple[int, float]], ts: int) -> float | None:
    """Our-side price at ts via step/linear interpolation over the ascending series."""
    if not series:
        return None
    if ts <= series[0][0]:
        return series[0][1]
    if ts >= series[-1][0]:
        return series[-1][1]
    prev = series[0]
    for cur in series[1:]:
        if cur[0] >= ts:
            t0, p0 = prev
            t1, p1 = cur
            if t1 == t0:
                return p1
            frac = (ts - t0) / (t1 - t0)
            return p0 + frac * (p1 - p0)
        prev = cur
    return series[-1][1]


def curve_features(
    series: list[tuple[int, float]],
    entry_ts: int | None,
    entry_p: float | None,
    close_ts: int | None,
    won: bool | None,
) -> dict | None:
    """Extract return/timing features from one bet's our-side price path.

    All prices are OUR side's implied prob (higher = market agrees with us more =
    more expensive to enter). Return at a given entry price for a WIN = 1/p − 1.
    """
    s = [(t, p) for t, p in series if 0.0 < p < 1.0]
    if len(s) < 3:
        return None
    ts0, ts1 = s[0][0], s[-1][0]
    span_h = max((ts1 - ts0) / 3600.0, 0.01)

    prices = [p for _t, p in s]
    p_min, p_max = min(prices), max(prices)
    min_ts = next(t for t, p in s if p == p_min)  # cheapest our-side = best entry for a win
    max_ts = next(t for t, p in s if p == p_max)

    # Time spent in the 50-50 (max two-sided uncertainty) band, and when it left it.
    fifty_pts = [(t, p) for t, p in s if FIFTY_LO <= p <= FIFTY_HI]
    frac_at_5050 = len(fifty_pts) / len(s)
    last_5050_ts = fifty_pts[-1][0] if fifty_pts else None

    # Convergence: last point still uncertain (in [0.05,0.95]); after this the market "knew".
    in_band = [(t, p) for t, p in s if UNCERTAIN_LO <= p <= UNCERTAIN_HI]
    last_uncertain_ts = in_band[-1][0] if in_band else None

    def h_to_close(ts):
        if ts is None or close_ts is None:
            return None
        return round((close_ts - ts) / 3600.0, 2)

    feats: dict = {
        "n_points": len(s),
        "window_hours": round(span_h, 2),
        "our_p_min": round(p_min, 3),           # cheapest entry for our side
        "our_p_max": round(p_max, 3),
        "our_p_min_h_to_close": h_to_close(min_ts),   # how long before close it was cheapest
        "our_p_max_h_to_close": h_to_close(max_ts),
        "frac_window_at_5050": round(frac_at_5050, 3),
        "last_5050_h_to_close": h_to_close(last_5050_ts),    # when it left the coin-flip zone
        "convergence_h_to_close": h_to_close(last_uncertain_ts),  # when the market "knew"
        "best_entry_return_pct": round((1.0 / p_min - 1.0) * 100.0, 1),  # if won, entered cheapest
    }

    # Where our ACTUAL entry fell in the path, and the return we left on the table.
    if entry_p and 0.0 < entry_p < 1.0:
        rng = max(p_max - p_min, 1e-6)
        feats["entry_pctile_in_path"] = round((entry_p - p_min) / rng, 2)  # 0=cheapest, 1=dearest
        feats["entry_return_pct"] = round((1.0 / entry_p - 1.0) * 100.0, 1)
        feats["return_left_on_table_pct"] = round(
            feats["best_entry_return_pct"] - feats["entry_return_pct"], 1
        )
    if entry_ts is not None:
        ep = _interp(s, entry_ts)
        feats["entry_h_to_close"] = h_to_close(entry_ts)
        if ep is not None:
            feats["our_p_at_entry_ts_from_curve"] = round(ep, 3)

    # "Were we sure?" — for a WIN, could we have entered LATE & near-certain (converged early)?
    if won is True and last_uncertain_ts is not None and close_ts is not None:
        feats["win_converged_early"] = (close_ts - last_uncertain_ts) >= 3600  # ≥1h pre-close lock
    return feats


def analyze_cycle(db_path, bet_ids: list[int] | None = None, fetch_missing: bool = True) -> dict:
    """Per-bet curve features + per-category timing aggregates for a reflect cycle."""
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    ensure_table(con)
    if bet_ids:
        q = "SELECT * FROM bets WHERE id IN (%s)" % ",".join("?" * len(bet_ids))
        rows = con.execute(q, bet_ids).fetchall()
    else:
        rows = con.execute(
            "SELECT * FROM bets WHERE mode='paper' AND status IN ('won','lost') "
            "AND close_time IS NOT NULL ORDER BY id DESC LIMIT 40"
        ).fetchall()

    per_bet, agg = [], {}
    for r in rows:
        b = dict(r)
        series = load_series(con, b["id"])
        if len(series) < 3 and fetch_missing:
            persist_series_for_bet(con, b)
            series = load_series(con, b["id"])
        try:
            close_ts = int(datetime.datetime.fromisoformat(b["close_time"].replace("Z", "+00:00")).timestamp())
        except Exception:
            close_ts = None
        entry_ts = None
        if b.get("placed_at"):
            try:
                entry_ts = int(datetime.datetime.fromisoformat(b["placed_at"].replace("Z", "+00:00")).timestamp())
            except Exception:
                entry_ts = None
        feats = curve_features(
            series, entry_ts, b.get("price_implied_p_at_entry"), close_ts,
            won=(b["status"] == "won") if b["status"] in ("won", "lost") else None,
        )
        if not feats:
            continue
        cat = b.get("category") or "?"
        won = b["status"] == "won"
        # left-on-table is ONLY meaningful for wins: for a loss the cheapest price
        # is the market correctly converging AGAINST us, so its "best return" is fake.
        if won:
            feats["foreseeable_loss"] = None
        else:
            # for a loss: did the market turn against us EARLY (edge never real) or LATE (variance)?
            # convergence_h_to_close large = market knew early = the loss was foreseeable.
            ch = feats.get("convergence_h_to_close")
            feats["foreseeable_loss"] = (ch is not None and ch >= 6.0)
            feats["return_left_on_table_pct"] = None  # not actionable on a loss
        feats.update({"id": b["id"], "category": cat, "book": b["book"],
                      "subtype": b.get("subtype"), "status": b["status"]})
        per_bet.append(feats)
        a = agg.setdefault(cat, {"n": 0, "wins": 0, "left_on_table_wins": [],
                                 "win_converged_early": 0, "foreseeable_losses": 0, "losses": 0,
                                 "cheapest_h_to_close": [], "conv_h_to_close": [], "frac_5050": []})
        a["n"] += 1
        if won:
            a["wins"] += 1
            if feats.get("return_left_on_table_pct") is not None:
                a["left_on_table_wins"].append(feats["return_left_on_table_pct"])
            if feats.get("win_converged_early"):
                a["win_converged_early"] += 1
        else:
            a["losses"] += 1
            if feats.get("foreseeable_loss"):
                a["foreseeable_losses"] += 1
        if feats.get("our_p_min_h_to_close") is not None:
            a["cheapest_h_to_close"].append(feats["our_p_min_h_to_close"])
        if feats.get("convergence_h_to_close") is not None:
            a["conv_h_to_close"].append(feats["convergence_h_to_close"])
        a["frac_5050"].append(feats.get("frac_window_at_5050", 0))
    con.close()

    def med(xs):
        xs = sorted(x for x in xs if x is not None)
        return round(xs[len(xs) // 2], 2) if xs else None

    summary = {
        cat: {
            "n": a["n"], "wins": a["wins"], "losses": a["losses"],
            "median_return_left_on_table_pct_WINS": med(a["left_on_table_wins"]),
            "wins_converged_early": f"{a['win_converged_early']}/{a['wins']}" if a["wins"] else "0/0",
            "foreseeable_losses": f"{a['foreseeable_losses']}/{a['losses']}" if a["losses"] else "0/0",
            "median_cheapest_entry_h_to_close": med(a["cheapest_h_to_close"]),
            "median_convergence_h_to_close": med(a["conv_h_to_close"]),
            "median_frac_window_at_5050": med(a["frac_5050"]),
        }
        for cat, a in agg.items()
    }
    return {"per_bet": per_bet, "by_category": summary}
