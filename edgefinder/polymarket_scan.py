"""Polymarket (Gamma API) candidate scanner for /betdaily Phase 2.

Replaces the old inline single-query scan that lived in `betdaily.md`. That scan
silently under-sampled the market (Issue 2026-06-18-06): the Gamma `/markets`
endpoint **hard-caps page size at 100 regardless of `limit`**, and the old query
ordered by *volume descending*, so short-dated in-window markets fell below the
100-row cutoff behind huge long-horizon election/crypto futures. On 2026-06-18 it
missed the highest-volume in-window market on the board (USA-vs-Australia World Cup
moneyline, vol 748k) plus three other bettable WC favorite moneylines.

This module fixes it two ways, belt-and-suspenders:
  1. Server-side window filter — `end_date_min` / `end_date_max` make Gamma return
     ONLY markets closing inside [now, now+max_days]. Volume can no longer bury an
     in-window market, because out-of-window markets are never returned.
  2. Offset pagination — because each page is still capped at 100, we page with
     `offset` until a short page, so the ENTIRE in-window set is fetched.

`fetch_in_window_markets` takes an injectable `http_get` so the regression test can
drive a paginated mock without hitting the network — the test asserts that a market
reachable only at `offset>=100` still surfaces, which fails closed if anyone ever
reverts to a single non-paginated query.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

GAMMA = "https://gamma-api.polymarket.com"

# Gamma hard-caps page size at 100 regardless of the `limit` query param. This is
# the whole reason the old single `limit=500` query under-sampled. Do not raise it
# expecting more rows per page — page with `offset` instead.
PAGE_SIZE = 100

# Backstop on pagination. The PRIMARY terminator is the short-page break (window
# exhausted) or the offset-too-large 422 (Gamma rejects offsets past a
# result-count-dependent ceiling ~2000-5000 with HTTP 422 "offset too large").
# 25 pages * 100 = 2500 markets covers a full in-window set (~2100 observed
# 2026-06-18); the 422-break stops us cleanly if the ceiling is lower. Server-side
# volume ordering is NOT used — Gamma silently ignores `order=volume`, so ranking is
# done client-side after the full in-window set is fetched.
MAX_PAGES = 25

# Polite pacing between page requests (seconds). Default 0 (tests/direct callers);
# the CLI passes a small value so a ~21-page live scan doesn't hammer Gamma.
DEFAULT_PAUSE_S = 0.0

# PM lanes enabled per Strategy Config `pm_categories_enabled` (binding 2026-06-09):
# politics + sports ONLY. A market that matches neither is DROPPED (no default bucket
# — the old keyword-default-into-culture routed unclassifiable junk into the pool).
_POLITICS_TAGS = {"politics", "elections", "trump", "biden", "congress", "scotus"}
_POLITICS_KW = ("election", "trump", "biden", "senate", "scotus", "governor", "supreme court")
_SPORTS_TAGS = {
    "sports", "nba", "mlb", "nfl", "nhl", "cfb", "soccer", "tennis",
    "ufc", "f1", "golf", "boxing",
}
_SPORTS_KW = ("vs.", "beat", "win the", "cup", "championship", "super bowl")

# League/sport prefix as the FIRST hyphen-delimited token of a market or event slug.
# Game moneyline markets ("Will United States win on 2026-06-19?") carry NO tags and
# the bare verb "win" isn't in _SPORTS_KW, so they were silently dropped — but their
# slug is `fifwc-usa-aus-2026-06-19-usa`, i.e. the sport prefix is unambiguous. This
# was the second half of Issue 2026-06-18-06: even once paginated in, the 748k-volume
# USA World Cup moneyline classified to None. The slug-token catch fixes it.
_SPORTS_SLUG_TOKENS = {
    "fifwc", "fifa", "wc", "ucl", "uel", "epl", "mls", "laliga", "seriea",
    "bundesliga", "ligue1", "soccer", "nba", "mlb", "nfl", "nhl", "wnba",
    "ncaab", "ncaaf", "cfb", "cbb", "ufc", "atp", "wta", "pga", "golf",
    "tennis", "f1", "nascar", "boxing",
}
# Game moneyline question shape: "Will <team> win on <YYYY-MM-DD>?" — a dated "win on"
# is a single-game moneyline (politics is matched FIRST, so an election "win on" date
# never reaches this).
_MONEYLINE_RE = re.compile(r"win on \d{4}-\d{2}-\d{2}")

DEFAULT_CAPS = {"sports": 40, "politics": 25}


def _slug_first_token(slug: str | None) -> str:
    return (slug or "").lower().split("-", 1)[0]


def _default_http_get(url: str):
    """Fetch a Gamma URL and return parsed JSON. Mirrors the urllib style used by
    the existing single-market PM lookups in cli.py (no httpx dependency)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (trusted host)
        return json.loads(resp.read())


def classify(market: dict) -> str | None:
    """Classify a Gamma market into 'politics' | 'sports' | None (drop).

    Politics is checked first (most specific), then sports. No positive match ->
    None -> the market is dropped, never bucketed by default.

    Sports detection layers four signals so tagless game markets aren't lost
    (Issue 2026-06-18-06): market/event TAGS, question KEYWORDS, the slug league
    PREFIX (e.g. `fifwc-...`), and the dated "win on <date>" MONEYLINE shape.
    """
    q = (market.get("question") or "").lower()
    events = market.get("events") or []
    event = events[0] if events else {}

    tags = [(t.get("label") or "").lower() for t in (market.get("tags") or [])]
    tags += [(t.get("label") or "").lower() for t in (event.get("tags") or [])]

    # politics first (most specific) — an election "win on <date>" routes here, not sports
    if any(t in tags for t in _POLITICS_TAGS) or any(k in q for k in _POLITICS_KW):
        return "politics"

    slug_tok = _slug_first_token(market.get("slug"))
    event_tok = _slug_first_token(event.get("slug"))
    if (
        any(t in tags for t in _SPORTS_TAGS)
        or any(k in q for k in _SPORTS_KW)
        or slug_tok in _SPORTS_SLUG_TOKENS
        or event_tok in _SPORTS_SLUG_TOKENS
        or _MONEYLINE_RE.search(q)
    ):
        return "sports"
    return None


