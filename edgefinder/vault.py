"""Obsidian vault integration for EdgeFinder.

Writes the bet ledger, daily reports, and ensures the folder structure exists.
The reflection analyst writes per-bet research notes and reflection summaries
directly via the Write tool — those don't go through this module.
"""

from __future__ import annotations

import os
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from edgefinder.position import position_headline

try:
    from zoneinfo import ZoneInfo
    EDT = ZoneInfo("America/New_York")
except ImportError:
    EDT = UTC  # fallback

VAULT_ROOT = Path(
    os.path.expanduser(
        os.environ.get(
            "EDGEFINDER_VAULT",
            "~/Documents/Obsidian Vault/work/active/EdgeFinder",
        )
    )
)
TRACKING_DIR = VAULT_ROOT / "05 Tracking"
RESEARCH_DIR = VAULT_ROOT / "06 Research"
REFLECTIONS_DIR = VAULT_ROOT / "07 Reflections"
DAILY_REPORTS_DIR = TRACKING_DIR / "Daily Reports"
LEDGER_PATH = TRACKING_DIR / "1 - Bet Ledger.md"
HYPOTHESIS_LEDGER_PATH = TRACKING_DIR / "2 - Hypothesis Ledger.md"

CATEGORIES = ["sports", "politics", "economics", "weather", "culture", "other"]


def init_vault_structure() -> dict[str, list[str]]:
    """Create the folder structure + _Index.md scaffolds if missing.
    Idempotent — re-running is safe."""
    created = []
    skipped = []

    # Top-level folders
    for folder in (TRACKING_DIR, RESEARCH_DIR, REFLECTIONS_DIR, DAILY_REPORTS_DIR):
        if folder.exists():
            skipped.append(str(folder.relative_to(VAULT_ROOT)))
        else:
            folder.mkdir(parents=True, exist_ok=True)
            created.append(str(folder.relative_to(VAULT_ROOT)))

    # Per-category research subfolders
    for cat in CATEGORIES:
        sub = RESEARCH_DIR / cat.title()
        if sub.exists():
            skipped.append(str(sub.relative_to(VAULT_ROOT)))
        else:
            sub.mkdir(parents=True, exist_ok=True)
            created.append(str(sub.relative_to(VAULT_ROOT)))
            _write_research_category_index(sub, cat)

    # Top-level index files
    if not (RESEARCH_DIR / "_Index.md").exists():
        _write_research_root_index()
        created.append("06 Research/_Index.md")
    if not (REFLECTIONS_DIR / "_Index.md").exists():
        _write_reflections_index()
        created.append("07 Reflections/_Index.md")
    if not LEDGER_PATH.exists():
        _write_empty_ledger()
        created.append("05 Tracking/1 - Bet Ledger.md")
    if not HYPOTHESIS_LEDGER_PATH.exists():
        _write_empty_hypothesis_ledger()
        created.append("05 Tracking/2 - Hypothesis Ledger.md")

    return {"created": created, "skipped": skipped}


def _write_empty_hypothesis_ledger() -> None:
    """Initial scaffold for Hypothesis Ledger when no hypothesis bets exist yet."""
    HYPOTHESIS_LEDGER_PATH.write_text(
        f"""---
date: {datetime.now(UTC).date().isoformat()}
description: Append-only ledger of every EdgeFinder hypothesis-test bet. Isolated from main paper-sim P/L. Auto-regenerated on every vault-sync.
tags: [edgefinder, ledger, hypotheses, tracking]
aliases: [Hypothesis Ledger]
---

# Hypothesis Ledger

> Hypothesis-test bets only. These are intentionally lower-confidence picks that bypass the +5-50% EV envelope to test active hypotheses. They live here so they don't pollute the main paper-sim P/L. See [[Hypotheses|Hypothesis Register]] for the test designs, [[Bet Ledger]] for main paper bets.

_(no hypothesis tests logged yet — run `/betdaily` and a hypothesis-tagged pick will appear here when a specialist surfaces a candidate that fits an active hypothesis.)_

## Related
- [[Hypotheses]] — register of active hypotheses
- [[Bet Ledger]] — main paper bets (excludes hypothesis tests)
- [[EdgeFinder]] — project hub
"""
    )


def _write_research_root_index() -> None:
    (RESEARCH_DIR / "_Index.md").write_text(
        """---
date: """ + datetime.now(UTC).date().isoformat() + """
description: Index of EdgeFinder per-bet research notes, organized by category. Each note is one deeply-researched bet — created during /kalshireflect.
tags: [edgefinder, research, index]
---

# EdgeFinder Research

Per-category notes from `/kalshireflect` deep-dives. Each note explores what niche public data could have improved a specific bet's prediction.

## Categories
- [[Sports/_Index|Sports]]
- [[Politics/_Index|Politics]]
- [[Economics/_Index|Economics]]
- [[Weather/_Index|Weather]]
- [[Culture/_Index|Culture]]
- [[Other/_Index|Other]]

## How notes are filed
- Filename: `YYYY-MM-DD - <short-title>.md`
- Frontmatter: bet ID, ticker, category, outcome, related lessons
- Body: research findings, new data sources discovered, links to upstream and downstream notes

## Related
- [[EdgeFinder]] — project hub
- [[Bet Ledger]] — running history of all bets
"""
    )


