"""Deterministic system-state gates — the single source of truth for two numbers
the LLM kept hand-computing wrong:

  * the **measurement-freeze counter** — read 14→17→18→16→17 across consecutive
    cycles (impossible for an append-only "settled since a fixed date" metric) and
    conflated a main-only count with the all-pools clear-threshold; and
  * **per-hypothesis loop state** — 62 hypotheses in the register, only 15 ever got
    a bet, 47 sit at n=0 forever, none ever reached its confirm N.

Everything here is computed from the DB (and, for the active set, parsed from the
prose register by THIS CODE — never inline-read into LLM context; a subprocess can
read a 500KB file freely). The CLI commands `freeze-status` and `hypo-status` are
the only blessed way to read these numbers — no agent hand-types X/150 or an n/N
again (Issue 2026-06-19, EdgeFinder simplification decision record).
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(os.environ.get("EDGEFINDER_DB", "data/edgefinder.db"))

# --- measurement freeze (Strategy Config: "+150 NEW settled main+hypothesis bets
# post-2026-06-09 clears the freeze") -------------------------------------------
FREEZE_SINCE = "2026-06-09"
FREEZE_THRESHOLD = 150

# --- hypothesis register -------------------------------------------------------
_VAULT = Path(os.environ.get("EDGEFINDER_VAULT", str(Path.home() / "Documents/Obsidian Vault")))
DEFAULT_REGISTER = _VAULT / "work/active/EdgeFinder/05 Tracking/Hypotheses.md"

# A `### HYP-NNN — …` header carrying ANY of these markers is terminal/parked, i.e.
# NOT an active hypothesis the loop should still be feeding bets to.
_TERMINAL = re.compile(
    r"REJECTED|RESOLVED|CLOSED|SUPERSEDED|MERGED|DORMANT|PARKED|PAUSED|INCONCLUSIVE|ARCHIVED",
    re.I,
)
_HYP_HEADER = re.compile(r"^###\s+(HYP-\d{3})\b(.*)$")

# --- Track classification (bet-counted vs curve-analysis) ----------------------
# Canonical precedence (every component uses THIS exact order):
#   1. explicit `Track: bet-counted` / `Track: curve-analysis` line in the body -> use it
#   2. else body matches /analysis only|no live-betting change/i -> curve-analysis
#   3. else -> bet-counted
# bet-counted hyps are scored by settled bets.hypothesis_id (the existing ledger gate).
# curve-analysis hyps are analysis-only — scored by the curve engine, NEVER counted as
# UNTESTED/starved against the bet ledger, reported in a separate pool.
# Matches any of: `Track: bet-counted`, `- **Track:** curve-analysis`,
# `* **Track**: bet-counted` — the `**` may wrap the label and may sit before OR
# after the colon (Obsidian bold variants), so allow `*` runs around the colon.
_TRACK_EXPLICIT = re.compile(
    r"(?im)^\s*[-*]?\s*\**\s*Track\s*\**\s*:\s*\**\s*(bet-counted|curve-analysis)\b"
)
_CURVE_HEURISTIC = re.compile(
    r"analysis only|analysis-only|no live-?betting change|no live betting", re.I
)
# `**Created:** YYYY-MM-DD` — the reaper's age source.
_CREATED = re.compile(r"\*\*Created:\*\*\s*(\d{4}-\d{2}-\d{2})")
# `**Test design:**` bullet — first ~200 chars feed the brief's test_design_excerpt.
_TEST_DESIGN = re.compile(r"\*\*Test design:\*\*\s*(.+)", re.I)

CONFIRM_BAR_N = 20  # n>=20 (+ binomial p<0.01) is the confirm bar (Strategy Config)
STALE_DAYS = 14     # an active hypothesis idle this long with n<N is STALLED

# --- bounded closed loop (Strategy Config, binding 2026-06-19) ------------------
# These apply to the BET-COUNTED pool ONLY. curve-analysis hyps are a separate pool.
HYPOTHESIS_ACTIVE_TARGET = 12          # cap on bet-counted active hyps (drain-before-mint)
HYPOTHESIS_STARVATION_CLOSE_DAYS = 21  # bet-counted UNTESTED past this age -> auto-close
STALE_DAYS_REAP = HYPOTHESIS_STARVATION_CLOSE_DAYS  # reaper threshold alias


def _connect(db) -> sqlite3.Connection:
    return sqlite3.connect(str(db))


def freeze_status(db=DEFAULT_DB, *, since: str = FREEZE_SINCE, threshold: int = FREEZE_THRESHOLD) -> dict:
    """The measurement-freeze counter, computed once, from the DB.

    Counts NEW settled (won/lost/push) paper bets — both main AND hypothesis pools,
    excluding `pre_settle_drop` rows (no exposure) — with settled_at >= `since`.
    Returns main-only and hypothesis-only breakdowns too so the all-pools-vs-main
    conflation can never recur.
    """
    con = _connect(db)
    try:
        row = con.execute(
            "SELECT "
            "  SUM(CASE WHEN settled_at >= ? THEN 1 ELSE 0 END), "
            "  SUM(CASE WHEN settled_at >= ? AND hypothesis_id IS NULL THEN 1 ELSE 0 END), "
            "  SUM(CASE WHEN settled_at >= ? AND hypothesis_id IS NOT NULL THEN 1 ELSE 0 END) "
            "FROM bets "
            "WHERE mode='paper' AND status IN ('won','lost','push') "
            "  AND COALESCE(archive_reason,'') != 'pre_settle_drop'",
            (since, since, since),
        ).fetchone()
    finally:
        con.close()
    total = row[0] or 0
    return {
        "since": since,
        "threshold": threshold,
        "settled_main_plus_hyp": total,
        "main_only": row[1] or 0,
        "hypothesis_only": row[2] or 0,
        "remaining": max(0, threshold - total),
        "frozen": total < threshold,
    }


def _classify_track(text: str) -> str:
    """Canonical track precedence applied to a hyp's searchable text
    (header-rest + body). Explicit `Track:` line wins; else the curve heuristic;
    else bet-counted (the backward-compatible default)."""
    m = _TRACK_EXPLICIT.search(text)
    if m:
        return m.group(1)
    if _CURVE_HEURISTIC.search(text):
        return "curve-analysis"
    return "bet-counted"


def parse_active_hypotheses(register=DEFAULT_REGISTER) -> list[dict]:
    """Return [{id, statement, track}] for hypotheses whose `### HYP-NNN` header
    carries NO terminal/parked marker, in first-seen order.

    `track` is "bet-counted" | "curve-analysis", classified by the canonical
    precedence (explicit `Track:` line > /analysis only|no live-betting change/i
    heuristic > bet-counted default). Reads the (large) register + each hyp's body
    from disk — fine in a subprocess, never in LLM context.

    Each returned dict also carries `body` (the full text after the first header,
    used by reaper_due/hypo_brief for Created/Test-design extraction)."""
    p = Path(register)
    if not p.exists():
        return []
    # The register has duplicate `### HYP-NNN` headers (a canonical entry plus
    # cross-references / restatements). A hypothesis is terminal if ANY occurrence
    # carries a terminal marker — otherwise a marked HYP looks active via its
    # unmarked cross-ref. Dedupe by id, preserving first-seen order. Accumulate
    # each hyp's body (every line after its first header, until the next
    # `### HYP-` header or EOF) so Track / Created / Test-design can be parsed.
    headers: dict[str, dict] = {}
    current_id: str | None = None
    for line in p.read_text(encoding="utf-8").splitlines():
        m = _HYP_HEADER.match(line)
        if m:
            hid, rest = m.group(1), m.group(2)
            h = headers.setdefault(
                hid, {"statement": "", "terminal": False, "header_rest": "", "body": ""}
            )
            if _TERMINAL.search(rest):
                h["terminal"] = True
            if not h["statement"]:
                h["statement"] = rest.lstrip(" —·*").strip()[:80]
                h["header_rest"] = rest
            current_id = hid
        elif current_id is not None:
            headers[current_id]["body"] += line + "\n"

    out = []
    for hid, h in headers.items():
        if h["terminal"]:
            continue
        searchable = h["header_rest"] + "\n" + h["body"]
        out.append({
            "id": hid,
            "statement": h["statement"],
            "track": _classify_track(searchable),
            "body": h["body"],
        })
    return out


def _bet_counts(con: sqlite3.Connection) -> dict:
    rows = con.execute(
        "SELECT hypothesis_id, "
        "  SUM(CASE WHEN status IN ('won','lost','push') THEN 1 ELSE 0 END) AS settled, "
        "  SUM(CASE WHEN status='won' THEN 1 ELSE 0 END) AS won, "
        "  SUM(CASE WHEN status='lost' THEN 1 ELSE 0 END) AS lost, "
        "  SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending, "
        "  MAX(placed_at) AS last_bet "
        "FROM bets WHERE hypothesis_id IS NOT NULL AND mode='paper' "
        "GROUP BY hypothesis_id"
    ).fetchall()
    return {
        r[0]: {"settled": r[1] or 0, "won": r[2] or 0, "lost": r[3] or 0,
               "pending": r[4] or 0, "last_bet": r[5]}
        for r in rows
    }


def brier_by_lane(db=DEFAULT_DB, *, group: str = "category") -> dict:
    """Per-lane model-vs-market Brier — the ONE experiment that matters.

    The system-wide fact is the model is less calibrated than the market
    (Brier ~0.255 vs ~0.215). The only path to real edge is finding a single
    anchor lane that beats market Brier at n>=20. This computes, per `group`
    (category or subtype), model Brier (fair_p) vs market Brier (entry-implied),
    the delta, whether the model BEATS the market there, and whether n>=20 yet.
    Same our-side convention as analytics: outcome=1 if won, 0 if lost.
    """
    col = "subtype" if group == "subtype" else "category"
    con = _connect(db)
    try:
        rows = con.execute(
            f"SELECT {col}, status, fair_p, price_implied_p_at_entry "
            "FROM bets WHERE mode='paper' AND status IN ('won','lost') "
            "  AND COALESCE(archive_reason,'') != 'pre_settle_drop' "
            "  AND fair_p IS NOT NULL AND price_implied_p_at_entry IS NOT NULL"
        ).fetchall()
    finally:
        con.close()
    lanes: dict[str, list] = {}
    for lane, status, fair, mkt in rows:
        lanes.setdefault(lane or "(none)", []).append((status, fair, mkt))

    def _brier(rs, idx):
        return round(sum((rec[idx] - (1.0 if rec[0] == "won" else 0.0)) ** 2 for rec in rs) / len(rs), 4)

    out = []
    for lane, rs in lanes.items():
        n = len(rs)
        bm, bk = _brier(rs, 1), _brier(rs, 2)
        out.append({
            "lane": lane, "n": n, "brier_model": bm, "brier_market": bk,
            "delta": round(bm - bk, 4), "model_beats_market": bm < bk, "confirm_ready": n >= CONFIRM_BAR_N,
        })
    out.sort(key=lambda r: (not r["model_beats_market"], r["delta"]))
    allr = [rec for rs in lanes.values() for rec in rs]
    overall = None
    if allr:
        bm, bk = _brier(allr, 1), _brier(allr, 2)
        overall = {"n": len(allr), "brier_model": bm, "brier_market": bk,
                   "delta": round(bm - bk, 4), "model_beats_market": bm < bk}
    return {"group": col, "overall": overall, "lanes": out}


def _idle_days(last, now) -> int | None:
    if not last:
        return None
    try:
        ld = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
        if ld.tzinfo is None:
            ld = ld.replace(tzinfo=timezone.utc)
        return (now - ld).days
    except Exception:
        return None


def _created_age_days(body: str, now) -> tuple[str | None, int | None]:
    """Parse `**Created:** YYYY-MM-DD` from a hyp body. Returns (created_str, age_days)
    or (None, None) when no parseable date — a hyp whose creation date can't be
    established is NEVER reaped (can't prove it's old)."""
    m = _CREATED.search(body or "")
    if not m:
        return None, None
    created = m.group(1)
    try:
        cd = datetime.fromisoformat(created).replace(tzinfo=timezone.utc)
        return created, (now - cd).days
    except Exception:
        return created, None


def hypo_status(db=DEFAULT_DB, *, register=DEFAULT_REGISTER, now: datetime | None = None) -> dict:
    """Per ACTIVE hypothesis: settled n, W-L, pending, last-bet date, idle days, and a
    loop STATE — split by TRACK so the curve pool never inflates the bet-ledger numbers.

    BET-COUNTED hyps run the existing ledger state machine:
      UNTESTED (0 bets ever) · STALLED (idle > STALE_DAYS, n<confirm-bar) ·
      PROGRESSING (recent bet, n<confirm-bar) · CONFIRM-READY (n>=confirm-bar).
    CURVE-ANALYSIS hyps are analysis-only: state='CURVE-ANALYSIS', NEVER counted as
    UNTESTED/STALLED/PROGRESSING/CONFIRM-READY against the bet ledger. They accrue a
    verdict via the curve engine; `curve_pending` counts curve hyps with no verdict yet.

    The headline untested/stalled/progressing/confirm_ready numbers describe ONLY the
    bet-counted subset — this is the fix that stops the curve hyps from being counted
    as starved against a ledger they're structurally never fed by.
    """
    now = now or datetime.now(timezone.utc)
    con = _connect(db)
    try:
        counts = _bet_counts(con)
    finally:
        con.close()
    active = parse_active_hypotheses(register)
    rows = []
    for h in active:
        hid, stmt, track, body = h["id"], h["statement"], h["track"], h.get("body", "")
        c = counts.get(hid, {"settled": 0, "won": 0, "lost": 0, "pending": 0, "last_bet": None})
        last = c["last_bet"]
        idle = _idle_days(last, now)
        n = c["settled"]
        created, age_days = _created_age_days(body, now)
        if track == "curve-analysis":
            # Analysis-only pool: do NOT run the bet-ledger state machine. A curve hyp
            # has a "verdict" once it has any settled curve observation proxy — here we
            # treat any settled OR pending bet tag as observed; with zero, it's pending.
            state = "CURVE-ANALYSIS"
            curve_verdict_pending = (n == 0 and c["pending"] == 0)
        else:
            curve_verdict_pending = False
            if n == 0 and c["pending"] == 0:
                state = "UNTESTED"
            elif n >= CONFIRM_BAR_N:
                state = "CONFIRM-READY"
            elif idle is not None and idle > STALE_DAYS:
                state = "STALLED"
            else:
                state = "PROGRESSING"
        rows.append({
            "id": hid, "statement": stmt, "track": track, "settled": n,
            "won": c["won"], "lost": c["lost"], "pending": c["pending"],
            "last_bet": (str(last)[:10] if last else "never"),
            "days_idle": idle, "state": state, "created": created, "age_days": age_days,
            "curve_pending": curve_verdict_pending,
        })

    # Bet-counted first (CONFIRM-READY, STALLED, UNTESTED, PROGRESSING), curve last.
    def _sort_key(r):
        return (
            r["track"] == "curve-analysis",
            r["state"] != "CONFIRM-READY",
            r["state"] != "STALLED",
            r["state"] != "UNTESTED",
            -r["settled"],
        )
    rows.sort(key=_sort_key)

    active_ids = {h["id"] for h in active}
    orphans = sorted(hid for hid in counts if hid not in active_ids)
    bet_rows = [r for r in rows if r["track"] == "bet-counted"]
    curve_rows = [r for r in rows if r["track"] == "curve-analysis"]
    summary = {
        "active_count": len(active),
        "bet_counted_count": len(bet_rows),
        "curve_count": len(curve_rows),
        "untested": sum(1 for r in bet_rows if r["state"] == "UNTESTED"),
        "stalled": sum(1 for r in bet_rows if r["state"] == "STALLED"),
        "progressing": sum(1 for r in bet_rows if r["state"] == "PROGRESSING"),
        "confirm_ready": sum(1 for r in bet_rows if r["state"] == "CONFIRM-READY"),
        "curve_pending": sum(1 for r in curve_rows if r["curve_pending"]),
        "orphans_with_bets": orphans,
    }
    return {"summary": summary, "hypotheses": rows, "curve_hypotheses": curve_rows}


def reaper_due(db=DEFAULT_DB, *, register=DEFAULT_REGISTER, now=None,
               close_days=STALE_DAYS_REAP) -> list[dict]:
    """Stale-UNTESTED reaper candidate finder — the deterministic feed for
    `hypo-close-stale`. Returns ONLY bet-counted hyps that are UNTESTED (0 settled,
    0 pending) AND whose age-since-creation > close_days. curve-analysis hyps are
    NEVER reaped (they are not bet-fed). A hyp whose `**Created:**` line can't be
    parsed is never reaped (can't establish age). Each item:
    {id, statement, created, age_days, reason:'UNTESTED-UNFEEDABLE'}."""
    now = now or datetime.now(timezone.utc)
    con = _connect(db)
    try:
        counts = _bet_counts(con)
    finally:
        con.close()
    out = []
    for h in parse_active_hypotheses(register):
        if h["track"] != "bet-counted":
            continue
        c = counts.get(h["id"], {"settled": 0, "pending": 0})
        if c.get("settled", 0) != 0 or c.get("pending", 0) != 0:
            continue  # has data — not UNTESTED
        created, age_days = _created_age_days(h.get("body", ""), now)
        if created is None or age_days is None:
            continue  # can't establish age — never reap
        if age_days > close_days:
            out.append({
                "id": h["id"], "statement": h["statement"], "created": created,
                "age_days": age_days, "reason": "UNTESTED-UNFEEDABLE",
            })
    out.sort(key=lambda r: -r["age_days"])
    return out


def can_mint(db=DEFAULT_DB, *, register=DEFAULT_REGISTER,
             target=HYPOTHESIS_ACTIVE_TARGET) -> dict:
    """Hard mint-gate (Rules §5 bounded-closed-loop). Counts BET-COUNTED active hyps
    only — curve hyps are evaluated by the curve engine, not the bounded-test budget,
    so they don't consume the slot target. can_mint is True ONLY IF bet_counted_active
    < target AND untested_backlog == 0 (drain-before-mint: a non-empty UNTESTED backlog
    blocks new proposals even under the raw count target)."""
    hs = hypo_status(db, register=register)
    s = hs["summary"]
    bet_active = s["bet_counted_count"]
    curve_active = s["curve_count"]
    backlog = s["untested"]
    ok = bet_active < target and backlog == 0
    if ok:
        reason = f"OK: {bet_active} bet-counted active < {target} and UNTESTED backlog empty"
    elif bet_active >= target:
        reason = (f"BLOCKED: {bet_active} bet-counted active >= target {target}"
                  + (f" and {backlog} UNTESTED unfed" if backlog else "")
                  + " — drain first")
    else:
        reason = (f"BLOCKED: {backlog} UNTESTED bet-counted unfed "
                  f"({bet_active} active < {target}) — drain-before-mint")
    return {
        "bet_counted_active": bet_active,
        "curve_active": curve_active,
        "target": target,
        "untested_backlog": backlog,
        "can_mint": ok,
        "reason": reason,
    }


def _prioritized_untested_queue(rows, *, close_days=STALE_DAYS_REAP) -> list[dict]:
    """Among BET-COUNTED hyps, build the test queue sorted STARVED-FIRST:
    UNTESTED first (oldest-created first = nearest auto-close), then STALLED
    (most-idle first), then PROGRESSING (fewest settled first = closest to needing
    feed). Curve hyps are excluded (they go in a separate list)."""
    bet = [r for r in rows if r["track"] == "bet-counted"]

    def _urgency(r):
        if r["state"] == "UNTESTED":
            if r["age_days"] is not None and r["age_days"] >= close_days - 3:
                return "AUTO-CLOSE-IMMINENT"
            return "STARVED"
        if r["state"] == "STALLED":
            return "STARVED"
        return "IN-PROGRESS"

    queue = []
    for r in bet:
        if r["state"] not in ("UNTESTED", "STALLED", "PROGRESSING"):
            continue
        queue.append({
            "id": r["id"], "statement": r["statement"], "state": r["state"],
            "settled": r["settled"], "age_days": r.get("age_days"),
            "days_idle": r.get("days_idle"), "urgency": _urgency(r),
        })

    state_rank = {"UNTESTED": 0, "STALLED": 1, "PROGRESSING": 2}

    def _key(r):
        if r["state"] == "UNTESTED":
            # oldest-created first => largest age_days first (None sorts last)
            return (0, -(r["age_days"] if r["age_days"] is not None else -1))
        if r["state"] == "STALLED":
            return (1, -(r["days_idle"] if r["days_idle"] is not None else -1))
        return (2, r["settled"])  # PROGRESSING: fewest settled first

    queue.sort(key=_key)
    return queue


_CATEGORY_KEYWORDS = {
    "weather": ["weather", "temp", "temperature", "nws", "afd", "narrow_bin", "offset_bin",
                "marine", "diurnal", "high temp", "degree", "°"],
    "sports": ["sport", "o/u", "over/under", "total", "league", "game", "team", "soccer",
               "basketball", "baseball", "hockey", "nba", "nfl", "mlb"],
    "politics": ["politic", "election", "senate", "congress", "vote", "poll", "candidate"],
    "economics": ["econ", "cpi", "inflation", "fed", "rate", "gdp", "jobs", "unemployment"],
    "crypto": ["crypto", "btc", "bitcoin", "eth", "ethereum", "kxbtc", "token"],
}


def _guess_category(text: str) -> str:
    t = (text or "").lower()
    best, best_hits = "other", 0
    for cat, kws in _CATEGORY_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in t)
        if hits > best_hits:
            best, best_hits = cat, hits
    return best


def hypo_brief(db=DEFAULT_DB, *, register=DEFAULT_REGISTER, now=None,
               per_category=False) -> dict:
    """Machine-built HYPOTHESIS_BRIEF the betdaily skill used to hand-assemble in prose.

    Returns:
      test_queue        — prioritized bet-counted hyps STARVED-FIRST, each with
                          id, statement, test_design_excerpt, n, N, state, urgency
      curve_queue       — curve-analysis hyps (analysis-only — routed to curve engine)
      mint_gate         — can_mint(...) dict
      reaper_due        — reaper_due(...) list
      top_feedable_starved — the single highest-priority bet-counted UNTESTED/STALLED
                          hyp id (betdaily's reserved slot), or None
    With per_category=True, test_queue rows also carry a guessed `category` and a
    `test_queue_by_category` bucket map is added.
    """
    now = now or datetime.now(timezone.utc)
    hs = hypo_status(db, register=register, now=now)
    rows = hs["hypotheses"]
    body_by_id = {h["id"]: h.get("body", "") for h in parse_active_hypotheses(register)}

    queue = _prioritized_untested_queue(rows)
    test_queue = []
    for q in queue:
        body = body_by_id.get(q["id"], "")
        m = _TEST_DESIGN.search(body)
        excerpt = (m.group(1).strip()[:200] if m else "")
        item = {
            "id": q["id"], "statement": q["statement"], "state": q["state"],
            "n": q["settled"], "N": CONFIRM_BAR_N, "urgency": q["urgency"],
            "test_design_excerpt": excerpt,
            "age_days": q.get("age_days"), "days_idle": q.get("days_idle"),
        }
        if per_category:
            item["category"] = _guess_category(q["statement"] + " " + excerpt)
        test_queue.append(item)

    curve_queue = [
        {"id": r["id"], "statement": r["statement"],
         "note": "analysis-only — routed to curve-intelligence-analyst"}
        for r in hs["curve_hypotheses"]
    ]

    top = test_queue[0]["id"] if test_queue else None

    out = {
        "test_queue": test_queue,
        "curve_queue": curve_queue,
        "mint_gate": can_mint(db, register=register),
        "reaper_due": reaper_due(db, register=register, now=now),
        "top_feedable_starved": top,
        "summary": hs["summary"],
    }
    if per_category:
        buckets: dict[str, list] = {}
        for item in test_queue:
            buckets.setdefault(item["category"], []).append(item)
        out["test_queue_by_category"] = buckets
    return out
