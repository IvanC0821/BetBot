"""Validate judge picks against live Kalshi API before logging.

Per Ivan: 'Make sure these are right bets and everything is accurate. You should
know the timestamp I'm running the command and accurate closing time price and
pays per dollar.'

For each pick in a final-picks.json file:
  • Fetch the market live from Kalshi public API
  • Verify status is 'active' — drop closed/settled markets
  • Refresh title, yes_bid, yes_ask, close_time from the API (specialist
    candidates can be stale by the time the judge runs)
  • Recompute EV with fresh prices
  • Drop picks where the API returns 404 or the market doesn't exist
"""

from __future__ import annotations

import json
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

import httpx

KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
POLYMARKET_GAMMA = "https://gamma-api.polymarket.com"
HEADERS = {"Accept": "application/json", "User-Agent": "EdgeFinder/0.1 (validate)"}


def _fetch_market(client: httpx.Client, event_id: str) -> dict | None:
    """Return raw Kalshi market dict or None if not found."""
    try:
        resp = client.get(f"{KALSHI_API}/markets/{event_id}")
        if resp.status_code != 200:
            return None
        return resp.json().get("market") or None
    except Exception:
        return None


def _fetch_polymarket_market(client: httpx.Client, slug: str) -> dict | None:
    """Return raw Polymarket market dict (from Gamma API) or None if not found.

    Polymarket validation path added 2026-05-18 (E-015): prior to this, the
    validator unconditionally hit Kalshi's API for every pick regardless of
    `recommended_venue`, silently dropping Polymarket picks with
    "not found on Kalshi". A Tier A +20% MLB pick was lost this way.
    """
    try:
        resp = client.get(f"{POLYMARKET_GAMMA}/markets", params={"slug": slug})
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, list) or len(data) == 0:
            return None
        return data[0]
    except Exception:
        return None