def _write_research_category_index(folder: Path, category: str) -> None:
    (folder / "_Index.md").write_text(
        f"""---
date: {datetime.now(UTC).date().isoformat()}
description: Research notes for EdgeFinder {category} category — niche data sources, post-mortems, methodology improvements discovered during /kalshireflect.
tags: [edgefinder, research, {category}, index]
---

# {category.title()} Research

Per-bet research notes for EdgeFinder {category} picks. Each note dives into what specific public data could have changed a pick's outcome.

## Notes
_(auto-populated by /kalshireflect — sorted by date desc)_

## Related
- [[../_Index|All research]]
- [[../../05 Tracking/1 - Bet Ledger|Bet Ledger]]
- [[../../EdgeFinder|EdgeFinder hub]]
"""
    )


def _write_reflections_index() -> None:
    (REFLECTIONS_DIR / "_Index.md").write_text(
        """---
date: """ + datetime.now(UTC).date().isoformat() + """
description: Index of EdgeFinder reflection sessions — one file per /kalshireflect run. Cross-references the per-bet research notes that came out of each session.
tags: [edgefinder, reflection, index]
---

# EdgeFinder Reflections

One file per `/kalshireflect` session. Each summarizes what bets were processed, what new data sources got added to specialist toolkits, and which topics (if any) were marked as "avoid."

## Sessions
_(auto-populated by /kalshireflect — sorted by date desc)_

## Related
- [[../06 Research/_Index|Research]] — the per-bet notes that came out of these sessions
- [[../05 Tracking/1 - Bet Ledger|Bet Ledger]]
- [[../EdgeFinder|EdgeFinder hub]]
"""
    )


def _write_empty_ledger() -> None:
    LEDGER_PATH.write_text(
        """---
date: """ + datetime.now(UTC).date().isoformat() + """
description: Append-only ledger of every EdgeFinder paper bet. /kalshidaily appends new picks at the top, /kalshireflect fills outcomes when bets settle.
tags: [edgefinder, ledger, tracking]
aliases: [Bet Ledger]
---

# Bet Ledger

> Append-only history of every EdgeFinder paper bet. Read top-down to see chronological order.

## Running Totals

- **Total bets placed**: 0
- **Settled**: 0 (0W–0L)
- **Pending**: 0
- **Total stake**: $0.00
- **Total payout**: $0.00
- **Net P/L**: $+0.00
- **Net P/L after fees**: $+0.00 (est fees $0.00)
- **Gate CLV (robust w+s median)**: — (target ≥ +2%, N=0) · CLV by outcome: winners — / losers —
- **Hit rate**: — (context only — lagging indicator)

_(auto-recomputed on every append / settle)_

## All Bets

| Placed | # | Cat | Ticker | Bet | Side | Stake | Pays/$1 | EV% | Status | Outcome | Settled | Net | Research |
|--------|---|-----|--------|-----|------|-------|---------|-----|--------|---------|---------|-----|----------|

## Related
- [[EdgeFinder]] — project hub
- [[06 Research/_Index|Research notes]]
- [[07 Reflections/_Index|Reflection sessions]]
"""
    )


# ============================================================================
# Ledger helpers — called by ingest_picks and settle_with_outcome
# ============================================================================


def _fmt_edt(iso_utc: str | None, fmt: str = "%Y-%m-%d %H:%M EDT") -> str:
    if not iso_utc:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        return dt.astimezone(EDT).strftime(fmt)
    except (ValueError, AttributeError):
        return "—"


def _ledger_row(bet: dict[str, Any], rank: int) -> str:
    """Build one markdown table row from a bet dict."""
    placed = _fmt_edt(bet.get("placed_at"), "%Y-%m-%d %H:%M")
    settled = _fmt_edt(bet.get("settled_at"), "%H:%M %m/%d") if bet.get("settled_at") else "—"
    closes = _fmt_edt(bet.get("close_time"), "%a %m/%d %-I:%M%p EDT") if bet.get("close_time") else "—"
    ticker = bet.get("event_id", "")
    venue = (bet.get("book") or "kalshi").title()
    tier_raw = (bet.get("tier") or "conviction").lower()
    tier_cell = "A" if tier_raw == "conviction" else "B"
    url = bet.get("external_url") or ""
    ticker_cell = f"[`{ticker}`]({url})" if url else f"`{ticker}`"
    # E-051: the "Bet" column leads with the translated POSITION action
    # ("Back Boston", "Bet UNDER 8.5 total runs") when position_headline can
    # derive it — same source as the callouts above, so the audit table stays
    # consistent with the primary callout surface instead of showing a bare
    # question + YES/NO. Falls back to the market question on None (ambiguous /
    # unsupported type). The contract side stays in the separate Side column.
    bet_cell = (position_headline(bet) or bet.get("title") or "").replace("**", "").replace("|", "/")
    if len(bet_cell) > 40:
        bet_cell = bet_cell[:37] + "..."
    side = (bet.get("side") or "").upper()
    stake = bet.get("stake") or 0
    decimal = bet.get("price_decimal_at_entry") or 0
    ev = bet.get("ev_pct")
    ev_str = f"{ev:+.1f}%" if ev is not None else "—"
    status = bet.get("status") or "pending"
    outcome = ""
    net = ""
    if status == "won":
        outcome = "✓ WON"
        net = f"+${(bet.get('payout') or 0) - stake:.2f}"
    elif status == "lost":
        outcome = "✗ LOST"
        net = f"-${stake:.2f}"
    elif status in ("push", "void"):
        outcome = status.upper()
        net = "$0.00"
    # Archived rows are filtered out before reaching here (per Ivan 2026-05-24:
    # "if its dropped just completely remove it from bet ledger"). This branch
    # is defensive only — if an archived row leaks through, render it visibly
    # so the leak is obvious rather than silently mislabeled as `pending`.
    elif status == "pending" and bet.get("archived"):
        status = "dropped"
        outcome = "✗ DROPPED (leaked)"
        net = "$0.00"
    # Research link: ALWAYS link to the per-category rolling _Index.md (Option A
    # binding 2026-05-17 PM per Ivan). Per-bet notes are inconsistently created;
    # the category _Index is the canonical rolling knowledge store that /betdaily
    # specialists read and /betreflect appends to (depth ladder, confirmed edges,
    # topics to avoid, data sources, trends). One click → all category context.
    cat_dir = (bet.get("category") or "other").title()
    research_link = f"[[06 Research/{cat_dir}/_Index\\|{cat_dir} research]]"
    # Hypothesis-test bets get a HYP-NNN badge in front (always relevant context)
    hyp = bet.get("hypothesis_id")
    if hyp:
        research_link = f"**{hyp}** · {research_link}"
    return (
        f"| {placed} | {rank} | {venue} | {tier_cell} | {bet.get('category','—')} | {ticker_cell} | "
        f"{bet_cell} | {side} | ${stake:.0f} | ${decimal:.2f} | {ev_str} | "
        f"{closes} | {status} | {outcome} | {settled} | {net} | {research_link} |"
    )


