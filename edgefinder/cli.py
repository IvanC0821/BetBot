"""EdgeFinder CLI entry point."""

from __future__ import annotations

import argparse
import random
import sys
from datetime import datetime, UTC, timedelta

from rich.console import Console
from rich.table import Table

import json as _json
from pathlib import Path as _Path

from .daily import run_daily
from .db.store import init_db
from .io_json import dump_candidates, ingest_picks
from .odds import american_to_decimal, american_to_prob
from .portfolio import (
    archive_all_pending,
    archive_long_term,
    backfill_bet_meta,
    kalshi_search_url,
    portfolio_view,
)
from .vault import init_vault_structure, vault_sync_from_db
from .reflect import (
    list_pending,
    mark_bets_reflected,
    outcomes_summary,
    settle_with_outcome,
)
from .scan import scan_kalshi, summarize_by_category
from .tracker import Bet, DEFAULT_DB, add_bet, print_report, settle_bet

_console = Console()


def cmd_init(args: argparse.Namespace) -> int:
    init_db(DEFAULT_DB)
    print(f"Initialized DB at {DEFAULT_DB}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    print_report(DEFAULT_DB, mode=args.mode, category=args.category)
    return 0


def cmd_seed_fake(args: argparse.Namespace) -> int:
    """Seed 10 fake bets across all categories for Phase 0 validation."""
    random.seed(42)
    events = [
        ("nba-2026-05-12-lal-bos", "sports", "moneyline", "Lakers ML", -110),
        ("nba-2026-05-13-okc-den", "sports", "spread", "Thunder +3.5", -108),
        ("mlb-2026-05-13-nyy-bos", "sports", "total", "Over 8.5", -115),
        ("kal-fed-2026q2-rate-cut", "economics", "binary", "Yes", 180),
        ("kal-2026-spx-eom-may", "economics", "binary", "No", -130),
        ("kal-noaa-nyc-tmax-may-15", "weather", "binary", "Yes", 120),
        ("kal-oscars-2027-best-pic", "culture", "binary", "Yes", -150),
        ("kal-tx-gov-2026-incumbent", "politics", "binary", "Yes", -200),
        ("nhl-2026-05-12-fla-edm", "sports", "moneyline", "Panthers ML", 135),
        ("kal-rocket-launch-2026q2", "culture", "binary", "Yes", -110),
    ]

    now = datetime.now(UTC)
    seeded = 0

    for i, (event_id, category, market_type, side, american) in enumerate(events):
        d = american_to_decimal(american)
        p_entry = american_to_prob(american)
        # Simulate a close that drifts +/- 5% in probability space
        p_close = max(0.02, min(0.98, p_entry + random.uniform(-0.05, 0.05)))
        # Win/loss by Bernoulli draw against the implied (with-vig) probability
        won = random.random() < p_entry
        payout = (d * 10.0) if won else 0.0
        status = "won" if won else "lost"
        placed = now - timedelta(days=10 - i, hours=random.randint(0, 8))

        bet = Bet(
            category=category,
            event_id=event_id,
            market_type=market_type,
            side=side,
            stake=10.0,
            placed_at=placed,
            price_decimal_at_entry=d,
            price_implied_p_at_entry=p_entry,
            mode="paper",
            book="seed",
            research_summary=f"Phase 0 fake seed for category={category}",
        )
        bid = add_bet(bet)
        settle_bet(bid, status, payout, price_implied_p_at_close=p_close)
        seeded += 1

    print(f"Seeded {seeded} fake bets into {DEFAULT_DB}")
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    """Scan Kalshi for tradeable markets, categorize, and emit candidates."""
    print(f"Scanning Kalshi (max_pages={args.max_pages}, page_size={args.page_size})...")
    scanned, candidates = scan_kalshi(
        db_path=DEFAULT_DB,
        max_pages=args.max_pages,
        page_size=args.page_size,
    )
    by_cat = summarize_by_category(candidates)

    summary = Table(title=f"Kalshi scan — {scanned} markets seen, {len(candidates)} research-worthy candidates")
    summary.add_column("Category", style="cyan")
    summary.add_column("Candidates", justify="right", style="bold")
    for cat in ("sports", "politics", "economics", "weather", "culture", "other"):
        summary.add_row(cat, str(by_cat.get(cat, 0)))
    _console.print(summary)

    if args.show > 0 and candidates:
        # Sort by liquidity desc, then by closeness to 0.5 (highest research room)
        candidates.sort(
            key=lambda c: (-c.liquidity_usd, abs(c.yes_mid - 0.5))
        )
        detail = Table(title=f"Top {min(args.show, len(candidates))} candidates (by liquidity)")
        detail.add_column("Category", width=10)
        detail.add_column("Ticker", width=32)
        detail.add_column("Title", width=40)
        detail.add_column("Yes Mid", justify="right", width=8)
        detail.add_column("Spread", justify="right", width=7)
        detail.add_column("Liq USD", justify="right", width=10)
        detail.add_column("Closes", width=10)
        for c in candidates[: args.show]:
            close = c.close_time.strftime("%Y-%m-%d") if c.close_time else "—"
            detail.add_row(
                c.category,
                c.event_id[:32],
                (c.title or "—")[:40],
                f"{c.yes_mid:.3f}",
                f"{c.spread:.3f}",
                f"${c.liquidity_usd:,.0f}",
                close,
            )
        _console.print(detail)

    return 0


def cmd_candidates(args: argparse.Namespace) -> int:
    """Dump current Kalshi candidates as JSON. Optionally filter by category and time-to-close."""
    # Honor --max-days-to-close=0 as "disable filter"; otherwise pass through.
    mdtc = args.max_days_to_close
    if mdtc is not None and mdtc == 0:
        mdtc = None
    payload = dump_candidates(
        max_pages=args.max_pages,
        page_size=args.page_size,
        category=args.category,
        limit=args.limit,
        max_days_to_close=mdtc,
    )
    out_path = _Path(args.out) if args.out else None
    text = _json.dumps(payload, indent=2)
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text)
        print(f"Wrote {len(payload['candidates'])} candidates to {out_path}")
    else:
        print(text)
    return 0


def cmd_pm_candidates(args: argparse.Namespace) -> int:
    """Scan Polymarket (Gamma API) for in-window candidates, PAGINATED, and write
    polymarket-<category>-candidates.json per enabled category.

    Replaces the old inline single-query scan in /betdaily Phase 2 that silently
    under-sampled the market (Issue 2026-06-18-06: Gamma hard-caps pages at 100, and
    volume-desc ordering buried short-dated in-window markets behind long-horizon
    futures). Uses the server-side end_date window filter + offset pagination so the
    whole in-window set is fetched.
    """
    from .polymarket_scan import scan as pm_scan

    now = datetime.now(UTC)
    cats = tuple(c.strip() for c in args.categories.split(",") if c.strip())
    result = pm_scan(now, max_days=args.max_days, enabled_categories=cats, pause=0.25)
    raw_n = result.pop("_raw_in_window", 0)
    out_dir = _Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for cat in cats:
        payload = result.get(cat, {"total_candidates": 0, "candidates": []})
        path = out_dir / f"polymarket-{cat}-candidates.json"
        path.write_text(_json.dumps(payload, indent=2))
        print(f"  polymarket-{cat}: {payload['total_candidates']} (from {raw_n} in-window markets)")
    return 0


def cmd_freeze_status(args: argparse.Namespace) -> int:
    """Print the measurement-freeze counter from the DB — the ONE blessed source.
    No agent hand-types X/150 again (the counter drifted 14→17→18→16 across cycles)."""
    from .gates import freeze_status

    fs = freeze_status()
    if args.json:
        print(_json.dumps(fs, indent=2))
        return 0
    state = "FROZEN" if fs["frozen"] else "CLEARED"
    print(
        f"Measurement freeze: {state} — {fs['settled_main_plus_hyp']}/{fs['threshold']} "
        f"new settled bets since {fs['since']} "
        f"(main {fs['main_only']} + hyp {fs['hypothesis_only']}); {fs['remaining']} remaining."
    )
    return 0


def _gate_kwargs(args: argparse.Namespace) -> dict:
    """Optional db/register overrides (used by tests; default to gates' DEFAULT_*)."""
    from .gates import DEFAULT_DB, DEFAULT_REGISTER
    kw: dict = {}
    kw["db"] = _Path(getattr(args, "db", None)) if getattr(args, "db", None) else DEFAULT_DB
    reg = getattr(args, "register", None)
    kw["register"] = _Path(reg) if reg else DEFAULT_REGISTER
    return kw


def cmd_hypo_status(args: argparse.Namespace) -> int:
    """Print per-active-hypothesis loop state from the DB + register — split by track
    so the 18 curve-analysis hyps no longer count as starved against the bet ledger."""
    from .gates import hypo_status

    kw = _gate_kwargs(args)
    hs = hypo_status(db=kw["db"], register=kw["register"])
    if args.json:
        print(_json.dumps(hs, indent=2, default=str))
        return 0
    s = hs["summary"]
    print(
        f"Bet-counted active: {s['bet_counted_count']} "
        f"(UNTESTED {s['untested']} · STALLED {s['stalled']} · PROGRESSING {s['progressing']} · CONFIRM-READY {s['confirm_ready']})"
    )
    for r in hs["hypotheses"]:
        if r["track"] != "bet-counted":
            continue
        idle = "" if r["days_idle"] is None else f"{r['days_idle']}d idle"
        print(
            f"  {r['id']:8} {r['state']:13} n={r['settled']:2} ({r['won']}-{r['lost']}) "
            f"pend={r['pending']} last={r['last_bet']:10} {idle:9} | {r['statement'][:54]}"
        )
    curve = hs["curve_hypotheses"]
    print(
        f"Curve-analysis (analysis-only, not bet-fed): {s['curve_count']} "
        f"(verdict-pending {s['curve_pending']})"
    )
    for r in curve:
        print(f"  {r['id']:8} CURVE-ANALYSIS n={r['settled']:2} | {r['statement'][:54]}")
    if s["orphans_with_bets"]:
        print(f"  (orphans with bets but no longer active: {', '.join(s['orphans_with_bets'])})")
    return 0


def cmd_hypo_close_stale(args: argparse.Namespace) -> int:
    """Deterministic stale-UNTESTED reaper (DETECTOR, not editor). Lists bet-counted
    UNTESTED hyps past --days with reason+age; DRY-RUN unless --apply (which is a
    reserved no-op — register edits stay the curator/vault agent's job)."""
    from .gates import reaper_due

    kw = _gate_kwargs(args)
    try:
        due = reaper_due(db=kw["db"], register=kw["register"], close_days=args.days)
    except Exception as e:  # register-not-found / DB error
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(_json.dumps(due, indent=2, default=str))
    else:
        if not due:
            print(f"Reaper: 0 bet-counted UNTESTED hyps past {args.days}d.")
        else:
            tail = ", ".join(f"{d['id']} ({d['age_days']}d)" for d in due)
            print(f"Reaper: {len(due)} bet-counted UNTESTED hyps past {args.days}d — {tail}")
            for d in due:
                print(f"  {d['id']:8} age={d['age_days']:3}d created={d['created']} {d['reason']}")
    if getattr(args, "apply", False):
        print("manual close required — hand the list to hypothesis-curator")
    return 0


