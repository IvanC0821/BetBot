"""Tests for the analytics module — stratification helpers, flagging, rendering."""

from __future__ import annotations

from edgefinder.analytics import (
    _time_window,
    _hour_of_day,
    _day_of_week,
    _close_horizon_band,
)


class TestTimeWindow:
    def test_afternoon(self):
        # 19:00 UTC = 15:00 EDT
        assert _time_window({"placed_at": "2026-05-21T19:00:00+00:00"}) == "12-18 afternoon"

    def test_morning(self):
        # 10:07 UTC = 06:07 EDT
        assert _time_window({"placed_at": "2026-05-21T10:07:00+00:00"}) == "06-12 morning"

    def test_evening(self):
        # 23:00 UTC = 19:00 EDT
        assert _time_window({"placed_at": "2026-05-21T23:00:00+00:00"}) == "18-24 evening"

    def test_overnight(self):
        # 06:00 UTC = 02:00 EDT
        assert _time_window({"placed_at": "2026-05-21T06:00:00+00:00"}) == "00-06 overnight"

    def test_missing_returns_none(self):
        assert _time_window({"placed_at": None}) is None
        assert _time_window({}) is None


class TestHourOfDay:
    def test_hour(self):
        assert _hour_of_day({"placed_at": "2026-05-21T21:00:00+00:00"}) == "17:00"

    def test_missing(self):
        assert _hour_of_day({"placed_at": ""}) is None


class TestDayOfWeek:
    def test_thursday(self):
        # 2026-05-21 19:00 UTC = Thu 15:00 EDT
        assert _day_of_week({"placed_at": "2026-05-21T19:00:00+00:00"}) == "Thu"

    def test_edt_rollback(self):
        # 2026-05-21 02:00 UTC = Wed 22:00 EDT
        assert _day_of_week({"placed_at": "2026-05-21T02:00:00+00:00"}) == "Wed"


class TestCloseHorizonBand:
    def test_under_6h(self):
        assert _close_horizon_band({
            "placed_at": "2026-05-21T19:00:00+00:00",
            "close_time": "2026-05-21T22:00:00+00:00",
        }) == "<6h"

    def test_6_24h(self):
        assert _close_horizon_band({
            "placed_at": "2026-05-21T10:00:00+00:00",
            "close_time": "2026-05-22T06:00:00+00:00",
        }) == "6-24h"

    def test_48_72h_plus(self):
        assert _close_horizon_band({
            "placed_at": "2026-05-21T10:00:00+00:00",
            "close_time": "2026-05-24T10:00:00+00:00",
        }) == "48-72h+"

    def test_missing_close_returns_none(self):
        assert _close_horizon_band({"placed_at": "2026-05-21T10:00:00+00:00",
                                    "close_time": None}) is None


from edgefinder.analytics import (
    _entry_price_band,
    _market_type,
    _prefix_postfix,
)


class TestEntryPriceBand:
    def test_longshot(self):
        assert _entry_price_band({"price_implied_p_at_entry": 0.03}) == "<0.30 longshot"

    def test_mid(self):
        assert _entry_price_band({"price_implied_p_at_entry": 0.56}) == "0.50-0.70"

    def test_near_lock(self):
        assert _entry_price_band({"price_implied_p_at_entry": 0.95}) == ">0.90 near-lock"

    def test_missing(self):
        assert _entry_price_band({"price_implied_p_at_entry": None}) is None


class TestMarketType:
    def test_weather_temp(self):
        assert _market_type({"event_id": "KXHIGHLAX-26MAY21-B74.5"}) == "weather-temp"

    def test_crypto_bracket(self):
        assert _market_type({"event_id": "KXBTCD-26MAY2117-T77499.99"}) == "crypto-bracket"

    def test_game_winner(self):
        assert _market_type({"event_id": "KXMLBGAME-26MAY20MILCHC-MIL"}) == "game-winner"

    def test_mlb_strikeout(self):
        assert _market_type({"event_id": "KXMLBKS-26MAY20-SFTMAHLE54-5"}) == "mlb-strikeout"

    def test_polymarket_ou(self):
        assert _market_type({"event_id": "mlb-mil-chc-2026-05-20-total-7pt5"}) == "ou-total"

    def test_other(self):
        assert _market_type({"event_id": "some-unknown-slug"}) == "other"