def _compute_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    # E-028 guard (2026-05-30, ^change-2026-05-30-01): exclude pre_settle_drop rows
    # from the Running Totals aggregate — same predicate as analytics.py and
    # reflect.py::outcomes_summary. The `rows` list still contains them (so they
    # can be displayed or audited), but they must not inflate settled/wins/losses/net.
    settled = [
        r for r in rows
        if r.get("status") in ("won", "lost", "push", "void")
        and (r.get("archive_reason") or "") != "pre_settle_drop"
    ]
    wins = sum(1 for r in settled if r.get("status") == "won")
    losses = sum(1 for r in settled if r.get("status") == "lost")
    stake_total = sum(r.get("stake") or 0 for r in rows)
    payout_total = sum(r.get("payout") or 0 for r in settled)
    stake_settled = sum(r.get("stake") or 0 for r in settled)
    net = payout_total - stake_settled
    hit_rate = (wins / (wins + losses) * 100.0) if (wins + losses) > 0 else None
    # NOTE: clv_pct is stored as a FRACTION despite the `_pct` name
    # (0.3293 = +32.93%) — multiply by 100 exactly once, at display time.
    # avg_clv is the DEMOTED contaminated aggregate — kept in the totals dict
    # for compat but never rendered (2026-06-09 audit); the headline CLV is
    # the robust gate median + the won/lost split below.
    clv_vals = [r.get("clv_pct") for r in settled if r.get("clv_pct") is not None]
    avg_clv = (sum(clv_vals) / len(clv_vals) * 100.0) if clv_vals else None
    # Gate CLV + CLV-by-outcome + fee-adjusted net — same math as the
    # Analytics Dashboard (single source of truth in analytics.py) so the
    # ledger header and the dashboard can never disagree.
    from .analytics import _clv_pcts, _clv_by_outcome, _fee_stats, _gate_clv_robust
    settled_wl = [r for r in settled if r.get("status") in ("won", "lost")]
    gate = _gate_clv_robust(settled_wl)
    clv_by_outcome = _clv_by_outcome(settled_wl)
    fee_stats = _fee_stats(settled)  # push/void rows net 0 with fee 0
    # Pending count must EXCLUDE archived rows. The active-picks callout
    # filter (line ~388) already excludes archived; the Running Totals
    # number has to agree, or Ivan sees "Pending: 2" with only 1 callout.
    pending_active = sum(
        1 for r in rows
        if (r.get("status") or "pending") == "pending" and not r.get("archived")
    )
    return {
        "total_placed": len(rows),
        "settled_count": len(settled),
        "wins": wins,
        "losses": losses,
        "pending": pending_active,
        "stake_total": stake_total,
        "payout_total": payout_total,
        "net": net,
        "hit_rate": hit_rate,
        "avg_clv": avg_clv,
        "gate_clv_median_pct": gate["gate_clv_robust_median_pct"],
        "gate_clv_n": gate["gate_clv_robust_n"],
        "clv_won_median_pct": clv_by_outcome["won"]["median_pct"],
        "clv_won_n": clv_by_outcome["won"]["n"],
        "clv_lost_median_pct": clv_by_outcome["lost"]["median_pct"],
        "clv_lost_n": clv_by_outcome["lost"]["n"],
        "total_fees_est": fee_stats["total_fees_est"],
        "net_after_fees": fee_stats["net_pl_after_fees"],
    }


def _totals_header_lines(totals: dict[str, Any]) -> tuple[str, str]:
    """Format the two headline metric lines shared by both ledger renders
    (2026-06-09 audit): the robust gate-CLV line (replaces the contaminated
    'Avg CLV' aggregate, which is computed but never rendered) and the
    fee-adjusted net line. Returns (gate_line, fees_line) without bullets."""
    gate = totals.get("gate_clv_median_pct")
    gate_str = f"{gate:+.2f}%" if gate is not None else "—"
    won = totals.get("clv_won_median_pct")
    lost = totals.get("clv_lost_median_pct")
    won_str = f"{won:+.2f}%" if won is not None else "—"
    lost_str = f"{lost:+.2f}%" if lost is not None else "—"
    gate_line = (
        f"**Gate CLV (robust w+s median)**: {gate_str} "
        f"(target ≥ +2%, N={totals.get('gate_clv_n', 0)}) · "
        f"CLV by outcome: winners {won_str} / losers {lost_str}"
    )
    fees_line = (
        f"**Net P/L after fees**: ${totals.get('net_after_fees', 0.0):+.2f} "
        f"(est fees ${totals.get('total_fees_est', 0.0):.2f})"
    )
    return gate_line, fees_line