def cmd_hypo_brief(args: argparse.Namespace) -> int:
    """The machine-built HYPOTHESIS_BRIEF betdaily used to hand-assemble in prose:
    prioritized bet-counted test queue (STARVED-FIRST) + curve queue + mint gate +
    reaper. --json emits the full dict (what betdaily/betreflect consume)."""
    from .gates import hypo_brief

    kw = _gate_kwargs(args)
    try:
        brief = hypo_brief(db=kw["db"], register=kw["register"],
                           per_category=getattr(args, "per_category", False))
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(_json.dumps(brief, indent=2, default=str))
        return 0
    print("TEST QUEUE (bet-counted, STARVED-FIRST):")
    for i, r in enumerate(brief["test_queue"], 1):
        print(f"  {i:2}. {r['id']:8} {r['state']:12} n={r['n']}/{r['N']} {r['urgency']:20} | {r['statement'][:54]}")
    print("CURVE-ANALYSIS (routed to curve engine, NOT bet-fed):")
    for r in brief["curve_queue"]:
        print(f"      {r['id']:8} | {r['statement'][:60]}")
    mg = brief["mint_gate"]
    print(f"MINT GATE: {mg['reason']}")
    rd = brief["reaper_due"]
    if rd:
        print(f"REAPER DUE: {len(rd)} — " + ", ".join(f"{d['id']} ({d['age_days']}d)" for d in rd))
    else:
        print("REAPER DUE: 0")
    print(f"TOP FEEDABLE STARVED: {brief['top_feedable_starved'] or '(none)'}")
    return 0


def cmd_hypo_can_mint(args: argparse.Namespace) -> int:
    """Hard mint-gate. Exit 0 = minting allowed, exit 1 = BLOCKED (drain first),
    exit 2 = error. The exit code is the contract so a shell `if` can branch."""
    from .gates import can_mint

    kw = _gate_kwargs(args)
    try:
        res = can_mint(db=kw["db"], register=kw["register"], target=args.target)
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(_json.dumps(res, indent=2, default=str))
    else:
        state = "OK" if res["can_mint"] else "BLOCKED"
        print(
            f"MINT GATE: {state} — {res['reason']}  "
            f"(bet-counted active {res['bet_counted_active']}/{res['target']}, "
            f"UNTESTED backlog {res['untested_backlog']}, curve active {res['curve_active']})"
        )
    return 0 if res["can_mint"] else 1


def cmd_brier_by_lane(args: argparse.Namespace) -> int:
    """Per-lane model-vs-market Brier — the experiment dashboard for the only
    question that matters: does any anchor lane beat the market's calibration?"""
    from .gates import brier_by_lane

    r = brier_by_lane(group=args.group)
    if args.json:
        print(_json.dumps(r, indent=2))
        return 0
    ov = r["overall"]
    if ov:
        beat = "model BEATS market ✓" if ov["model_beats_market"] else "model WORSE than market ✗"
        print(f"Overall (n={ov['n']}): model {ov['brier_model']} vs market {ov['brier_market']} (Δ{ov['delta']:+}) — {beat}")
    print(f"By {r['group']} (sorted best-first; ★ = model beats market):")
    for L in r["lanes"]:
        star = "★" if L["model_beats_market"] else " "
        ready = " [n≥20]" if L["confirm_ready"] else ""
        print(f"  {star} {str(L['lane']):16} n={L['n']:3}  model {L['brier_model']:.4f}  market {L['brier_market']:.4f}  Δ{L['delta']:+.4f}{ready}")
    return 0


def cmd_ingest_picks(args: argparse.Namespace) -> int:
    """Read judge-agent picks JSON, validate against live Kalshi, log paper bets."""
    result = ingest_picks(
        _Path(args.file),
        stake=args.stake,
        mode=args.mode,
        validate_with_kalshi=not args.skip_validate,
    )
    val = result.get("validation")
    if val:
        print(
            f"Validated: {val['valid_count']} OK, {val['dropped_count']} dropped"
        )
        for d in val.get("dropped", []):
            print(f"  ✗ {d['event_id']}: {d['reason']}")
    print(f"Logged {result['logged_count']} {args.mode} bets:")
    for b in result["logged"]:
        print(f"  #{b['bet_id']} {b['event_id']} (EV {b['ev_pct']:+.2f}%)")
    return 0


def cmd_picks_today(args: argparse.Namespace) -> int:
    """Check if today already has 5 active paper bets. If yes, print rank+ticker
    line for use as a same-day cache check in /kalshidaily."""
    from .validate import latest_paper_bets_today
    bets = latest_paper_bets_today(DEFAULT_DB, mode=args.mode)
    if len(bets) >= 1:
        print(f"FOUND {len(bets)} paper bet(s) placed today (UTC)")
        for b in bets:
            print(f"  id={b['id']} {b['event_id']}  placed={b['placed_at']}")
    else:
        print("NONE")
    return 0


def cmd_pending(args: argparse.Namespace) -> int:
    """List pending paper bets as JSON. Used by /kalshireflect to fetch
    the day's open positions for outcome entry."""
    bets = list_pending(mode=args.mode)
    text = _json.dumps(bets, indent=2, default=str)
    if args.out:
        out_path = _Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text)
        print(f"Wrote {len(bets)} pending {args.mode} bets to {out_path}")
    else:
        print(text)
    return 0


def cmd_settle(args: argparse.Namespace) -> int:
    """Settle one pending bet with an outcome. Payout auto-computed from
    decimal odds. Optional --close-p flag sets the closing implied probability
    for CLV computation.
    """
    try:
        result = settle_with_outcome(
            bet_id=args.bet_id,
            outcome=args.outcome,
            price_implied_p_at_close=args.close_p,
        )
    except ValueError as e:
        print(f"Error: {e}")
        return 1
    print(
        f"Settled bet #{result['bet_id']} as {result['outcome']}: "
        f"stake=${result['stake']:.2f}, payout=${result['payout']:.2f}, "
        f"net=${result['net']:+.2f}"
    )
    if result["clv_pct"] is not None:
        print(f"  CLV: {result['clv_pct']*100:+.2f}%")
    return 0


def cmd_vault_init(args: argparse.Namespace) -> int:
    """Create the EdgeFinder Obsidian folder structure (idempotent)."""
    result = init_vault_structure()
    if result["created"]:
        print(f"Created {len(result['created'])} new vault entries:")
        for c in result["created"]:
            print(f"  + {c}")
    print(f"Skipped (already existed): {len(result['skipped'])}")
    return 0


def cmd_vault_sync(args: argparse.Namespace) -> int:
    """Rebuild the Bet Ledger from the full bets table in SQLite. Idempotent."""
    result = vault_sync_from_db(DEFAULT_DB)
    print(
        f"Synced {result['rows_synced']} bets → {result['ledger_path']}"
    )
    return 0


def cmd_mark_reflected(args: argparse.Namespace) -> int:
    """Mark a list of bet IDs as reflected_at = now (settled bets only — E-052)."""
    ids = [int(x) for x in args.ids.split(",") if x.strip()]
    result = mark_bets_reflected(ids)
    print(f"Marked {result['marked']} bets as reflected_at={result['at']}")
    print(f"  IDs: {result['ids']}")
    skipped = result.get("skipped_pending") or []
    if skipped:
        print(f"  ⚠ SKIPPED {len(skipped)} still-pending bet(s) — not settled, cannot reflect (E-052): {skipped}")
    return 0


def cmd_outcomes(args: argparse.Namespace) -> int:
    """Print summary stats over settled bets (or since a specific bet ID)."""
    stats = outcomes_summary(
        mode=args.mode,
        since_id=args.since_id,
        only_unreflected=args.only_unreflected,
        include_duplicates=getattr(args, "include_duplicates", False),
        include_hypothesis=getattr(args, "include_hypothesis", False),
        hypothesis_only=getattr(args, "hypothesis_only", False),
    )

    summary = Table(title=f"Outcomes summary (mode={args.mode})")
    summary.add_column("Metric", style="cyan")
    summary.add_column("Value", style="bold")
    summary.add_row("Settled bets", str(stats["settled_count"]))
    summary.add_row("Wins / Losses / Push", f"{stats['wins']} / {stats['losses']} / {stats['pushes']}")
    summary.add_row("Total stake", f"${stats['stake_total']:.2f}")
    summary.add_row("Total payout", f"${stats['payout_total']:.2f}")
    net_color = "green" if stats["net"] >= 0 else "red"
    summary.add_row("Net P/L", f"[{net_color}]${stats['net']:+.2f}[/]")
    summary.add_row("ROI", f"[{net_color}]{stats['roi_pct']:+.2f}%[/]")
    summary.add_row("Hit rate", f"{stats['hit_rate_pct']:.1f}%")
    _console.print(summary)

    if stats["by_category"]:
        cat_table = Table(title="By category")
        cat_table.add_column("Category", style="cyan")
        cat_table.add_column("N", justify="right")
        cat_table.add_column("W-L", justify="right")
        cat_table.add_column("Stake", justify="right")
        cat_table.add_column("Payout", justify="right")
        cat_table.add_column("Net", justify="right")
        for cat, d in sorted(stats["by_category"].items()):
            net = d["payout"] - d["stake"]
            net_c = "green" if net >= 0 else "red"
            cat_table.add_row(
                cat,
                str(d["n"]),
                f"{d['wins']}-{d['losses']}",
                f"${d['stake']:.0f}",
                f"${d['payout']:.0f}",
                f"[{net_c}]${net:+.0f}[/]",
            )
        _console.print(cat_table)

    if args.out:
        out_path = _Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(_json.dumps(stats, indent=2, default=str))
        print(f"\nWrote full stats JSON to {out_path}")
    return 0


def cmd_archive_long_term(args: argparse.Namespace) -> int:
    """Move pending bets that close beyond N days into archived=1."""
    result = archive_long_term(days_threshold=args.days, mode=args.mode)
    print(
        f"Archived {result['archived_count']} long-dated bets "
        f"(close beyond {result['days_threshold']} days)."
    )
    if result["archived_ids"]:
        print(f"  IDs: {result['archived_ids']}")
    return 0


def cmd_archive_stale(args: argparse.Namespace) -> int:
    """Archive ALL pending paper bets except the ones to keep. Used by /kalshidaily
    so only the latest run's picks are ever active.
    """
    keep_ids = []
    if args.keep:
        keep_ids = [int(x) for x in args.keep.split(",") if x.strip()]
    result = archive_all_pending(mode=args.mode, keep_ids=keep_ids)
    print(
        f"Archived {result['archived_count']} stale pending bets. "
        f"Kept active: {result['kept_ids'] or '(none)'}"
    )
    if result["archived_ids"]:
        print(f"  Archived IDs: {result['archived_ids']}")
    return 0


def cmd_backfill_bet_meta(args: argparse.Namespace) -> int:
    """Fill in title + close_time for bets missing those fields from Kalshi API."""
    result = backfill_bet_meta(only_missing=not args.all)
    print(
        f"Checked {result['fetched']} bets — updated {result['updated']}, "
        f"failed {result['failed']}."
    )
    return 0


def cmd_backfill_clv(args: argparse.Namespace) -> int:
    """Backfill closing-line value (CLV) for settled Kalshi bets via candlesticks."""
    from .clv import backfill_clv

    result = backfill_clv(DEFAULT_DB, only_missing=not args.all)
    print(
        f"CLV backfill: updated {result['updated']}, "
        f"skipped {result['skipped_degenerate']} degenerate (never uncertain in-window), "
        f"failed {result['failed']}."
    )
    return 0


def cmd_backfill_curves(args: argparse.Namespace) -> int:
    """Persist the historical hourly our-side price curve for recent settled bets.

    Reuses clv.py's candlestick/CLOB fetch but keeps the WHOLE series (price_snapshots)
    for the returns-timing-analyst. Kalshi candlesticks persist ~5d; Polymarket history
    is purged at resolution, so settled-PM curves only exist if snapshot-prices captured
    them live beforehand.
    """
    import sqlite3
    import time as _t

    from .returns_timing import ensure_table, load_series, persist_series_for_bet

    con = sqlite3.connect(str(DEFAULT_DB))
    con.row_factory = sqlite3.Row
    ensure_table(con)
    rows = con.execute(
        "SELECT * FROM bets WHERE mode='paper' AND status IN ('won','lost') "
        "AND close_time IS NOT NULL ORDER BY id DESC LIMIT ?",
        (args.limit,),
    ).fetchall()
    persisted = skipped = 0
    for r in rows:
        b = dict(r)
        if len(load_series(con, b["id"])) >= 3:
            skipped += 1
            continue
        if persist_series_for_bet(con, b):
            persisted += 1
        else:
            skipped += 1
        _t.sleep(0.5)
    con.close()
    print(f"backfill-curves: persisted curves for {persisted} bets, skipped {skipped} (have/none).")
    return 0


