"""Closing Line Value (CLV) math + backfill.

CLV is the leading indicator of betting skill. ROI is the lagging indicator.
A bettor with positive CLV over hundreds of bets has demonstrably found edges
the market later agreed with. ROI catches up over thousands of bets, but CLV
shows up first.

NOTE on EdgeFinder's market structure (binding 2026-05-29): our markets settle
on an external value at a timestamp (crypto price at HH:00, daily-high temp), so
the price AT close_time ≈ the resolution. Using it would make CLV a proxy for
(outcome × entry-cheapness), not price-skill. So the "closing line" here is the
last PRE-resolution UNCERTAIN price (last point in [0.05, 0.95]) — the last
moment the market still had two-sided uncertainty. Markets that were never
uncertain in-window get NO CLV (it's undefined, left NULL).
"""

from __future__ import annotations


def compute_clv(p_at_entry: float, p_at_close: float) -> float:
    """CLV in implied-probability space, framed as the prob of YOUR bet's outcome.

    Returns a decimal (0.025 = +2.5%). Positive = the market moved toward agreeing
    with you (you took a better price than the closing line).
    """
    if not 0.0 < p_at_entry < 1.0:
        raise ValueError(f"p_at_entry must be in (0, 1), got {p_at_entry}")
    if not 0.0 < p_at_close < 1.0:
        raise ValueError(f"p_at_close must be in (0, 1), got {p_at_close}")
    return (p_at_close - p_at_entry) / p_at_entry


def closing_line(series: list[tuple[int, float]], lo: float = 0.05, hi: float = 0.95) -> float | None:
    """Last our-side price still in the uncertain band [lo, hi] (ascending series).

    Excludes the final convergence to the resolution extreme. Returns None if the
    market was never uncertain in-window (CLV undefined for that bet).
    """
    last = None
    for _ts, p in series:
        if lo <= p <= hi:
            last = p
    return last


def _ourside_series_kalshi(ticker: str, close_iso: str, side: str, lookback_hours: int = 120):
    """Ascending [(ts, our_side_implied_prob)] from Kalshi candlesticks, up to close."""
    import datetime
    import json
    import urllib.request

    try:
        ce = int(datetime.datetime.fromisoformat(close_iso.replace("Z", "+00:00")).timestamp())
    except Exception:
        return []
    ser = ticker.split("-")[0]
    url = (
        f"https://api.elections.kalshi.com/trade-api/v2/series/{ser}/markets/{ticker}"
        f"/candlesticks?start_ts={ce - lookback_hours * 3600}&end_ts={ce}&period_interval=60"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        cs = json.loads(urllib.request.urlopen(req, timeout=15).read()).get("candlesticks", [])
    except Exception:
        return []
    out = []
    for k in cs:
        if k.get("end_period_ts", 0) > ce:
            continue
        pr = k.get("price", {}) or {}
        ya = k.get("yes_ask", {}) or {}
        val = pr.get("close_dollars") or ya.get("close_dollars")
        try:
            yes = float(val)
        except (TypeError, ValueError):
            continue
        if 0.0 < yes < 1.0:
            out.append((k["end_period_ts"], yes if side == "yes" else 1.0 - yes))
    return out


def _ourside_series_polymarket(slug: str, side: str):
    """Ascending [(ts, our_side_implied_prob)] from Polymarket CLOB price-history.

    Re-fetches the clob_token_ids by slug (not stored on the bet), then pulls the
    price-history of OUR token (token[0]=first outcome, token[1]=second).
    """
    import json
    import urllib.parse
    import urllib.request

    try:
        u = f"https://gamma-api.polymarket.com/markets?slug={urllib.parse.quote(slug)}"
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        data = json.loads(urllib.request.urlopen(req, timeout=15).read())
    except Exception:
        return []
    if not data:
        return []
    toks = json.loads((data[0].get("clobTokenIds") or "[]"))
    if len(toks) < 2:
        return []
    tok = toks[0] if side == "yes" else toks[1]
    try:
        u2 = f"https://clob.polymarket.com/prices-history?market={tok}&interval=max&fidelity=60"
        req2 = urllib.request.Request(u2, headers={"User-Agent": "Mozilla/5.0"})
        hist = json.loads(urllib.request.urlopen(req2, timeout=15).read()).get("history", [])
    except Exception:
        return []
    out = []
    for h in hist:
        try:
            p = float(h["p"])
            t = int(h["t"])
        except (TypeError, ValueError, KeyError):
            continue
        if 0.0 < p < 1.0:
            out.append((t, p))  # p is already OUR token's price = our-side implied
    return out


def backfill_clv(db_path, only_missing: bool = True, sleep_s: float = 0.6) -> dict:
    """Populate price_implied_p_at_close + clv_pct using the de-contaminated closing line.

    Closing line = last pre-resolution uncertain price (see module docstring). Kalshi via
    candlesticks; Polymarket via CLOB price-history (token re-fetched by slug).
    """
    import sqlite3
    import time

    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    cur = con.cursor()
    where = "AND clv_pct IS NULL" if only_missing else ""
    rows = cur.execute(
        f"""SELECT id, event_id, side, book, price_implied_p_at_entry, close_time
            FROM bets WHERE mode='paper' AND status IN ('won','lost')
              AND price_implied_p_at_entry IS NOT NULL AND close_time IS NOT NULL {where}"""
    ).fetchall()
    updated = skipped_degenerate = failed = 0
    for r in rows:
        if r["book"] == "kalshi":
            series = _ourside_series_kalshi(r["event_id"], r["close_time"], r["side"])
        elif r["book"] == "polymarket":
            series = _ourside_series_polymarket(r["event_id"], r["side"])
        else:
            failed += 1
            continue
        time.sleep(sleep_s)
        if not series:
            failed += 1
            continue
        p_close = closing_line(series)
        if p_close is None:
            skipped_degenerate += 1  # never uncertain in-window → CLV undefined, leave NULL
            continue
        p_close = min(max(p_close, 0.001), 0.999)
        p_entry = r["price_implied_p_at_entry"]
        if not (0.0 < p_entry < 1.0):
            failed += 1
            continue
        clv = compute_clv(p_entry, p_close)
        cur.execute(
            "UPDATE bets SET price_implied_p_at_close=?, clv_pct=? WHERE id=?",
            (p_close, clv, r["id"]),
        )
        updated += 1
    con.commit()
    con.close()
    return {"updated": updated, "skipped_degenerate": skipped_degenerate, "failed": failed}