def _headline_body(b: dict[str, Any], title_full: str) -> str:
    """Build the leading callout body line(s) for a bet (E-051).

    When ``position_headline(b)`` returns a string H, lead with the bold action
    headline and demote the question title to a plain context line:
        > **{H}**
        > {title_full}
    When it returns None, render exactly as today (bold title, no extra line):
        > **{title_full}**

    Both forms end with a trailing newline so callers can drop this straight
    into the block template. Regression-safe: the None path is byte-for-byte
    identical to the previous ``f"> **{title_full}**\\n"`` line.

    Binding: EdgeFinder Rules §3 / E-051 / M-015 / Issue 2026-06-14-03 — every
    pick must LEAD with the concrete real-world position, never a bare YES/NO.
    """
    headline = position_headline(b)
    if headline:
        return f"> **{headline}**\n> {title_full}\n"
    return f"> **{title_full}**\n"


def _settled_unreflected_callouts(sorted_bets: list[dict[str, Any]], rank_by_id: dict[int, int]) -> str:
    """Render settled-but-not-yet-reflected bets as orange Obsidian callouts.

    These are bets the cron has auto-settled (won/lost) but `/betreflect`
    hasn't analyzed yet. Visible reminder that there's deep-reflection work
    pending. Auto-disappears when `mark-reflected` sets `reflected_at`.

    Binding 2026-05-17 PM per Ivan: "create it in orange for not reflected
    yet but closed. This should be like it everytime cron updates."
    """
    settled_unreflected = [
        b for b in sorted_bets
        if b.get("status") in ("won", "lost", "push", "void")
        and not b.get("reflected_at")
        # §3: dropped/archived bets are invisible in ALL ledger surfaces. The
        # All-Bets table loop and the active-picks renderer already skip
        # archived rows; this orange "needs reflection" callout must too, or a
        # dropped-then-settled-but-unreflected bet leaks back in here while
        # staying hidden everywhere else. Display half of the E-028 fix
        # (2026-05-28); the data half landed in reflect.py::outcomes_summary +
        # analytics.py but missed this renderer.
        and not b.get("archived")
    ]
    if not settled_unreflected:
        return ""

    blocks: list[str] = []
    for b in settled_unreflected:
        bid = b.get("id")
        rank = rank_by_id.get(bid, "?")
        venue = (b.get("book") or "kalshi").title()
        tier_raw = (b.get("tier") or "conviction").lower()
        tier_letter = "A" if tier_raw == "conviction" else "B"
        cat = b.get("category") or "—"
        title_full = (b.get("title") or "").replace("**", "").strip()
        side = (b.get("side") or "").upper()
        stake = b.get("stake") or 0
        entry = b.get("price_implied_p_at_entry") or 0
        payout = b.get("payout") or 0
        net = payout - stake
        status = (b.get("status") or "").upper()
        outcome_emoji = "✅" if status == "WON" else ("❌" if status == "LOST" else "⚖️")
        net_str = f"+${net:.2f}" if net >= 0 else f"−${abs(net):.2f}"
        ev = b.get("ev_pct")
        ev_str = f"{ev:+.1f}%" if ev is not None else "—"
        settled_at = _fmt_edt(b.get("settled_at"), "%a %m/%d %-I:%M %p EDT") if b.get("settled_at") else "—"
        url = b.get("external_url") or ""
        hyp = b.get("hypothesis_id")
        hyp_tag = f" · 🧪 {hyp}" if hyp else ""
        link_md = f"🔗 [Bet on {venue}]({url})" if url else "_(no URL)_"

        # E-051: lead with the concrete real-world position (the ACTION), not a
        # bare YES/NO. When position_headline can confidently translate the bet,
        # the headline becomes the bold first body line and the question title
        # demotes to a plain context line. When it returns None, render exactly
        # as before (bold title, no extra line) — regression-safe.
        title_lines = _headline_body(b, title_full)

        block = (
            f"> [!warning] 🔔 #{rank} · {venue} · {cat} · Tier {tier_letter}{hyp_tag} · "
            f"**{outcome_emoji} {status}** · Net **{net_str}** · NOT REFLECTED YET\n"
            f"{title_lines}"
            f"> Side: **{side}** · Stake ${stake:.0f} · Entry ${entry:.2f} · EV at scan **{ev_str}** · "
            f"Settled {settled_at}\n"
            f"> ⏭️ run `/betreflect` for deep analysis (specialist file updates, hypothesis evidence, depth-ladder check)\n"
            f"> {link_md}"
        )
        blocks.append(block)

    header = (
        f"\n## 🔔 Settled — not yet reflected ({len(blocks)} bet"
        f"{'s' if len(blocks) != 1 else ''} — run `/betreflect` for deep analysis)\n\n"
    )
    return header + "\n\n".join(blocks)


