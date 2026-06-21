"""Daily market scan: pulls Kalshi markets, categorizes, persists,
and emits candidate list for downstream research (Phase 2).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from pathlib import Path

from .categorize import categorize, categorize_kalshi_native
from .db.store import transaction
from .ingest.kalshi import KalshiEvent, KalshiMarket, iter_events_with_markets, iter_markets
from .tracker import DEFAULT_DB

# Daily-betting default: only pick markets that resolve within this many days.
DEFAULT_MAX_DAYS_TO_CLOSE = int(os.environ.get("EDGEFINDER_MAX_DAYS_TO_CLOSE", "3"))

# Kalshi series tickers that contain near-term tradeable single-binary markets.
# Hand-curated because the /events endpoint buries these behind auto-generated
# multi-event parlays (`KXMVE*`, `is_provisional=true`) that dominate volume.
# Pulling by series_ticker reliably surfaces the single-game / single-event markets.
PRIORITY_SERIES: dict[str, list[str]] = {
    "sports": [
        # --- Game lines + series/event outcomes ---
        "KXNBAGAME",    # NBA single-game moneyline
        "KXNHLGAME",    # NHL single-game moneyline
        "KXMLBGAME",    # MLB single-game moneyline
        "KXWNBAGAME",   # WNBA single-game
        "KXNBASERIES",  # NBA playoff series winner
        "KXNHLSERIES",  # NHL playoff series winner
        "KXNBAPLAYOFF", # NBA playoff round/series outcomes
        "KXNHLPLAYOFF", # NHL playoff round/series outcomes
        "KXNBAFINALS",  # NBA Finals
        "KXNHLCUP",     # Stanley Cup
        "KXMLBWS",      # World Series (year-long but listed)
        "KXTENNISGAME", # Tennis match (when in season)
        "KXGOLFTOURN",  # Golf tournament (when active)
        "KXF1RACE",     # F1 race
        "KXUFCFIGHT",   # UFC fights
        "KXSOCCERMATCH",# Soccer matches
        # --- In-game PLAYER / TEAM stat props (HYP-052 stat-prop lane, added 2026-06-07) ---
        # Per-game counting-stat markets. The softest sports markets (limits 100-400x
        # lower than game winners) — secondary-player props are the edge (see the
        # kalshi-sports-analyst factor model + 06 Research/Sports/Stat-Prop Factor Model).
        # NOTE: long-horizon milestone/leader/award series (KXNBAPLAYOFFPTS "50+ in the
        # playoffs", KXNBASERIESPTS, KX*LEADER*, KXNBA*POY) are deliberately EXCLUDED —
        # they close weeks out and the §1 3-day rule would filter them anyway.
        # These list + activate identically to KXNBAGAME (pre-listed with a series close,
        # then firm to a game-time close + live quotes on game day); is_research_worthy's
        # 3-day + live-quote + spread filters gate them like everything else.
        "KXMLBKS",      # MLB pitcher strikeouts (FanGraphs K% rule)
        "KXMLBHIT",     # MLB batter hits
        "KXMLBHR",      # MLB batter home runs
        "KXMLBTB",      # MLB batter total bases
        "KXMLBSB",      # MLB stolen bases
        "KXMLBHRR",     # MLB hits + runs + RBIs
        "KXNBAPTS",     # NBA player points
        "KXNBAREB",     # NBA player rebounds
        "KXNBAAST",     # NBA player assists
        "KXNBA3PT",     # NBA player threes made
        "KXNBAFTM",     # NBA player free throws made
        "KXNBABLK",     # NBA player blocks
        "KXNBASTL",     # NBA player steals
        "KXNBAPRA",     # NBA points + rebounds + assists
        "KXNBAPR",      # NBA points + rebounds
        "KXNBAPA",      # NBA points + assists
        "KXNBARA",      # NBA rebounds + assists
        "KXNBAH2HPRA",  # NBA head-to-head combined PRA matchup
        "KXNHLAST",     # NHL player assists
        "KXWNBA3PT",    # WNBA player threes
        "KXWNBATOTAL",  # WNBA game total (in-season; pace/ref factor model applies)
        # NFL player props — seasonal (empty in summer, ready for fall; 404/empty = skipped)
        "KXNFLPASSYDS", # passing yards
        "KXNFLPASSTDS", # passing TDs
        "KXNFLRSHYDS",  # rushing yards
        "KXNFLRECYDS",  # receiving yards
        "KXNFLREC",     # receptions
    ],
    "economics": [
        "KXFED",       # Fed meeting outcomes (rate cuts/holds)
        "KXFEDDECISION",
        "KXCPI",       # CPI release outcomes
        "KXCPIY",
        "KXPCE",       # PCE release outcomes
        "KXJOBS",      # Nonfarm payroll
        "KXGDP",       # GDP releases
        "KXINX",       # Index thresholds (S&P, Nasdaq)
        "KXBTCD",      # BTC daily closing prices
        "KXETHD",      # ETH daily closing prices
    ],
    "weather": [
        "KXHIGHNY",    # NYC high temp
        "KXHIGHLAX",   # LAX area high temp
        "KXHIGHCHI",   # Chicago high temp
        "KXHIGHMIA",   # Miami high temp
        "KXHIGHDEN",   # Denver high temp
        "KXLOWNY",
        "KXLOWLAX",
        "KXLOWCHI",
        "KXSNOW",
        "KXRAIN",
    ],
}


@dataclass
class Candidate:
    """A market worth researching further (Phase 2 input)."""
    event_id: str
    category: str
    title: str
    yes_mid: float
    yes_bid: float
    yes_ask: float
    spread: float
    liquidity_usd: float
    volume: int
    close_time: datetime | None
    # Phase 1 has no probability estimator yet, so fair_p starts at mid-price.
    # Phase 2 LLM research will adjust fair_p, then EV is recomputed.
    fair_p: float
    ev_pct: float


def is_research_worthy(
    m: KalshiMarket,
    *,
    max_days_to_close: int | None = DEFAULT_MAX_DAYS_TO_CLOSE,
    now: datetime | None = None,
) -> bool:
    """Phase 1 heuristic — a market worth Phase 2 research, with a daily-betting
    near-term filter applied by default.

    Criteria:
    - Active, tradeable (real bid/ask), not provisional (excludes Kalshi's
      auto-generated multi-leg parlay-style markets which dominate the feed).
    - Tight enough spread for placement (<= 8 cents).
    - Skip Kalshi multi-event aggregations (KXMVE* prefix).
    - Not pinned at extremes (0.03 < yes_mid < 0.97).
    - **NEW: resolves within `max_days_to_close` days from now** (default 7).
      Picks that resolve in years are paper-trade dead weight — we run this
      daily, so we need outcomes daily(-ish). Pass `max_days_to_close=None`
      to disable the time filter.
    - We do NOT require liquidity_usd > 0; Kalshi reports liquidity for
      resting orders only, not bid/ask depth. Most fresh markets show 0.
    """
    if not m.is_active:
        return False
    if m.yes_mid is None or m.spread is None:
        return False
    if m.spread > 0.08:
        return False
    if m.ticker.startswith("KXMVE"):
        return False
    if not 0.03 < m.yes_mid < 0.97:
        return False
    if max_days_to_close is not None:
        if m.close_time is None:
            return False  # untriaged close time = dead weight
        ref_now = now or datetime.now(UTC)
        delta = m.close_time - ref_now
        if delta < timedelta(0):
            return False  # already closed
        if delta > timedelta(days=max_days_to_close):
            return False
    # Phantom-default filter: untraded markets sitting at ~50¢ are Kalshi's
    # default opening price with no real counterparty. Apparent "edge" against
    # them is fictional — you can't actually fill the order.
    if m.volume == 0 and abs(m.yes_mid - 0.5) < 0.03:
        return False
    return True


def days_until_close(m: KalshiMarket, *, now: datetime | None = None) -> float | None:
    """Hours-precision days remaining until a market closes. None if no close_time."""
    if m.close_time is None:
        return None
    ref_now = now or datetime.now(UTC)
    return (m.close_time - ref_now).total_seconds() / 86400.0


def market_to_candidate(m: KalshiMarket) -> Candidate:
    """Phase 1: candidate uses mid-price as placeholder fair_p (EV=0).
    Phase 2 will overwrite fair_p with research-adjusted probability.
    """
    assert m.yes_mid is not None
    category = categorize(m.ticker, m.title, m.subtitle)
    # EV at fair_p = mid is 0 by construction; Phase 2 changes fair_p.
    return Candidate(
        event_id=m.ticker,
        category=category,
        title=m.title or m.subtitle,
        yes_mid=m.yes_mid,
        yes_bid=m.yes_bid,
        yes_ask=m.yes_ask,
        spread=m.spread,
        liquidity_usd=m.liquidity_usd,
        volume=m.volume,
        close_time=m.close_time,
        fair_p=m.yes_mid,
        ev_pct=0.0,
    )


def persist_market(m: KalshiMarket, category: str, db_path: Path) -> None:
    """Upsert event + market rows into SQLite."""
    fetched_at = datetime.now(UTC).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """INSERT OR REPLACE INTO events
                (id, category, title, start_at, status, source)
                VALUES (?, ?, ?, ?, ?, ?)""",
            (
                m.event_ticker or m.ticker,
                category,
                m.title or m.subtitle,
                m.open_time.isoformat() if m.open_time else None,
                m.status,
                "kalshi",
            ),
        )
        # Yes-side market
        if m.yes_mid is not None:
            conn.execute(
                """INSERT OR IGNORE INTO markets
                    (event_id, market_type, side, line, book,
                     price_decimal, price_implied_p, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    m.event_ticker or m.ticker,
                    m.market_type,
                    "yes",
                    None,
                    "kalshi",
                    1.0 / m.yes_mid if m.yes_mid > 0 else 0.0,
                    m.yes_mid,
                    fetched_at,
                ),
            )