def cmd_snapshot_prices(args: argparse.Namespace) -> int:
    """Append the current our-side price of every active pending bet (cron forward-capture).

    This is the ONLY way to build Polymarket price curves (CLOB history is purged at
    resolution). Wired into the 30-min check-resolved cron so curves accrue automatically.
    """
    import datetime
    import json
    import sqlite3
    import time as _t
    import urllib.parse
    import urllib.request

    from .returns_timing import ensure_table, snapshot_current

    con = sqlite3.connect(str(DEFAULT_DB))
    con.row_factory = sqlite3.Row
    ensure_table(con)
    now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    rows = con.execute(
        "SELECT id, event_id, side, book FROM bets "
        "WHERE mode='paper' AND status='pending' AND archived=0"
    ).fetchall()
    snapped = failed = 0
    for r in rows:
        b = dict(r)
        yes = None
        try:
            if b["book"] == "kalshi":
                u = f"https://api.elections.kalshi.com/trade-api/v2/markets/{b['event_id']}"
                req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
                m = json.loads(urllib.request.urlopen(req, timeout=12).read()).get("market", {})
                ya = m.get("yes_ask")
                yes = (float(ya) / 100.0) if ya is not None else None
            elif b["book"] == "polymarket":
                u = f"https://gamma-api.polymarket.com/markets?slug={urllib.parse.quote(b['event_id'])}"
                req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
                d = json.loads(urllib.request.urlopen(req, timeout=12).read())
                pr = json.loads(d[0].get("outcomePrices", "[]") or "[]") if d else []
                yes = float(pr[0]) if pr else None
        except Exception:
            yes = None
        if yes is not None and 0.0 < yes < 1.0:
            our = yes if b["side"] == "yes" else (1.0 - yes)
            snapshot_current(con, b["id"], our, now)
            snapped += 1
        else:
            failed += 1
        _t.sleep(0.3)
    # Also grab the FINE 1-min CLOB curve for any just-settled live-event (sports) bet
    # BEFORE Polymarket purges its price-history (§11). The cron runs `check-resolved;
    # snapshot-prices`, so this fires seconds after a bet settles — inside the purge
    # window. Additive + bulletproof: a failure here never affects price snapshots.
    try:
        grabbed = _capture_game_curves(con)
        if grabbed:
            print(f"snapshot-prices: captured {grabbed} fine game-curve(s) pre-purge.")
    except Exception as _e:  # noqa: BLE001 — never let curve capture break the cron
        print(f"snapshot-prices: game-curve capture skipped ({_e}).")
    con.close()
    print(f"snapshot-prices: captured {snapped} live price points, {failed} failed/unavailable.")
    return 0


def _capture_game_curves(con, lookback_hours: int = 6, min_points: int = 30) -> int:
    """Save the FINE 1-min CLOB price curve of recently-settled Polymarket live-event
    bets before Polymarket purges the history (§11). Output:
    data/game_replays/<event-slug>/ply-curve-<bet_id>.json — read by the game-replay-analyst
    (/betreflect Phase 5h). Idempotent (skips existing files); auto-detects "live event"
    by requiring >= min_points of 1-min history (instant-settle markets are skipped).
    """
    import datetime
    import json
    import os
    import sqlite3 as _sql
    import urllib.parse
    import urllib.request

    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = (now - datetime.timedelta(hours=lookback_hours)).isoformat()
    rows = con.execute(
        "SELECT id, event_id, side, COALESCE(external_url,'') AS ext, settled_at FROM bets "
        "WHERE book='polymarket' AND status IN ('won','lost') "
        "AND settled_at IS NOT NULL AND settled_at >= ?",
        (cutoff,),
    ).fetchall()
    base = os.path.join(os.path.dirname(str(DEFAULT_DB)), "game_replays")
    saved = 0
    for r in rows:
        bid = r["id"] if isinstance(r, _sql.Row) else r[0]
        slug = r["event_id"] if isinstance(r, _sql.Row) else r[1]
        side = r["side"] if isinstance(r, _sql.Row) else r[2]
        ext_url = (r["ext"] if isinstance(r, _sql.Row) else r[3]) or ""
        settled_at = r["settled_at"] if isinstance(r, _sql.Row) else r[4]
        try:
            st = datetime.datetime.fromisoformat(str(settled_at).replace("Z", "+00:00"))
            settle_unix = int(st.timestamp())
        except Exception:
            settle_unix = int(now.timestamp())
        try:
            # Fast path: /markets?slug (works during + right after the game).
            m = None
            u = f"https://gamma-api.polymarket.com/markets?slug={urllib.parse.quote(slug)}"
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            data = json.loads(urllib.request.urlopen(req, timeout=15).read())
            if data:
                m = data[0]
            elif "/event/" in ext_url:
                # The market delists from /markets ~30 min post-settle (E-013), but the
                # /events endpoint + the CLOB history persist longer. Get the event slug
                # from external_url and find the market under the event.
                ev = ext_url.rstrip("/").split("/event/")[-1].split("?")[0]
                ue = f"https://gamma-api.polymarket.com/events?slug={urllib.parse.quote(ev)}"
                reqe = urllib.request.Request(ue, headers={"User-Agent": "Mozilla/5.0"})
                edata = json.loads(urllib.request.urlopen(reqe, timeout=15).read())
                if edata:
                    for mm in edata[0].get("markets", []):
                        if mm.get("slug") == slug:
                            m = mm
                            break
            if not m:
                continue
            toks = json.loads(m.get("clobTokenIds") or "[]")
            if len(toks) < 2:
                continue
            our_tok = toks[0] if side == "yes" else toks[1]
            # Event slug from external_url (always the EVENT url) — groups all of an
            # event's markets in one dir, for both the fast and events-fallback paths.
            ev_slug = (
                ext_url.rstrip("/").split("/event/")[-1].split("?")[0]
                if "/event/" in ext_url
                else slug
            )
            outpath = os.path.join(base, ev_slug, f"ply-curve-{bid}.json")
            if os.path.exists(outpath):
                continue  # idempotent
            # Window the query to the game period (settle ±) so fidelity=1 returns TRUE
            # 1-min points — interval=max over the market's multi-day life downsamples
            # to ~10-min and would miss fast scoring runs (the whole point).
            end_ts = settle_unix + 600
            start_ts = settle_unix - 6 * 3600  # ~6h covers any game + pre-game lead-in
            u2 = (
                "https://clob.polymarket.com/prices-history?"
                f"market={our_tok}&startTs={start_ts}&endTs={end_ts}&fidelity=1"
            )
            req2 = urllib.request.Request(u2, headers={"User-Agent": "Mozilla/5.0"})
            hist = json.loads(urllib.request.urlopen(req2, timeout=20).read()).get("history", [])
            if len(hist) < min_points:
                continue  # not a live-traded event (instant-settle) — skip
            curve = []
            for h in hist:
                try:
                    t = int(h["t"])
                    p = float(h["p"])
                except (TypeError, ValueError, KeyError):
                    continue
                edt = datetime.datetime.fromtimestamp(
                    t, datetime.timezone(datetime.timedelta(hours=-4))
                )
                curve.append({"t": t, "our_side_p": round(p, 4), "edt": edt.strftime("%m-%d %H:%M")})
            os.makedirs(os.path.dirname(outpath), exist_ok=True)
            json.dump(
                {
                    "bet_id": bid,
                    "market_slug": slug,
                    "event_slug": ev_slug,
                    "side": side,
                    "question": m.get("question"),
                    "fidelity": "1min",
                    "n_points": len(curve),
                    "captured_at": now.isoformat(),
                    "note": "our_side_p = OUR bet-side implied prob; fine CLOB curve grabbed pre-purge",
                    "curve": curve,
                },
                open(outpath, "w"),
                indent=2,
            )
            saved += 1
        except Exception:  # noqa: BLE001 — one bad market never blocks the rest
            continue
    return saved


def cmd_capture_game_curves(args: argparse.Namespace) -> int:
    """Standalone entry: grab fine CLOB curves for recently-settled live-event bets.

    Auto-runs at the tail of `snapshot-prices` (the 30-min cron); exposed standalone so
    a curve can be grabbed manually right after a game if needed.
    """
    import sqlite3

    con = sqlite3.connect(str(DEFAULT_DB))
    con.row_factory = sqlite3.Row
    lookback = getattr(args, "lookback_hours", 6) or 6
    n = _capture_game_curves(con, lookback_hours=lookback)
    con.close()
    print(f"capture-game-curves: saved {n} fine game-curve(s) (lookback {lookback}h).")
    return 0