def _active_picks_callouts(sorted_bets: list[dict[str, Any]], rank_by_id: dict[int, int]) -> str:
    """Render PENDING (active, non-archived) bets as Obsidian callouts so the
    full title is visible — Obsidian's reading view truncates long table cells
    but renders callouts with proper text wrapping.

    Ivan's binding rule (2026-05-17): "I will be betting on the web instead of
    the app — give me the full bet and a clickable URL, not just a ticker."

    Ivan's binding rule (2026-05-19): NO MORE "Awaiting venue resolution"
    section. The only orange-callout state in the Ledger is "Settled — not
    yet reflected." Past-close pending bets are either (a) resolved by us
    via outcome research in /betdaily Phase 0.5 or by the auto-settle cron,
    or (b) rendered as normal green active picks with a small "trading
    closed, awaiting event" inline note if the event itself hasn't happened
    yet (e.g., Polymarket markets whose trading closes before the underlying
    event resolves). Never hide a closed bet behind an orange purgatory block.
    """
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    pending = [
        b for b in sorted_bets
        if (b.get("status") or "pending") == "pending" and not b.get("archived")
    ]
    if not pending:
        return "_(no active picks — all settled or archived. Run `/betdaily` for tonight's picks.)_"

    # Group pending bets that share ONE event so multiple legs of a single
    # market (several margin-bins of one election, several temperature-bins of
    # one daily-high market) render in ONE grouped 🧺 callout instead of N
    # separate boxes. Ivan directive 2026-06-20: "group it with the other bets
    # together … grouped and organized in the same box." Rules §3 multi-bet
    # grouping. Group key = the event-level external_url (shared by all legs of
    # one Polymarket event or one Kalshi daily event); bets without a real URL
    # render solo. A size-1 group renders BYTE-IDENTICALLY to the legacy
    # single-bet callout (regression-safe — the E-051 callout tests pass single
    # bets, which form size-1 groups).
    from collections import OrderedDict
    groups: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
    for b in pending:
        url = (b.get("external_url") or "").strip()
        key = url if url.lower().startswith("http") else f"__solo_{b.get('id')}"
        groups.setdefault(key, []).append(b)

    active_blocks: list[str] = []
    for legs in groups.values():
        if len(legs) == 1:
            active_blocks.append(_single_pick_block(legs[0], rank_by_id, now))
        else:
            active_blocks.append(_basket_block(legs, rank_by_id, now))

    if active_blocks:
        return "\n\n".join(active_blocks)
    return "_(no truly active picks — all pending bets have closed and are awaiting `/betreflect`.)_"


def _single_pick_block(b: dict[str, Any], rank_by_id: dict[int, int], now) -> str:
    """Render ONE pending bet as a green active-pick callout (legacy layout).

    Byte-for-byte identical to the pre-grouping per-bet block so single-bet
    rendering (and its E-051 tests) are unchanged.
    """
    from datetime import datetime
    bid = b.get("id")
    rank = rank_by_id.get(bid, "?")
    venue = (b.get("book") or "kalshi").title()
    tier_raw = (b.get("tier") or "conviction").lower()
    tier_letter = "A" if tier_raw == "conviction" else "B"
    cat = b.get("category") or "—"
    title_full = (b.get("title") or "").replace("**", "").strip()
    side = (b.get("side") or "").upper()
    stake = b.get("stake") or 0
    entry = b.get("price_implied_p_at_entry") or 0
    ev = b.get("ev_pct")
    ev_str = f"{ev:+.1f}%" if ev is not None else "—"
    pays = b.get("price_decimal_at_entry") or 0
    url = b.get("external_url") or ""
    closes_str = _fmt_edt(b.get("close_time"), "%a %m/%d %-I:%M %p EDT") if b.get("close_time") else "—"
    hyp = b.get("hypothesis_id")
    hyp_tag = f" · 🧪 {hyp}" if hyp else ""

    link_md = f"🔗 [Bet on {venue}]({url})" if url else "_(no URL — needs backfill)_"

    # Determine if past close_time. Per binding 2026-05-19, we don't render an
    # orange "awaiting venue" section anymore — we either auto-settle or render
    # as a normal active pick with an inline note.
    is_past_close = False
    ct_str = b.get("close_time")
    if ct_str:
        try:
            if datetime.fromisoformat(ct_str.replace("Z", "+00:00")) < now:
                is_past_close = True
        except Exception:
            pass

    # E-051: lead with the translated real-world position when available.
    title_lines = _headline_body(b, title_full)

    if is_past_close:
        return (
            f"> [!tip] #{rank} · {venue} · {cat} · Tier {tier_letter}{hyp_tag}\n"
            f"{title_lines}"
            f"> Side: **{side}** · Stake ${stake:.0f} · Entry ${entry:.2f} · Pays ${pays:.2f}/$1 · EV **{ev_str}** · Closed {closes_str}\n"
            f"> _Trading closed — outcome pending. Will auto-settle once resolvable (next /betdaily Phase 0.5 or hourly cron)._\n"
            f"> {link_md}"
        )
    return (
        f"> [!tip] #{rank} · {venue} · {cat} · Tier {tier_letter}{hyp_tag}\n"
        f"{title_lines}"
        f"> Side: **{side}** · Stake ${stake:.0f} · Entry ${entry:.2f} · Pays ${pays:.2f}/$1 · EV **{ev_str}** · Closes {closes_str}\n"
        f"> {link_md}"
    )


# Trailing connector/filler words trimmed off a basket's common title stem so
# the grouped-callout header reads as a clean name (e.g. "…presidential
# election" instead of "…presidential election by").
_STEM_TRAILING_FILLER = {
    "by", "the", "of", "a", "an", "in", "on", "at", "to", "for", "be", "is",
    "–", "-", "—", ":", "vs", "vs.",
}


