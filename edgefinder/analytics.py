"""EdgeFinder advanced analytics — quantitative reflection layer.

Computes Brier score, calibration buckets, per-tier/per-venue/per-EV-band
stratified hit rates, recent-window trends, and win/loss streak analysis.
Generates matplotlib charts for embedding in reflection notes.

Deterministic Python. No LLM. Designed for /betreflect Phase 4.5 + standalone CLI.
"""

from __future__ import annotations

import sqlite3
import statistics
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from .tracker import DEFAULT_DB


# ---------- math helpers ----------

def _hit_rate(wins: int, losses: int) -> float:
    return 100.0 * wins / (wins + losses) if (wins + losses) > 0 else 0.0


def _stratify(rows: list[dict], group_fn) -> dict[str, dict[str, Any]]:
    """Group rows by `group_fn(row)` and compute per-group stats."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        key = group_fn(r)
        if key is not None:
            groups[str(key)].append(r)
    out = {}
    for k, group in groups.items():
        n = len(group)
        w = sum(1 for r in group if r["status"] == "won")
        l = sum(1 for r in group if r["status"] == "lost")
        stake = sum(r["stake"] for r in group)
        payout = sum(r.get("payout") or 0 for r in group)
        out[k] = {
            "n": n, "wins": w, "losses": l,
            "hit_rate": round(_hit_rate(w, l), 1),
            "stake": round(stake, 2),
            "payout": round(payout, 2),
            "net": round(payout - stake, 2),
        }
    return out


def _brier(rows: list[dict]) -> float:
    """Mean (fair_p - outcome)^2 across rows that have fair_p set."""
    pairs = []
    for r in rows:
        fair_p = r.get("fair_p")
        if fair_p is None: continue
        outcome = 1.0 if r["status"] == "won" else 0.0
        pairs.append((fair_p - outcome) ** 2)
    return round(sum(pairs) / len(pairs), 4) if pairs else 0.0


def _brier_market(rows: list[dict]) -> float:
    """Mean (price_implied_p_at_entry - outcome)^2 across rows with an entry
    price — what the MARKET's implied probability would have scored on the
    same bets. The skill benchmark for _brier (the model's fair_p):
    brier_delta = brier_model − brier_market; positive = model WORSE than
    the market it bets against."""
    pairs = []
    for r in rows:
        p = r.get("price_implied_p_at_entry")
        if p is None: continue
        outcome = 1.0 if r["status"] == "won" else 0.0
        pairs.append((p - outcome) ** 2)
    return round(sum(pairs) / len(pairs), 4) if pairs else 0.0


# Real-Money-Gate condition 2 measures CLV only on the categories whose
# closing line is liquid and pre-resolution-meaningful (weather, sports).
# Crypto/economics markets settle on an external value with thin in-window
# books, so their CLV is structurally noisy and excluded from the gate.
GATE_CLV_CATEGORIES = ("weather", "sports")


def _clv_pcts(rows: list[dict]) -> list[float]:
    """Extract CLV values as PERCENT from rows that have one.

    CAUTION — fraction-vs-name mismatch: the `clv_pct` column stores a
    FRACTION despite its `_pct` name (0.3293 = +32.93%; see clv.compute_clv).
    Do NOT rename the column (227+ historical rows + every consumer assume
    it); multiply by 100 exactly once, here.
    """
    return [r["clv_pct"] * 100.0 for r in rows if r.get("clv_pct") is not None]


def _gate_clv_robust(rows: list[dict]) -> dict[str, Any]:
    """Median CLV% over settled weather+sports rows with a CLV — the
    Real-Money-Gate condition 2 metric (target ≥ +2%). Median, not mean:
    the mean is contaminated by outcome-correlated drift (winners' CLV is
    mechanically inflated — see _clv_by_outcome)."""
    vals = _clv_pcts([r for r in rows if r.get("category") in GATE_CLV_CATEGORIES])
    return {
        "gate_clv_robust_median_pct": (
            round(statistics.median(vals), 2) if vals else None
        ),
        "gate_clv_robust_n": len(vals),
    }


def _clv_by_outcome(rows: list[dict]) -> dict[str, Any]:
    """Mean + median CLV% split by won vs lost — decontamination
    transparency: shows how much of any aggregate CLV is outcome-correlated
    drift rather than entry-price skill."""
    out: dict[str, Any] = {}
    for status in ("won", "lost"):
        vals = _clv_pcts([r for r in rows if r["status"] == status])
        out[status] = {
            "n": len(vals),
            "mean_pct": round(sum(vals) / len(vals), 2) if vals else None,
            "median_pct": round(statistics.median(vals), 2) if vals else None,
        }
    return out


def _fee_stats(rows: list[dict]) -> dict[str, Any]:
    """Fee-adjusted aggregates for a group of settled rows.

    Net convention (fees.py): net = payout − stake − fee_est for settled
    won/lost (lost ⇒ payout 0); push/void rows net 0 and carry fee 0."""
    stake = sum(r["stake"] for r in rows)
    payout = sum((r.get("payout") or 0) for r in rows)
    fees = sum((r.get("fee_est") or 0.0) for r in rows)
    net_after = payout - stake - fees
    return {
        "n": len(rows),
        "total_fees_est": round(fees, 2),
        "net_pl_after_fees": round(net_after, 2),
        "roi_after_fees_pct": (
            round(net_after / stake * 100, 2) if stake > 0 else 0.0
        ),
    }


def _ev_band(ev_pct: float | None) -> str:
    """Map ev_pct to a band label."""
    if ev_pct is None: return "unknown"
    if ev_pct < 0: return "<0%"
    if ev_pct < 3: return "0-3%"
    if ev_pct < 5: return "+3-5%"
    if ev_pct < 10: return "+5-10%"
    if ev_pct < 15: return "+10-15%"
    if ev_pct < 20: return "+15-20%"
    if ev_pct < 50: return "+20-50%"
    return "+50%+"


def _confidence_from_summary(summary: str | None) -> str:
    """Best-effort: extract confidence from research_summary text.

    Detects two formats:
    - Bracket-prefix format (new, from sug-2026-05-27-01): '[high] ...', '[medium] ...', '[low] ...'
    - Legacy literal-quote format (from research/runner.py persist_research): '"high"', '"medium"', '"low"'
    - Natural-language fallback: 'high confidence', 'medium confidence', 'low confidence'
    """
    if not summary: return "unknown"
    s = summary.lower()
    # Bracket-prefix format (canonical — emitted by io_json.py after sug-2026-05-27-01)
    import re
    m = re.match(r'^\[(high|medium|low)\]', s)
    if m: return m.group(1)
    # Legacy literal-quote format (from runner.py persist_research)
    if '"high"' in s: return "high"
    if '"medium"' in s: return "medium"
    if '"low"' in s: return "low"
    # Natural-language fallback
    if "high confidence" in s: return "high"
    if "medium confidence" in s: return "medium"
    if "low confidence" in s: return "low"
    return "unknown"


# ---------- stratification-dimension helpers (Analytics Dashboard) ----------

_EDT = timezone(timedelta(hours=-4))  # EdgeFinder operates in EDT (May = no DST gap)
# The 2026-05-21 anti-longshot root-cause fix — splits pre-fix from post-fix bets.
PREFIX_CUTOFF = datetime(2026, 5, 21, 1, 30, tzinfo=timezone.utc)


def _parse_ts(ts) -> datetime | None:
    """Parse a stored ISO timestamp to a tz-aware UTC datetime, or None."""
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _time_window(row: dict) -> str | None:
    """Bucket placed_at (the /betdaily run time) into an EDT day-quarter."""
    dt = _parse_ts(row.get("placed_at"))
    if dt is None:
        return None
    hr = dt.astimezone(_EDT).hour
    if hr < 6:  return "00-06 overnight"
    if hr < 12: return "06-12 morning"
    if hr < 18: return "12-18 afternoon"
    return "18-24 evening"


def _hour_of_day(row: dict) -> str | None:
    """Bucket placed_at into its EDT hour, e.g. '17:00'."""
    dt = _parse_ts(row.get("placed_at"))
    if dt is None:
        return None
    return f"{dt.astimezone(_EDT).hour:02d}:00"


def _day_of_week(row: dict) -> str | None:
    """EDT day-of-week of placed_at (Mon, Tue, ...)."""
    dt = _parse_ts(row.get("placed_at"))
    if dt is None:
        return None
    return dt.astimezone(_EDT).strftime("%a")


def _close_horizon_band(row: dict) -> str | None:
    """Hours from placed_at to close_time, bucketed. None if either is missing."""
    placed = _parse_ts(row.get("placed_at"))
    close = _parse_ts(row.get("close_time"))
    if placed is None or close is None:
        return None
    hours = (close - placed).total_seconds() / 3600
    if hours < 0:  return None
    if hours < 6:  return "<6h"
    if hours < 24: return "6-24h"
    if hours < 48: return "24-48h"
    return "48-72h+"


def _entry_price_band(row: dict) -> str | None:
    """Band our-side market-implied prob at entry. This is the anti-longshot
    lens — the 2026-05-21 fix floors `price_implied_p_at_entry` at 0.50."""
    p = row.get("price_implied_p_at_entry")
    if p is None:
        return None
    if p < 0.30: return "<0.30 longshot"
    if p < 0.50: return "0.30-0.50"
    if p < 0.70: return "0.50-0.70"
    if p < 0.90: return "0.70-0.90"
    return ">0.90 near-lock"


def _market_type(row: dict) -> str:
    """Derive a market-shape label from the event_id ticker / slug."""
    eid_raw = row.get("event_id") or ""
    eid = eid_raw.upper()
    if eid.startswith("KXHIGH"):
        return "weather-temp"
    if eid.startswith("KXBTCD") or eid.startswith("KXETHD"):
        return "crypto-bracket"
    if eid.startswith("KXINX"):
        return "index-bin"
    if eid.startswith("KXMLBKS"):
        return "mlb-strikeout"
    if eid.startswith("KX") and "GAME-" in eid:
        return "game-winner"
    low = eid_raw.lower()
    if "highest-temperature" in low:
        return "weather-temp"
    if "-total-" in low or low.endswith("pt5") or "o-u" in low:
        return "ou-total"
    if "moneyline" in low:
        return "moneyline"
    return "other"


def _prefix_postfix(row: dict) -> str:
    """Label a bet pre- or post- the 2026-05-21 anti-longshot fix."""
    dt = _parse_ts(row.get("placed_at"))
    if dt is None:
        return "unknown"
    return "post-fix" if dt >= PREFIX_CUTOFF else "pre-fix"


def _crosstab(rows: list[dict], row_fn, col_fn) -> dict[str, dict[str, dict]]:
    """2-D stratification: {row_key: {col_key: {n, wins, losses, hit_rate}}}."""
    cells: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        rk, ck = row_fn(r), col_fn(r)
        if rk is None or ck is None:
            continue
        cells[(str(rk), str(ck))].append(r)
    out: dict[str, dict] = defaultdict(dict)
    for (rk, ck), group in cells.items():
        w = sum(1 for r in group if r["status"] == "won")
        l = sum(1 for r in group if r["status"] == "lost")
        out[rk][ck] = {"n": len(group), "wins": w, "losses": l,
                       "hit_rate": round(_hit_rate(w, l), 1)}
    return {k: dict(v) for k, v in out.items()}


def _flag_patterns(report: dict, min_n: int = 8, min_dev: float = 15.0) -> list[dict]:
    """Flag buckets whose hit rate deviates >= min_dev pp from the overall hit
    rate with n >= min_n. Sorted strongest-first."""
    overall = report["overall"]["hit_rate"]
    dims = {
        "time-of-day": report.get("by_time_of_day", {}),
        "day-of-week": report.get("by_day_of_week", {}),
        "close-horizon": report.get("by_close_horizon", {}),
        "entry-price band": report.get("by_entry_price_band", {}),
        "category": report.get("by_category", {}),
        "EV band": report.get("by_ev_band", {}),
        "tier": report.get("by_tier", {}),
        "confidence": report.get("by_confidence", {}),
        "side": report.get("by_side", {}),
        "market type": report.get("by_market_type", {}),
    }
    flags = []
    for dim_name, buckets in dims.items():
        for bucket, d in buckets.items():
            n = d.get("n", 0)
            if n < min_n:
                continue
            dev = round(d["hit_rate"] - overall, 1)
            if abs(dev) >= min_dev:
                flags.append({
                    "dimension": dim_name,
                    "bucket": bucket,
                    "hit_rate": d["hit_rate"],
                    "n": n,
                    "deviation": dev,
                    "net": d.get("net", 0.0),
                })
    flags.sort(key=lambda f: -abs(f["deviation"]))
    return flags


def _calibration_buckets(rows: list[dict], n_buckets: int = 10) -> list[dict]:
    """For each probability bucket, compute predicted mean vs actual hit rate."""
    buckets = [[] for _ in range(n_buckets)]
    for r in rows:
        fair_p = r.get("fair_p")
        if fair_p is None: continue
        idx = min(int(fair_p * n_buckets), n_buckets - 1)
        outcome = 1 if r["status"] == "won" else 0
        buckets[idx].append((fair_p, outcome))
    out = []
    for i, bucket in enumerate(buckets):
        if not bucket:
            out.append({
                "bucket": f"{i*10}-{(i+1)*10}%",
                "predicted_mean": None, "actual_hit_rate": None, "n": 0,
            })
            continue
        pmean = sum(p for p, _ in bucket) / len(bucket)
        ahit = sum(o for _, o in bucket) / len(bucket)
        out.append({
            "bucket": f"{i*10}-{(i+1)*10}%",
            "predicted_mean": round(pmean, 3),
            "actual_hit_rate": round(ahit, 3),
            "n": len(bucket),
        })
    return out


def _win_loss_streak(rows: list[dict], window: int = 30) -> dict[str, Any]:
    """Last N bets as W/L sequence + longest streaks."""
    recent = sorted(rows, key=lambda r: r["settled_at"] or "")[-window:]
    seq = ["W" if r["status"] == "won" else "L" for r in recent]
    longest_w = longest_l = cur_w = cur_l = 0
    for ch in seq:
        if ch == "W":
            cur_w += 1; longest_w = max(longest_w, cur_w); cur_l = 0
        else:
            cur_l += 1; longest_l = max(longest_l, cur_l); cur_w = 0
    return {
        "sequence": seq,
        "labels": [r.get("settled_at", "")[:10] for r in recent],
        "ids": [r["id"] for r in recent],
        "longest_win_streak": longest_w,
        "longest_loss_streak": longest_l,
    }


def _brier_over_time(rows: list[dict], window: int = 30) -> list[dict]:
    """Rolling-N-bet Brier score over chronological order."""
    sorted_rows = sorted(rows, key=lambda r: r["settled_at"] or "")
    out = []
    for i in range(len(sorted_rows)):
        window_rows = sorted_rows[max(0, i - window + 1): i + 1]
        b = _brier(window_rows)
        out.append({
            "bet_id": sorted_rows[i]["id"],
            "settled_at": sorted_rows[i]["settled_at"],
            "rolling_brier": b,
            "window_n": len(window_rows),
        })
    return out


# ---------- main entry ----------

def compute_analytics(
    db_path: Path = DEFAULT_DB,
    mode: str = "paper",
    include_hypothesis: bool = False,
    rolling_window: int = 30,
) -> dict[str, Any]:
    """Return a structured analytics report for the bets table."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        sql = (
            "SELECT * FROM bets WHERE mode = ? AND status IN ('won','lost') "
            "AND duplicate = 0"
            # Exclude deliberately-dropped bets that were settled for
            # informational purposes only. A pre_settle_drop row must never
            # enter analytics, regardless of its `archived` flag (E-028:
            # #161 is archived=1 yet still leaks in without this clause).
            " AND COALESCE(archive_reason, '') != 'pre_settle_drop'"
        )
        if not include_hypothesis:
            sql += " AND hypothesis_id IS NULL"
        sql += " ORDER BY settled_at"
        rows = [dict(r) for r in conn.execute(sql, (mode,)).fetchall()]
        # Both pools (main + hypothesis) under the SAME settled predicate —
        # used only for the fees main-book vs hypothesis-book split below,
        # because `rows` already excludes one pool by default.
        pool_sql = (
            "SELECT * FROM bets WHERE mode = ? AND status IN ('won','lost') "
            "AND duplicate = 0"
            " AND COALESCE(archive_reason, '') != 'pre_settle_drop'"
            " ORDER BY settled_at"
        )
        all_pool_rows = [dict(r) for r in conn.execute(pool_sql, (mode,)).fetchall()]
    finally:
        conn.close()

    # Overall
    n = len(rows)
    w = sum(1 for r in rows if r["status"] == "won")
    l = sum(1 for r in rows if r["status"] == "lost")
    stake = sum(r["stake"] for r in rows)
    payout = sum((r.get("payout") or 0) for r in rows)
    net = payout - stake
    roi = (net / stake * 100) if stake > 0 else 0
    brier_model = _brier(rows)
    brier_market = _brier_market(rows)
    overall = {
        "settled_count": n,
        "wins": w, "losses": l,
        "hit_rate": round(_hit_rate(w, l), 1),
        # Flip-test baseline: hit rate of betting the OPPOSITE side every time.
        # Read by system-auditor structural Check 2c (alarm if our hit_rate <= flip).
        # Pure derived field — read-only diagnostic, never affects pick selection.
        "flip_test_hit_rate": round(100.0 - _hit_rate(w, l), 1),
        "total_stake": round(stake, 2),
        "total_payout": round(payout, 2),
        "net_pl": round(net, 2),
        "roi_pct": round(roi, 2),
        "brier_score": brier_model,  # legacy key (model fair_p) — kept for compat
        "brier_model": brier_model,
        "brier_market": brier_market,
        # positive = model worse-calibrated than the market it bets against
        "brier_delta": round(brier_model - brier_market, 4),
    }
    # Real-Money-Gate condition 2 (robust median CLV%, weather+sports).
    overall.update(_gate_clv_robust(rows))
    # DEMOTED aggregate — kept in JSON for compat only, never headlined in
    # rendered markdown: the mean CLV is contaminated by outcome-correlated
    # drift (clv_by_outcome shows the winner/loser split). clv_pct is a
    # FRACTION despite the name — _clv_pcts does the single ×100.
    clv_vals = _clv_pcts(rows)
    overall["avg_clv_pct"] = (
        round(sum(clv_vals) / len(clv_vals), 2) if clv_vals else None
    )
    overall["clv_n"] = len(clv_vals)
    clv_by_outcome = _clv_by_outcome(rows)

    # Fees: overall + per-category + main-book vs hypothesis-book pools.
    _cat_groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        _cat_groups[r["category"]].append(r)
    fees_by_category = {cat: _fee_stats(group) for cat, group in _cat_groups.items()}
    fees_section = {
        "overall": _fee_stats(rows),
        "by_category": fees_by_category,
        "main_pool": _fee_stats(
            [r for r in all_pool_rows if not r.get("hypothesis_id")]
        ),
        "hypothesis_pool": _fee_stats(
            [r for r in all_pool_rows if r.get("hypothesis_id")]
        ),
    }
    # Convenience scalars on overall (manager-facing names).
    overall["total_fees_est"] = fees_section["overall"]["total_fees_est"]
    overall["net_pl_after_fees"] = fees_section["overall"]["net_pl_after_fees"]
    overall["roi_after_fees_pct"] = fees_section["overall"]["roi_after_fees_pct"]

    # By tier — annotate vs target
    by_tier = _stratify(rows, lambda r: r.get("tier") or "conviction")
    target_a, target_b = 55.0, 45.0
    if "conviction" in by_tier:
        by_tier["conviction"]["target_hit_rate"] = target_a
        by_tier["conviction"]["delta_vs_target"] = round(
            by_tier["conviction"]["hit_rate"] - target_a, 1
        )
    if "exploration" in by_tier:
        by_tier["exploration"]["target_hit_rate"] = target_b
        by_tier["exploration"]["delta_vs_target"] = round(
            by_tier["exploration"]["hit_rate"] - target_b, 1
        )

    # By venue — nested per-category
    by_venue = {}
    for venue_name in {(r.get("book") or "kalshi") for r in rows}:
        v_rows = [r for r in rows if (r.get("book") or "kalshi") == venue_name]
        venue_stats = _stratify([{"_k": "all", **r} for r in v_rows], lambda r: "all").get("all", {})
        venue_stats["by_category"] = _stratify(v_rows, lambda r: r["category"])
        by_venue[venue_name] = venue_stats

    by_ev_band = _stratify(rows, lambda r: _ev_band(r.get("ev_pct")))
    by_confidence = _stratify(rows, lambda r: _confidence_from_summary(r.get("research_summary")))
    by_category = _stratify(rows, lambda r: r["category"])

    # New stratification dimensions (Analytics Dashboard)
    by_time_of_day = _stratify(rows, _time_window)
    by_hour = _stratify(rows, _hour_of_day)
    by_day_of_week = _stratify(rows, _day_of_week)
    by_close_horizon = _stratify(rows, _close_horizon_band)
    by_entry_price_band = _stratify(rows, _entry_price_band)
    by_side = _stratify(rows, lambda r: (r.get("side") or "?").upper())
    by_market_type = _stratify(rows, _market_type)
    by_prefix_postfix = _stratify(rows, _prefix_postfix)
    crosstab_cat_time = _crosstab(rows, lambda r: r["category"], _time_window)
    crosstab_cat_entry = _crosstab(rows, lambda r: r["category"], _entry_price_band)
    crosstab_ev_entry = _crosstab(rows, lambda r: _ev_band(r.get("ev_pct")), _entry_price_band)

    # Recent window
    recent = sorted(rows, key=lambda r: r["settled_at"] or "")[-rolling_window:]
    r_w = sum(1 for r in recent if r["status"] == "won")
    r_l = sum(1 for r in recent if r["status"] == "lost")
    r_stake = sum(r["stake"] for r in recent)
    r_payout = sum((r.get("payout") or 0) for r in recent)
    recent_window = {
        "settled_count": len(recent),
        "wins": r_w, "losses": r_l,
        "hit_rate": round(_hit_rate(r_w, r_l), 1),
        "net_pl": round(r_payout - r_stake, 2),
        "brier_score": _brier(recent),
    }

    report = {
        "computed_at": datetime.now().isoformat(),
        "mode": mode,
        "include_hypothesis": include_hypothesis,
        "rolling_window": rolling_window,
        "overall": overall,
        "clv_by_outcome": clv_by_outcome,
        "fees": fees_section,
        "by_tier": by_tier,
        "by_venue": by_venue,
        "by_ev_band": by_ev_band,
        "by_confidence": by_confidence,
        "by_category": by_category,
        "by_time_of_day": by_time_of_day,
        "by_hour": by_hour,
        "by_day_of_week": by_day_of_week,
        "by_close_horizon": by_close_horizon,
        "by_entry_price_band": by_entry_price_band,
        "by_side": by_side,
        "by_market_type": by_market_type,
        "by_prefix_postfix": by_prefix_postfix,
        "crosstab_cat_time": crosstab_cat_time,
        "crosstab_cat_entry": crosstab_cat_entry,
        "crosstab_ev_entry": crosstab_ev_entry,
        "recent_window": recent_window,
        "calibration_buckets": _calibration_buckets(rows),
        "win_loss_streak": _win_loss_streak(rows, window=rolling_window),
        "brier_over_time": _brier_over_time(rows, window=rolling_window),
    }
    report["flagged_patterns"] = _flag_patterns(report)
    return report