def cmd_analytics(args: argparse.Namespace) -> int:
    """Compute analytics report + charts + markdown summary.

    Used by /betreflect Phase 4.5 to feed the quant-analyst agent.
    Also runnable standalone for ad-hoc analysis.
    """
    from .analytics import compute_analytics, generate_charts, render_markdown, render_dashboard
    from pathlib import Path

    report = compute_analytics(
        mode=args.mode,
        include_hypothesis=getattr(args, "include_hypothesis", False),
        rolling_window=getattr(args, "rolling", 30),
    )

    # JSON output
    out_json = getattr(args, "out", None)
    if out_json:
        Path(out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(out_json).write_text(_json.dumps(report, indent=2, default=str))
        print(f"Analytics JSON → {out_json}")
    else:
        # Print a compact summary to stdout
        o = report["overall"]
        r = report["recent_window"]
        print(f"EdgeFinder Analytics — mode={args.mode}, hypothesis={'on' if getattr(args, 'include_hypothesis', False) else 'off'}")
        print(f"  Overall: {o['settled_count']} settled · {o['wins']}W-{o['losses']}L · "
              f"hit={o['hit_rate']}% · net=${o['net_pl']:+.2f} · brier={o['brier_score']}")
        print(f"  Last {report['rolling_window']}: {r['settled_count']} settled · {r['wins']}W-{r['losses']}L · "
              f"hit={r['hit_rate']}% · net=${r['net_pl']:+.2f} · brier={r['brier_score']}")
        for tier, d in report["by_tier"].items():
            delta = d.get("delta_vs_target")
            delta_str = f" ({delta:+.1f} vs target)" if delta is not None else ""
            print(f"  Tier {tier}: {d['n']} bets · {d['hit_rate']}% hit{delta_str}")

    # Markdown output
    md_path = getattr(args, "markdown", None)
    if md_path:
        Path(md_path).parent.mkdir(parents=True, exist_ok=True)
        Path(md_path).write_text(render_markdown(report))
        print(f"Markdown summary → {md_path}")

    # Charts
    charts_dir = getattr(args, "charts_dir", None)
    if charts_dir:
        paths = generate_charts(report, Path(charts_dir))
        print(f"Generated {len(paths)} charts → {charts_dir}")
        for p in paths:
            print(f"  {p.name}")

    # Dashboard note
    dashboard_path = getattr(args, "dashboard", None)
    if dashboard_path:
        chart_embed = None
        if charts_dir:
            # vault-relative path for ![[...]] embeds — keep the last 5 path
            # segments (work/active/EdgeFinder/08 Analytics/<date>)
            parts = Path(charts_dir).parts
            chart_embed = "/".join(parts[-5:]) if len(parts) >= 5 else str(charts_dir)
        Path(dashboard_path).parent.mkdir(parents=True, exist_ok=True)
        Path(dashboard_path).write_text(render_dashboard(report, chart_embed_dir=chart_embed))
        print(f"Dashboard note → {dashboard_path}")

    return 0


# Kalshi KXHIGH<CITY> → NWS settlement station + issuing WFO.
# Used by the NWS-research fallback in cmd_check_resolved (binding 2026-05-27):
# when Kalshi hasn't yet flipped status=settled but the bet is past close + the
# NWS daily CLI is published, the cron can resolve directly from primary data
# instead of waiting hours for Kalshi's status flag.
_KALSHI_WEATHER_STATIONS = {
    "KXHIGHNY":  ("NYC",  "OKX"),  # NYC Central Park, issued by Upton
    "KXHIGHCHI": ("MDW",  "LOT"),  # Chicago Midway, issued by Romeoville
    "KXHIGHLAX": ("LAX",  "LOX"),  # Los Angeles Intl, issued by Oxnard
    "KXHIGHDEN": ("DEN",  "BOU"),  # Denver Intl, issued by Boulder
    "KXHIGHMIA": ("MIA",  "MFL"),  # Miami Intl, issued by Miami WFO
}


def _kalshi_weather_settle_from_nws(event_id: str, side: str, hours_past: float, client, verbose: bool = False) -> str | None:
    """Try to settle a Kalshi KXHIGH* weather bet from NWS CLI data.

    Returns "won" / "lost" / None (None = can't determine).
    Only fires when bet is ≥4 hours past close (Kalshi gets first crack).

    Ticker format: KXHIGH<CITY>-<DATE>-<B<N>.5 | T<N>>
      - B87.5 → bin 87-88°F (YES if max in [87, 88))
      - T84   → threshold >84°F (YES if max > 84)
    """
    import re
    if hours_past < 4.0:
        return None  # let Kalshi have first crack
    m = re.match(r"^(KXHIGH[A-Z]+)-(\d{2}[A-Z]+\d{2})-([BT])([\d.]+)$", event_id)
    if not m:
        return None
    series, _date, kind, num_str = m.group(1), m.group(2), m.group(3), m.group(4)
    if series not in _KALSHI_WEATHER_STATIONS:
        return None
    station, wfo = _KALSHI_WEATHER_STATIONS[series]
    try:
        num = float(num_str)
    except ValueError:
        return None

    # Fetch NWS CLI for the station/WFO
    cli_url = f"https://forecast.weather.gov/product.php?site={wfo}&issuedby={station}&product=CLI&format=CI&version=1"
    try:
        r = client.get(cli_url)
        if r.status_code != 200:
            if verbose:
                print(f"      NWS CLI fetch failed ({r.status_code}) for {station}")
            return None
        text = r.text
    except Exception as e:
        if verbose:
            print(f"      NWS CLI fetch error for {station}: {e}")
        return None

    # Parse the MAXIMUM temperature from the YESTERDAY section.
    # NWS CLI format varies by station — some use "MAXIMUM 79 252 PM ..." (no colon),
    # others use "MAXIMUM 83 12:30 PM ..." (with colon). Match both by accepting any
    # digits+optional-colon+digits before the AM/PM marker.
    # Also fall back to bare-number form ("MAXIMUM 83") if the time column is missing.
    mx = re.search(r"MAXIMUM\s+(\d+)\s+\d+:?\d*\s*[AP]M", text)
    if not mx:
        mx = re.search(r"MAXIMUM\s+(\d+)\b", text)  # bare-number fallback
    if not mx:
        if verbose:
            print(f"      NWS CLI for {station}: MAXIMUM not parseable from product text")
        return None
    actual_max = int(mx.group(1))

    # Resolve the market based on bin (B) or threshold (T):
    #   B<N>.5 → bin floor=N, ceiling=N+1 (NWS reports integer degrees) → YES iff max in [N, N+1]
    #   T<N>   → YES iff max > N (Kalshi convention for "above" markets)
    if kind == "B":
        # Bin convention: B87.5 → bin "87-88°F". YES if max == 87 or max == 88
        bin_floor = int(num)  # 87.5 → 87
        bin_ceiling = bin_floor + 1  # 88
        in_bin = (actual_max == bin_floor) or (actual_max == bin_ceiling)
        kalshi_yes = in_bin
    elif kind == "T":
        # Threshold markets are NOT uniformly 'above' — Kalshi frames some T<N>
        # tickers as BELOW-threshold (title '<N°', YES iff max < N) and others
        # as ABOVE-threshold (title '>N°' / 'above N°', YES iff max > N).
        # The NWS fallback cannot infer direction from the ticker alone, so it
        # must NOT guess. Return None here and let the canonical Kalshi `result`
        # path (direction-agnostic: outcome = won if result == side) settle T
        # markets. Bug ref: bet #286 KXHIGHNY-26JUN13-T87 ('<87°') mis-settled
        # as LOSS by the hardcoded max>N heuristic (actual 84°F, YES side WON).
        return None
    else:
        return None

    outcome = "won" if (kalshi_yes == (side == "yes")) else "lost"
    if verbose:
        bin_desc = f"bin {int(num)}-{int(num)+1}°F" if kind == "B" else f">{num:.0f}°F"
        print(f"      NWS CLI {station}: max={actual_max}°F · market={bin_desc} → YES={kalshi_yes} · our {side.upper()} → {outcome}")
    return outcome


def cmd_check_resolved(args: argparse.Namespace) -> int:
    """Auto-settle pending bets whose markets have resolved.

    Hits Kalshi + Polymarket APIs for every pending paper bet past close_time.
    Settles via `settle_with_outcome` (auto-clears archived=0 per E-007).
    Re-runs `vault_sync_from_db` so the Bet Ledger reflects fresh state.

    Designed for cron (every 15 min) so the Bet Ledger auto-updates without
    requiring /betreflect. /betreflect remains the path for deep reflection
    (post-mortems, hypothesis updates, depth-ladder progression).

    Quiet by default — only prints when something settled. Pass --verbose for
    full diagnostic output (useful when debugging cron).
    """
    import httpx
    from datetime import datetime, timezone

    verbose = getattr(args, "verbose", False)
    now = datetime.now(timezone.utc)

    KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
    POLY = "https://gamma-api.polymarket.com"
    HEADERS = {"User-Agent": "Mozilla/5.0"}

    init_db(DEFAULT_DB)
    from .db.store import get_connection
    conn = get_connection(DEFAULT_DB)
    try:
        rows = [
            dict(r) for r in conn.execute(
                "SELECT id, event_id, side, book, close_time, external_url FROM bets "
                "WHERE mode='paper' AND status='pending'"
            ).fetchall()
        ]
    finally:
        conn.close()

    # Only check bets whose close_time has passed.
    past_close = []
    for b in rows:
        ct_str = b.get("close_time")
        if not ct_str:
            continue
        try:
            ctp = datetime.fromisoformat(ct_str.replace("Z", "+00:00"))
            if ctp < now:
                past_close.append(b)
        except Exception:
            continue

    if not past_close:
        if verbose:
            print(f"check-resolved: {len(rows)} pending, 0 past close_time. Nothing to do.")
        return 0

    if verbose:
        print(f"check-resolved: {len(rows)} pending, {len(past_close)} past close_time. Looking up...")

    settled_count = 0
    error_count = 0
    with httpx.Client(timeout=10.0, headers=HEADERS) as client:
        for b in past_close:
            bid = b["id"]
            ev = b["event_id"]
            side = (b["side"] or "").lower()
            book = (b["book"] or "kalshi").lower()
            outcome: str | None = None
            try:
                if book == "kalshi":
                    resp = client.get(f"{KALSHI}/markets/{ev}")
                    if resp.status_code == 200:
                        m = resp.json().get("market", {})
                        status = (m.get("status") or "").lower()
                        result = (m.get("result") or "").lower()
                        if status in ("settled", "finalized") and result in ("yes", "no"):
                            outcome = "won" if result == side else "lost"
                    # NWS-research fallback (binding 2026-05-27 per Ivan):
                    # Kalshi can take 6-12+ hours to flip status=settled on
                    # KXHIGH* weather markets even after the bin period ends and
                    # NWS publishes the daily CLI. Don't wait — if the bet is
                    # past close ≥4h and the ticker matches a known KXHIGH*
                    # series with a settlement station we can fetch, settle
                    # directly from primary data.
                    if outcome is None:
                        try:
                            ct_str = b.get("close_time") or ""
                            ctp = datetime.fromisoformat(ct_str.replace("Z", "+00:00"))
                            hours_past = (now - ctp).total_seconds() / 3600.0
                        except Exception:
                            hours_past = 0.0
                        outcome = _kalshi_weather_settle_from_nws(
                            ev, side, hours_past, client, verbose=verbose
                        )
                elif book == "polymarket":
                    resp = client.get(f"{POLY}/markets?slug={ev}")
                    m: dict = {}
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, list) and len(data) > 0:
                            m = data[0]
                        elif isinstance(data, dict):
                            m = data
                    # E-014 fix: when `/markets?slug=` returns empty, the market may
                    # be resolved-but-dropped from the markets endpoint while still
                    # available via the parent event endpoint. Try `/events?slug=`
                    # using the event slug parsed from external_url before declaring
                    # E-013 (true delisting). Bug discovered 2026-05-22 on bet #126
                    # (NVDA $215) — resolved YES, but `/markets?slug=` returned [],
                    # so the cron incorrectly skipped as E-013 for ~6h post-close.
                    if not m:
                        ext = (b.get("external_url") or "").strip()
                        event_slug = ""
                        if "polymarket.com/event/" in ext:
                            event_slug = ext.split("polymarket.com/event/")[-1].strip("/").split("?")[0]
                        if event_slug:
                            try:
                                eresp = client.get(f"{POLY}/events?slug={event_slug}")
                                if eresp.status_code == 200:
                                    edata = eresp.json()
                                    ev_obj = edata[0] if isinstance(edata, list) and edata else (edata if isinstance(edata, dict) else {})
                                    for sub in ev_obj.get("markets", []) or []:
                                        if (sub.get("slug") or "") == ev:
                                            m = sub
                                            break
                            except Exception:
                                pass
                    if not m:
                        if verbose:
                            print(
                                f"  #{bid} {book} {ev}: not found via /markets or /events "
                                f"(E-013 delisted — needs manual settle)"
                            )
                        error_count += 1
                        continue
                    closed_f = bool(m.get("closed"))
                    prices = _json.loads(m.get("outcomePrices", "[]") or "[]")
                    # Settle if ANY of:
                    #   (a) `closed=true` — Polymarket formally resolved
                    #   (b) prices pegged at >0.95 / <0.05 — market certain (always-on)
                    #   (c) >= 6h past close AND prices pegged at >0.90 / <0.10
                    #   (d) >= 24h past close AND prices pegged at >0.80 / <0.20
                    # The tiered time-decay reflects that Polymarket's UMA oracle
                    # can take hours to days to flip `closed=true` even after the
                    # outcome is functionally determined.
                    if prices and len(prices) >= 2:
                        try:
                            p0 = float(prices[0])
                            ct_str = b.get("close_time") or ""
                            hours_past = 0.0
                            try:
                                ctp = datetime.fromisoformat(ct_str.replace("Z", "+00:00"))
                                hours_past = (now - ctp).total_seconds() / 3600.0
                            except Exception:
                                pass
                            pegged_strict = (p0 > 0.95) or (p0 < 0.05)
                            pegged_6h = hours_past >= 6.0 and ((p0 > 0.90) or (p0 < 0.10))
                            pegged_24h = hours_past >= 24.0 and ((p0 > 0.80) or (p0 < 0.20))
                            if closed_f or pegged_strict or pegged_6h or pegged_24h:
                                if p0 > 0.5:
                                    outcome = "won" if side == "yes" else "lost"
                                else:
                                    outcome = "won" if side == "no" else "lost"
                                if verbose:
                                    trig = (
                                        "closed=true" if closed_f else
                                        "strict-peg" if pegged_strict else
                                        "6h-peg" if pegged_6h else "24h-peg"
                                    )
                                    print(
                                        f"  #{bid} polymarket {ev}: settling via {trig} "
                                        f"(p0={p0:.3f}, {hours_past:.1f}h past close)"
                                    )
                        except Exception:
                            pass
            except Exception as e:
                if verbose:
                    print(f"  #{bid} {book} {ev}: API error {e}")
                error_count += 1
                continue

            if outcome:
                try:
                    settle_with_outcome(bet_id=bid, outcome=outcome)
                    settled_count += 1
                    if verbose:
                        print(f"  #{bid} {book} {ev} {side} -> {outcome}")
                except Exception as e:
                    if verbose:
                        print(f"  #{bid} settle failed: {e}")
                    error_count += 1

    # ALWAYS resync the vault — even when nothing settled. The Ledger's
    # `_active_picks_callouts` makes a render-time decision based on close_time
    # vs now() to render past-close pending bets with a "trading closed,
    # outcome pending" inline note. If we skip vault-sync on quiet runs, that
    # state stays visually stale.
    from .vault import vault_sync_from_db
    vault_sync_from_db(DEFAULT_DB)

    # Surface unresolved past-close bets LOUDLY. Per binding 2026-05-19 (Ivan:
    # "no more awaiting venue but resolve it yourself whenever it happens"),
    # any bet that's past close_time but the venue API can't settle is a
    # candidate for human / orchestrator-driven resolution via research. The
    # cron itself can't research, but it CAN print a clear warning to the log
    # so the next /betdaily Phase 0.5 picks them up and the user is never
    # surprised by a closed bet sitting silently in the Ledger.
    unresolved = [b for b in past_close if b["id"] not in {bb["id"] for bb in past_close[:settled_count]}]
    # Re-query the actual still-pending bets to be correct (settle_with_outcome
    # changed their status), filtered by past-close.
    conn2 = get_connection(DEFAULT_DB)
    try:
        still_pending = [
            dict(r) for r in conn2.execute(
                "SELECT id, event_id, side, book, close_time, title FROM bets "
                "WHERE mode='paper' AND status='pending' AND archived=0"
            ).fetchall()
        ]
    finally:
        conn2.close()
    still_unresolved = []
    for b in still_pending:
        ct_str = b.get("close_time")
        if not ct_str:
            continue
        try:
            ctp = datetime.fromisoformat(ct_str.replace("Z", "+00:00"))
            if ctp < now:
                still_unresolved.append(b)
        except Exception:
            continue

    if still_unresolved:
        print(
            f"check-resolved: ⚠ {len(still_unresolved)} past-close bets remain "
            f"unresolved (venue API couldn't settle). The next /betdaily Phase 0.5 "
            f"will research outcomes for these. List:"
        )
        for b in still_unresolved:
            title = (b.get("title") or b.get("event_id") or "?")[:70]
            print(f"  - #{b['id']} [{b['book']}] {title} ({b['side']}) — closed at {b['close_time']}")

    if settled_count > 0 or verbose or still_unresolved:
        print(
            f"check-resolved: settled {settled_count} of {len(past_close)} past-close bets"
            f" ({error_count} errors, {len(still_unresolved)} unresolved). Bet Ledger refreshed."
        )
    return 0