def _common_stem_words(titles: list[str]) -> list[str]:
    """Longest common leading word-sequence shared by every title."""
    if not titles:
        return []
    stem: list[str] = []
    for words in zip(*[t.split() for t in titles]):
        if all(w == words[0] for w in words):
            stem.append(words[0])
        else:
            break
    return stem


def _basket_block(legs: list[dict[str, Any]], rank_by_id: dict[int, int], now) -> str:
    """Render 2+ pending bets that share ONE event as a single grouped 🧺
    callout. Each leg keeps its own #id but they read as one organized box.

    Ivan directive 2026-06-20 (group same-event bets); Rules §3 multi-bet
    grouping. Legs are sorted by id for a stable order.
    """
    from datetime import datetime
    legs = sorted(legs, key=lambda b: (b.get("id") or 0))
    venue = (legs[0].get("book") or "kalshi").title()
    cat = legs[0].get("category") or "—"
    url = legs[0].get("external_url") or ""
    ids = " ".join(f"#{rank_by_id.get(b.get('id'), '?')}" for b in legs)
    total_stake = sum((b.get("stake") or 0) for b in legs)

    titles = [(b.get("title") or "").replace("**", "").strip() for b in legs]
    stem_words = _common_stem_words(titles)
    # Header name = common stem with trailing connector words trimmed.
    disp_words = list(stem_words)
    while disp_words and disp_words[-1].lower().strip(",;") in _STEM_TRAILING_FILLER:
        disp_words.pop()
    basket_name = " ".join(disp_words).strip(" ?:—-,") or (titles[0] if titles else "Basket")

    header = (
        f"> [!tip] 🧺 Basket · {venue} · {cat} · {len(legs)} legs · {ids}\n"
        f"> **{basket_name}**\n"
        f"> _One event, {len(legs)} outcomes grouped · total stake ${total_stake:.0f} · "
        f"mutually-exclusive legs (at most one can lose)._\n"
        f">\n"
    )

    leg_lines: list[str] = []
    for b in legs:
        rank = rank_by_id.get(b.get("id"), "?")
        tier_letter = "A" if (b.get("tier") or "conviction").lower() == "conviction" else "B"
        side = (b.get("side") or "").upper()
        stake = b.get("stake") or 0
        entry = b.get("price_implied_p_at_entry") or 0
        ev = b.get("ev_pct")
        ev_str = f"{ev:+.1f}%" if ev is not None else "—"
        pays = b.get("price_decimal_at_entry") or 0
        title_full = (b.get("title") or "").replace("**", "").strip()
        hyp = b.get("hypothesis_id")
        hyp_tag = f" · 🧪 {hyp}" if hyp else ""
        closes_str = _fmt_edt(b.get("close_time"), "%a %m/%d %-I:%M %p EDT") if b.get("close_time") else "—"

        # Per-leg label: prefer the translated E-051 position; else the part of
        # this title that distinguishes the leg from the shared stem.
        headline = position_headline(b)
        if headline:
            label = headline
        else:
            rest_words = title_full.split()[len(stem_words):]
            label = " ".join(rest_words).strip(" ?:—-,") or title_full

        note = ""
        ct_str = b.get("close_time")
        if ct_str:
            try:
                if datetime.fromisoformat(ct_str.replace("Z", "+00:00")) < now:
                    note = " · _trading closed, outcome pending_"
            except Exception:
                pass

        leg_lines.append(
            f"> • **#{rank}** · Tier {tier_letter}{hyp_tag} — **{label}** → "
            f"Side **{side}** · ${stake:.0f} @ ${entry:.2f} · pays ${pays:.2f}/$1 · "
            f"EV **{ev_str}** · Closes {closes_str}{note}"
        )

    link_md = f"> 🔗 [Bet on {venue}]({url})" if url else "> _(no URL — needs backfill)_"
    return header + "\n".join(leg_lines) + "\n>\n" + link_md