def build_candidate(market: dict) -> dict:
    """Normalize a Gamma market dict to the candidate schema that /betdaily Phase 3
    specialists read (identical fields to the old inline builder)."""
    prices = json.loads(market.get("outcomePrices", "[]") or "[]")
    outcomes = json.loads(market.get("outcomes", "[]") or "[]")
    yes_ask = float(prices[0]) if prices else None
    events = market.get("events") or []
    # The user-facing URL is the EVENT slug, not the market slug (a market slug with a
    # bin/strike suffix 404s on polymarket.com — lesson from 2026-05-16).
    event_slug = events[0].get("slug") if events else market.get("slug")
    return {
        "event_id": market.get("slug") or market.get("conditionId"),
        "platform": "polymarket",
        "title": market.get("question"),
        "subtitle": market.get("groupItemTitle") or "",
        "outcomes": outcomes,
        "yes_ask": yes_ask,
        "yes_mid": yes_ask,
        "volume": float(market.get("volumeNum") or 0),
        "liquidity_usd": float(market.get("liquidityNum") or 0),
        "close_time": market.get("endDate"),
        "polymarket_market_slug": market.get("slug"),
        "polymarket_event_slug": event_slug,
        "polymarket_url": f"https://polymarket.com/event/{event_slug}",
        "condition_id": market.get("conditionId"),
        "clob_token_ids": market.get("clobTokenIds"),
    }


def _window_bounds(now: datetime, max_days: int) -> tuple[str, str]:
    cutoff = now + timedelta(days=max_days)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return now.strftime(fmt), cutoff.strftime(fmt)


def fetch_in_window_markets(
    now: datetime,
    max_days: int = 3,
    *,
    http_get=_default_http_get,
    page_size: int = PAGE_SIZE,
    max_pages: int = MAX_PAGES,
    pause: float = DEFAULT_PAUSE_S,
) -> list[dict]:
    """Fetch EVERY active Gamma market closing within [now, now+max_days].

    Uses the server-side end_date window filter AND offset pagination so no market
    can be lost to the 100-row page cap. Returns the raw market dicts (unclassified).

    CRITICAL (Issue 2026-06-18-06): this MUST page. A single request returns at most
    `page_size` (100) rows; the rest are silently dropped. The regression test in
    tests/test_polymarket_scan.py drives a buried-at-offset-100 market to ensure this
    never regresses to a single query.

    Robustness: Gamma 422s ("offset too large") past a result-count-dependent ceiling.
    A 422 (or any HTTPError) on a LATER page = end of the reachable set -> stop with
    what we have. A failure on the FIRST page is a genuine outage/bad-params signal ->
    one retry, then raise (never silently return an empty scan, which would look like
    a quiet 0-candidate night — exactly the kind of false-empty M-008 guards against).
    """
    end_min, end_max = _window_bounds(now, max_days)
    out: list[dict] = []
    for page_idx in range(max_pages):
        offset = page_idx * page_size
        url = (
            f"{GAMMA}/markets?active=true&closed=false"
            f"&end_date_min={urllib.parse.quote(end_min)}"
            f"&end_date_max={urllib.parse.quote(end_max)}"
            f"&limit={page_size}&offset={offset}"
        )
        try:
            page = http_get(url)
        except urllib.error.HTTPError:
            if offset > 0:
                break  # offset-too-large ceiling — end of the reachable in-window set
            time.sleep(0.5)
            page = http_get(url)  # first-page retry; if this raises too, fail loud
        if not isinstance(page, list) or not page:
            break
        out.extend(page)
        if len(page) < page_size:
            break  # short final page -> window exhausted
        if pause:
            time.sleep(pause)
    return out


def scan(
    now: datetime,
    max_days: int = 3,
    *,
    enabled_categories=("politics", "sports"),
    caps: dict | None = None,
    http_get=_default_http_get,
    pause: float = DEFAULT_PAUSE_S,
) -> dict:
    """Full Phase-2 scan: fetch all in-window markets (paginated) -> classify ->
    build candidates -> per-category volume-sort + cap.

    Returns {category: {"total_candidates": N, "candidates": [...]}, ...} plus a
    "_raw_in_window" count. A defensive client-side re-filter on endDate guards
    against any market whose window the server filter let slip (same belt-and-
    suspenders as the old Phase 2.5 pass).
    """
    caps = caps or DEFAULT_CAPS
    raw = fetch_in_window_markets(now, max_days, http_get=http_get, pause=pause)
    cutoff = now + timedelta(days=max_days)
    buckets: dict[str, list[dict]] = {c: [] for c in enabled_categories}
    for m in raw:
        ct = m.get("endDate")
        if not ct:
            continue
        try:
            dt = datetime.fromisoformat(ct.replace("Z", "+00:00"))
        except Exception:
            continue
        if not (now <= dt <= cutoff):
            continue
        cat = classify(m)
        if cat in buckets:
            buckets[cat].append(build_candidate(m))
    result: dict = {}
    for cat, cands in buckets.items():
        cands.sort(key=lambda x: -(x.get("volume") or 0))
        cap = caps.get(cat, 25)
        result[cat] = {"total_candidates": len(cands[:cap]), "candidates": cands[:cap]}
    result["_raw_in_window"] = len(raw)
    return result
