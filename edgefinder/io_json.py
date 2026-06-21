"""JSON IO for the agent-orchestrated daily pipeline.

`edgefinder candidates` emits research-worthy candidates as JSON so
specialist agents can pick them up. `edgefinder ingest-picks` consumes
the judge agent's final top-5 JSON and logs them as paper bets.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from .odds import compute_ev_pct
from .research.runner import ResearchResult, persist_research
from .scan import Candidate, scan_kalshi
from .tracker import Bet, DEFAULT_DB, add_bet


def dump_candidates(
    *,
    db_path: Path = DEFAULT_DB,
    max_pages: int = 5,
    page_size: int = 100,
    category: str | None = None,
    limit: int | None = None,
    max_days_to_close: int | None = None,
) -> dict[str, Any]:
    """Run a fresh scan and dump candidates as a JSON-serializable dict.

    Optionally filter by category. `max_days_to_close=None` uses the
    scanner's default (7 days). Set explicitly to override.
    """
    scan_kwargs = dict(db_path=db_path, max_pages=max_pages, page_size=page_size)
    if max_days_to_close is not None:
        scan_kwargs["max_days_to_close"] = max_days_to_close
    scanned, candidates = scan_kalshi(**scan_kwargs)

    if category:
        candidates = [c for c in candidates if c.category == category]

    now = datetime.now(UTC)

    if limit:
        # Sort: prefer near-term close + near-50% (research room) + tight spread.
        def score(c: Candidate) -> float:
            days = (
                (c.close_time - now).total_seconds() / 86400.0
                if c.close_time
                else 365.0
            )
            # Near-term bonus: closes today = +1.0, closes in 7 days = +0.15
            near_term = max(0.0, 1.0 - days / 7.0)
            room = 0.5 - abs(c.yes_mid - 0.5)
            tight = max(0.0, 0.08 - c.spread)
            return near_term * 2.0 + room + tight
        candidates = sorted(candidates, key=score, reverse=True)[:limit]

    payload: dict[str, Any] = {
        "scanned_at": datetime.now(UTC).isoformat(),
        "total_scanned": scanned,
        "total_candidates": len(candidates),
        "filter_category": category,
        "max_days_to_close": max_days_to_close,
        "candidates": [
            {
                "event_id": c.event_id,
                "category": c.category,
                "title": c.title,
                "yes_mid": c.yes_mid,
                "yes_bid": c.yes_bid,
                "yes_ask": c.yes_ask,
                "spread": c.spread,
                "liquidity_usd": c.liquidity_usd,
                "volume": c.volume,
                "close_time": c.close_time.isoformat() if c.close_time else None,
                "days_to_close": round(
                    (c.close_time - now).total_seconds() / 86400.0, 2
                ) if c.close_time else None,
            }
            for c in candidates
        ],
    }
    return payload


def ingest_picks(
    picks_file: Path,
    *,
    db_path: Path = DEFAULT_DB,
    stake: float = 10.0,
    mode: str = "paper",
    validate_with_kalshi: bool = True,
) -> dict[str, Any]:
    """Read a picks JSON file produced by the judge agent and log paper bets.

    Expected schema:
    {
      "judged_at": "2026-05-12T...",
      "picks": [
        {
          "event_id": "KXBOND-30-CAL",
          "category": "culture",
          "side": "yes",
          "title": "...",
          "yes_ask": 0.51,
          "yes_mid": 0.50,
          "true_probability": 0.45,
          "confidence": "medium",
          "adjustment_from_market": -0.05,
          "reasoning": "...",
          "key_factors_for_yes": ["..."],
          "key_factors_for_no": ["..."],
          "sources": ["..."],
          "agent": "kalshi-culture-analyst"
        }
      ]
    }
    """
    # Step 1: validate against live Kalshi API. Drops markets that no longer
    # exist or are closed/settled, refreshes title/prices/close_time. Keeps
    # paper-bet accuracy honest to the moment of logging.
    validation_report = None
    if validate_with_kalshi:
        from .validate import validate_picks_file
        validation_report = validate_picks_file(Path(picks_file))

    payload = json.loads(Path(picks_file).read_text())

    # Issue 2026-05-21-04 defense-in-depth: the judge agent is an LLM and its
    # output contract drifts (this is the 3rd serialization regression — see
    # Issues 2026-05-16-02, 2026-05-21-04). The canonical contract is ONE
    # "picks" array (kalshi-bet-judge.md §6 rule 1). If the judge nonetheless
    # emits a separate "hypothesis_picks" array, merge it in here rather than
    # silently dropping every hypothesis bet. Loud warning so the regression
    # stays visible — E-019 still catches it in the double-checker.
    picks_list = list(payload.get("picks", []))
    stray_hyp = payload.get("hypothesis_picks")
    if stray_hyp:
        print(
            f"[warn] final-picks.json has a separate 'hypothesis_picks' array "
            f"({len(stray_hyp)} picks) — contract violation E-019. Merging into "
            f"'picks'. Fix the judge output contract."
        )
        picks_list.extend(stray_hyp)

    logged = []
    skipped_repeats = []
    for p in picks_list:
        # Issue 2026-05-21-04 defense-in-depth: ingest requires a numeric
        # `true_probability`. If the judge omitted it but supplied the
        # calibration-capped `effective_true_probability` (or the raw
        # `claimed_true_probability`), recover from those instead of aborting
        # the whole ingest with a KeyError. Loud warning — E-019 catches it.
        if "true_probability" not in p:
            fallback = p.get("effective_true_probability")
            if fallback is None:
                fallback = p.get("claimed_true_probability")
            if fallback is not None:
                print(
                    f"[warn] pick {p.get('event_id')!r} missing 'true_probability' "
                    f"— recovered from effective/claimed_true_probability "
                    f"({fallback}). Contract violation E-019; fix the judge."
                )
                p["true_probability"] = fallback
        # Dedup: skip if there's already a pending non-archived bet on the same
        # (event_id, side, book). Same-day re-runs of /betdaily would otherwise
        # stack duplicates — see CLAUDE.md "repeats flagged, not duplicated" rule.
        side_norm = p.get("side", "yes").lower()
        venue_norm = (p.get("recommended_venue") or "kalshi").lower()
        from .db.store import get_connection as _get_conn, init_db as _init_db
        _init_db(db_path)
        _conn = _get_conn(db_path)
        try:
            _existing = _conn.execute(
                "SELECT id FROM bets WHERE event_id = ? AND side = ? "
                "AND book = ? AND status = 'pending' AND archived = 0",
                (p["event_id"], side_norm, venue_norm),
            ).fetchone()
        finally:
            _conn.close()
        if _existing is not None:
            skipped_repeats.append({
                "event_id": p["event_id"],
                "side": side_norm,
                "book": venue_norm,
                "already_active_as": _existing["id"],
            })
            print(
                f"[skip] repeat — {p['event_id']} {side_norm} ({venue_norm}) "
                f"already active as #{_existing['id']}"
            )
            continue

        yes_ask = float(p["yes_ask"])
        yes_mid = float(p.get("yes_mid", yes_ask))
        # Real no_ask from validator (or fall back to zero-vig proxy if missing).
        # Issue 2026-05-16-01: using 1-yes_ask for NO entry price systematically
        # inflated NO-side EV by 4-27pp because it ignored the bid/ask spread.
        no_ask = float(p["no_ask"]) if p.get("no_ask") is not None else round(1.0 - yes_ask, 4)
        true_p_yes = float(p["true_probability"])
        true_p_yes = max(0.01, min(0.99, true_p_yes))
        side = p.get("side", "yes").lower()
        # For YES bets: entry_price = yes_ask, win_p = true_p_yes.
        # For NO bets: entry_price = no_ask (real, from Kalshi API), win_p = 1 - true_p_yes.
        if side == "no":
            entry_price = max(0.01, min(0.99, no_ask))
            win_p = 1.0 - true_p_yes
            # E-040 (2026-06-08): detect convention mismatch — judge contract requires
            # true_probability = P(YES), but some specialists write P(NO wins) instead.
            # When the judge emits P(NO wins) as true_probability, 1 - true_p_yes gives
            # P(YES), producing a win_p near zero and a large-negative EV for a bet the
            # judge approved.  Guard: our_side_implied_prob is always P(our-side wins), so
            # it should roughly agree with win_p when both are correctly derived.
            # If win_p < 0.20 AND our_side_implied_prob > 0.40, that is the E-040 signature.
            our_side_ip = float(p.get("our_side_implied_prob", win_p))
            if win_p < 0.20 and our_side_ip > 0.40:
                import warnings
                warnings.warn(
                    f"E-040: probable true_probability convention mismatch for NO pick "
                    f"event_id={p.get('event_id')} — win_p={win_p:.4f} but "
                    f"our_side_implied_prob={our_side_ip:.4f}. Judge may have written "
                    f"P(NO wins) instead of P(YES). Recovering by treating "
                    f"true_probability as P(NO wins) → win_p = true_p_yes. "
                    f"Fix the judge output contract (kalshi-bet-judge.md rule 2).",
                    stacklevel=2,
                )
                win_p = true_p_yes  # recover: judge wrote P(NO wins), so win_p = that value
            # entry_mid is the market's implied prob of our side; for NO it's
            # (no_bid + no_ask) / 2 if available, else (1 - yes_mid).
            no_bid = float(p.get("no_bid") or (1.0 - yes_mid))
            entry_mid = max(0.01, min(0.99, (no_bid + no_ask) / 2.0))
        else:
            entry_price = max(0.01, min(0.99, yes_ask))
            win_p = true_p_yes
            entry_mid = max(0.01, min(0.99, yes_mid))
        decimal_at_entry = 1.0 / entry_price
        ev_pct = compute_ev_pct(win_p, decimal_at_entry)
        # For CLV / tracker book-keeping we store the probability of OUR side.
        # price_implied_p_at_entry = entry_price (the price WE paid in $ ≡ implied p of OUR outcome)
        # fair_p = win_p (our estimate of the probability of OUR outcome happening)
        # market_p = entry_mid (market's implied probability of OUR outcome, mid-price)

        # Persist research artifact — store the probability of OUR side outcome
        r = ResearchResult(
            candidate_event_id=p["event_id"],
            true_probability=win_p,
            confidence=p.get("confidence", "medium"),
            key_factors_for_yes=list(p.get("key_factors_for_yes", [])),
            key_factors_for_no=list(p.get("key_factors_for_no", [])),
            sources=list(p.get("sources", [])),
            reasoning=p.get("reasoning", ""),
            adjustment_from_market=float(p.get("adjustment_from_market", 0.0)),
        )
        persist_research(
            r,
            depth="deep",
            model=p.get("agent", "manual"),
            db_path=db_path,
        )

        # Title + close_time are stored on the bet row so /kalshireflect can
        # show the exact Kalshi question without joining the events table.
        from datetime import datetime as _dt
        bet_title = p.get("title", "")
        bet_close_time = None
        if p.get("close_time"):
            try:
                bet_close_time = _dt.fromisoformat(p["close_time"].replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                bet_close_time = None

        # E-026 auto-enrich (binding 2026-05-25): Polymarket binary markets
        # whose `outcomes` array is not literally ["Yes","No"] (e.g.,
        # ["Phoenix Mercury","New York Liberty"], ["Over","Under"]) render in
        # the Bet Ledger as just `Side: NO`, leaving Ivan unable to translate
        # NO → which team / direction. Append "— NO = <outcomes[1]>" (or YES
        # variant) at ingest so the title reads unambiguously.
        outcomes_raw = p.get("outcomes") or []
        if (
            venue_norm == "polymarket"
            and isinstance(outcomes_raw, list)
            and len(outcomes_raw) == 2
            and {str(o).strip().lower() for o in outcomes_raw} != {"yes", "no"}
        ):
            chosen_outcome = outcomes_raw[0] if side_norm == "yes" else outcomes_raw[1]
            disambig_tag = f" — {side_norm.upper()} = {chosen_outcome}"
            # Avoid double-appending if specialist already enriched the title
            if disambig_tag not in bet_title and f"= {chosen_outcome}" not in bet_title:
                bet_title = f"{bet_title}{disambig_tag}"

        # Tier comes from the judge. Accept either the long form ('conviction' /
        # 'exploration') or the short display form ('A' / 'B'). Pre-tier-system
        # picks (no `tier` key at all) default to 'conviction' for backward compat.
        # **Strict validation**: if `tier` is explicitly set but not in the
        # alias map, raise. Silent fallback to 'conviction' (the pre-fix behavior)
        # masked Issue 2026-05-16-02 for an entire /betdaily cycle.
        raw_tier = p.get("tier")
        if raw_tier is None:
            tier = "conviction"
        else:
            tier_raw = str(raw_tier).strip().lower()
            tier_map = {
                "conviction": "conviction", "a": "conviction",
                "exploration": "exploration", "b": "exploration",
            }
            if tier_raw not in tier_map:
                raise ValueError(
                    f"Pick {p.get('event_id')!r} has unrecognized tier {raw_tier!r}. "
                    f"Must be one of: conviction, exploration, A, B."
                )
            tier = tier_map[tier_raw]

        # Optional hypothesis_id — set when the pick is a designated test for an
        # entry in 05 Tracking/Hypotheses.md. Format: "HYP-NNN". Just passed through.
        hypothesis_id = p.get("hypothesis_id")
        if hypothesis_id is not None:
            hypothesis_id = str(hypothesis_id).strip().upper()
            if not hypothesis_id.startswith("HYP-"):
                raise ValueError(
                    f"Pick {p.get('event_id')!r} has malformed hypothesis_id "
                    f"{p.get('hypothesis_id')!r}. Must be 'HYP-NNN'."
                )

        # Optional subtype — near-lock / structural-pattern tag emitted by the
        # judge or carried through from specialist. Valid values:
        #   live_obs_confirms, in_progress_resolved, stale_quote_gap,
        #   polymarket_pegged_extreme, narrow_bin_no, offset_bin
        # NULL is acceptable for bets without a structural tag.
        # Added 2026-05-23 to enable HYP-008 per-subtype stratification
        # (sug-2026-05-23-01 — duo first-cycle ACCEPT).
        subtype = p.get("subtype")
        if subtype is not None:
            subtype = str(subtype).strip().lower() or None

        # Optional true_p_band — calibration bucket for HYP-006 stratification.
        # Auto-derived from win_p if the judge didn't emit one explicitly.
        true_p_band = p.get("true_p_band")
        if true_p_band is None and win_p is not None:
            # Floor-to-10s — '0-10', '10-20', ..., '90-100'
            wp = max(0.0, min(1.0, win_p)) * 100.0
            lo = int(wp // 10) * 10
            hi = lo + 10
            true_p_band = f"{lo}-{hi}"
        elif true_p_band is not None:
            true_p_band = str(true_p_band).strip() or None

        bet = Bet(
            category=p["category"],
            event_id=p["event_id"],
            market_type="binary",
            side=side,
            stake=stake,
            price_decimal_at_entry=decimal_at_entry,
            price_implied_p_at_entry=entry_price,
            model_p=None,
            market_p=entry_mid,
            fair_p=win_p,
            ev_pct=ev_pct,
            research_summary=(
                f"[{r.confidence}]"
                + (f"[pre_cap_ev={p.get('pre_cap_ev_pct')}%]" if p.get("pre_cap_ev_pct") is not None else "")
                + f" {r.reasoning[:480]}"
            ),
            mode=mode,
            # Real venue, not a hardcoded 'kalshi' — add_bet derives fee_est
            # from the book (kalshi fee formula vs polymarket $0), so the Bet
            # must carry the actual venue at insert time. The post-insert
            # UPDATE below still sets book (same value, unchanged behavior).
            book=venue_norm,
            tier=tier,
            hypothesis_id=hypothesis_id,
            subtype=subtype,
            true_p_band=true_p_band,
        )
        bid = add_bet(bet, db_path=db_path)
        # Backfill title, close_time, external_url, and book on the row after insert.
        venue = (p.get("recommended_venue") or "kalshi").lower()
        if venue == "polymarket":
            # Polymarket frontend URLs use the EVENT slug, not the market slug.
            # Market slugs (with bin/strike suffix like '-84-85f') 404 on the
            # consumer site even when the Gamma API recognizes them.
            # Preference: explicit polymarket_url > explicit polymarket_event_slug
            #             > derived from Gamma API > fallback to market slug (may 404).
            event_slug = p.get("polymarket_event_slug")
            if not event_slug and not p.get("polymarket_url"):
                # Fetch canonical event slug from Gamma API. Failure is non-fatal —
                # we'll fall back to event_id and risk a 404, which is no worse
                # than the prior behavior.
                try:
                    import urllib.request, json as _json2
                    req = urllib.request.Request(
                        f"https://gamma-api.polymarket.com/markets?slug={p['event_id']}",
                        headers={"User-Agent": "Mozilla/5.0"},
                    )
                    with urllib.request.urlopen(req, timeout=8) as r:
                        data = _json2.loads(r.read())
                    m = data[0] if isinstance(data, list) and data else data
                    events = (m or {}).get("events") or []
                    if events:
                        event_slug = events[0].get("slug")
                except Exception as e:
                    print(f"[warn] polymarket event-slug lookup failed for {p['event_id']}: {e}")
            event_slug = event_slug or p["event_id"]  # last-resort fallback
            ext_url = p.get("polymarket_url") or f"https://polymarket.com/event/{event_slug}"
        else:
            # Kalshi consumer URL pattern is 3-segment:
            #   `kalshi.com/markets/<series_ticker.lower>/<series_title_slug>/<event_ticker.lower>`
            # Example: `kalshi.com/markets/kxhighchi/highest-temperature-in-chicago/kxhighchi-26may17`
            # The 1-segment form (just series) also works but doesn't deep-link to the
            # specific date's event. Ivan reported the 1-segment URL didn't take him to
            # the right page — building 3-segment now (binding 2026-05-17).
            import re
            series_ticker = p.get("kalshi_series_ticker")
            event_ticker = p.get("kalshi_event_ticker")
            series_title = p.get("kalshi_series_title")
            if not (series_ticker and event_ticker and series_title):
                try:
                    import urllib.request, json as _json2
                    # Fetch the market — gives series_ticker + event_ticker
                    req = urllib.request.Request(
                        f"https://api.elections.kalshi.com/trade-api/v2/markets/{p['event_id']}",
                        headers={"User-Agent": "Mozilla/5.0"},
                    )
                    with urllib.request.urlopen(req, timeout=8) as r:
                        m = _json2.loads(r.read()).get("market", {})
                    event_ticker = event_ticker or m.get("event_ticker")
                    # Get series_ticker from event_ticker (strip last segment)
                    if not series_ticker and event_ticker:
                        parts = event_ticker.split("-")
                        series_ticker = parts[0] if parts else event_ticker
                    # Fetch the series — gives the title for slug derivation
                    if series_ticker and not series_title:
                        sreq = urllib.request.Request(
                            f"https://api.elections.kalshi.com/trade-api/v2/series/{series_ticker}",
                            headers={"User-Agent": "Mozilla/5.0"},
                        )
                        with urllib.request.urlopen(sreq, timeout=8) as r:
                            series = _json2.loads(r.read()).get("series", {})
                        series_title = series.get("title", "")
                except Exception as e:
                    print(f"[warn] kalshi URL lookup failed for {p['event_id']}: {e}")
            # Slugify series title: lowercase, replace non-alphanum with hyphens, strip
            def _slugify(s: str) -> str:
                s = (s or "").lower()
                s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
                return s
            if series_ticker and event_ticker and series_title:
                slug = _slugify(series_title)
                ext_url = (
                    f"https://kalshi.com/markets/"
                    f"{series_ticker.lower()}/{slug}/{event_ticker.lower()}"
                )
            elif series_ticker:
                # Series-only fallback (lands on series page, not deep event)
                ext_url = f"https://kalshi.com/markets/{series_ticker.lower()}"
            else:
                # Last resort — full market ticker
                ext_url = f"https://kalshi.com/markets/{p['event_id'].lower()}"
        if bet_title or bet_close_time or ext_url or venue:
            from .db.store import transaction as _tx
            with _tx(db_path) as conn:
                conn.execute(
                    "UPDATE bets SET title = ?, close_time = ?, external_url = ?, book = ? WHERE id = ?",
                    (
                        bet_title,
                        bet_close_time.isoformat() if bet_close_time else None,
                        ext_url,
                        venue,
                        bid,
                    ),
                )
        logged.append({"bet_id": bid, "event_id": p["event_id"], "ev_pct": ev_pct})

    # Sync the vault ledger after logging.
    # Issue 2026-05-21-03: `ingest-picks` no longer writes the vault Daily
    # Report. The old `write_daily_report` call regenerated
    # `05 Tracking/Daily Reports/<date>.md` from a stale pre-2026-05-15
    # template ("# Picks for / ## Top 5", frontmatter crediting the deleted
    # /kalshidaily + /kalshireflect commands), clobbering the proper report
    # on every run. The Bet Ledger is the canonical view (CLAUDE.md binding);
    # /betdaily Phase 7 owns the vault Daily Report. ingest only syncs ledgers.
    try:
        from .vault import vault_sync_from_db
        vault_sync_from_db(db_path)
    except Exception as e:
        # Vault sync is best-effort — don't fail ingest if it errors
        print(f"[warn] vault sync failed: {e}")

    return {
        "logged_count": len(logged),
        "logged": logged,
        "skipped_repeats": skipped_repeats,
        "validation": validation_report,
    }