def rebuild_ledger(all_bets: list[dict[str, Any]]) -> None:
    """Regenerate the Bet Ledger.md from a full list of bet rows (latest first)."""
    init_vault_structure()
    totals = _compute_totals(all_bets)

    # Sort newest first by placed_at
    sorted_bets = sorted(
        all_bets,
        key=lambda b: b.get("placed_at") or "",
        reverse=True,
    )

    # Display number = the real DB bet id (Ivan 2026-05-28). This was previously
    # a positional rank (len(sorted_bets) - i), but "#88" then meant the 88th bet
    # placed — a DIFFERENT bet than DB id 88 — which collided with the real ids
    # and caused genuine confusion. Showing the true id means "#88" always refers
    # to the same bet forever and matches the DB + how it's referenced in chat.
    # Archived rows are still filtered out of the table/callouts below.
    # (rank_by_id is now an id→id map; the name is kept only so the callout
    # helpers that thread it through don't need to change.)
    rows = []
    rank_by_id: dict[int, int] = {}
    for i, b in enumerate(sorted_bets):
        rank = b.get("id")
        rank_by_id[b.get("id")] = rank
        if b.get("archived"):
            continue  # skip archived/dropped — invisible in Bet Ledger
        rows.append(_ledger_row(b, rank))
    table_body = "\n".join(rows) if rows else ""

    active_picks_section = _active_picks_callouts(sorted_bets, rank_by_id)
    settled_unreflected_section = _settled_unreflected_callouts(sorted_bets, rank_by_id)

    hit_str = f"{totals['hit_rate']:.1f}%" if totals["hit_rate"] is not None else "—"
    net_str = f"${totals['net']:+.2f}"
    gate_line, fees_line = _totals_header_lines(totals)

    content = f"""---
date: {datetime.now(UTC).date().isoformat()}
updated: {datetime.now(UTC).isoformat()}
description: Append-only ledger of every EdgeFinder MAIN paper bet. Hypothesis tests live in [[Hypothesis Ledger]] — they're isolated to keep main P/L clean.
tags: [edgefinder, ledger, tracking]
aliases: [Bet Ledger]
---

# Bet Ledger

> Main paper bets only. Hypothesis-test bets live in [[Hypothesis Ledger]] — kept separate so simulation P/L isn't distorted by intentionally-exploratory picks. Newest at top.

## Running Totals

- **Total bets placed**: {totals['total_placed']}
- **Settled**: {totals['settled_count']} ({totals['wins']}W–{totals['losses']}L)
- **Pending**: {totals['pending']}
- **Total stake**: ${totals['stake_total']:.2f}
- **Total payout**: ${totals['payout_total']:.2f}
- **Net P/L**: {net_str}
- {fees_line}
- {gate_line}
- **Hit rate**: {hit_str} (context only — lagging indicator)

_Auto-recomputed on every append / settle._

## Active picks (place these — full bet description + clickable URL)

{active_picks_section}
{settled_unreflected_section}

## All Bets

| Placed (EDT) | # | Venue | Tier | Cat | Ticker / URL | Bet | Side | Stake | Pays/$1 | EV% | Closes (EDT) | Status | Outcome | Settled | Net | Research |
|--------------|---|-------|------|-----|--------------|-----|------|-------|---------|-----|--------------|--------|---------|---------|-----|----------|
{table_body}

## Related
- [[EdgeFinder]] — project hub
- [[06 Research/_Index|Research notes]]
- [[07 Reflections/_Index|Reflection sessions]]
"""
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(content)


def rebuild_hypothesis_ledger(hyp_bets: list[dict[str, Any]]) -> None:
    """Regenerate the Hypothesis Ledger.md — mirrors the Bet Ledger format
    (Running Totals + Active picks callouts + Settled-not-reflected callouts +
    All Bets table), with an extra Per-hypothesis status block at the top for
    evidence tracking (which IS the point of hypothesis bets).

    Binding 2026-05-19 late-PM per Ivan: "fix the hypothesis ledger and make
    sure it is the same format as the bet ledger. It makes it a lot easier
    to read."

    Auto-regenerated on every vault_sync_from_db call.
    """
    init_vault_structure()
    if not hyp_bets:
        _write_empty_hypothesis_ledger()
        return

    # Display number = the real DB bet id (Ivan 2026-05-28), same as the main
    # Bet Ledger — so hypothesis-pool picks show their true id rather than a
    # positional #1/#2/#3 that could collide with DB ids.
    sorted_chrono = sorted(hyp_bets, key=lambda b: b.get("placed_at") or "")
    rank_by_id: dict[int, int] = {}
    for i, b in enumerate(sorted_chrono):
        rank_by_id[b.get("id")] = b.get("id")

    # Newest-first sort for display (same as Bet Ledger)
    sorted_bets = sorted(hyp_bets, key=lambda b: b.get("placed_at") or "", reverse=True)

    # Aggregate totals across all hypothesis bets (matches Bet Ledger Running Totals)
    totals = _compute_totals(hyp_bets)
    hit_str = f"{totals['hit_rate']:.1f}%" if totals["hit_rate"] is not None else "—"
    net_str = f"${totals['net']:+.2f}"
    gate_line, fees_line = _totals_header_lines(totals)

    # Per-hypothesis status block (preserved — evidence tracking matters)
    from collections import defaultdict
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in hyp_bets:
        hid = (b.get("hypothesis_id") or "UNKNOWN").upper()
        groups[hid].append(b)
    stat_lines = []
    for hid in sorted(groups.keys()):
        bets = groups[hid]
        # Archived rows are WITHDRAWN picks (pre-settle drops kept settled for
        # informational purposes only) — they must not contaminate the
        # hypothesis evidence counts (2026-06-09 audit: HYP-013 showed
        # "7 bets · 3W-4L" when the held pool was 2W-2L + 3 withdrawn).
        # Same exclusion as every other ledger surface (§3 / E-028); the
        # withdrawn count stays visible as a suffix for audit transparency.
        held = [b for b in bets if not b.get("archived")]
        withdrawn = len(bets) - len(held)
        settled = [b for b in held if b.get("status") in ("won", "lost", "push", "void")]
        pending = len(held) - len(settled)
        wins = sum(1 for b in settled if b.get("status") == "won")
        losses = sum(1 for b in settled if b.get("status") == "lost")
        payout = sum(b.get("payout") or 0 for b in settled)
        net = payout - sum(b.get("stake") or 0 for b in settled)
        hit = f"{100*wins/(wins+losses):.0f}%" if (wins + losses) > 0 else "—"
        withdrawn_suffix = f" · {withdrawn} withdrawn" if withdrawn else ""
        stat_lines.append(
            f"- **{hid}**: {len(held)} bets ({len(settled)} settled · {pending} pending) · {wins}W-{losses}L · hit {hit} · net ${net:+.2f}{withdrawn_suffix}"
        )
    stats_block = "\n".join(stat_lines) if stat_lines else "_(no hypothesis bets yet)_"

    # Callouts (active + settled-not-reflected) — same helpers as Bet Ledger
    active_picks_section = _active_picks_callouts(sorted_bets, rank_by_id)
    settled_unreflected_section = _settled_unreflected_callouts(sorted_bets, rank_by_id)

    # All-bets table rows (same _ledger_row helper as Bet Ledger).
    # Archived rows filtered out per Ivan 2026-05-24 ("if its dropped just
    # completely remove it from bet ledger"). Ranks in rank_by_id stay sticky.
    rows = [
        _ledger_row(b, rank_by_id.get(b.get("id"), "?"))
        for b in sorted_bets
        if not b.get("archived")
    ]
    table_body = "\n".join(rows) if rows else ""

    content = f"""---
date: {datetime.now(UTC).date().isoformat()}
updated: {datetime.now(UTC).isoformat()}
description: Append-only ledger of every EdgeFinder hypothesis-test bet. Same format as Bet Ledger. Isolated from main paper-sim P/L.
tags: [edgefinder, ledger, hypotheses, tracking]
aliases: [Hypothesis Ledger]
---

# Hypothesis Ledger

> Hypothesis-test bets only. These are exploratory picks bypassing the standard envelope to test active hypotheses (see [[Hypotheses|Hypothesis Register]] for designs). Same format as [[Bet Ledger]]. Hypothesis bets are isolated from main paper-sim P/L. Newest at top.

## Running Totals

- **Total hypothesis bets placed**: {totals['total_placed']}
- **Settled**: {totals['settled_count']} ({totals['wins']}W–{totals['losses']}L)
- **Pending**: {totals['pending']}
- **Total stake**: ${totals['stake_total']:.2f}
- **Total payout**: ${totals['payout_total']:.2f}
- **Net P/L**: {net_str}
- {fees_line}
- {gate_line}
- **Hit rate**: {hit_str} (context only — lagging indicator)

_Auto-recomputed on every append / settle._

## Per-hypothesis status (evidence tracking)

{stats_block}

## Active picks (place these — full bet description + clickable URL)

{active_picks_section}
{settled_unreflected_section}

## All Hypothesis Bets

| Placed (EDT) | # | Venue | Tier | Cat | Ticker / URL | Bet | Side | Stake | Pays/$1 | EV% | Closes (EDT) | Status | Outcome | Settled | Net | Research |
|--------------|---|-------|------|-----|--------------|-----|------|-------|---------|-----|--------------|--------|---------|---------|-----|----------|
{table_body}

## Related
- [[Hypotheses]] — register of active hypotheses (test designs)
- [[Experiments]] — strategy experiments tracked alongside hypotheses
- [[Bet Ledger]] — main paper bets (excludes hypothesis tests)
- [[EdgeFinder]] — project hub
"""
    HYPOTHESIS_LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    HYPOTHESIS_LEDGER_PATH.write_text(content)