class TestPrefixPostfix:
    def test_pre_fix(self):
        assert _prefix_postfix({"placed_at": "2026-05-20T19:00:00+00:00"}) == "pre-fix"

    def test_post_fix(self):
        assert _prefix_postfix({"placed_at": "2026-05-21T10:07:00+00:00"}) == "post-fix"

    def test_missing(self):
        assert _prefix_postfix({"placed_at": None}) == "unknown"


from edgefinder.analytics import _crosstab, _flag_patterns


def _row(status, **ov):
    d = {"status": status, "stake": 10.0, "payout": 20.0 if status == "won" else 0.0,
         "category": "weather", "placed_at": "2026-05-21T19:00:00+00:00"}
    d.update(ov)
    return d


class TestCrosstab:
    def test_cells(self):
        rows = [
            _row("won", category="weather"),
            _row("lost", category="weather"),
            _row("won", category="sports"),
        ]
        ct = _crosstab(rows, lambda r: r["category"], _time_window)
        assert ct["weather"]["12-18 afternoon"]["n"] == 2
        assert ct["weather"]["12-18 afternoon"]["hit_rate"] == 50.0
        assert ct["sports"]["12-18 afternoon"]["n"] == 1


class TestFlagPatterns:
    def test_flags_big_deviation_with_enough_n(self):
        report = {
            "overall": {"hit_rate": 50.0},
            "by_time_of_day": {
                "18-24 evening": {"n": 20, "wins": 6, "losses": 14,
                                  "hit_rate": 30.0, "net": -70.0},
                "12-18 afternoon": {"n": 39, "wins": 21, "losses": 18,
                                    "hit_rate": 53.8, "net": 71.0},
            },
        }
        flags = _flag_patterns(report)
        assert len(flags) == 1
        assert flags[0]["dimension"] == "time-of-day"
        assert flags[0]["bucket"] == "18-24 evening"
        assert flags[0]["deviation"] == -20.0

    def test_low_n_not_flagged(self):
        report = {
            "overall": {"hit_rate": 50.0},
            "by_category": {"culture": {"n": 3, "wins": 0, "losses": 3,
                                        "hit_rate": 0.0, "net": -30.0}},
        }
        assert _flag_patterns(report) == []

    def test_small_deviation_not_flagged(self):
        report = {
            "overall": {"hit_rate": 50.0},
            "by_category": {"economics": {"n": 20, "wins": 11, "losses": 9,
                                          "hit_rate": 55.0, "net": 10.0}},
        }
        assert _flag_patterns(report) == []


# ---------- integration: compute_analytics exposes new dimensions ----------

import sqlite3
from edgefinder.db.store import init_db
from edgefinder.analytics import compute_analytics


def _insert_settled(db_path, **ov):
    d = dict(category="weather", event_id="KXHIGHCHI-26MAY20-B61.5",
             market_type="binary", side="no", stake=10.0,
             placed_at="2026-05-20T19:00:00+00:00",
             price_decimal_at_entry=2.0, price_implied_p_at_entry=0.50,
             status="won", settled_at="2026-05-21T06:00:00+00:00",
             payout=20.0, mode="paper", book="kalshi", duplicate=0,
             close_time="2026-05-21T05:59:00+00:00")
    d.update(ov)
    conn = sqlite3.connect(db_path)
    cols = ",".join(d.keys())
    ph = ",".join("?" * len(d))
    conn.execute(f"INSERT INTO bets ({cols}) VALUES ({ph})", tuple(d.values()))
    conn.commit()
    conn.close()


