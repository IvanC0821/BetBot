"""Daily pipeline — the user-visible deliverable.

`edgefinder daily` runs:
1. Scan Kalshi for candidates (Phase 1)
2. Pick top 5 across categories, prioritizing diversity + reasonable spread + non-extreme prices
3. Run LLM research per candidate (Phase 2)
4. Apply research adjustment → recompute EV
5. Write markdown report to data/reports/YYYY-MM-DD.md
6. Auto-log top 5 as paper bets (mode='paper')
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, UTC
from pathlib import Path

from .odds import compute_ev_pct, prob_to_decimal
from .research.runner import ResearchResult, persist_research, research_candidate
from .scan import Candidate, scan_kalshi
from .tracker import Bet, DEFAULT_DB, add_bet


REPORTS_DIR = Path("data/reports")
DAILY_BET_CAP_USD = float(os.environ.get("EDGEFINDER_DAILY_BET_CAP_USD", "50"))
PER_BET_USD = float(os.environ.get("EDGEFINDER_PER_BET_USD", "10"))
MAX_BETS_PER_DAY = int(os.environ.get("EDGEFINDER_MAX_BETS_PER_DAY", "5"))
DAILY_RESEARCH_CAP_USD = float(os.environ.get("EDGEFINDER_DAILY_RESEARCH_CAP_USD", "10"))


@dataclass
class DailyPick:
    candidate: Candidate
    research: ResearchResult
    adjusted_fair_p: float
    decimal_at_entry: float
    ev_pct: float


def _diversify_top_n(candidates: list[Candidate], n: int) -> list[Candidate]:
    """Pick a diverse top-N: at most 2 per category, prefer non-extreme prices."""
    # Score: closeness to 0.5 (most research room) + tight spread
    def score(c: Candidate) -> float:
        room = 0.5 - abs(c.yes_mid - 0.5)  # 0.5 = best, 0.0 = worst
        spread_bonus = max(0.0, 0.08 - c.spread)
        return room + spread_bonus

    sorted_cands = sorted(candidates, key=score, reverse=True)
    per_category: dict[str, int] = {}
    picks: list[Candidate] = []
    for c in sorted_cands:
        if len(picks) >= n:
            break
        if per_category.get(c.category, 0) >= 2:
            continue
        picks.append(c)
        per_category[c.category] = per_category.get(c.category, 0) + 1
    return picks


def _build_pick(c: Candidate, r: ResearchResult) -> DailyPick:
    """Apply research adjustment to candidate and compute EV at YES bid/ask."""
    adjusted_p = max(0.01, min(0.99, c.yes_mid + r.adjustment_from_market))
    # We "buy YES at yes_ask" — decimal odds = 1 / yes_ask
    decimal_at_entry = 1.0 / max(0.01, c.yes_ask)
    ev_pct = compute_ev_pct(adjusted_p, decimal_at_entry)
    return DailyPick(
        candidate=c,
        research=r,
        adjusted_fair_p=adjusted_p,
        decimal_at_entry=decimal_at_entry,
        ev_pct=ev_pct,
    )


def _format_report(picks: list[DailyPick], total_candidates: int, total_scanned: int, today: str) -> str:
    """Render daily report as markdown."""
    lines: list[str] = []
    lines.append(f"# EdgeFinder Daily Report — {today}")
    lines.append("")
    lines.append(
        f"Scanned **{total_scanned}** Kalshi markets, "
        f"filtered to **{total_candidates}** research-worthy candidates, "
        f"selected top **{len(picks)}** for deep research."
    )
    lines.append("")
    lines.append(f"All paper bets logged at ${PER_BET_USD:.0f} flat per pick.")
    lines.append("")

    total_cost = sum(p.research.cost_usd for p in picks)
    lines.append(f"**Research API cost today**: ${total_cost:.2f} (cap: ${DAILY_RESEARCH_CAP_USD:.0f})")
    lines.append("")
    lines.append("---")
    lines.append("")

    for i, p in enumerate(picks, 1):
        c = p.candidate
        r = p.research
        lines.append(f"## #{i} · {c.category.upper()} — {c.title}")
        lines.append("")
        lines.append(f"- **Ticker:** `{c.event_id}`")
        lines.append(f"- **Side:** YES")
        lines.append(f"- **Kalshi YES bid/ask:** ${c.yes_bid:.3f} / ${c.yes_ask:.3f} (mid ${c.yes_mid:.3f} = {c.yes_mid*100:.1f}%)")
        lines.append(f"- **Decimal odds at YES ask:** {p.decimal_at_entry:.2f}")
        lines.append(f"- **Adjusted fair p:** {p.adjusted_fair_p*100:.1f}%  ({r.adjustment_from_market:+.1%} adjustment vs market)")
        lines.append(f"- **EV at $10 stake:** {p.ev_pct:+.2f}%")
        lines.append(f"- **Confidence:** {r.confidence}")
        if c.close_time:
            lines.append(f"- **Closes:** {c.close_time.strftime('%Y-%m-%d %H:%M UTC')}")
        lines.append("")
        if r.reasoning:
            lines.append(f"**Reasoning.** {r.reasoning}")
            lines.append("")
        if r.key_factors_for_yes:
            lines.append("**Factors for YES:**")
            for f in r.key_factors_for_yes:
                lines.append(f"- {f}")
            lines.append("")
        if r.key_factors_for_no:
            lines.append("**Factors for NO (counter-argument):**")
            for f in r.key_factors_for_no:
                lines.append(f"- {f}")
            lines.append("")
        if r.sources:
            lines.append("**Sources:**")
            for s in r.sources:
                lines.append(f"- {s}")
            lines.append("")
        lines.append("---")
        lines.append("")

    lines.append("## Discipline reminders")
    lines.append("- This is **paper trading**. No real money placement until Phase 4 gate passes.")
    lines.append("- Hard caps: $50/day total, $10/bet, ≤5 bets/day, $10/day research API.")
    lines.append("- Phase 4 unlocks only when: ≥100 paper bets, ≥+2% CLV, ≥45% hit rate, 14-day cooldown.")
    return "\n".join(lines)


def run_daily(
    *,
    max_scan_pages: int = 5,
    page_size: int = 100,
    enable_research: bool = True,
    enable_web_search: bool = True,
    auto_log_bets: bool = True,
    db_path: Path = DEFAULT_DB,
    report_dir: Path = REPORTS_DIR,
) -> tuple[Path, list[DailyPick]]:
    """Run the full daily pipeline and write the report.

    Returns (report_path, picks).
    """
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"{today}.md"

    # 1. Scan Kalshi
    scanned, candidates = scan_kalshi(
        db_path=db_path, max_pages=max_scan_pages, page_size=page_size
    )

    # 2. Pick diverse top N (default 5, configurable)
    n_picks = MAX_BETS_PER_DAY
    top = _diversify_top_n(candidates, n_picks)

    # 3. Research each
    picks: list[DailyPick] = []
    cost_so_far = 0.0
    for c in top:
        if cost_so_far >= DAILY_RESEARCH_CAP_USD:
            # Hard cap hit — emit a "skipped" research result for the rest
            r = ResearchResult(
                candidate_event_id=c.event_id,
                true_probability=c.yes_mid,
                confidence="skipped",
                reasoning=f"Daily research cap (${DAILY_RESEARCH_CAP_USD:.0f}) reached; skipped.",
            )
        elif enable_research:
            r = research_candidate(c, enable_web_search=enable_web_search)
            cost_so_far += r.cost_usd
            persist_research(r, db_path=db_path)
        else:
            r = ResearchResult(
                candidate_event_id=c.event_id,
                true_probability=c.yes_mid,
                confidence="disabled",
                reasoning="--no-research flag set; LLM call skipped.",
            )
        picks.append(_build_pick(c, r))

    # 4. Write report
    report_md = _format_report(picks, len(candidates), scanned, today)
    report_path.write_text(report_md)

    # 5. Auto-log paper bets
    if auto_log_bets:
        for p in picks:
            c = p.candidate
            bet = Bet(
                category=c.category,
                event_id=c.event_id,
                market_type="binary",
                side="yes",
                stake=PER_BET_USD,
                price_decimal_at_entry=p.decimal_at_entry,
                price_implied_p_at_entry=c.yes_ask,
                model_p=None,
                market_p=c.yes_mid,
                fair_p=p.adjusted_fair_p,
                ev_pct=p.ev_pct,
                research_summary=p.research.reasoning[:500],
                mode="paper",
                book="kalshi",
            )
            add_bet(bet, db_path=db_path)

    return report_path, picks