def cmd_rerank_pending(args: argparse.Namespace) -> int:
    """Refresh the displayed EV on every pending paper bet and re-sync the
    ledger. Archives NOTHING — every pending bet stays visible (Issue
    2026-05-21-05). Originally the second half of merge-and-rerank (Issue
    2026-05-16-03); the "demote losers to archived=1" behaviour was removed
    because it created invisible E-011 zombies and shifted sticky ranks.

    What it still does: recompute each pending bet's `ev_pct` from its LOCKED
    entry price (Issue 2026-05-20-02 — keeps the ledger row internally
    consistent), print the pool ordered by live EV for transparency, and
    re-sync the Bet Ledger.

    Called automatically from /betdaily Phase 5 after ingest-picks. Can also
    run standalone (e.g., end-of-day cleanup before /betreflect).
    """
    import httpx
    from .db.store import get_connection, transaction

    # `--keep` is accepted for CLI back-compat but is now a no-op: rerank
    # archives nothing (Issue 2026-05-21-05), so there is no top-N cut.
    _ = getattr(args, "keep", 10)
    mode = getattr(args, "mode", "paper")

    KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
    POLY = "https://gamma-api.polymarket.com"
    HEADERS = {"User-Agent": "Mozilla/5.0"}

    init_db(DEFAULT_DB)
    conn = get_connection(DEFAULT_DB)
    try:
        # Issue 2026-05-20-01: hypothesis bets are isolated from the main
        # paper-sim pool (separate Hypothesis Ledger). They must NOT compete
        # for main `--keep` slots and must ALL stay archived=0 regardless of
        # main-pool ranking. Exclude `hypothesis_id IS NOT NULL` rows here so
        # rerank only ranks/keeps the main pool.
        rows = [
            dict(r) for r in conn.execute(
                "SELECT * FROM bets WHERE mode=? AND status='pending' "
                "AND archived=0 AND hypothesis_id IS NULL",
                (mode,),
            ).fetchall()
        ]
    finally:
        conn.close()

    # Issue 2026-05-21-05: rerank no longer archives PENDING bets. Archiving a
    # pending bet makes it an invisible E-011 zombie — gone from the Bet
    # Ledger's active section (archived) and not yet settled. The binding
    # rule is "all bets visible, never hide via archived=1"; the active-picks
    # count is dynamic (no fixed top-N). The 3-day close-time rule is enforced
    # at PLACEMENT time (/betdaily Phase 2.5); a pending bet already past 72h
    # is a settle target for the cron / Phase 0.5, not something to hide.
    # We still surface a >72h note for transparency, but we do NOT archive.
    now = datetime.now(UTC)
    cutoff = now + timedelta(days=3)
    out_of_window = []
    for r in rows:
        ct_str = r.get("close_time")
        if ct_str:
            try:
                ct = datetime.fromisoformat(ct_str.replace("Z", "+00:00"))
                if ct > cutoff:
                    out_of_window.append(r["id"])
            except Exception:
                pass
    if out_of_window:
        print(
            f"Note: {len(out_of_window)} pending bets close >72h out: "
            f"{out_of_window} — kept visible (not archived). "
            f"3-day rule is enforced at placement; these are settle targets."
        )

    if not rows:
        print("No pending bets to rerank.")
        return 0

    print(f"Reranking {len(rows)} pending paper bets (refresh EV, archive nothing)...")

    # Issue 2026-05-20-02: a placed paper bet's cost is LOCKED at its entry
    # price. `rank_ev` is the LIVE-refreshed EV used only to SORT the pool;
    # `display_ev` is computed from the LOCKED entry price and is what gets
    # written to the `ev_pct` column so the ledger row stays internally
    # consistent (Entry / Pays / EV all reconcile). Never write a live-refresh
    # EV onto a placed bet — that produced the impossible +638% EV row.
    updates = []  # (id, rank_ev, display_ev, current_entry_price, source)
    with httpx.Client(timeout=12.0, headers=HEADERS) as client:
        for b in rows:
            bid = b["id"]
            event_id = b["event_id"]
            book = (b.get("book") or "kalshi").lower()
            side = (b.get("side") or "yes").lower()
            fair_p = b.get("fair_p")  # specialist's true_p of OUR side
            # display_ev: recompute from the LOCKED entry price + fair_p so the
            # stored ev_pct always reconciles with price_decimal_at_entry.
            locked_decimal = b.get("price_decimal_at_entry")
            if locked_decimal and fair_p is not None:
                display_ev = (float(locked_decimal) * float(fair_p) - 1.0) * 100.0
            else:
                display_ev = b.get("ev_pct") or 0.0
            if fair_p is None:
                # Can't recompute live rank EV without fair_p — skip; keep the
                # bet ranked by its existing ev_pct, write the locked display_ev.
                updates.append((bid, b.get("ev_pct") or 0.0, display_ev,
                                b["price_implied_p_at_entry"], "skip"))
                continue

            try:
                if book == "kalshi":
                    resp = client.get(f"{KALSHI}/markets/{event_id}")
                    if resp.status_code != 200:
                        updates.append((bid, b.get("ev_pct") or 0.0, display_ev, b["price_implied_p_at_entry"], "not-found"))
                        continue
                    m = resp.json().get("market") or {}
                    yes_ask = float(m.get("yes_ask_dollars") or m.get("yes_ask") or 0)
                    no_ask = float(m.get("no_ask_dollars") or m.get("no_ask") or 0)
                    if side == "no":
                        entry = no_ask if no_ask > 0 else (1.0 - yes_ask)
                    else:
                        entry = yes_ask
                elif book == "polymarket":
                    resp = client.get(f"{POLY}/markets?slug={event_id}")
                    if resp.status_code != 200:
                        updates.append((bid, b.get("ev_pct") or 0.0, display_ev, b["price_implied_p_at_entry"], "not-found"))
                        continue
                    data = resp.json()
                    m = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else {})
                    prices = _json.loads(m.get("outcomePrices", "[]") or "[]")
                    if not prices or len(prices) < 2:
                        updates.append((bid, b.get("ev_pct") or 0.0, display_ev, b["price_implied_p_at_entry"], "no-prices"))
                        continue
                    yes_ask = float(prices[0])
                    if side == "no":
                        entry = float(prices[1])  # NO outcome price
                    else:
                        entry = yes_ask
                else:
                    updates.append((bid, b.get("ev_pct") or 0.0, display_ev, b["price_implied_p_at_entry"], f"unknown-book:{book}"))
                    continue

                entry = max(0.01, min(0.99, entry))
                decimal = 1.0 / entry
                # fair_p is already P(our side wins) per io_json line 195.
                # rank_ev uses the LIVE entry price — it is for SORTING only.
                rank_ev = (fair_p * decimal - 1.0) * 100.0
                # Extreme-price guard. These sentinels (-200 / +200) bias the
                # DISPLAY ORDER only (rank_ev sorts the print). display_ev
                # stays the locked-entry EV so the ledger row never shows an
                # impossible figure, and NOTHING is archived (Issue
                # 2026-05-21-05) — both states stay visible pending bets that
                # the cron / Phase 0.5 will settle.
                # entry < 0.05: market says OUR outcome is almost-impossible —
                #   sorted to the bottom of the print; still a visible pending
                #   bet, settled on the next cron pass.
                # entry > 0.95: market says OUR outcome is near-certain —
                #   sorted to the top of the print; winner-in-waiting.
                if entry < 0.05:
                    state = "near-resolved-against-us"
                    rank_ev = -200.0  # sort to bottom of display
                elif entry > 0.95:
                    state = "near-resolved-our-favor"
                    rank_ev = 200.0   # sort to top of display
                else:
                    state = "ok"
                updates.append((bid, rank_ev, display_ev, entry, state))
            except Exception as e:
                updates.append((bid, b.get("ev_pct") or 0.0, display_ev, b["price_implied_p_at_entry"], f"err:{e}"))

    # Sort by current live (rank) EV desc — for DISPLAY ordering only. Stable.
    ranked = sorted(zip(rows, updates), key=lambda x: -x[1][1])

    # Issue 2026-05-21-05: rerank archives NOTHING. Every pending bet stays
    # archived=0 and visible in the Bet Ledger's active section. The old
    # `--keep N` cut set archived=1 on pending bets that fell out of the top
    # N — that created invisible E-011 zombies and (because vault rank counts
    # only non-archived rows) silently shifted every later bet's rank. There
    # is no fixed top-N active set; "Active picks (N pending)" is dynamic.
    # `--keep` is fully ignored now; the sort below is display ordering only.
    with transaction(DEFAULT_DB) as conn:
        # Write the LOCKED-entry display_ev to the ev_pct column (Issue
        # 2026-05-20-02) — never the live rank_ev, which can be a sentinel
        # or a live-price figure that doesn't reconcile with the entry.
        for bid, _rank_ev, display_ev, _entry, status_str in updates:
            conn.execute("UPDATE bets SET ev_pct=? WHERE id=?", (display_ev, bid))

    # Display — show the live rank EV (what drove the sort) for transparency.
    # All bets remain active; this just orders the print by current EV.
    print(f"\nPending bets ranked by live EV ({len(ranked)} — all stay visible):")
    for r, (bid, rank_ev, _display_ev, entry, _s) in ranked:
        print(f"  #{bid:3d} {(r.get('event_id') or '')[:42]:42s} {r['side']:3s} "
              f"@ ${entry:.2f}  rankEV={rank_ev:+6.1f}%  ({_s})")

    # Resync the Bet Ledger so the display reflects new state.
    vault_sync_from_db(DEFAULT_DB)
    return 0