def write_daily_report(date_iso: str, picks: list[dict[str, Any]]) -> None:
    """DEPRECATED no-op — retained only so existing imports don't break.

    Issue 2026-05-21-03: this function used to regenerate
    `05 Tracking/Daily Reports/<date>.md` from a stale pre-2026-05-15
    template ("# Picks for / ## Top 5 (by quality score)", frontmatter
    crediting the deleted /kalshidaily + /kalshireflect commands). Called
    from `ingest_picks`, it clobbered the proper morning Daily Report on
    every /betdaily run.

    The vault Daily Report is now owned exclusively by `/betdaily` Phase 7,
    which writes the current 2-table format. The Bet Ledger is the canonical
    view (CLAUDE.md binding). This stub intentionally does NOTHING and writes
    nothing to the vault — do not re-implement a writer here.
    """
    return None


def vault_sync_from_db(db_path: Path) -> dict[str, Any]:
    """Rebuild BOTH ledgers from the bets table. Idempotent.

    - Bet Ledger.md: main paper bets (hypothesis_id IS NULL).
    - Hypothesis Ledger.md: hypothesis-test bets only (hypothesis_id IS NOT NULL).

    Settled hypothesis bets stay in the Hypothesis Ledger forever (we don't
    filter archived=0 there) so each hypothesis's evidence stays visible.
    """
    import sqlite3

    init_vault_structure()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        # Issue 2026-05-21-05 (symptom 2): the main-pool SELECT intentionally
        # does NOT filter `archived = 0`. Binding rule 3 ("all bets visible,
        # never hide via archived=1") wants every main bet available to the
        # renderer; `_active_picks_callouts` and the table loop still filter
        # archived rows out of what's actually displayed, so including them here
        # does not pollute the active view. (Historical: this also kept the old
        # positional-rank denominator stable; the display now uses the real DB
        # bet id, so that reason no longer applies.)
        main_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM bets WHERE mode = 'paper' "
                "AND duplicate = 0 AND hypothesis_id IS NULL "
                "ORDER BY placed_at"
            ).fetchall()
        ]
        hyp_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM bets WHERE mode = 'paper' "
                "AND duplicate = 0 AND hypothesis_id IS NOT NULL "
                "ORDER BY placed_at"
            ).fetchall()
        ]
    finally:
        conn.close()
    rebuild_ledger(main_rows)
    rebuild_hypothesis_ledger(hyp_rows)
    return {
        "rows_synced": len(main_rows),
        "hypothesis_rows_synced": len(hyp_rows),
        "ledger_path": str(LEDGER_PATH),
        "hypothesis_ledger_path": str(HYPOTHESIS_LEDGER_PATH),
    }