# ---------- chart generation ----------

def generate_charts(report: dict[str, Any], out_dir: Path) -> list[Path]:
    """Generate up to 8 PNG charts from analytics report. Returns list of paths.

    Charts:
      1. calibration_curve.png
      2. hit_rate_by_ev_band.png
      3. cumulative_pl.png   (skipped — needs per-bet history; placeholder for now)
      4. venue_comparison.png
      5. brier_over_time.png
      6. win_loss_streak.png
      7. hit_rate_by_time_of_day.png
      8. hit_rate_by_entry_price_band.png
    """
    import matplotlib
    matplotlib.use("Agg")  # headless
    import matplotlib.pyplot as plt
    import numpy as np

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    plt.style.use("default")

    # ---- 1. Calibration curve ----
    cal = report["calibration_buckets"]
    pmeans = [b["predicted_mean"] for b in cal if b["predicted_mean"] is not None]
    actuals = [b["actual_hit_rate"] for b in cal if b["actual_hit_rate"] is not None]
    sizes = [b["n"] * 40 for b in cal if b["predicted_mean"] is not None]
    fig, ax = plt.subplots(figsize=(8, 6), dpi=120)
    ax.plot([0, 1], [0, 1], "--", color="gray", alpha=0.5, label="Perfect calibration")
    if pmeans:
        ax.scatter(pmeans, actuals, s=sizes, alpha=0.7, c="steelblue", edgecolors="navy")
        for p, a, n in zip(pmeans, actuals, [b["n"] for b in cal if b["predicted_mean"] is not None]):
            ax.annotate(f"n={n}", (p, a), textcoords="offset points", xytext=(7, 4), fontsize=8)
    ax.set_xlabel("Predicted probability (specialist's fair_p)")
    ax.set_ylabel("Actual hit rate")
    ax.set_title("Calibration curve — are our true_p estimates well-calibrated?")
    ax.set_xlim(-0.05, 1.05); ax.set_ylim(-0.05, 1.05)
    ax.grid(alpha=0.3); ax.legend(loc="upper left")
    p = out_dir / "calibration_curve.png"
    fig.savefig(p, bbox_inches="tight"); plt.close(fig); paths.append(p)

    # ---- 2. Hit rate by EV band ----
    order = ["<0%", "0-3%", "+3-5%", "+5-10%", "+10-15%", "+15-20%", "+20-50%", "+50%+"]
    ev_data = report["by_ev_band"]
    bands = [b for b in order if b in ev_data]
    hits = [ev_data[b]["hit_rate"] for b in bands]
    ns = [ev_data[b]["n"] for b in bands]
    fig, ax = plt.subplots(figsize=(10, 5.5), dpi=120)
    bars = ax.bar(bands, hits, color=["#e74c3c" if h < 50 else "#27ae60" for h in hits], edgecolor="black")
    for bar, n, h in zip(bars, ns, hits):
        ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 1, f"{h:.0f}%\n(n={n})",
                ha="center", fontsize=9)
    ax.axhline(50, color="gray", linestyle="--", alpha=0.5, label="50% baseline")
    ax.set_ylabel("Hit rate (%)"); ax.set_xlabel("EV band at scan time")
    ax.set_title("Hit rate by EV band — tests HYP-002 sweet spot")
    ax.set_ylim(0, max(hits + [60]) + 15); ax.legend(); ax.grid(axis="y", alpha=0.3)
    p = out_dir / "hit_rate_by_ev_band.png"
    fig.savefig(p, bbox_inches="tight"); plt.close(fig); paths.append(p)

    # ---- 3. Cumulative P/L over time (per category) ----
    # Reconstruct from raw rows (already in report's by_category metadata via DB)
    # For simplicity, use win_loss_streak data + ev_band proxy. Better: query DB.
    # Skipping per-category here — show overall cumulative for now.
    brier_series = report.get("brier_over_time", [])
    if brier_series:
        # Use the same ordering as brier_over_time for cumulative P/L proxy
        # We need stake/payout — fetch separately
        # For chart simplicity: just show cumulative bet number vs cumulative outcome
        # Real cumulative P/L requires per-row stake/payout — defer to a v2 chart
        # Here we just plot rolling brier instead and call it Brier-over-time
        pass

    # ---- 4. Venue comparison (Kalshi vs Polymarket per category) ----
    by_venue = report["by_venue"]
    categories = set()
    for v in by_venue.values():
        for c in v.get("by_category", {}).keys():
            categories.add(c)
    categories = sorted(categories)
    if categories:
        fig, ax = plt.subplots(figsize=(10, 5.5), dpi=120)
        x = np.arange(len(categories))
        width = 0.35
        kalshi_data = by_venue.get("kalshi", {}).get("by_category", {})
        poly_data = by_venue.get("polymarket", {}).get("by_category", {})
        k_hits = [kalshi_data.get(c, {}).get("hit_rate", 0) for c in categories]
        p_hits = [poly_data.get(c, {}).get("hit_rate", 0) for c in categories]
        k_ns = [kalshi_data.get(c, {}).get("n", 0) for c in categories]
        p_ns = [poly_data.get(c, {}).get("n", 0) for c in categories]
        b1 = ax.bar(x - width/2, k_hits, width, label="Kalshi", color="#3498db", edgecolor="black")
        b2 = ax.bar(x + width/2, p_hits, width, label="Polymarket", color="#9b59b6", edgecolor="black")
        for bar, n in zip(b1, k_ns):
            if n > 0:
                ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 1, f"n={n}", ha="center", fontsize=8)
        for bar, n in zip(b2, p_ns):
            if n > 0:
                ax.text(bar.get_x() + bar.get_width()/2, bar.get_height() + 1, f"n={n}", ha="center", fontsize=8)
        ax.axhline(50, color="gray", linestyle="--", alpha=0.5)
        ax.set_xticks(x); ax.set_xticklabels(categories)
        ax.set_ylabel("Hit rate (%)"); ax.set_title("Venue comparison — Kalshi vs Polymarket hit rate by category")
        ax.legend(); ax.grid(axis="y", alpha=0.3); ax.set_ylim(0, 100)
        p = out_dir / "venue_comparison.png"
        fig.savefig(p, bbox_inches="tight"); plt.close(fig); paths.append(p)

    # ---- 5. Brier over time ----
    brier_series = report.get("brier_over_time", [])
    if brier_series:
        fig, ax = plt.subplots(figsize=(10, 5), dpi=120)
        xs = list(range(1, len(brier_series) + 1))
        ys = [b["rolling_brier"] for b in brier_series]
        ax.plot(xs, ys, color="darkorange", linewidth=2)
        ax.fill_between(xs, 0, ys, alpha=0.2, color="darkorange")
        ax.set_xlabel(f"Bet # (chronological)")
        ax.set_ylabel(f"Rolling-{report['rolling_window']}-bet Brier score (lower = better)")
        ax.set_title("Calibration drift over time")
        ax.grid(alpha=0.3); ax.set_ylim(0, max(ys + [0.5]) + 0.05)
        p = out_dir / "brier_over_time.png"
        fig.savefig(p, bbox_inches="tight"); plt.close(fig); paths.append(p)

    # ---- 6. Win/loss streak ----
    streak = report["win_loss_streak"]
    seq = streak["sequence"]
    if seq:
        fig, ax = plt.subplots(figsize=(max(10, len(seq) * 0.3), 1.8), dpi=120)
        for i, ch in enumerate(seq):
            color = "#27ae60" if ch == "W" else "#e74c3c"
            ax.add_patch(plt.Rectangle((i, 0), 0.9, 1, facecolor=color, edgecolor="black", linewidth=0.5))
            ax.text(i + 0.45, 0.5, ch, ha="center", va="center", color="white", fontsize=10, fontweight="bold")
        ax.set_xlim(0, len(seq)); ax.set_ylim(0, 1)
        ax.set_yticks([])
        ax.set_xticks([0, len(seq) - 1])
        ax.set_xticklabels([
            f"#{streak['ids'][0]}\n{(streak['labels'][0] or '')[:10]}",
            f"#{streak['ids'][-1]}\n{(streak['labels'][-1] or '')[:10]}",
        ], fontsize=8)
        ax.set_title(f"Last {len(seq)} bets — longest W streak: {streak['longest_win_streak']}, longest L streak: {streak['longest_loss_streak']}")
        p = out_dir / "win_loss_streak.png"
        fig.savefig(p, bbox_inches="tight"); plt.close(fig); paths.append(p)

    # ---- 7. Hit rate by time-of-day ----
    tod_order = ["00-06 overnight", "06-12 morning", "12-18 afternoon", "18-24 evening"]
    tod = report.get("by_time_of_day", {})
    tod_keys = [k for k in tod_order if k in tod]
    if tod_keys:
        hits = [tod[k]["hit_rate"] for k in tod_keys]
        ns = [tod[k]["n"] for k in tod_keys]
        fig, ax = plt.subplots(figsize=(9, 5), dpi=120)
        bars = ax.bar(tod_keys, hits,
                      color=["#e74c3c" if h < 50 else "#27ae60" for h in hits],
                      edgecolor="black")
        for bar, n, h in zip(bars, ns, hits):
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 1,
                    f"{h:.0f}%\n(n={n})", ha="center", fontsize=9)
        ax.axhline(50, color="gray", linestyle="--", alpha=0.5)
        ax.set_ylabel("Hit rate (%)"); ax.set_xlabel("Time of day (EDT) placed")
        ax.set_title("Hit rate by time-of-day — when is /betdaily best?")
        ax.set_ylim(0, max(hits + [60]) + 15); ax.grid(axis="y", alpha=0.3)
        p = out_dir / "hit_rate_by_time_of_day.png"
        fig.savefig(p, bbox_inches="tight"); plt.close(fig); paths.append(p)

    # ---- 8. Hit rate by entry-price band ----
    epb_order = ["<0.30 longshot", "0.30-0.50", "0.50-0.70", "0.70-0.90", ">0.90 near-lock"]
    epb = report.get("by_entry_price_band", {})
    epb_keys = [k for k in epb_order if k in epb]
    if epb_keys:
        hits = [epb[k]["hit_rate"] for k in epb_keys]
        ns = [epb[k]["n"] for k in epb_keys]
        fig, ax = plt.subplots(figsize=(9, 5), dpi=120)
        bars = ax.bar(epb_keys, hits,
                      color=["#e74c3c" if h < 50 else "#27ae60" for h in hits],
                      edgecolor="black")
        for bar, n, h in zip(bars, ns, hits):
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 1,
                    f"{h:.0f}%\n(n={n})", ha="center", fontsize=9)
        ax.axhline(50, color="gray", linestyle="--", alpha=0.5)
        ax.set_ylabel("Hit rate (%)")
        ax.set_xlabel("Our-side market-implied prob at entry")
        ax.set_title("Hit rate by entry-price band — the anti-longshot lens")
        ax.set_ylim(0, max(hits + [60]) + 15); ax.grid(axis="y", alpha=0.3)
        p = out_dir / "hit_rate_by_entry_price_band.png"
        fig.savefig(p, bbox_inches="tight"); plt.close(fig); paths.append(p)

    return paths