def test_compute_analytics_exposes_new_dimensions(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    _insert_settled(db, status="won", payout=20.0)
    _insert_settled(db, status="lost", payout=0.0,
                    placed_at="2026-05-20T23:00:00+00:00")
    report = compute_analytics(db_path=db)
    for key in ["by_time_of_day", "by_hour", "by_day_of_week", "by_close_horizon",
                "by_entry_price_band", "by_side", "by_market_type",
                "by_prefix_postfix", "crosstab_cat_time", "crosstab_cat_entry",
                "flagged_patterns"]:
        assert key in report, f"missing report key: {key}"
    assert isinstance(report["flagged_patterns"], list)
    assert report["by_side"]["NO"]["n"] == 2


from edgefinder.analytics import render_dashboard


def _fake_report():
    return {
        "computed_at": "2026-05-21T16:00:00",
        "mode": "paper",
        "overall": {"settled_count": 64, "wins": 30, "losses": 34,
                    "hit_rate": 46.9, "net_pl": 6.64, "brier_score": 0.28},
        "by_time_of_day": {
            "12-18 afternoon": {"n": 39, "wins": 21, "losses": 18,
                                "hit_rate": 53.8, "net": 71.31},
            "18-24 evening": {"n": 20, "wins": 6, "losses": 14,
                              "hit_rate": 30.0, "net": -70.01},
        },
        "by_hour": {}, "by_day_of_week": {}, "by_close_horizon": {},
        "by_entry_price_band": {}, "by_category": {}, "by_ev_band": {},
        "by_tier": {}, "by_confidence": {}, "by_side": {}, "by_market_type": {},
        "by_prefix_postfix": {"pre-fix": {"n": 64, "wins": 30, "losses": 34,
                                          "hit_rate": 46.9, "net": 6.64}},
        "crosstab_cat_time": {}, "crosstab_cat_entry": {},
        "flagged_patterns": [
            {"dimension": "time-of-day", "bucket": "18-24 evening",
             "hit_rate": 30.0, "n": 20, "deviation": -16.9, "net": -70.01},
        ],
    }


class TestRenderDashboard:
    def test_has_frontmatter_and_sections(self):
        md = render_dashboard(_fake_report())
        assert md.startswith("---\n")
        assert "# EdgeFinder Analytics Dashboard" in md
        assert "## 🔎 Flagged patterns" in md
        assert "## Breakdowns" in md

    def test_flagged_pattern_rendered(self):
        md = render_dashboard(_fake_report())
        assert "18-24 evening" in md
        assert "-16.9pp" in md

    def test_chart_embeds_when_dir_given(self):
        md = render_dashboard(_fake_report(), chart_embed_dir="work/x/charts")
        assert "![[work/x/charts/hit_rate_by_time_of_day.png]]" in md

    def test_no_charts_when_dir_omitted(self):
        md = render_dashboard(_fake_report())
        assert ".png]]" not in md


from edgefinder.analytics import generate_charts


class TestNewCharts:
    def test_time_and_entry_charts_generated(self, tmp_path):
        report = _fake_report()
        report["by_entry_price_band"] = {
            "0.50-0.70": {"n": 30, "wins": 18, "losses": 12,
                          "hit_rate": 60.0, "net": 40.0},
        }
        # minimal keys the other charts need so generate_charts doesn't crash
        report["calibration_buckets"] = []
        report["by_venue"] = {}
        report["brier_over_time"] = []
        report["win_loss_streak"] = {"sequence": [], "labels": [], "ids": [],
                                     "longest_win_streak": 0, "longest_loss_streak": 0}
        report["rolling_window"] = 30
        paths = generate_charts(report, tmp_path)
        names = {p.name for p in paths}
        assert "hit_rate_by_time_of_day.png" in names
        assert "hit_rate_by_entry_price_band.png" in names
        assert (tmp_path / "hit_rate_by_time_of_day.png").exists()


# ---------- 2026-06-09 audit additions: gate CLV, CLV-by-outcome, ----------
# ---------- brier_market, fee aggregates ----------

from edgefinder.analytics import (
    _brier_market,
    _clv_by_outcome,
    _fee_stats,
    _gate_clv_robust,
)


def _clv_row(category, clv_pct, status="won", **ov):
    """clv_pct argument is the stored FRACTION (0.05 = +5%)."""
    d = {"status": status, "category": category, "clv_pct": clv_pct,
         "stake": 10.0, "payout": 20.0 if status == "won" else 0.0}
    d.update(ov)
    return d


class TestGateClvRobust:
    def test_median_over_weather_sports_only(self):
        rows = [
            _clv_row("weather", 0.01),          # +1%
            _clv_row("sports", 0.03),           # +3%
            _clv_row("weather", 0.05),          # +5%
            _clv_row("economics", 9.99),        # excluded category
            _clv_row("weather", None),          # no CLV → excluded
        ]
        gate = _gate_clv_robust(rows)
        assert gate["gate_clv_robust_median_pct"] == 3.0
        assert gate["gate_clv_robust_n"] == 3

    def test_median_not_mean(self):
        # One huge winner-side move must not drag the metric (robustness).
        rows = [
            _clv_row("weather", -0.02),
            _clv_row("sports", -0.01),
            _clv_row("weather", 5.00),  # +500% outlier
        ]
        gate = _gate_clv_robust(rows)
        assert gate["gate_clv_robust_median_pct"] == -1.0

    def test_empty_is_none(self):
        gate = _gate_clv_robust([_clv_row("economics", 0.10)])
        assert gate["gate_clv_robust_median_pct"] is None
        assert gate["gate_clv_robust_n"] == 0


class TestClvByOutcome:
    def test_split_means_and_medians(self):
        rows = [
            _clv_row("weather", 0.10, status="won"),   # +10%
            _clv_row("weather", 0.30, status="won"),   # +30%
            _clv_row("sports", -0.20, status="lost"),  # -20%
            _clv_row("sports", -0.40, status="lost"),  # -40%
            _clv_row("sports", None, status="lost"),   # excluded
        ]
        cbo = _clv_by_outcome(rows)
        assert cbo["won"]["n"] == 2
        assert cbo["won"]["mean_pct"] == 20.0
        assert cbo["won"]["median_pct"] == 20.0
        assert cbo["lost"]["n"] == 2
        assert cbo["lost"]["mean_pct"] == -30.0
        assert cbo["lost"]["median_pct"] == -30.0

    def test_empty_side_is_none(self):
        cbo = _clv_by_outcome([_clv_row("weather", 0.10, status="won")])
        assert cbo["lost"]["n"] == 0
        assert cbo["lost"]["mean_pct"] is None


class TestBrierMarket:
    def test_exact_value(self):
        rows = [
            {"status": "won", "price_implied_p_at_entry": 0.80},   # (0.8-1)^2 = 0.04
            {"status": "lost", "price_implied_p_at_entry": 0.40},  # (0.4-0)^2 = 0.16
        ]
        assert _brier_market(rows) == pytest.approx(0.10)

    def test_rows_without_price_skipped(self):
        rows = [
            {"status": "won", "price_implied_p_at_entry": 0.80},
            {"status": "won", "price_implied_p_at_entry": None},
        ]
        assert _brier_market(rows) == pytest.approx(0.04)

    def test_empty(self):
        assert _brier_market([]) == 0.0


class TestFeeStats:
    def test_net_after_fees_convention(self):
        rows = [
            {"status": "won", "stake": 10.0, "payout": 20.0, "fee_est": 0.35},
            {"status": "lost", "stake": 10.0, "payout": 0.0, "fee_est": 0.35},
        ]
        fs = _fee_stats(rows)
        assert fs["total_fees_est"] == 0.70
        # net = payout − stake − fees = 20 − 20 − 0.70
        assert fs["net_pl_after_fees"] == pytest.approx(-0.70)
        assert fs["roi_after_fees_pct"] == pytest.approx(-3.5)

    def test_missing_fee_treated_as_zero(self):
        fs = _fee_stats([{"status": "won", "stake": 10.0, "payout": 20.0}])
        assert fs["total_fees_est"] == 0.0
        assert fs["net_pl_after_fees"] == 10.0


import pytest


def test_compute_analytics_gate_brier_fees_integration(tmp_path):
    """End-to-end: gate median excludes archived pre_settle_drop rows +
    non-gate categories; brier_market + brier_delta + fee aggregates and the
    main/hypothesis fee pool split all come out of one compute_analytics call."""
    db = tmp_path / "t.db"
    init_db(db)
    # Two weather rows with CLV (one won, one lost), fair_p set.
    _insert_settled(db, event_id="w1", status="won", payout=20.0,
                    clv_pct=0.04, fair_p=0.60, fee_est=0.35)
    _insert_settled(db, event_id="w2", status="lost", payout=0.0,
                    clv_pct=-0.10, fair_p=0.55, fee_est=0.35)
    # Economics row with CLV — must NOT enter the gate median.
    _insert_settled(db, event_id="e1", category="economics", status="won",
                    payout=20.0, clv_pct=2.0, fair_p=0.70, fee_est=0.35)
    # Archived pre_settle_drop weather row — must NOT enter anything (E-028).
    _insert_settled(db, event_id="w-dropped", status="won", payout=20.0,
                    clv_pct=8.0, fair_p=0.90, fee_est=0.35,
                    archived=1, archive_reason="pre_settle_drop")
    # Hypothesis-pool row — excluded from main rows, visible in fee pool split.
    _insert_settled(db, event_id="h1", status="won", payout=20.0,
                    clv_pct=0.02, fair_p=0.50, fee_est=0.35,
                    hypothesis_id="HYP-001")

    report = compute_analytics(db_path=db)
    o = report["overall"]
    assert o["settled_count"] == 3  # w1, w2, e1 (drop + hyp excluded)
    # Gate: weather rows only → median of (+4%, −10%) = −3%
    assert o["gate_clv_robust_median_pct"] == pytest.approx(-3.0)
    assert o["gate_clv_robust_n"] == 2
    # CLV by outcome over all 3 rows with CLV: won = +4%, +200%; lost = −10%
    assert report["clv_by_outcome"]["won"]["n"] == 2
    assert report["clv_by_outcome"]["lost"]["median_pct"] == pytest.approx(-10.0)
    # Brier: model = mean((0.6-1)², (0.55-0)², (0.7-1)²) = (0.16+0.3025+0.09)/3
    assert o["brier_model"] == pytest.approx(0.1842, abs=1e-4)
    # Market: all entries at 0.50 → mean((0.5-1)², (0.5-0)², (0.5-1)²) = 0.25
    assert o["brier_market"] == pytest.approx(0.25)
    assert o["brier_delta"] == pytest.approx(o["brier_model"] - o["brier_market"], abs=1e-4)
    assert o["brier_score"] == o["brier_model"]  # legacy key preserved
    # flip_test_hit_rate = 100 - hit_rate (pure derived; auditor Check 2c reads it)
    assert o["flip_test_hit_rate"] == pytest.approx(round(100.0 - o["hit_rate"], 1))
    # Fees: 3 main rows × $0.35 = $1.05; gross net = 40 − 30 = 10
    assert o["total_fees_est"] == pytest.approx(1.05)
    assert o["net_pl_after_fees"] == pytest.approx(8.95)
    fees = report["fees"]
    assert fees["main_pool"]["n"] == 3
    assert fees["hypothesis_pool"]["n"] == 1
    assert fees["hypothesis_pool"]["total_fees_est"] == pytest.approx(0.35)
    assert "weather" in fees["by_category"] and "economics" in fees["by_category"]
    # Demoted aggregate still present in JSON for compat.
    assert "avg_clv_pct" in o


def test_render_dashboard_headlines_leading_indicators():
    """The dashboard must headline gate CLV / brier vs market / net after fees,
    demote hit rate to context-only, and never render an 'Avg CLV' line."""
    report = _fake_report()
    report["overall"].update({
        "gate_clv_robust_median_pct": -1.03, "gate_clv_robust_n": 52,
        "brier_model": 0.2549, "brier_market": 0.211, "brier_delta": 0.0439,
        "avg_clv_pct": 32.93, "clv_n": 77,
    })
    report["clv_by_outcome"] = {
        "won": {"n": 44, "mean_pct": 63.13, "median_pct": 42.46},
        "lost": {"n": 33, "mean_pct": -7.33, "median_pct": -53.97},
    }
    report["fees"] = {"overall": {"n": 64, "total_fees_est": 35.14,
                                  "net_pl_after_fees": 48.80,
                                  "roi_after_fees_pct": 3.61}}
    md = render_dashboard(report)
    assert "Gate CLV (robust w+s median)**: -1.03% (target ≥ +2%, N=52)" in md
    assert "Brier model vs market**: 0.2549 vs 0.211" in md
    assert "Net P/L after fees**: $+48.80" in md
    assert "winners +42.46% (n=44) / losers -53.97% (n=33)" in md
    assert "(context only — lagging indicator)" in md
    assert "Avg CLV" not in md
    # Headline block must come BEFORE the hit-rate context line.
    assert md.index("Gate CLV") < md.index("context only")


def test_render_dashboard_tolerates_missing_new_keys():
    """Old-shape reports (no gate/fees keys) still render with dashes."""
    md = render_dashboard(_fake_report())
    assert "Gate CLV (robust w+s median)**: —" in md
    assert "Avg CLV" not in md