def scan_kalshi(
    *,
    db_path: Path = DEFAULT_DB,
    max_pages: int = 10,
    page_size: int = 100,
    max_days_to_close: int | None = DEFAULT_MAX_DAYS_TO_CLOSE,
    use_priority_series: bool = True,
) -> tuple[int, list[Candidate]]:
    """Pull open Kalshi markets, persist, and return near-term research candidates.

    Two-pass strategy:
    1. Hand-curated PRIORITY_SERIES — sports, econ, weather single-binary markets
       that Kalshi keeps behind series_ticker filters (not surfaced in /events).
       These are the bread-and-butter daily-resolution markets.
    2. General /events scan — covers politics, culture, and anything the
       curated list misses.

    Default `max_days_to_close=7` keeps everything near-term.
    """
    candidates: list[Candidate] = []
    seen_tickers: set[str] = set()
    scanned = 0
    now = datetime.now(UTC)

    # Pass 1: priority series (sports, econ, weather)
    if use_priority_series:
        for category, series_list in PRIORITY_SERIES.items():
            for series in series_list:
                try:
                    for m in iter_markets(
                        status="open",
                        series_ticker=series,
                        max_pages=3,
                        page_size=200,
                    ):
                        scanned += 1
                        if m.ticker in seen_tickers:
                            continue
                        seen_tickers.add(m.ticker)
                        persist_market(m, category, db_path)
                        if is_research_worthy(
                            m, max_days_to_close=max_days_to_close, now=now
                        ):
                            cand = market_to_candidate(m)
                            cand.category = category
                            candidates.append(cand)
                except Exception:
                    # If a series doesn't exist or 404s, skip silently
                    continue

    # Pass 2: general /events scan for politics/culture/etc
    for ev, markets in iter_events_with_markets(
        status="open", max_pages=max_pages, page_size=page_size
    ):
        native_cat = categorize_kalshi_native(ev.category)
        for m in markets:
            scanned += 1
            if m.ticker in seen_tickers:
                continue
            seen_tickers.add(m.ticker)
            category = native_cat or categorize(m.ticker, m.title, m.subtitle)
            persist_market(m, category, db_path)
            if is_research_worthy(m, max_days_to_close=max_days_to_close, now=now):
                cand = market_to_candidate(m)
                cand.category = category
                candidates.append(cand)

    return scanned, candidates


def summarize_by_category(candidates: list[Candidate]) -> dict[str, int]:
    """Count candidates per category."""
    counts: dict[str, int] = {}
    for c in candidates:
        counts[c.category] = counts.get(c.category, 0) + 1
    return counts