def _fmt_close(close_iso: str | None) -> str:
    """Format close time as absolute EDT timestamp plus relative delta.
    Returns e.g. '01:00 AM EDT May 13 (in 0.2h)' or 'EXPIRED 0.1h ago' if past.
    """
    if not close_iso:
        return "—"
    from datetime import datetime, timezone
    try:
        from zoneinfo import ZoneInfo
        EDT = ZoneInfo("America/New_York")
    except ImportError:
        EDT = timezone.utc  # fallback

    try:
        ct = datetime.fromisoformat(close_iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return "—"
    now = datetime.now(timezone.utc)
    delta = ct - now
    hrs = delta.total_seconds() / 3600.0

    ct_local = ct.astimezone(EDT)
    # Day-of-week + 24h clock removes 12 AM / 12 PM ambiguity:
    # "Thu 00:59 EDT 5/14" instead of "12:59 AM 5/14"
    dow = ct_local.strftime("%a")
    time_str = ct_local.strftime("%H:%M") + " EDT"
    date_str = ct_local.strftime("%-m/%-d")
    full = f"{dow} {time_str} {date_str}"

    if hrs < 0:
        return f"[red]EXPIRED {-hrs:.1f}h ago[/]"
    if hrs < 1:
        return f"[yellow]{full} ({hrs*60:.0f}m)[/]"
    if hrs < 24:
        return f"{full} ({hrs:.1f}h)"
    return f"{full} ({hrs/24:.1f}d)"


def cmd_portfolio(args: argparse.Namespace) -> int:
    """Show ACTIVE + ARCHIVED + SETTLED bet tables in box format."""
    from rich import box

    view = portfolio_view(
        mode=args.mode,
        include_duplicates=getattr(args, "include_duplicates", False),
        include_hypothesis=getattr(args, "include_hypothesis", False),
    )
    totals = view["totals"]

    # === ACTIVE BETS ===
    active = view["active"]
    if active:
        t = Table(
            title=f"ACTIVE BETS ({len(active)}) — short-term, still pending",
            box=box.HEAVY_HEAD,
            show_lines=True,
        )
        t.add_column("ID", justify="right", width=4)
        t.add_column("Category", width=10, style="cyan")
        t.add_column("The Bet (Kalshi question)", width=44, style="bold white")
        t.add_column("Ticker (search on Kalshi)", width=34, style="dim")
        t.add_column("Side", width=4)
        t.add_column("Stake", justify="right", width=6)
        t.add_column("Pays\nper $1", justify="right", width=7)
        t.add_column("EV%", justify="right", width=7, style="bold green")
        t.add_column("Closes", width=10)

        for b in active:
            side = b["side"].upper()
            side_color = "red" if side == "NO" else "green"
            ev_str = (
                f"{b['ev_pct']:+.1f}%" if b.get("ev_pct") is not None else "—"
            )
            t.add_row(
                str(b["id"]),
                b["category"],
                ((b.get("title") or "(title unknown — run backfill)")[:44]),
                b["event_id"][:34],
                f"[{side_color}]{side}[/]",
                f"${b['stake']:.0f}",
                f"${b['price_decimal_at_entry']:.2f}",
                ev_str,
                _fmt_close(b.get("close_time")),
            )
        _console.print(t)
    else:
        _console.print("[dim]No active bets.[/]")

    # === ARCHIVED LONG-TERM ===
    archived = view["inactive_archived"]
    if archived:
        t = Table(
            title=f"\nINACTIVE / ARCHIVED ({len(archived)}) — long-dated, parked",
            box=box.SIMPLE_HEAD,
            show_lines=False,
        )
        t.add_column("ID", justify="right", width=4)
        t.add_column("Category", width=10, style="cyan")
        t.add_column("The Bet", width=44)
        t.add_column("Ticker", width=34, style="dim")
        t.add_column("Side", width=4)
        t.add_column("EV%", justify="right", width=7, style="dim")
        t.add_column("Closes", width=10)
        # Sort archived by category for grouping
        for b in sorted(archived, key=lambda x: (x["category"], x["id"])):
            side = b["side"].upper()
            ev_str = (
                f"{b['ev_pct']:+.1f}%" if b.get("ev_pct") is not None else "—"
            )
            t.add_row(
                str(b["id"]),
                b["category"],
                ((b.get("title") or "(title unknown)")[:44]),
                b["event_id"][:34],
                side,
                ev_str,
                _fmt_close(b.get("close_time")),
            )
        _console.print(t)

    # === SETTLED ===
    settled = view["settled"]
    if settled:
        t = Table(
            title=f"\nSETTLED BETS ({len(settled)}) — wins, losses, payouts",
            box=box.HEAVY_HEAD,
            show_lines=True,
        )
        t.add_column("ID", justify="right", width=4)
        t.add_column("Category", width=10, style="cyan")
        t.add_column("The Bet", width=40)
        t.add_column("Side", width=4)
        t.add_column("Status", width=6)
        t.add_column("Stake", justify="right", width=6)
        t.add_column("Payout", justify="right", width=7)
        t.add_column("Net", justify="right", width=8)
        # Group by status: wins first, then losses, then pushes
        order_key = {"won": 0, "lost": 1, "push": 2, "void": 3}
        for b in sorted(settled, key=lambda x: (order_key.get(x["status"], 9), x["category"], x["id"])):
            side = b["side"].upper()
            status = b["status"]
            stake = b["stake"]
            payout = b.get("payout") or 0.0
            net = payout - stake
            status_color = {"won": "green", "lost": "red", "push": "yellow", "void": "yellow"}.get(status, "white")
            net_color = "green" if net >= 0 else "red"
            t.add_row(
                str(b["id"]),
                b["category"],
                ((b.get("title") or b["event_id"])[:40]),
                side,
                f"[{status_color}]{status}[/]",
                f"${stake:.0f}",
                f"${payout:.2f}",
                f"[{net_color}]${net:+.2f}[/]",
            )
        _console.print(t)

        # Summary card
        sm = Table(title="\nRunning totals — settled bets only", box=box.SIMPLE)
        sm.add_column("Metric", style="cyan")
        sm.add_column("Value", style="bold")
        sm.add_row("Settled", str(totals["settled_count"]))
        sm.add_row("Wins / Losses", f"{totals['wins']} / {totals['losses']}")
        sm.add_row("Hit rate", f"{totals['hit_rate_pct']:.1f}%")
        sm.add_row("Total stake", f"${totals['stake_settled']:.2f}")
        sm.add_row("Total payout", f"${totals['payout_settled']:.2f}")
        net_c = "green" if totals["net_settled"] >= 0 else "red"
        sm.add_row(
            "Net P/L (so far)",
            f"[{net_c}]${totals['net_settled']:+.2f}[/]",
        )
        _console.print(sm)

        # By-category breakdown
        if view["by_category"]:
            cat_t = Table(title="\nSettled performance by category", box=box.SIMPLE_HEAD)
            cat_t.add_column("Category", style="cyan")
            cat_t.add_column("N", justify="right")
            cat_t.add_column("W-L", justify="right")
            cat_t.add_column("Hit%", justify="right")
            cat_t.add_column("Stake", justify="right")
            cat_t.add_column("Payout", justify="right")
            cat_t.add_column("Net", justify="right")
            for cat, d in sorted(view["by_category"].items()):
                net = d["payout"] - d["stake"]
                net_c = "green" if net >= 0 else "red"
                wl = d["wins"] + d["losses"]
                hit_p = (d["wins"] / wl * 100.0) if wl else 0.0
                cat_t.add_row(
                    cat,
                    str(d["n"]),
                    f"{d['wins']}-{d['losses']}",
                    f"{hit_p:.0f}%",
                    f"${d['stake']:.0f}",
                    f"${d['payout']:.0f}",
                    f"[{net_c}]${net:+.0f}[/]",
                )
            _console.print(cat_t)
    else:
        _console.print(
            "\n[dim]No bets have settled yet. "
            "Run `/kalshireflect lookup` after markets resolve.[/]"
        )

    _console.print(
        f"\n[dim]Tip: search any ticker on Kalshi at "
        f"https://kalshi.com/markets?search=<ticker>[/]"
    )
    return 0


def cmd_picks(args: argparse.Namespace) -> int:
    """Render today's final-picks.json (or latest) as a clean box table."""
    from datetime import datetime, timezone
    from rich import box
    import glob
    import json

    if args.file:
        path = _Path(args.file)
    else:
        # Find the latest data/runs/<ts>/final-picks.json
        runs = sorted(glob.glob("data/runs/*/final-picks.json"))
        if not runs:
            print("No final-picks.json found under data/runs/. Run /kalshidaily first.")
            return 1
        path = _Path(runs[-1])

    if not path.exists():
        print(f"File not found: {path}")
        return 1

    data = json.loads(path.read_text())
    picks = data.get("picks", [])
    if not picks:
        print(f"No picks in {path}.")
        return 0

    now = datetime.now(timezone.utc)
    judged_at = data.get("judged_at", "")
    summary = data.get("filter_summary", {})

    # === Header timestamp: when is this snapshot from + when is "now" ===
    from datetime import datetime as _dt
    try:
        from zoneinfo import ZoneInfo
        EDT = ZoneInfo("America/New_York")
    except ImportError:
        EDT = timezone.utc
    now_edt = now.astimezone(EDT)
    judged_local = ""
    if judged_at:
        try:
            jdt = _dt.fromisoformat(judged_at.replace("Z", "+00:00"))
            jdt_edt = jdt.astimezone(EDT)
            judged_local = f"Picks generated at: [cyan]{jdt_edt.strftime('%a %b %-d, %-I:%M %p EDT')}[/] ({jdt.strftime('%H:%M UTC')})"
        except (ValueError, AttributeError):
            pass
    _console.print(
        f"[bold]Now:[/] [green]{now_edt.strftime('%a %b %-d, %-I:%M %p EDT')}[/] "
        f"({now.strftime('%H:%M UTC')})"
    )
    if judged_local:
        _console.print(judged_local)
    _console.print()

    import re as _re

    def _clean_title(s: str, limit: int = 50) -> str:
        """Strip markdown bold/italic markers and squish whitespace."""
        s = _re.sub(r"\*\*(.+?)\*\*", r"\1", s)
        s = _re.sub(r"\*(.+?)\*", r"\1", s)
        s = " ".join(s.split())
        if len(s) > limit:
            s = s[: limit - 1].rstrip() + "…"
        return s

    t = Table(
        title=f"EdgeFinder Top Picks — {judged_at[:16].replace('T', ' ')} UTC",
        box=box.SIMPLE_HEAD,
        show_lines=True,  # back on, because each row is now 2 lines (title+ticker)
        padding=(0, 1),
        title_style="bold",
    )
    t.add_column("#", justify="right", width=2, style="bold")
    t.add_column("Category", width=10, style="cyan")
    t.add_column("Bet  ·  Ticker (copy into Kalshi search)", width=52)
    t.add_column("Side", width=4, justify="center")
    t.add_column("Price", justify="right", width=6)
    t.add_column("Pays", justify="right", width=6)
    t.add_column("EV", justify="right", width=8, style="bold green")
    t.add_column("Conf", width=6)
    t.add_column("Closes (EDT)", width=22, style="dim")

    for p in picks:
        side = p.get("side", "yes").upper()
        yes_ask = float(p.get("yes_ask", 0))
        # Issue 2026-05-16-01: read real no_ask from pick if validator stored it,
        # else fall back to zero-vig proxy.
        no_ask = float(p.get("no_ask")) if p.get("no_ask") is not None else (1.0 - yes_ask)
        true_p_yes = float(p.get("true_probability", yes_ask))
        if side == "NO":
            entry_price = max(0.01, no_ask)
            win_p = 1.0 - true_p_yes
        else:
            entry_price = max(0.01, yes_ask)
            win_p = true_p_yes
        decimal_odds = 1.0 / entry_price

        closes_str = _fmt_close(p.get("close_time"))

        conf = p.get("confidence", "medium")
        conf_color = {"high": "green", "medium": "yellow", "low": "red"}.get(conf, "white")
        side_color = "red" if side == "NO" else "green"
        ev_pct = float(p.get("ev_pct", 0.0))

        # Two-line cell: human-readable bet on top, ticker in yellow bold below
        title_line = _clean_title(p.get("title") or "—", limit=52)
        ticker = p.get("event_id", "")
        bet_cell = f"{title_line}\n[yellow bold]{ticker}[/]"

        t.add_row(
            str(p.get("rank", "?")),
            p.get("category", ""),
            bet_cell,
            f"[{side_color}]{side}[/]",
            f"${entry_price:.2f}",
            f"${decimal_odds:.2f}",
            f"{ev_pct:+.1f}%",
            f"[{conf_color}]{conf}[/]",
            closes_str,
        )
    _console.print(t)

    if summary:
        _console.print(
            f"[dim]Pipeline: {summary.get('received', 0)} specialist picks → "
            f"{summary.get('received', 0) - sum(v for k, v in summary.items() if k != 'received')} survived → "
            f"top {len(picks)} after diversification.[/]"
        )

    # === Notable about this run (auto-synthesized) ===
    if picks:
        from collections import Counter
        _console.print("\n[bold]Notable about this run[/bold]")

        # Category mix
        cats = Counter(p.get("category", "?") for p in picks)
        cat_str = ", ".join(f"{n} {c}" for c, n in cats.most_common())
        _console.print(f"  • Category mix: {cat_str}")

        # Highest-EV pick called out
        top = max(picks, key=lambda p: float(p.get("ev_pct", 0)))
        top_conf = top.get("confidence", "?")
        top_title = _clean_title(top.get("title") or "", limit=70)
        _console.print(
            f"  • Highest EV: #{top.get('rank','?')} ({top_conf} conf, {float(top.get('ev_pct',0)):+.1f}%) — {top_title}"
        )

        # Correlation check: same series prefix
        prefix_groups: dict[str, list[dict]] = {}
        for p in picks:
            eid = p.get("event_id", "")
            prefix = eid.split("-", 1)[0] if "-" in eid else eid
            prefix_groups.setdefault(prefix, []).append(p)
        for prefix, group in prefix_groups.items():
            if len(group) >= 2:
                ids = ", ".join(f"#{p.get('rank','?')}" for p in group)
                _console.print(
                    f"  • Correlated: {len(group)} picks share series [yellow]{prefix}[/] "
                    f"({ids}). Treat as one position for sizing."
                )

        # YES/NO directional skew
        sides = Counter(p.get("side", "yes").upper() for p in picks)
        if len(sides) == 1:
            only = list(sides.keys())[0]
            _console.print(
                f"  • All {len(picks)} picks are [{('red' if only == 'NO' else 'green')}]{only}[/] side — "
                f"system is leaning one direction across categories."
            )

        # High-confidence count
        confs = Counter(p.get("confidence", "?") for p in picks)
        if confs.get("high", 0) >= 1:
            _console.print(
                f"  • [green]{confs['high']} high-confidence pick(s)[/] — strongest source backing."
            )

    # === Reasoning detail (drill-down) ===
    _console.print("\n[bold]Detail · reasoning per pick[/bold]")
    for p in picks:
        side = p.get("side", "yes").upper()
        side_color = "red" if side == "NO" else "green"
        ev = p.get("ev_pct", 0)
        ev_color = "green" if ev > 0 else "red"
        rank = p.get("rank", "?")
        ticker = p.get("event_id", "")
        reasoning = (p.get("reasoning") or "").strip()
        sources = p.get("sources") or []

        _console.print(
            f"\n[bold]#{rank}[/]  [{side_color}]{side}[/]  ·  [cyan]{p.get('category','?')}[/]"
            f"  ·  [{ev_color}]EV {ev:+.1f}%[/]  ·  [yellow]{ticker}[/]"
        )
        if reasoning:
            import textwrap as _tw
            wrapped = _tw.fill(
                reasoning, width=100, initial_indent="   ", subsequent_indent="   "
            )
            _console.print(wrapped)
        if sources:
            srcs = " · ".join(s[:55] for s in sources[:3])
            _console.print(f"   [dim]src: {srcs}{' …' if len(sources) > 3 else ''}[/]")

    _console.print(
        "\n[dim]Legend: Price = $ paid per $1 contract for OUR side. "
        "Pays = gross payout per $1 if we win (includes stake back). "
        "EV% = expected return per bet given our estimated win probability.[/]"
    )
    return 0


def cmd_daily(args: argparse.Namespace) -> int:
    """Run the full daily pipeline: scan Kalshi → top 5 → research → report → paper bets."""
    print("Running EdgeFinder daily pipeline...")
    report_path, picks = run_daily(
        max_scan_pages=args.max_pages,
        page_size=args.page_size,
        enable_research=not args.no_research,
        enable_web_search=not args.no_web_search,
        auto_log_bets=not args.no_log,
    )
    print(f"\nReport written to: {report_path}")
    print(f"Picks logged as paper bets: {len(picks)}\n")

    detail = Table(title=f"Top {len(picks)} picks for today")
    detail.add_column("#", width=3)
    detail.add_column("Category", width=10)
    detail.add_column("Title", width=42)
    detail.add_column("YES ask", justify="right", width=8)
    detail.add_column("Fair p", justify="right", width=8)
    detail.add_column("EV%", justify="right", width=8)
    detail.add_column("Conf", width=8)
    for i, p in enumerate(picks, 1):
        ev_color = "green" if p.ev_pct >= 0 else "red"
        detail.add_row(
            str(i),
            p.candidate.category,
            (p.candidate.title or "—")[:42],
            f"${p.candidate.yes_ask:.3f}",
            f"{p.adjusted_fair_p*100:.1f}%",
            f"[{ev_color}]{p.ev_pct:+.2f}%[/]",
            p.research.confidence,
        )
    _console.print(detail)
    return 0


def cmd_clear(args: argparse.Namespace) -> int:
    """Wipe the bet log (for re-running Phase 0 demo cleanly)."""
    if not args.yes:
        confirm = input(f"Wipe all bets in {DEFAULT_DB}? Type 'yes' to confirm: ")
        if confirm != "yes":
            print("Aborted.")
            return 1
    from .db.store import get_connection

    init_db(DEFAULT_DB)
    conn = get_connection(DEFAULT_DB)
    try:
        conn.execute("DELETE FROM bets")
        conn.execute("DELETE FROM research_runs")
        conn.commit()
    finally:
        conn.close()
    print("Wiped bets + research_runs.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="edgefinder",
        description="Daily +EV bet identification with deep research, targeting Kalshi event contracts.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize the SQLite database")
    p_init.set_defaults(func=cmd_init)

    p_report = sub.add_parser("report", help="Print performance report")
    p_report.add_argument("--mode", choices=["paper", "real", "sandbox"], default=None)
    p_report.add_argument(
        "--category",
        choices=["sports", "politics", "economics", "weather", "culture", "other"],
        default=None,
    )
    p_report.add_argument(
        "--weekly", action="store_true", help="Alias — same output as the default"
    )
    p_report.set_defaults(func=cmd_report)

    p_seed = sub.add_parser(
        "seed-fake-bets",
        help="Seed 10 fake bets across all categories (Phase 0 validation only)",
    )
    p_seed.set_defaults(func=cmd_seed_fake)

    p_scan = sub.add_parser(
        "scan",
        help="Scan Kalshi public markets, categorize, persist, and emit research candidates",
    )
    p_scan.add_argument("--max-pages", type=int, default=5)
    p_scan.add_argument("--page-size", type=int, default=200)
    p_scan.add_argument(
        "--show", type=int, default=15, help="How many top candidates to print (0 to skip detail table)"
    )
    p_scan.set_defaults(func=cmd_scan)

    p_cand = sub.add_parser(
        "candidates",
        help="Dump research-worthy Kalshi candidates as JSON (input for specialist agents)",
    )
    p_cand.add_argument("--max-pages", type=int, default=5)
    p_cand.add_argument("--page-size", type=int, default=100)
    p_cand.add_argument(
        "--category",
        choices=["sports", "politics", "economics", "weather", "culture", "other"],
        default=None,
        help="Filter to one category",
    )
    p_cand.add_argument("--limit", type=int, default=None, help="Cap output count, ranked by near-term + research room + spread")
    p_cand.add_argument(
        "--max-days-to-close",
        type=int,
        default=None,
        help="Filter to markets resolving within N days (default: 7, from EDGEFINDER_MAX_DAYS_TO_CLOSE env). Pass 0 to disable.",
    )
    p_cand.add_argument("--out", default=None, help="Write to file instead of stdout")
    p_cand.set_defaults(func=cmd_candidates)

    p_pmcand = sub.add_parser(
        "pm-candidates",
        help="Scan Polymarket in-window candidates, PAGINATED (Issue 2026-06-18-06 fix); writes polymarket-<cat>-candidates.json per category",
    )
    p_pmcand.add_argument("--out-dir", required=True, help="Run dir to write polymarket-<cat>-candidates.json into")
    p_pmcand.add_argument("--max-days", type=int, default=3, help="Close-time window in days (default 3)")
    p_pmcand.add_argument(
        "--categories",
        default="politics,sports",
        help="Comma-separated PM-enabled categories (Strategy Config pm_categories_enabled; default politics,sports)",
    )
    p_pmcand.set_defaults(func=cmd_pm_candidates)

    p_freeze = sub.add_parser(
        "freeze-status",
        help="Print the measurement-freeze counter (the ONE source of truth; no more hand-typed X/150)",
    )
    p_freeze.add_argument("--json", action="store_true", help="Emit JSON")
    p_freeze.set_defaults(func=cmd_freeze_status)

    p_hypo = sub.add_parser(
        "hypo-status",
        help="Print per-active-hypothesis loop state (n/N, starvation) so the test loop stays fed",
    )
    p_hypo.add_argument("--json", action="store_true", help="Emit JSON")
    p_hypo.add_argument("--db", help="Override DB path")
    p_hypo.add_argument("--register", help="Override register path")
    p_hypo.set_defaults(func=cmd_hypo_status)

    p_close = sub.add_parser(
        "hypo-close-stale",
        help="Deterministic reaper: list bet-counted UNTESTED hyps past N days (DRY by default)",
    )
    p_close.add_argument("--days", type=int, default=21,
                         help="Reaper threshold in days (default 21 = hypothesis_starvation_close_days)")
    p_close.add_argument("--json", action="store_true", help="Emit JSON (reaper_due list verbatim)")
    p_close.add_argument("--apply", action="store_true",
                         help="RESERVED no-op — register edits stay the curator's job")
    p_close.add_argument("--db", help="Override DB path")
    p_close.add_argument("--register", help="Override register path")
    p_close.set_defaults(func=cmd_hypo_close_stale)

    p_brief = sub.add_parser(
        "hypo-brief",
        help="Machine-built HYPOTHESIS_BRIEF: prioritized bet-counted test queue + curve queue + mint gate",
    )
    p_brief.add_argument("--json", action="store_true", help="Emit the full hypo_brief dict")
    p_brief.add_argument("--per-category", action="store_true",
                         help="Bucket the test queue by guessed category")
    p_brief.add_argument("--db", help="Override DB path")
    p_brief.add_argument("--register", help="Override register path")
    p_brief.set_defaults(func=cmd_hypo_brief)

    p_mint = sub.add_parser(
        "hypo-can-mint",
        help="Hard mint-gate: exit 0 = may propose, exit 1 = BLOCKED (drain first), exit 2 = error",
    )
    p_mint.add_argument("--target", type=int, default=12,
                        help="Bet-counted active cap (default 12 = hypothesis_active_target)")
    p_mint.add_argument("--json", action="store_true", help="Emit JSON")
    p_mint.add_argument("--db", help="Override DB path")
    p_mint.add_argument("--register", help="Override register path")
    p_mint.set_defaults(func=cmd_hypo_can_mint)

    p_brier = sub.add_parser(
        "brier-by-lane",
        help="Per-lane model-vs-market Brier — does any anchor lane beat the market at n>=20 (the only experiment that matters)",
    )
    p_brier.add_argument("--group", choices=["category", "subtype"], default="category")
    p_brier.add_argument("--json", action="store_true", help="Emit JSON")
    p_brier.set_defaults(func=cmd_brier_by_lane)

    p_ingest = sub.add_parser(
        "ingest-picks",
        help="Read judge-agent picks JSON and log paper bets (used by /kalshidaily orchestrator)",
    )
    p_ingest.add_argument("file", help="Path to picks JSON file")
    p_ingest.add_argument("--stake", type=float, default=10.0)
    p_ingest.add_argument("--mode", choices=["paper", "real", "sandbox"], default="paper")
    p_ingest.add_argument(
        "--skip-validate",
        action="store_true",
        help="Skip live Kalshi validation (don't refresh prices/title/close_time)",
    )
    p_ingest.set_defaults(func=cmd_ingest_picks)

    p_today = sub.add_parser(
        "picks-today",
        help="Check if today already has paper bets logged (cache check for /kalshidaily)",
    )
    p_today.add_argument("--mode", choices=["paper", "real", "sandbox"], default="paper")
    p_today.set_defaults(func=cmd_picks_today)

    p_picks = sub.add_parser(
        "picks",
        help="Render the latest /kalshidaily final-picks.json as a box table",
    )
    p_picks.add_argument(
        "--file",
        default=None,
        help="Specific final-picks.json path. Default: latest under data/runs/",
    )
    p_picks.set_defaults(func=cmd_picks)

    p_pending = sub.add_parser(
        "pending",
        help="List pending paper bets as JSON (input for /kalshireflect)",
    )
    p_pending.add_argument(
        "--mode", choices=["paper", "real", "sandbox"], default="paper"
    )
    p_pending.add_argument("--out", default=None)
    p_pending.set_defaults(func=cmd_pending)

    p_settle = sub.add_parser(
        "settle",
        help="Settle one pending bet by outcome (used by /kalshireflect)",
    )
    p_settle.add_argument("bet_id", type=int)
    p_settle.add_argument("outcome", choices=["won", "lost", "push", "void"])
    p_settle.add_argument(
        "--close-p",
        type=float,
        default=None,
        help="Closing implied probability of OUR side (for CLV computation)",
    )
    p_settle.set_defaults(func=cmd_settle)

    p_outcomes = sub.add_parser(
        "outcomes",
        help="Aggregate hit-rate / ROI / by-category over settled bets",
    )
    p_outcomes.add_argument(
        "--mode", choices=["paper", "real", "sandbox"], default="paper"
    )
    p_outcomes.add_argument(
        "--since-id", type=int, default=None, help="Only count bets with id >= this"
    )
    p_outcomes.add_argument(
        "--only-unreflected",
        action="store_true",
        help="Only include settled bets that haven't been reflected on yet (reflected_at IS NULL)",
    )
    p_outcomes.add_argument(
        "--out", default=None, help="Write full stats JSON to this path"
    )
    p_outcomes.add_argument(
        "--include-duplicates",
        action="store_true",
        help="Include duplicate rows (same event+side as an earlier bet) in stats. "
             "Off by default — stats reflect unique trials.",
    )
    p_outcomes.add_argument(
        "--include-hypothesis",
        action="store_true",
        help="Include hypothesis-tagged bets in stats. Off by default — main stats "
             "exclude hypothesis tests to avoid polluting the paper-sim P/L.",
    )
    p_outcomes.add_argument(
        "--hypothesis-only",
        action="store_true",
        help="Only include hypothesis-tagged bets in stats. Used by /betreflect "
             "when reflecting on the hypothesis pool separately.",
    )
    p_outcomes.set_defaults(func=cmd_outcomes)

    p_mark = sub.add_parser(
        "mark-reflected",
        help="Mark a batch of bet IDs as reflected_at = now (used by /kalshireflect on completion)",
    )
    p_mark.add_argument("--ids", required=True, help="Comma-separated bet IDs")
    p_mark.set_defaults(func=cmd_mark_reflected)

    p_vault_init = sub.add_parser(
        "vault-init",
        help="Create EdgeFinder's Obsidian folder structure (06 Research/, 07 Reflections/, Daily Reports/, Bet Ledger.md). Idempotent.",
    )
    p_vault_init.set_defaults(func=cmd_vault_init)

    p_vault_sync = sub.add_parser(
        "vault-sync",
        help="Rebuild the Bet Ledger.md from the SQLite bets table (called automatically after ingest-picks and settle).",
    )
    p_vault_sync.set_defaults(func=cmd_vault_sync)

    p_archive = sub.add_parser(
        "archive-long-term",
        help="Mark pending bets with close_time beyond N days as archived (hidden from active view)",
    )
    p_archive.add_argument("--days", type=int, default=7)
    p_archive.add_argument("--mode", choices=["paper", "real", "sandbox"], default="paper")
    p_archive.set_defaults(func=cmd_archive_long_term)

    p_archive_stale = sub.add_parser(
        "archive-stale",
        help="Archive all pending paper bets. Use --keep '56,57,58,59,60' to keep specific IDs active. Used by /kalshidaily so only today's picks are active.",
    )
    p_archive_stale.add_argument("--mode", choices=["paper", "real", "sandbox"], default="paper")
    p_archive_stale.add_argument("--keep", default="", help="Comma-separated bet IDs to keep active")
    p_archive_stale.set_defaults(func=cmd_archive_stale)

    p_backfill = sub.add_parser(
        "backfill-bet-meta",
        help="Fetch each bet's title and close_time from Kalshi to fill missing fields",
    )
    p_backfill.add_argument(
        "--all", action="store_true", help="Re-fetch even if title/close_time already set"
    )
    p_backfill.set_defaults(func=cmd_backfill_bet_meta)

    p_clv = sub.add_parser(
        "backfill-clv",
        help="Fetch each settled Kalshi bet's closing price from candlesticks and compute CLV",
    )
    p_clv.add_argument(
        "--all", action="store_true", help="Recompute even if clv_pct already set"
    )
    p_clv.set_defaults(func=cmd_backfill_clv)

    p_bfc = sub.add_parser(
        "backfill-curves",
        help="Persist historical our-side price CURVES (not just CLV closing line) for "
             "recent settled bets, into price_snapshots, for the returns-timing-analyst.",
    )
    p_bfc.add_argument("--limit", type=int, default=30)
    p_bfc.set_defaults(func=cmd_backfill_curves)

    p_snap = sub.add_parser(
        "snapshot-prices",
        help="Append the current our-side price of every active pending bet (forward "
             "price-curve capture; wired into the 30-min cron, only way to get PM curves).",
    )
    p_snap.set_defaults(func=cmd_snapshot_prices)

    p_capcurve = sub.add_parser(
        "capture-game-curves",
        help="Grab the fine 1-min CLOB curve of recently-settled live-event (sports) bets "
             "before Polymarket purges it (auto-runs at the tail of snapshot-prices).",
    )
    p_capcurve.add_argument("--lookback-hours", type=int, default=6,
                            help="Settle-window to scan (default 6h).")
    p_capcurve.set_defaults(func=cmd_capture_game_curves)

    p_analytics = sub.add_parser(
        "analytics",
        help="Compute analytics report (Brier, calibration, per-tier/venue/EV-band stratified hit rates) "
             "+ generate matplotlib charts. Used by /betreflect Phase 4.5.",
    )
    p_analytics.add_argument("--out", default=None, help="Write JSON report to path")
    p_analytics.add_argument("--markdown", default=None, help="Write markdown summary to path")
    p_analytics.add_argument("--charts-dir", default=None, help="Generate PNG charts in directory")
    p_analytics.add_argument("--mode", choices=["paper", "real", "sandbox"], default="paper")
    p_analytics.add_argument("--include-hypothesis", action="store_true")
    p_analytics.add_argument("--rolling", type=int, default=30, help="Rolling window size")
    p_analytics.add_argument(
        "--dashboard", default=None,
        help="Write the standing Analytics Dashboard markdown note to this path",
    )
    p_analytics.set_defaults(func=cmd_analytics)

    p_check = sub.add_parser(
        "check-resolved",
        help="Auto-settle pending bets whose markets have resolved on Kalshi/Polymarket. "
             "Designed for cron (every 15 min) so the Bet Ledger stays fresh without /betreflect.",
    )
    p_check.add_argument(
        "--verbose", action="store_true",
        help="Print full diagnostic output (default: quiet — only print when something settled)."
    )
    p_check.set_defaults(func=cmd_check_resolved)

    p_rerank = sub.add_parser(
        "rerank-pending",
        help="Refresh live EV on every pending bet, sort, keep top-N active, demote rest. "
             "The merge-and-rerank rule (binding 2026-05-15). Run from /betdaily Phase 5 "
             "or standalone before /betreflect.",
    )
    p_rerank.add_argument(
        "--keep", type=int, default=10,
        help="No-op since Issue 2026-05-21-05 — rerank archives nothing, all "
             "pending bets stay visible. Accepted only for CLI back-compat."
    )
    p_rerank.add_argument(
        "--mode", choices=["paper", "real", "sandbox"], default="paper"
    )
    p_rerank.set_defaults(func=cmd_rerank_pending)

    p_portfolio = sub.add_parser(
        "portfolio",
        help="Show ACTIVE + ARCHIVED + SETTLED bet tables with exact Kalshi titles and tickers",
    )
    p_portfolio.add_argument("--mode", choices=["paper", "real", "sandbox"], default="paper")
    p_portfolio.add_argument(
        "--include-duplicates",
        action="store_true",
        help="Include duplicate rows in settled stats. Off by default — settled counts reflect unique trials.",
    )
    p_portfolio.add_argument(
        "--include-hypothesis",
        action="store_true",
        help="Include hypothesis-tagged bets across all three groups (active / archived / settled). "
             "Off by default — main portfolio excludes hypothesis tests.",
    )
    p_portfolio.set_defaults(func=cmd_portfolio)

    p_daily = sub.add_parser(
        "daily",
        help="Full pipeline: scan Kalshi → top 5 → research → write report → log paper bets",
    )
    p_daily.add_argument("--max-pages", type=int, default=5)
    p_daily.add_argument("--page-size", type=int, default=100)
    p_daily.add_argument("--no-research", action="store_true", help="Skip LLM research (placeholders only)")
    p_daily.add_argument("--no-web-search", action="store_true", help="Disable Claude's web_search tool")
    p_daily.add_argument("--no-log", action="store_true", help="Don't auto-log picks as paper bets")
    p_daily.set_defaults(func=cmd_daily)

    p_clear = sub.add_parser("clear", help="Wipe all bets (dangerous)")
    p_clear.add_argument(
        "--yes", action="store_true", help="Skip confirmation prompt"
    )
    p_clear.set_defaults(func=cmd_clear)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