# ---------- markdown report ----------

def _fmt_signed_pct(v: float | None, dash: str = "—") -> str:
    """'+2.35%' or an em-dash when the metric is undefined (no data)."""
    return f"{v:+.2f}%" if v is not None else dash


def _headline_lines(report: dict[str, Any]) -> list[str]:
    """The leading-indicator headline block shared by render_markdown and
    render_dashboard. Order is binding (2026-06-09 audit): gate CLV, CLV by
    outcome, Brier model vs market, net after fees FIRST; hit rate AFTER,
    explicitly labeled context-only. Never headline the contaminated mean
    CLV aggregate (avg_clv_pct stays JSON-only)."""
    o = report["overall"]
    cbo = report.get("clv_by_outcome", {})
    won, lost = cbo.get("won", {}), cbo.get("lost", {})
    brier_model = o.get("brier_model", o.get("brier_score"))
    brier_market = o.get("brier_market")
    delta = o.get("brier_delta")
    delta_str = f"{delta:+.4f}" if delta is not None else "—"
    fees_o = report.get("fees", {}).get("overall", {})
    net_after = fees_o.get("net_pl_after_fees")
    return [
        f"- **Gate CLV (robust w+s median)**: "
        f"{_fmt_signed_pct(o.get('gate_clv_robust_median_pct'))} "
        f"(target ≥ +2%, N={o.get('gate_clv_robust_n', 0)}) — Real Money Gate condition 2",
        f"- **CLV by outcome (median)**: winners "
        f"{_fmt_signed_pct(won.get('median_pct'))} (n={won.get('n', 0)}) / losers "
        f"{_fmt_signed_pct(lost.get('median_pct'))} (n={lost.get('n', 0)})",
        f"- **Brier model vs market**: {brier_model if brier_model is not None else '—'} vs "
        f"{brier_market if brier_market is not None else '—'} · Δ {delta_str} "
        f"(positive = model worse than market)",
        f"- **Net P/L after fees**: "
        + (f"${net_after:+.2f}" if net_after is not None else "—")
        + f" (est fees ${fees_o.get('total_fees_est', 0.0):.2f}) · "
        f"ROI after fees {_fmt_signed_pct(fees_o.get('roi_after_fees_pct'))}",
        f"- {o['settled_count']} settled · {o['wins']}W-{o['losses']}L · "
        f"hit {o['hit_rate']}% (context only — lagging indicator) · "
        f"gross net ${o['net_pl']:+.2f}",
    ]