def validate_picks_file(picks_file: Path) -> dict[str, Any]:
    """Validate every pick in the picks file against live Kalshi data.

    Updates the file in place: refreshed title/prices/close_time, dropped
    invalid picks, recomputed EV. Returns a summary of what changed.
    """
    payload = json.loads(picks_file.read_text())
    picks = payload.get("picks", [])

    valid: list[dict] = []
    dropped: list[dict] = []

    with httpx.Client(timeout=12.0, headers=HEADERS) as client:
        for p in picks:
            event_id = p.get("event_id", "")
            venue = (p.get("recommended_venue") or p.get("platform") or "kalshi").lower()

            if venue == "polymarket":
                m = _fetch_polymarket_market(client, event_id)
                if m is None:
                    dropped.append(
                        {"event_id": event_id, "reason": "not found on Polymarket"}
                    )
                    continue

                if m.get("closed", False) or not m.get("active", True):
                    dropped.append(
                        {
                            "event_id": event_id,
                            "reason": f"polymarket market closed/inactive",
                        }
                    )
                    continue

                try:
                    prices = json.loads(m.get("outcomePrices") or "[]")
                except Exception:
                    prices = []
                if len(prices) < 2:
                    dropped.append(
                        {"event_id": event_id, "reason": "polymarket outcomePrices missing"}
                    )
                    continue

                # Polymarket binary markets: outcomes[0] is "Yes" (or first option),
                # outcomes[1] is "No". Prices are decimal probabilities 0-1 that
                # also serve as live mid quotes. No separate bid/ask via Gamma —
                # use the price as both bid and ask.
                yes_ask = float(prices[0])
                no_ask = float(prices[1])
                if yes_ask <= 0 or yes_ask >= 1.0:
                    dropped.append(
                        {
                            "event_id": event_id,
                            "reason": f"polymarket untradeable (yes={yes_ask})",
                        }
                    )
                    continue
                yes_bid = yes_ask  # Gamma doesn't expose bid/ask spread separately
                no_bid = no_ask
                yes_mid = yes_ask

                old_title = p.get("title", "")
                old_close = p.get("close_time", "")
                old_ask = p.get("yes_ask", 0.0)

                p["title"] = m.get("question") or old_title
                p["close_time"] = m.get("endDate") or old_close
                p["yes_bid"] = yes_bid
                p["yes_ask"] = yes_ask
                p["yes_mid"] = yes_mid
                p["no_bid"] = no_bid
                p["no_ask"] = no_ask

                # Make sure the event slug (for the consumer URL) round-trips
                events = m.get("events") or []
                if events and isinstance(events, list):
                    event_slug = events[0].get("slug")
                    if event_slug:
                        p["polymarket_event_slug"] = event_slug
                        p["polymarket_url"] = (
                            f"https://polymarket.com/event/{event_slug}"
                        )

                true_p_yes = float(p.get("true_probability", yes_mid))
                true_p_yes = max(0.01, min(0.99, true_p_yes))
                side = p.get("side", "yes").lower()
                if side == "no":
                    entry = max(0.01, no_ask)
                    win_p = 1.0 - true_p_yes
                else:
                    entry = max(0.01, yes_ask)
                    win_p = true_p_yes
                decimal = 1.0 / entry
                p["ev_pct"] = (win_p * decimal - 1.0) * 100.0

                changes = []
                if old_title and old_title != p["title"]:
                    changes.append(f"title: '{old_title[:40]}' -> '{p['title'][:40]}'")
                if old_close and old_close != p["close_time"]:
                    changes.append(f"close: {old_close} -> {p['close_time']}")
                if abs(old_ask - yes_ask) > 0.02:
                    changes.append(f"yes_ask: {old_ask:.2f} -> {yes_ask:.2f}")
                if changes:
                    p["validation_changes"] = changes

                valid.append(p)
                continue

            # Default: Kalshi validation path
            m = _fetch_market(client, event_id)

            if m is None:
                dropped.append({"event_id": event_id, "reason": "not found on Kalshi"})
                continue

            status = (m.get("status") or "").lower()
            if status not in ("active", "open"):
                dropped.append(
                    {"event_id": event_id, "reason": f"market status={status} (not active)"}
                )
                continue

            yes_bid = float(m.get("yes_bid_dollars") or m.get("yes_bid") or 0)
            yes_ask = float(m.get("yes_ask_dollars") or m.get("yes_ask") or 0)
            # Read NO-side directly. Kalshi reports no_ask_dollars separately
            # from yes_ask because the bid/ask spread is two-sided: in general
            # yes_ask + no_ask > 1.0 (the difference IS the spread/vig).
            # Deriving no_ask = 1 - yes_ask was a "zero-vig proxy" that
            # systematically understated entry cost on NO bets, inflating
            # ev_pct by 4-27pp (Issue 2026-05-16-01).
            no_bid = float(m.get("no_bid_dollars") or m.get("no_bid") or 0)
            no_ask = float(m.get("no_ask_dollars") or m.get("no_ask") or 0)

            if yes_ask <= 0 or yes_ask >= 1.0 or yes_bid <= 0:
                dropped.append(
                    {
                        "event_id": event_id,
                        "reason": f"untradeable (bid={yes_bid}, ask={yes_ask})",
                    }
                )
                continue

            yes_mid = (yes_bid + yes_ask) / 2.0

            # Refresh fields from live Kalshi data
            old_title = p.get("title", "")
            old_close = p.get("close_time", "")
            old_ask = p.get("yes_ask", 0.0)

            p["title"] = m.get("title") or m.get("yes_sub_title") or old_title
            p["close_time"] = m.get("close_time") or old_close
            p["yes_bid"] = yes_bid
            p["yes_ask"] = yes_ask
            p["yes_mid"] = yes_mid
            # Persist real NO-side quotes so downstream (ingest_picks, display)
            # uses the actual execution cost, not the zero-vig derivation.
            p["no_bid"] = no_bid
            p["no_ask"] = no_ask if no_ask > 0 else round(1.0 - yes_ask, 4)

            # Recompute EV with fresh prices, preserving specialist's true_probability
            true_p_yes = float(p.get("true_probability", yes_mid))
            true_p_yes = max(0.01, min(0.99, true_p_yes))
            side = p.get("side", "yes").lower()
            if side == "no":
                # Use the real no_ask. Fall back to zero-vig proxy only if API
                # didn't return no_ask (rare — usually only on dead markets).
                entry = max(0.01, p["no_ask"])
                win_p = 1.0 - true_p_yes
            else:
                entry = max(0.01, yes_ask)
                win_p = true_p_yes
            decimal = 1.0 / entry
            p["ev_pct"] = (win_p * decimal - 1.0) * 100.0

            # Track significant changes for audit
            changes = []
            if old_title and old_title != p["title"]:
                changes.append(f"title: '{old_title[:40]}' -> '{p['title'][:40]}'")
            if old_close and old_close != p["close_time"]:
                changes.append(f"close: {old_close} -> {p['close_time']}")
            if abs(old_ask - yes_ask) > 0.02:
                changes.append(f"yes_ask: {old_ask:.2f} -> {yes_ask:.2f}")
            if changes:
                p["validation_changes"] = changes

            valid.append(p)

    # Re-rank survivors by quality_score if present, else by EV.
    # Coerce with `or 0.0` (not the .get default) so an explicit null — e.g. a
    # hypothesis pick that bypasses quality-scoring writes quality_score: null —
    # sorts as 0.0 instead of crashing on float-vs-None comparison. (E-031, 2026-05-30)
    valid.sort(
        key=lambda x: (
            x.get("quality_score") or 0.0,
            x.get("ev_pct") or 0.0,
        ),
        reverse=True,
    )
    for i, p in enumerate(valid, 1):
        p["rank"] = i

    payload["picks"] = valid
    payload["validated_at"] = datetime.now(UTC).isoformat()
    payload["validation_dropped"] = dropped
    picks_file.write_text(json.dumps(payload, indent=2))

    return {
        "validated_at": payload["validated_at"],
        "valid_count": len(valid),
        "dropped_count": len(dropped),
        "dropped": dropped,
    }


def latest_paper_bets_today(db_path: Path, mode: str = "paper") -> list[dict]:
    """Return active paper bets placed during the current EDT trading day.

    'Today' resets at midnight EDT (4am UTC / 5am UTC during EST). This
    matches Ivan's mental model — '/kalshidaily' should give fresh picks
    when his calendar day flips, not at 8pm EDT (UTC midnight).
    """
    from datetime import datetime as _dt
    try:
        from zoneinfo import ZoneInfo
        EDT = ZoneInfo("America/New_York")
    except ImportError:
        EDT = UTC  # fallback to UTC if zoneinfo missing

    from .db.store import get_connection, init_db

    init_db(db_path)
    conn = get_connection(db_path)
    try:
        # Get all pending bets and filter in Python so we can localize the
        # placed_at timestamp to EDT before comparing dates.
        rows = conn.execute(
            """SELECT * FROM bets
                WHERE mode = ? AND status = 'pending' AND archived = 0
                ORDER BY id""",
            (mode,),
        ).fetchall()
        today_edt = _dt.now(EDT).date()
        result = []
        for r in rows:
            placed_str = r["placed_at"] or ""
            try:
                placed_utc = _dt.fromisoformat(placed_str.replace("Z", "+00:00"))
                placed_edt = placed_utc.astimezone(EDT)
                if placed_edt.date() == today_edt:
                    result.append(dict(r))
            except (ValueError, AttributeError):
                continue
        return result
    finally:
        conn.close()
