"""Tests for the deterministic gates — the freeze counter + hypothesis-loop state
that must never be hand-computed again."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from edgefinder import gates


def _mkdb(tmp_path, rows):
    """rows: list of (status, settled_at, hypothesis_id, placed_at, archive_reason)."""
    db = tmp_path / "t.db"
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE bets (id INTEGER PRIMARY KEY, status TEXT, settled_at TEXT, "
        "hypothesis_id TEXT, mode TEXT, placed_at TEXT, archive_reason TEXT, "
        "category TEXT, subtype TEXT, fair_p REAL, price_implied_p_at_entry REAL)"
    )
    for i, (status, settled, hyp, placed, arch) in enumerate(rows, 1):
        con.execute(
            "INSERT INTO bets (id,status,settled_at,hypothesis_id,mode,placed_at,archive_reason) "
            "VALUES (?,?,?,?,?,?,?)",
            (i, status, settled, hyp, "paper", placed, arch),
        )
    con.commit()
    con.close()
    return db


def _mkdb_brier(tmp_path, rows):
    """rows: list of (category, status, fair_p, price_implied_p_at_entry)."""
    db = tmp_path / "b.db"
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE bets (id INTEGER PRIMARY KEY, status TEXT, mode TEXT, archive_reason TEXT, "
        "category TEXT, subtype TEXT, fair_p REAL, price_implied_p_at_entry REAL)"
    )
    for i, (cat, status, fair, mkt) in enumerate(rows, 1):
        con.execute(
            "INSERT INTO bets (id,status,mode,archive_reason,category,subtype,fair_p,price_implied_p_at_entry) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (i, status, "paper", None, cat, None, fair, mkt),
        )
    con.commit()
    con.close()
    return db


def test_brier_by_lane_flags_a_lane_that_beats_market(tmp_path):
    # sports: model nails it (fair_p 0.9 on wins, 0.1 on losses), market is coin-flippy (0.5)
    # weather: model is worse (0.5) than a sharp market (0.9/0.1)
    rows = (
        [("sports", "won", 0.9, 0.5)] * 3 + [("sports", "lost", 0.1, 0.5)] * 2
        + [("weather", "won", 0.5, 0.9)] * 3 + [("weather", "lost", 0.5, 0.1)] * 2
    )
    r = gates.brier_by_lane(_mkdb_brier(tmp_path, rows))
    lanes = {L["lane"]: L for L in r["lanes"]}
    assert lanes["sports"]["model_beats_market"] is True
    assert lanes["weather"]["model_beats_market"] is False
    assert lanes["sports"]["brier_model"] < lanes["sports"]["brier_market"]
    assert lanes["sports"]["n"] == 5 and lanes["sports"]["confirm_ready"] is False
    assert r["lanes"][0]["lane"] == "sports"  # best-first ordering


# --------------------------------------------------------------------------- #
# freeze_status
# --------------------------------------------------------------------------- #

def test_freeze_status_counts_main_plus_hyp_since_date(tmp_path):
    db = _mkdb(tmp_path, [
        ("won", "2026-06-10", None, "2026-06-09", None),       # main, after -> count
        ("lost", "2026-06-11", "HYP-020", "2026-06-10", None),  # hyp, after -> count
        ("won", "2026-06-08", None, "2026-06-07", None),        # before cutoff -> no
        ("pending", None, None, "2026-06-12", None),            # unsettled -> no
        ("won", "2026-06-12", None, "2026-06-11", "pre_settle_drop"),  # excluded
    ])
    fs = gates.freeze_status(db, threshold=150)
    assert fs["settled_main_plus_hyp"] == 2
    assert fs["main_only"] == 1
    assert fs["hypothesis_only"] == 1
    assert fs["remaining"] == 148
    assert fs["frozen"] is True


def test_freeze_status_clears_at_threshold(tmp_path):
    rows = [("won", "2026-06-10", None, "2026-06-09", None) for _ in range(5)]
    fs = gates.freeze_status(_mkdb(tmp_path, rows), threshold=5)
    assert fs["settled_main_plus_hyp"] == 5
    assert fs["frozen"] is False
    assert fs["remaining"] == 0


# --------------------------------------------------------------------------- #
# parse_active_hypotheses — terminal-if-ANY-occurrence-marked
# --------------------------------------------------------------------------- #

def test_parse_active_excludes_terminal_and_dedups(tmp_path):
    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-002 — A clean active hypothesis\n"
        "body\n"
        "### HYP-007 — Some claim  ·  **RESOLVED 2026-05-27**\n"
        "### HYP-007 — Some claim (cross-ref, unmarked)\n"   # dup, must still be terminal
        "### HYP-022 — A paused one · **PAUSED 2026-06-15**\n"
        "### HYP-020 — Another active hypothesis\n",
        encoding="utf-8",
    )
    result = gates.parse_active_hypotheses(reg)
    assert isinstance(result, list) and all(isinstance(r, dict) for r in result)
    active = {r["id"] for r in result}
    assert active == {"HYP-002", "HYP-020"}
    assert "HYP-007" not in active  # terminal via its FIRST occurrence despite unmarked dup
    assert "HYP-022" not in active  # paused


# --------------------------------------------------------------------------- #
# hypo_status — loop state classification
# --------------------------------------------------------------------------- #

def test_hypo_status_states(tmp_path):
    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-100 — never tested\n"
        "### HYP-101 — stalled\n"
        "### HYP-102 — progressing\n"
        "### HYP-103 — confirm ready\n"
        "### HYP-200 — closed · **REJECTED**\n",
        encoding="utf-8",
    )
    now = datetime(2026, 6, 19, tzinfo=timezone.utc)
    rows = []
    # HYP-100: no bets -> UNTESTED
    # HYP-101: 3 settled, last bet 30d ago -> STALLED
    rows += [("won", "2026-05-19", "HYP-101", "2026-05-19", None) for _ in range(3)]
    # HYP-102: 2 settled, last bet yesterday -> PROGRESSING
    rows += [("won", "2026-06-18", "HYP-102", "2026-06-18", None) for _ in range(2)]
    # HYP-103: 20 settled -> CONFIRM-READY
    rows += [("won", "2026-06-10", "HYP-103", "2026-06-10", None) for _ in range(20)]
    # HYP-200 has a bet but is terminal -> orphan
    rows += [("won", "2026-06-10", "HYP-200", "2026-06-10", None)]

    hs = gates.hypo_status(_mkdb(tmp_path, rows), register=reg, now=now)
    states = {r["id"]: r["state"] for r in hs["hypotheses"]}
    assert states["HYP-100"] == "UNTESTED"
    assert states["HYP-101"] == "STALLED"
    assert states["HYP-102"] == "PROGRESSING"
    assert states["HYP-103"] == "CONFIRM-READY"
    assert "HYP-200" not in states  # terminal, not active
    assert "HYP-200" in hs["summary"]["orphans_with_bets"]
    s = hs["summary"]
    assert (s["active_count"], s["untested"], s["stalled"], s["progressing"], s["confirm_ready"]) == (4, 1, 1, 1, 1)


# --------------------------------------------------------------------------- #
# parse_active_hypotheses — track classification
# --------------------------------------------------------------------------- #

def test_parse_active_classifies_track(tmp_path):
    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-001 — explicit bet-counted\n"
        "- **Track:** bet-counted\n"
        "- body\n"
        "### HYP-002 — explicit curve\n"
        "- **Track:** curve-analysis\n"
        "### HYP-003 — heuristic curve via analysis only\n"
        "- **Test design:** ANALYSIS-ONLY — accumulate distribution.\n"
        "### HYP-004 — heuristic curve via no live-betting change\n"
        "- **Status:** active. No live-betting change — analysis only.\n"
        "### HYP-005 — plain default bet-counted\n"
        "- **Test design:** tag every pick and stratify.\n"
        "### HYP-006 — explicit WINS over conflicting heuristic\n"
        "- **Track:** bet-counted\n"
        "- This is analysis only in its prose but Track says bet-counted.\n"
        "### HYP-200 — terminal · **REJECTED**\n"
        "- body\n",
        encoding="utf-8",
    )
    tracks = {r["id"]: r["track"] for r in gates.parse_active_hypotheses(reg)}
    assert tracks["HYP-001"] == "bet-counted"
    assert tracks["HYP-002"] == "curve-analysis"
    assert tracks["HYP-003"] == "curve-analysis"        # /analysis only/
    assert tracks["HYP-004"] == "curve-analysis"        # /no live-betting change/
    assert tracks["HYP-005"] == "bet-counted"           # default
    assert tracks["HYP-006"] == "bet-counted"           # explicit Track WINS over heuristic
    assert "HYP-200" not in tracks                       # terminal excluded


def test_parse_active_backward_compat(tmp_path):
    # A hyp with NO Track marker and NO heuristic phrase still parses -> bet-counted.
    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-077 — a plain old hypothesis with no markers\n"
        "- **Created:** 2026-05-01\n"
        "- **Test design:** tag picks; stratify.\n",
        encoding="utf-8",
    )
    result = gates.parse_active_hypotheses(reg)
    assert isinstance(result, list) and isinstance(result[0], dict)
    assert result[0]["id"] == "HYP-077"
    assert result[0]["track"] == "bet-counted"


# --------------------------------------------------------------------------- #
# hypo_status — track split
# --------------------------------------------------------------------------- #

def test_hypo_status_splits_track(tmp_path):
    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-300 — bet-counted untested\n"
        "- **Created:** 2026-05-01\n"
        "### HYP-301 — bet-counted confirm ready\n"
        "- **Created:** 2026-05-01\n"
        "### HYP-400 — curve with bets tagged\n"
        "- **Test design:** ANALYSIS-ONLY.\n"
        "### HYP-401 — curve with no bets\n"
        "- No live-betting change — analysis only.\n",
        encoding="utf-8",
    )
    now = datetime(2026, 6, 19, tzinfo=timezone.utc)
    rows = []
    # HYP-301: 20 settled -> CONFIRM-READY (bet-counted)
    rows += [("won", "2026-06-10", "HYP-301", "2026-06-10", None) for _ in range(20)]
    # HYP-400: curve hyp WITH settled bets — must NOT be UNTESTED, state CURVE-ANALYSIS
    rows += [("won", "2026-06-10", "HYP-400", "2026-06-10", None) for _ in range(3)]
    # HYP-300 (bet-counted) & HYP-401 (curve) have zero bets.

    hs = gates.hypo_status(_mkdb(tmp_path, rows), register=reg, now=now)
    states = {r["id"]: r["state"] for r in hs["hypotheses"]}
    assert states["HYP-300"] == "UNTESTED"
    assert states["HYP-301"] == "CONFIRM-READY"
    assert states["HYP-400"] == "CURVE-ANALYSIS"
    assert states["HYP-401"] == "CURVE-ANALYSIS"
    s = hs["summary"]
    assert s["bet_counted_count"] == 2
    assert s["curve_count"] == 2
    assert s["untested"] == 1            # only the bet-counted untested
    assert s["confirm_ready"] == 1
    # a curve hyp with 0 settled bets is NOT reported as UNTESTED:
    assert states["HYP-401"] != "UNTESTED"
    # curve hyps surface in the convenience list:
    assert {r["id"] for r in hs["curve_hypotheses"]} == {"HYP-400", "HYP-401"}


# --------------------------------------------------------------------------- #
# reaper_due — stale bet-counted UNTESTED only
# --------------------------------------------------------------------------- #

def test_reaper_due_only_bet_counted_untested(tmp_path):
    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-500 — bet-counted untested OLD (30d)\n"
        "- **Created:** 2026-05-20\n"
        "### HYP-501 — bet-counted untested YOUNG (10d)\n"
        "- **Created:** 2026-06-09\n"
        "### HYP-502 — curve untested OLD (40d)\n"
        "- **Created:** 2026-05-10\n"
        "- analysis only\n"
        "### HYP-503 — bet-counted WITH bets, OLD\n"
        "- **Created:** 2026-05-10\n"
        "### HYP-504 — bet-counted untested OLD but NO created line\n"
        "- **Test design:** no date here.\n",
        encoding="utf-8",
    )
    now = datetime(2026, 6, 19, tzinfo=timezone.utc)
    rows = [("won", "2026-06-10", "HYP-503", "2026-06-10", None) for _ in range(2)]
    due = gates.reaper_due(_mkdb(tmp_path, rows), register=reg, now=now, close_days=21)
    ids = {d["id"] for d in due}
    assert ids == {"HYP-500"}
    d500 = next(d for d in due if d["id"] == "HYP-500")
    assert d500["reason"] == "UNTESTED-UNFEEDABLE"
    assert d500["age_days"] == 30
    assert d500["created"] == "2026-05-20"


# --------------------------------------------------------------------------- #
# can_mint — hard mint-gate
# --------------------------------------------------------------------------- #

def _reg_n_bet_counted(tmp_path, n_active, n_untested, n_curve=0, name="m.md"):
    """Build a register with n_active bet-counted hyps (the first n_untested of which
    will be UNTESTED unless fed) plus n_curve curve hyps."""
    reg = tmp_path / name
    lines = []
    for i in range(n_active):
        lines.append(f"### HYP-{600+i:03d} — bet-counted #{i}\n- **Created:** 2026-05-01\n")
    for i in range(n_curve):
        lines.append(f"### HYP-{700+i:03d} — curve #{i}\n- analysis only\n")
    reg.write_text("".join(lines), encoding="utf-8")
    return reg


def test_can_mint_gate(tmp_path):
    def _sub(name):
        d = tmp_path / name
        d.mkdir()
        return d

    # (a) 9 bet-counted active, 0 UNTESTED (all fed) -> True
    pa = _sub("a")
    reg_a = _reg_n_bet_counted(pa, 9, 0)
    rows_a = [("won", "2026-06-10", f"HYP-{600+i:03d}", "2026-06-10", None) for i in range(9)]
    res_a = gates.can_mint(_mkdb(pa, rows_a), register=reg_a, target=12)
    assert res_a["can_mint"] is True
    assert res_a["bet_counted_active"] == 9 and res_a["untested_backlog"] == 0

    # (b) 13 bet-counted active (>=12), 0 UNTESTED -> False, reason mentions target
    pb = _sub("b")
    reg_b = _reg_n_bet_counted(pb, 13, 0)
    rows_b = [("won", "2026-06-10", f"HYP-{600+i:03d}", "2026-06-10", None) for i in range(13)]
    res_b = gates.can_mint(_mkdb(pb, rows_b), register=reg_b, target=12)
    assert res_b["can_mint"] is False
    assert "target" in res_b["reason"] and "12" in res_b["reason"]

    # (c) 9 bet-counted active but 3 UNTESTED backlog -> False (drain-before-mint)
    pc = _sub("c")
    reg_c = _reg_n_bet_counted(pc, 9, 3)
    rows_c = [("won", "2026-06-10", f"HYP-{600+i:03d}", "2026-06-10", None) for i in range(6)]
    res_c = gates.can_mint(_mkdb(pc, rows_c), register=reg_c, target=12)
    assert res_c["can_mint"] is False
    assert res_c["untested_backlog"] == 3

    # (d) curve hyps don't count: 11 bet-counted + 20 curve, 0 untested -> True
    pd = _sub("d")
    reg_d = _reg_n_bet_counted(pd, 11, 0, n_curve=20)
    rows_d = [("won", "2026-06-10", f"HYP-{600+i:03d}", "2026-06-10", None) for i in range(11)]
    res_d = gates.can_mint(_mkdb(pd, rows_d), register=reg_d, target=12)
    assert res_d["can_mint"] is True
    assert res_d["bet_counted_active"] == 11 and res_d["curve_active"] == 20


# --------------------------------------------------------------------------- #
# hypo_brief — shape + ordering
# --------------------------------------------------------------------------- #

def test_hypo_brief_shape(tmp_path):
    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-800 — untested OLD bet-counted\n"
        "- **Created:** 2026-05-01\n"
        "- **Test design:** tag picks and stratify per band.\n"
        "### HYP-801 — untested YOUNG bet-counted\n"
        "- **Created:** 2026-06-01\n"
        "- **Test design:** tag picks.\n"
        "### HYP-802 — stalled bet-counted\n"
        "- **Created:** 2026-05-01\n"
        "### HYP-803 — progressing bet-counted\n"
        "- **Created:** 2026-06-01\n"
        "### HYP-900 — curve\n"
        "- analysis only\n",
        encoding="utf-8",
    )
    now = datetime(2026, 6, 19, tzinfo=timezone.utc)
    rows = []
    # HYP-802: stalled — 2 settled, last bet 30d ago
    rows += [("won", "2026-05-19", "HYP-802", "2026-05-19", None) for _ in range(2)]
    # HYP-803: progressing — 2 settled, last bet yesterday
    rows += [("won", "2026-06-18", "HYP-803", "2026-06-18", None) for _ in range(2)]
    brief = gates.hypo_brief(_mkdb(tmp_path, rows), register=reg, now=now)

    tq_ids = [r["id"] for r in brief["test_queue"]]
    # UNTESTED first (oldest = HYP-800 before HYP-801), then STALLED, then PROGRESSING.
    assert tq_ids == ["HYP-800", "HYP-801", "HYP-802", "HYP-803"]
    # curve never in test_queue
    assert "HYP-900" not in tq_ids
    assert {r["id"] for r in brief["curve_queue"]} == {"HYP-900"}
    assert brief["top_feedable_starved"] == "HYP-800"
    assert isinstance(brief["mint_gate"], dict) and "can_mint" in brief["mint_gate"]
    assert isinstance(brief["reaper_due"], list)
    # test_design_excerpt populated for HYP-800
    h800 = next(r for r in brief["test_queue"] if r["id"] == "HYP-800")
    assert "tag picks" in h800["test_design_excerpt"]
    assert h800["N"] == gates.CONFIRM_BAR_N


# --------------------------------------------------------------------------- #
# CLI smoke — new commands + exit-code contract
# --------------------------------------------------------------------------- #

def test_cli_new_commands_smoke(tmp_path, capsys):
    import json as _json
    from edgefinder import cli

    reg = tmp_path / "Hypotheses.md"
    reg.write_text(
        "### HYP-950 — bet-counted untested OLD\n"
        "- **Created:** 2026-05-01\n"
        "- **Test design:** tag picks; stratify.\n"
        "### HYP-951 — curve\n"
        "- analysis only\n",
        encoding="utf-8",
    )
    db = _mkdb(tmp_path, [])

    class NS:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    # hypo-can-mint: 1 bet-counted active w/ 1 UNTESTED backlog -> BLOCKED -> exit 1
    rc = cli.cmd_hypo_can_mint(NS(target=12, json=True, db=str(db), register=str(reg)))
    out = _json.loads(capsys.readouterr().out)
    assert rc == 1  # blocked: UNTESTED backlog non-empty
    assert out["can_mint"] is False and "bet_counted_active" in out

    # hypo-close-stale --json (dry run): HYP-950 is reap-due, exit 0
    rc = cli.cmd_hypo_close_stale(NS(days=21, json=True, apply=False, db=str(db), register=str(reg)))
    out = _json.loads(capsys.readouterr().out)
    assert rc == 0
    assert any(d["id"] == "HYP-950" for d in out)

    # hypo-brief --json: parseable, has the expected top-level keys
    rc = cli.cmd_hypo_brief(NS(json=True, per_category=False, db=str(db), register=str(reg)))
    out = _json.loads(capsys.readouterr().out)
    assert rc == 0
    for key in ("test_queue", "curve_queue", "mint_gate", "reaper_due", "top_feedable_starved"):
        assert key in out
    assert {r["id"] for r in out["curve_queue"]} == {"HYP-951"}