def render_markdown(report: dict[str, Any]) -> str:
    """Render a human-readable markdown summary of the analytics report."""
    o = report["overall"]
    r = report["recent_window"]
    lines = [
        f"# EdgeFinder Analytics — {report['computed_at'][:19]}",
        f"\nMode: `{report['mode']}` · include_hypothesis: {report['include_hypothesis']} · rolling window: {report['rolling_window']}",
        "\n## Overall",
        "",
        *_headline_lines(report),
        "",
        "| Metric | All-time | Last 30 |",
        "|---|---|---|",
        f"| Settled | {o['settled_count']} | {r['settled_count']} |",
        f"| Wins / Losses | {o['wins']} / {o['losses']} | {r['wins']} / {r['losses']} |",
        f"| Net P/L (gross) | ${o['net_pl']:+.2f} | ${r['net_pl']:+.2f} |",
        f"| ROI (gross) | {o['roi_pct']:+.2f}% | — |",
        f"| Brier score (model) | {o['brier_score']} | {r['brier_score']} |",
        f"| Hit rate (context only — lagging indicator) | {o['hit_rate']}% | {r['hit_rate']}% |",
        "\n## By tier",
        "",
        "| Tier | N | W-L | Hit% | Target | Δ | Net |",
        "|---|---|---|---|---|---|---|",
    ]
    for tier, d in report["by_tier"].items():
        target = d.get("target_hit_rate", "—")
        delta = d.get("delta_vs_target")
        delta_str = f"{delta:+.1f}" if delta is not None else "—"
        lines.append(
            f"| {tier} | {d['n']} | {d['wins']}-{d['losses']} | {d['hit_rate']}% | {target}% | {delta_str} | ${d['net']:+.2f} |"
        )
    lines += ["\n## By EV band", "", "| Band | N | W-L | Hit% | Net |", "|---|---|---|---|---|"]
    for band in ["<0%", "0-3%", "+3-5%", "+5-10%", "+10-15%", "+15-20%", "+20-50%", "+50%+"]:
        if band in report["by_ev_band"]:
            d = report["by_ev_band"][band]
            lines.append(f"| {band} | {d['n']} | {d['wins']}-{d['losses']} | {d['hit_rate']}% | ${d['net']:+.2f} |")
    lines += ["\n## By venue", ""]
    for venue, d in report["by_venue"].items():
        lines.append(f"### {venue.title()} — {d.get('n', 0)} bets, hit rate {d.get('hit_rate', 0)}%")
        lines.append("")
        lines.append("| Category | N | W-L | Hit% | Net |")
        lines.append("|---|---|---|---|---|")
        for cat, c in d.get("by_category", {}).items():
            lines.append(f"| {cat} | {c['n']} | {c['wins']}-{c['losses']} | {c['hit_rate']}% | ${c['net']:+.2f} |")
        lines.append("")
    lines += [
        f"\n## Streak (last {report['rolling_window']} bets)",
        f"\nLongest win streak: **{report['win_loss_streak']['longest_win_streak']}**",
        f"\nLongest loss streak: **{report['win_loss_streak']['longest_loss_streak']}**",
        f"\nRecent sequence: `{''.join(report['win_loss_streak']['sequence'])}`",
        "",
    ]
    return "\n".join(lines)


# ---------- dashboard renderer ----------

def _render_table(title: str, data: dict, order: list[str] | None = None,
                  low_n: int = 8) -> list[str]:
    """Render one `_stratify` dict as a markdown table (section lines)."""
    lines = [f"### {title}", "", "| Bucket | N | W-L | Hit% | Net |",
             "|---|---|---|---|---|"]
    if not data:
        lines += ["| _(no data)_ |  |  |  |  |", ""]
        return lines
    keys = [k for k in order if k in data] if order else \
        sorted(data, key=lambda k: -data[k]["n"])
    for k in keys:
        d = data[k]
        flag = " ⚠️low-N" if d["n"] < low_n else ""
        lines.append(
            f"| {k}{flag} | {d['n']} | {d['wins']}-{d['losses']} | "
            f"{d['hit_rate']}% | ${d['net']:+.2f} |"
        )
    lines.append("")
    return lines


def _render_crosstab(title: str, ct: dict, col_order: list[str]) -> list[str]:
    """Render a `_crosstab` dict as a markdown table — hit% (N) per cell."""
    lines = [f"### {title}", "", "Hit% (N) per cell.", ""]
    if not ct:
        lines += ["_(no data)_", ""]
        return lines
    lines.append("| Category | " + " | ".join(col_order) + " |")
    lines.append("|" + "---|" * (len(col_order) + 1))
    for rk in sorted(ct):
        cells = []
        for ck in col_order:
            c = ct[rk].get(ck)
            cells.append(f"{c['hit_rate']:.0f}% ({c['n']})" if c else "—")
        lines.append(f"| {rk} | " + " | ".join(cells) + " |")
    lines.append("")
    return lines


def render_dashboard(report: dict[str, Any], chart_embed_dir: str | None = None) -> str:
    """Render the standing Analytics Dashboard vault note from a report.

    chart_embed_dir: vault-relative dir holding the PNG charts (for ![[...]]
    embeds). If None, the charts section is omitted.
    """
    o = report["overall"]
    flags = report.get("flagged_patterns", [])
    pp = report.get("by_prefix_postfix", {})
    lines = [
        "---",
        f"date: {report['computed_at'][:10]}",
        "description: Auto-generated EdgeFinder analytics dashboard — every settled-bet "
        "data dimension cross-tabbed, with notable patterns flagged. Regenerated by "
        "/betreflect and /betdaily.",
        "tags: [edgefinder, analytics, dashboard]",
        f"updated: {report['computed_at']}",
        "---",
        "",
        "# EdgeFinder Analytics Dashboard",
        "",
        f"> Auto-generated — do not edit by hand. Last regenerated "
        f"**{report['computed_at'][:19]}** · mode `{report['mode']}` · "
        f"{o['settled_count']} settled bets.",
        "",
        "## Overall",
        "",
        # Leading indicators first (gate CLV, Brier vs market, net after
        # fees); hit rate demoted to context-only — see _headline_lines.
        *_headline_lines(report),
    ]
    pre, post = pp.get("pre-fix", {}), pp.get("post-fix", {})
    if pre or post:
        lines.append(
            f"- **Pre-fix** {pre.get('n', 0)} bets ({pre.get('hit_rate', 0)}% hit) · "
            f"**Post-fix** {post.get('n', 0)} bets ({post.get('hit_rate', 0)}% hit) "
            f"— split on the 2026-05-21 anti-longshot fix"
        )

    lines += ["", "## 🔎 Flagged patterns", ""]
    if flags:
        lines += ["Buckets ≥15pp off the overall hit rate, N≥8. Strongest first.", ""]
        for f in flags:
            arrow = "🟢" if f["deviation"] > 0 else "🔴"
            lines.append(
                f"- {arrow} **{f['dimension']} = {f['bucket']}** — {f['hit_rate']}% hit "
                f"({f['deviation']:+.1f}pp vs overall), N={f['n']}, "
                f"net ${f['net']:+.2f}"
            )
    else:
        lines.append("_No bucket clears the ≥15pp deviation / N≥8 bar yet._")

    lines += ["", "## Breakdowns", ""]
    lines += _render_table("By time-of-day (EDT)", report.get("by_time_of_day", {}),
                           order=["00-06 overnight", "06-12 morning",
                                  "12-18 afternoon", "18-24 evening"])
    lines += _render_table("By hour (EDT)", report.get("by_hour", {}),
                           order=[f"{h:02d}:00" for h in range(24)])
    lines += _render_table("By day-of-week", report.get("by_day_of_week", {}),
                           order=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
    lines += _render_table(
        "By close-horizon (placed→close; game-winner markets approximate — "
        "their close_time is series-end)",
        report.get("by_close_horizon", {}),
        order=["<6h", "6-24h", "24-48h", "48-72h+"])
    lines += _render_table("By entry-price band (our-side implied prob)",
                           report.get("by_entry_price_band", {}),
                           order=["<0.30 longshot", "0.30-0.50", "0.50-0.70",
                                  "0.70-0.90", ">0.90 near-lock"])
    lines += _render_table("By category", report.get("by_category", {}))
    lines += _render_table("By EV band", report.get("by_ev_band", {}),
                           order=["<0%", "0-3%", "+3-5%", "+5-10%", "+10-15%",
                                  "+15-20%", "+20-50%", "+50%+"])
    lines += _render_table("By tier", report.get("by_tier", {}))
    lines += _render_table("By confidence", report.get("by_confidence", {}))
    lines += _render_table("By side", report.get("by_side", {}))
    lines += _render_table("By market type", report.get("by_market_type", {}))
    lines += _render_table("Pre-fix vs post-fix", pp, order=["pre-fix", "post-fix"])

    lines += ["## Interaction cross-tabs", ""]
    lines += _render_crosstab("Category × time-of-day",
                              report.get("crosstab_cat_time", {}),
                              col_order=["00-06 overnight", "06-12 morning",
                                         "12-18 afternoon", "18-24 evening"])
    lines += _render_crosstab("Category × entry-price band",
                              report.get("crosstab_cat_entry", {}),
                              col_order=["<0.30 longshot", "0.30-0.50",
                                         "0.50-0.70", "0.70-0.90",
                                         ">0.90 near-lock"])

    if chart_embed_dir:
        lines += ["## Charts", ""]
        for name in ["hit_rate_by_time_of_day", "hit_rate_by_entry_price_band",
                     "calibration_curve", "hit_rate_by_ev_band",
                     "venue_comparison", "brier_over_time", "win_loss_streak"]:
            lines += [f"![[{chart_embed_dir}/{name}.png]]", ""]

    lines += ["## Related", "",
              "- [[Bet Ledger]] — source data (the `bets` table)",
              "- [[Self-Audit Log]] · [[Strategy Config]] — consumers of these patterns",
              "- [[Analytics Dashboard - Design Spec]] — the spec",
              "- [[../EdgeFinder|EdgeFinder hub]]", ""]
    return "\n".join(lines)
