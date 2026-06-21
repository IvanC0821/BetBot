"""Tests for the Bet Ledger renderer (edgefinder/vault.py).

Focus: the orange "Settled — not yet reflected" callout must obey §3 —
dropped/archived bets are invisible in ALL ledger surfaces. Regression guard
for the E-028 display-half leak (2026-05-28): a bet dropped pre-settle
(archive_reason='pre_settle_drop', archived=1) that later settled and was not
yet reflected used to leak into this callout while staying hidden from the
All-Bets table and active-picks renderer.

Also covers E-028 Running Totals residual (2026-05-30, ^change-2026-05-30-01):
_compute_totals must exclude pre_settle_drop bets from settled/wins/losses/net.
"""

from __future__ import annotations

import pytest

from edgefinder.vault import _compute_totals, _settled_unreflected_callouts


def make_settled_bet(**kwargs) -> dict:
    """A settled, not-yet-reflected bet dict with safe defaults."""
    defaults = dict(
        id=1,
        status="lost",
        reflected_at=None,
        archived=0,
        archive_reason=None,
        book="kalshi",
        tier="conviction",
        category="sports",
        title="Test Bet Title",
        side="yes",
        stake=10.0,
        price_implied_p_at_entry=0.5,
        payout=0.0,
        ev_pct=8.0,
        settled_at="2026-05-28T01:21:45+00:00",
        external_url="https://example.com/evt",
        hypothesis_id=None,
    )
    defaults.update(kwargs)
    return defaults


def test_dropped_bet_excluded_from_orange_callout():
    """A pre_settle_drop bet that settled + is unreflected must NOT render.

    This is the regression: without the `not archived` filter in
    _settled_unreflected_callouts, this dropped bet leaks into the orange
    'needs reflection' section even though it's hidden everywhere else.
    """
    dropped = make_settled_bet(
        id=161, status="lost", archived=1, archive_reason="pre_settle_drop"
    )
    out = _settled_unreflected_callouts([dropped], {161: 91})
    assert out == "", "dropped/archived bet must not appear in the orange callout"


def test_normal_settled_unreflected_renders():
    """A normal (non-archived) settled + unreflected bet must still render."""
    normal = make_settled_bet(id=42, status="won", archived=0)
    out = _settled_unreflected_callouts([normal], {42: 42})
    assert "NOT REFLECTED YET" in out
    assert "#42" in out


def test_dropped_and_normal_mix_only_normal_renders():
    """With one dropped + one normal bet, only the normal one renders."""
    dropped = make_settled_bet(
        id=161,
        status="lost",
        archived=1,
        archive_reason="pre_settle_drop",
        title="Dropped Marlins OU",
    )
    normal = make_settled_bet(
        id=42, status="won", archived=0, title="Legit Settled Bet"
    )
    out = _settled_unreflected_callouts([normal, dropped], {161: 91, 42: 42})
    assert "Legit Settled Bet" in out
    assert "Dropped Marlins OU" not in out
    # Header count must reflect 1 visible bet, not 2.
    assert "(1 bet" in out


# ── Running Totals regression (E-028 residual, ^change-2026-05-30-01) ─────────

def make_bet_row(**kwargs) -> dict:
    """A minimal bet dict for _compute_totals."""
    defaults = dict(
        id=1,
        status="won",
        stake=10.0,
        payout=18.0,
        clv_pct=None,
        archived=0,
        archive_reason=None,
    )
    defaults.update(kwargs)
    return defaults


def test_compute_totals_excludes_pre_settle_drop_from_settled():
    """pre_settle_drop settled bets must NOT appear in settled_count or net.

    Regression for ^issue-2026-05-29-02: vault.py Running Totals counted bet
    #161 (archive_reason='pre_settle_drop', settled LOST) as a real settled
    loss, producing a $10-low net and an inflated loss count vs analytics.json.
    """
    normal_win = make_bet_row(id=42, status="won", stake=10.0, payout=18.0)
    dropped_loss = make_bet_row(
        id=161, status="lost", stake=10.0, payout=0.0,
        archived=1, archive_reason="pre_settle_drop"
    )
    totals = _compute_totals([normal_win, dropped_loss])
    assert totals["settled_count"] == 1, "pre_settle_drop must not count as settled"
    assert totals["wins"] == 1
    assert totals["losses"] == 0, "pre_settle_drop loss must not count"
    assert totals["net"] == pytest.approx(8.0), "net must not include dropped bet stake"


def test_compute_totals_normal_settled_bets_still_counted():
    """Normal settled bets (no archive_reason) are counted correctly."""
    rows = [
        make_bet_row(id=1, status="won", stake=10.0, payout=18.0),
        make_bet_row(id=2, status="lost", stake=10.0, payout=0.0),
    ]
    totals = _compute_totals(rows)
    assert totals["settled_count"] == 2
    assert totals["wins"] == 1
    assert totals["losses"] == 1


# ── 2026-06-09 audit: header metrics + hypothesis-ledger archived exclusion ──

from edgefinder import vault as vault_mod
from edgefinder.vault import rebuild_hypothesis_ledger, rebuild_ledger


def test_compute_totals_gate_and_fee_fields():
    """_compute_totals exposes the robust gate CLV, the won/lost CLV split,
    and fee-adjusted net — same math as analytics.py."""
    rows = [
        make_bet_row(id=1, status="won", stake=10.0, payout=20.0,
                     clv_pct=0.04, category="weather", fee_est=0.35),
        make_bet_row(id=2, status="lost", stake=10.0, payout=0.0,
                     clv_pct=-0.10, category="sports", fee_est=0.35),
        make_bet_row(id=3, status="won", stake=10.0, payout=20.0,
                     clv_pct=2.00, category="economics", fee_est=0.35),
    ]
    totals = _compute_totals(rows)
    # Gate = weather+sports only → median(+4%, −10%) = −3%
    assert totals["gate_clv_median_pct"] == pytest.approx(-3.0)
    assert totals["gate_clv_n"] == 2
    assert totals["clv_won_median_pct"] == pytest.approx(102.0)  # median(+4, +200)
    assert totals["clv_lost_median_pct"] == pytest.approx(-10.0)
    assert totals["total_fees_est"] == pytest.approx(1.05)
    # net after fees = (40 − 30) − 1.05
    assert totals["net_after_fees"] == pytest.approx(8.95)


def _hyp_bet(bet_id, status, archived=0, archive_reason=None, won=False, **ov):
    d = dict(
        id=bet_id,
        hypothesis_id="HYP-013",
        status=status,
        archived=archived,
        archive_reason=archive_reason,
        stake=10.0,
        payout=25.0 if status == "won" else (0.0 if status == "lost" else 10.0),
        placed_at=f"2026-06-0{bet_id}T12:00:00+00:00",
        settled_at=f"2026-06-0{bet_id}T20:00:00+00:00",
        reflected_at="2026-06-09T06:30:00+00:00",
        category="sports",
        title=f"HYP-013 test bet {bet_id}",
        side="yes",
        book="kalshi",
        tier="exploration",
        price_implied_p_at_entry=0.5,
        price_decimal_at_entry=2.0,
        ev_pct=5.0,
        clv_pct=None,
        fee_est=0.35,
        external_url="https://example.com",
        close_time=None,
    )
    d.update(ov)
    return d


def test_hypothesis_ledger_excludes_archived_from_wl_counts():
    """The HYP-013 regression (2026-06-09 audit): 7 DB rows of which 3 are
    archived pre_settle_drop must render as '4 bets … 2W-2L … 3 withdrawn',
    not '7 bets · 3W-4L'."""
    bets = [
        _hyp_bet(1, "lost", archived=1, archive_reason="pre_settle_drop"),
        _hyp_bet(2, "lost", archived=1, archive_reason="pre_settle_drop"),
        _hyp_bet(3, "lost"),
        _hyp_bet(4, "won"),
        _hyp_bet(5, "won"),
        _hyp_bet(6, "won", archived=1, archive_reason="pre_settle_drop"),
        _hyp_bet(7, "lost"),
    ]
    rebuild_hypothesis_ledger(bets)
    text = vault_mod.HYPOTHESIS_LEDGER_PATH.read_text()
    assert "**HYP-013**: 4 bets (4 settled · 0 pending) · 2W-2L" in text
    assert "· 3 withdrawn" in text
    assert "3W-4L" not in text
    assert "7 bets" not in text


def test_hypothesis_ledger_no_withdrawn_suffix_when_none_archived():
    bets = [_hyp_bet(1, "won"), _hyp_bet(2, "lost")]
    rebuild_hypothesis_ledger(bets)
    text = vault_mod.HYPOTHESIS_LEDGER_PATH.read_text()
    assert "**HYP-013**: 2 bets (2 settled · 0 pending) · 1W-1L" in text
    assert "withdrawn" not in text


def test_bet_ledger_header_gate_line_replaces_avg_clv():
    """Bet Ledger Running Totals: robust gate-CLV line + net-after-fees line
    in; the contaminated 'Avg CLV' aggregate out; hit rate context-labeled."""
    rows = [
        _hyp_bet(1, "won", hypothesis_id=None, category="weather", clv_pct=0.04),
        _hyp_bet(2, "lost", hypothesis_id=None, category="sports", clv_pct=-0.10),
    ]
    rebuild_ledger(rows)
    text = vault_mod.LEDGER_PATH.read_text()
    assert "**Gate CLV (robust w+s median)**: -3.00% (target ≥ +2%, N=2)" in text
    assert "CLV by outcome: winners +4.00% / losers -10.00%" in text
    assert "**Net P/L after fees**: $+4.30 (est fees $0.70)" in text
    assert "Avg CLV" not in text
    assert "**Hit rate**: 50.0% (context only — lagging indicator)" in text


def test_hypothesis_ledger_header_no_avg_clv():
    rebuild_hypothesis_ledger([_hyp_bet(1, "won"), _hyp_bet(2, "lost")])
    text = vault_mod.HYPOTHESIS_LEDGER_PATH.read_text()
    assert "Avg CLV" not in text
    assert "**Gate CLV (robust w+s median)**" in text
    assert "**Net P/L after fees**" in text


# ── E-051 position headline translator (Rules §3 / M-015 / Issue 2026-06-14-03) ─

from edgefinder.position import position_headline
from edgefinder.vault import _active_picks_callouts, _headline_body, _ledger_row


# Every fixture from the synthesized E-051 spec. expected=None means refuse.
E051_FIXTURES = [
    # game-winner (prefix-XOR-suffix tail mapping)
    ("KXMLBGAME-26JUN141920TEXBOS-TEX", "Texas vs Boston Winner?", "yes",
     "Back Texas (to beat Boston)"),
    ("KXMLBGAME-26JUN141920TEXBOS-TEX", "Texas vs Boston Winner?", "no",
     "Back Boston (to beat Texas)"),
    ("KXMLBGAME-26JUN071515WSHAZ-AZ", "Washington vs Arizona Winner?", "yes",
     "Back Arizona (to beat Washington)"),
    ("KXMLBGAME-26JUN051420SFCHC-CHC", "San Francisco vs Chicago C Winner?", "yes",
     "Back Chicago C (to beat San Francisco)"),
    ("KXMLBGAME-26MAY141505STLATH-ATH", "St. Louis vs A's Winner?", "no",
     "Back St. Louis (to beat A's)"),
    ("KXMLBGAME-26MAY201540SFAZ-SF", "San Francisco vs Arizona Winner?", "no",
     "Back Arizona (to beat San Francisco)"),
    # over/under total
    ("mlb-mia-pit-2026-06-12-total-10pt5",
     "Miami Marlins vs. Pittsburgh Pirates: O/U 10.5 — NO = Under", "no",
     "Bet UNDER 10.5 total runs"),
    ("fifwc-kr-cze-2026-06-11-total-1pt5",
     "Korea Republic vs. Czechia: O/U 1.5 — YES = Over", "yes",
     "Bet OVER 1.5 total goals"),
    ("nba-sas-nyk-2026-06-08-total-216pt5",
     "Spurs vs. Knicks: O/U 216.5 — NO = Under", "no",
     "Bet UNDER 216.5 total points"),
    ("mlb-mil-chc-2026-05-18-total-12pt5",
     "Milwaukee Brewers vs. Chicago Cubs: O/U 12.5", "no", None),
    # threshold weather
    ("KXHIGHNY-26JUN13-T87", "Will the **high temp in NYC** be <87° on Jun 13, 2026?",
     "yes", "Bet NYC's high under 87°F"),
    ("KXHIGHDEN-26JUN14-T69", "Will the **high temp in Denver** be >69° on Jun 14, 2026?",
     "no", "Bet Denver's high 69°F or below"),
    ("KXHIGHLAX-26MAY13-T68", "Will the high temp in LA be >68 on May 13, 2026?",
     "no", "Bet LA's high 68°F or below"),
    # threshold crypto
    ("KXBTCD-26JUN1117-T61499.99",
     "Bitcoin price on Jun 11, 2026? — NO (BTC ends below $61,500 at 5pm EDT)", "no",
     "Bet BTC BELOW $61,500"),
    ("KXETHD-26JUN0617-T1569.99",
     "ETH > $1,569.99 @ 5PM EDT Jun 6 — YES (win if ETH ≥ $1,569.99)", "yes",
     "Bet ETH ABOVE $1,569.99"),
    ("KXETHD-26JUN0817-T1599.99",
     "Ethereum price at Jun 8, 2026 at 5pm EDT? — NO (win if ETH <= $1,599.99)", "no",
     "Bet ETH BELOW $1,599.99"),
    ("KXBTCD-26MAY1317-T80249.99", "Bitcoin price  on May 13, 2026?", "no", None),
    # ── E-051 regression (round-2 adversarial): crypto NEGATION BLINDNESS. A
    #    negated comparator ("not below" / "won't end below" / "not above")
    #    inverts the clause meaning, so the bare-comparator translation emits the
    #    WRONG direction. Must refuse (None), never a confident wrong headline.
    ("KXBTCD-26JUN1117-T61500",
     "Bitcoin? — NO (BTC not below $61,500)", "no", None),
    ("KXBTCD-26JUN1117-T61500",
     "Bitcoin? — YES (BTC not above $61,500)", "yes", None),
    ("KXBTCD-26JUN1117-T61500",
     "Bitcoin? — NO (BTC won't end below $61,500)", "no", None),
    # Affirmative "at or above" in the bet-side clause is NOT a negation -> still
    # emits (counter-check that the negation guard isn't over-broad).
    ("KXBTCD-26JUN1117-T61499.99",
     "Bitcoin? — NO (BTC ends at or above $61,500)", "no", "Bet BTC ABOVE $61,500"),
    # ── E-051 regression (round-2): crypto CROSS-CLAUSE COMPARATOR LEAK. When the
    #    bet-side clause carries no $-figure, the comparator search must NOT cross
    #    into the OTHER side's clause and pull its figure/direction. Must refuse.
    ("KXBTCD-26JUN1117-T61499.99",
     "Bitcoin? — NO (does not finish high) — YES (BTC above $61,500)", "no", None),
    ("KXBTCD-26JUN1117-T61499.99",
     "Bitcoin price? — NO (= yes inverse) — YES (BTC ends below $61,500 at 5pm)", "no", None),
    # bin weather
    ("KXHIGHCHI-26JUN14-B73.5", "Will the high temp in Chicago be 73-74° on Jun 14, 2026?",
     "no", "Bet Chicago's high is NOT 73-74°F"),
    ("KXHIGHNY-26JUN05-B87.5", "Will the **high temp in NYC** be 87-88° on Jun 5, 2026?",
     "yes", "Bet NYC's high IS 87-88°F"),
    # PM head-to-head
    ("wnba-sea-las-2026-06-08", "Seattle Storm vs. Las Vegas Aces — NO = Las Vegas Aces",
     "no", "Back Las Vegas Aces (to beat Seattle Storm)"),
    ("ufc-rei-lui12-2026-05-30",
     "UFC Fight Night: Rei Tsuruya vs. Luis Gurule (Bantamweight, Prelims) — YES = Rei Tsuruya",
     "yes", "Back Rei Tsuruya (to beat Luis Gurule)"),
    # refuse: non-competitor PM tag (id 146 live trap)
    ("will-the-price-of-bitcoin-be-between-74000-76000-on-may-28-2026",
     "Bitcoin price NOT between $74,000 and $76,000 on May 28, 2026 — NO = outside range",
     "no", None),
    # ── E-051 regression (round-2 critic gap): PM h2h with a valid "A vs. B"
    #    body BUT a NON-COMPETITOR outcome (Draw / Tie / Neither / outside range).
    #    Naming it as a team to "Back" is a confident wrong headline on 3-way /
    #    soccer markets. The outcome must fuzzy-match a competitor or we refuse.
    ("nba-lal-bos", "Lakers vs. Celtics — YES = Tie", "yes", None),
    ("soccer-ars-che", "Arsenal vs. Chelsea — YES = Draw", "yes", None),
    ("nfl-ne-nyj", "Patriots vs. Jets — NO = outside range", "no", None),
    ("pm-a-b-neither", "A vs. B — NO = Neither", "no", None),
    # refuse: unsupported shapes
    ("KXMLBKS-26JUN062210NYMSD-NYMNMCLEAN26-6", "Nolan McLean: 6+ strikeouts?",
     "yes", None),
    ("will-nirav-shah-win-the-2026-maine-governor-democratic-primary-election",
     "Will Nirav Shah win the 2026 Maine Governor Democratic primary election?",
     "no", None),
    ("will-trump-say-egg-during-wisconsin-events-20260602174202014",
     'Will Trump say "Egg" during Wisconsin events?', "yes", None),
    ("will-trumps-approval-rating-be-between-38pt0-and-38pt4-on-june-5-2026",
     "Will Trump's approval rating be between 38.0 and 38.4 on June 5, 2026?", "no", None),
    ("some-pm-h2h-no-tag", "Phoenix Mercury vs. New York Liberty", "no", None),
    # ── E-051 regression: game-winner YES team must be resolved by NAME, not by
    #    TITLE POSITION. Ticker tail TEX => YES=Texas regardless of whether the
    #    enriched title names Boston or Texas first. (Adversarial round-1 bug.)
    ("KXMLBGAME-26JUN141920TEXBOS-TEX", "Boston vs Texas Winner?", "yes",
     "Back Texas (to beat Boston)"),
    ("KXMLBGAME-26JUN141920TEXBOS-TEX", "Boston vs Texas Winner?", "no",
     "Back Boston (to beat Texas)"),
    # Realistic alphabetical-code ticker (ATLNYM) — tail ATL=Atlanta. Title in
    # home/away order (Mets first) must NOT flip the YES team to the Mets.
    ("KXMLBGAME-26JUN151920ATLNYM-ATL",
     "New York Mets vs Atlanta Braves Winner?", "yes",
     "Back Atlanta Braves (to beat New York Mets)"),
    ("KXMLBGAME-26JUN151920ATLNYM-ATL",
     "Atlanta Braves vs New York Mets Winner?", "yes",
     "Back Atlanta Braves (to beat New York Mets)"),
    ("KXMLBGAME-26JUN151920ATLNYM-ATL",
     "New York Mets vs Atlanta Braves Winner?", "no",
     "Back New York Mets (to beat Atlanta Braves)"),
    # ── E-051 regression: Polymarket O/U total with the number embedded in the
    #    outcome label and NO literal "O/U" token. Must translate to over/under
    #    — never treat "Under 44.5" as a competitor team ("Back Under 44.5").
    ("will-chiefs-bills-total", "Chiefs vs. Bills — YES = Under 44.5", "yes",
     "Bet UNDER 44.5 total"),
    ("will-mets-phils", "Mets vs. Phillies — NO = Over 8.5", "no",
     "Bet OVER 8.5 total"),
    ("will-arg-bra", "Argentina vs. Brazil — YES = Under 2.5 goals", "yes",
     "Bet UNDER 2.5 total goals"),
    # Bare-word "Under" (no number) cannot be translated -> refuse, NOT
    # "Back Under". Counter-check that the guard still refuses safely.
    ("will-x-y", "X vs. Y — YES = Under", "yes", None),
    # Direction-contradiction guard still holds on the embedded-number shape:
    # tag documents NO=Under but side=yes -> refuse (YES direction undocumented).
    ("will-q-r", "Q vs. R — NO = Under 5.5", "yes", None),
    # Trailing-punctuation guard (threshold-refuter finding 2026-06-15): the
    # enriched clause often runs on ("…$61,500, settles 5pm EDT"); the amount
    # capture must not leak the trailing sentence comma into the headline.
    (
        "KXBTCD-26JUN1117-T61499.99",
        "Bitcoin price on Jun 11, 2026? — NO (BTC ends below $61,500, settles 5pm EDT)",
        "no",
        "Bet BTC BELOW $61,500",
    ),
]


def _e051_bet(ticker, title, side):
    book = "kalshi" if ticker.upper().startswith("KX") else "polymarket"
    return {
        "event_id": ticker,
        "title": title,
        "side": side,
        "book": book,
        "market_type": "binary",
    }


@pytest.mark.parametrize("ticker,title,side,expected", E051_FIXTURES)
def test_position_headline_fixtures(ticker, title, side, expected):
    """Every spec fixture — exact string match, including the refuse (None) cases.

    E-051: a WRONG headline is a stop-ship correctness bug; a MISSING one is
    acceptable. So the None fixtures are as load-bearing as the emit ones.
    """
    assert position_headline(_e051_bet(ticker, title, side)) == expected


def test_position_headline_never_raises_on_garbage():
    """Pure + total: malformed / empty bets yield None, never an exception."""
    for bad in [{}, {"side": "maybe"}, {"event_id": None, "title": None, "side": "yes"},
                {"event_id": "KXMLBGAME-junk", "title": "no winner here", "side": "yes"},
                "not-a-dict", None]:
        assert position_headline(bad) is None


def test_game_winner_yes_team_independent_of_title_order():
    """E-051 round-1 stop-ship bug: the YES team was resolved by TITLE POSITION
    (prefix-of-code -> first-named team), so reversing the title's team order
    flipped the backed team while the ticker tail (the authoritative YES code)
    was unchanged. The fix maps the tail to a team by NAME. Same ticker + same
    side must yield the SAME team no matter which order the title names them.
    """
    ticker = "KXMLBGAME-26JUN141920TEXBOS-TEX"  # tail TEX => YES=Texas
    for title in ("Texas vs Boston Winner?", "Boston vs Texas Winner?"):
        assert position_headline(_e051_bet(ticker, title, "yes")) == \
            "Back Texas (to beat Boston)"
        assert position_headline(_e051_bet(ticker, title, "no")) == \
            "Back Boston (to beat Texas)"


def test_pm_ou_embedded_number_never_backs_a_direction_word():
    """E-051 round-1 stop-ship bug: a Polymarket O/U enriched as
    "— YES = Under 44.5" (number in the outcome label, no "O/U" token) was
    mistaken for a competitor team -> "Back Under 44.5". The fix routes these
    to the over/under translator. The headline must NEVER read "Back Over/Under".
    """
    for ticker, title, side in [
        ("will-chiefs-bills-total", "Chiefs vs. Bills — YES = Under 44.5", "yes"),
        ("will-mets-phils", "Mets vs. Phillies — NO = Over 8.5", "no"),
        ("will-arg-bra", "Argentina vs. Brazil — YES = Under 2.5 goals", "yes"),
    ]:
        out = position_headline(_e051_bet(ticker, title, side))
        assert out is not None
        assert out.startswith("Bet ")
        assert not out.lower().startswith("back ")


def test_each_fixture_matches_exactly_one_detector():
    """The six detectors are mutually exclusive on live tickers: an emitting
    fixture matches exactly one, a refusing fixture matches zero."""
    for ticker, title, side, expected in E051_FIXTURES:
        out = position_headline(_e051_bet(ticker, title, side))
        if expected is None:
            assert out is None
        else:
            assert out == expected


# ── callout wiring (E-051): headline leads when translatable, absent on None ──

def test_active_callout_leads_with_headline_when_translatable():
    """A game-winner bet renders the action headline as the bold first body
    line and demotes the question to a plain context line."""
    bet = make_settled_bet(
        id=292, status="pending", archived=0, category="sports",
        event_id="KXMLBGAME-26JUN141920TEXBOS-TEX",
        title="Texas vs Boston Winner?", side="yes", book="kalshi",
    )
    out = _active_picks_callouts([bet], {292: 292})
    assert "> **Back Texas (to beat Boston)**" in out
    # The question title demotes to a plain (non-bold) context line.
    assert "> Texas vs Boston Winner?" in out
    assert "> **Texas vs Boston Winner?**" not in out
    # Secondary detail (the contract side) is kept.
    assert "Side: **YES**" in out


def test_active_callout_falls_back_when_not_translatable():
    """A bet position_headline can't translate renders exactly as before:
    bold title, no extra leading headline line."""
    bet = make_settled_bet(
        id=99, status="pending", archived=0, category="economics",
        event_id="will-trump-say-egg-during-wisconsin-events-20260602174202014",
        title='Will Trump say "Egg" during Wisconsin events?', side="yes",
        book="polymarket",
    )
    out = _active_picks_callouts([bet], {99: 99})
    assert '> **Will Trump say "Egg" during Wisconsin events?**' in out
    assert "Back " not in out
    assert "Side: **YES**" in out


def test_settled_callout_leads_with_headline_when_translatable():
    """E-051 wiring on the ORANGE settled-not-reflected renderer. The green
    active renderer has this coverage; the orange path was wired but unasserted,
    so a regression dropping _headline_body from it would stay green. A settled,
    unreflected, non-archived translatable bet must lead with the action."""
    bet = make_settled_bet(
        id=292, status="won", archived=0, reflected_at=None, category="sports",
        event_id="KXMLBGAME-26JUN141920TEXBOS-TEX",
        title="Texas vs Boston Winner?", side="no", book="kalshi",
    )
    out = _settled_unreflected_callouts([bet], {292: 292})
    assert "NOT REFLECTED YET" in out  # still renders as the orange callout
    assert "> **Back Boston (to beat Texas)**" in out
    assert "> **Texas vs Boston Winner?**" not in out  # question demoted
    assert "Side: **NO**" in out


def test_headline_body_none_is_byte_identical_to_legacy():
    """Regression-safety: the None path must equal the prior bold-title line."""
    bet = _e051_bet("some-pm-h2h-no-tag", "Phoenix Mercury vs. New York Liberty", "no")
    assert _headline_body(bet, "Phoenix Mercury vs. New York Liberty") == \
        "> **Phoenix Mercury vs. New York Liberty**\n"


def test_headline_body_emit_leads_and_demotes():
    bet = _e051_bet("KXMLBGAME-26JUN141920TEXBOS-TEX", "Texas vs Boston Winner?", "yes")
    assert _headline_body(bet, "Texas vs Boston Winner?") == \
        "> **Back Texas (to beat Boston)**\n> Texas vs Boston Winner?\n"


# ── All-Bets table column (E-051): Bet column leads with the action ──────────

def test_ledger_row_bet_column_shows_position_headline():
    """E-051: the All-Bets table 'Bet' column leads with the translated action
    (consistent with the callouts), not a bare question + YES/NO."""
    row = _ledger_row(
        _e051_bet("KXMLBGAME-26JUN141920TEXBOS-TEX", "Texas vs Boston Winner?", "no"),
        292,
    )
    assert "Back Boston (to beat Texas)" in row
    assert "Texas vs Boston Winner?" not in row  # question replaced by the action
    assert "| NO |" in row  # contract side still shown in the Side column


def test_ledger_row_falls_back_to_title_when_not_translatable():
    """When position_headline can't translate, the Bet column keeps the title."""
    row = _ledger_row(
        _e051_bet("will-trump-say-egg", 'Will Trump say "Egg"?', "yes"),
        99,
    )
    assert 'Will Trump say "Egg"?' in row


# ── Active-picks basket grouping (Ivan directive 2026-06-20 / Rules §3) ───────


def test_active_callout_groups_same_event_legs_into_one_basket():
    """2+ pending bets sharing one event (same external_url) render in ONE 🧺
    grouped callout — each leg keeps its #id — not N separate boxes."""
    url = "https://polymarket.com/event/colombia-runoff-margin-20260604201910879"
    legs = [
        make_settled_bet(id=314, status="pending", archived=0, book="polymarket",
                         category="politics", side="no", external_url=url,
                         title="Will X win the runoff by 5-10%?", tier="exploration"),
        make_settled_bet(id=318, status="pending", archived=0, book="polymarket",
                         category="politics", side="no", external_url=url,
                         title="Will X win the runoff by 10-15%?", tier="exploration"),
        make_settled_bet(id=319, status="pending", archived=0, book="polymarket",
                         category="politics", side="no", external_url=url,
                         title="Will X win the runoff by 0-5%?", tier="exploration"),
    ]
    out = _active_picks_callouts(legs, {314: 314, 318: 318, 319: 319})
    assert out.count("> [!tip]") == 1, "the 3 legs must collapse into ONE callout"
    assert "🧺 Basket" in out
    assert "3 legs" in out
    for rid in ("#314", "#318", "#319"):
        assert rid in out
    # common stem becomes the basket name; the differing bins become leg labels
    assert "Will X win the runoff" in out
    assert "0-5%" in out and "5-10%" in out and "10-15%" in out
    # the shared event URL is rendered exactly once for the whole basket
    assert out.count(url) == 1


def test_active_callout_single_event_bet_not_basketed():
    """A lone pending bet renders as a normal solo callout (no 🧺)."""
    bet = make_settled_bet(
        id=42, status="pending", archived=0, book="kalshi", category="weather",
        side="no", external_url="https://kalshi.com/markets/kxhighny/x/kxhighny-26jun21",
        title="Will the high temp in NYC be 80-81 on Jun 21, 2026?",
    )
    out = _active_picks_callouts([bet], {42: 42})
    assert "🧺" not in out
    assert out.count("> [!tip]") == 1
    assert "#42" in out


def test_active_callout_different_events_do_not_group():
    """Pending bets on DIFFERENT events render as separate callouts."""
    a = make_settled_bet(id=1, status="pending", archived=0, book="polymarket",
                         external_url="https://polymarket.com/event/aaa", title="Event A?")
    b = make_settled_bet(id=2, status="pending", archived=0, book="polymarket",
                         external_url="https://polymarket.com/event/bbb", title="Event B?")
    out = _active_picks_callouts([a, b], {1: 1, 2: 2})
    assert out.count("> [!tip]") == 2
    assert "🧺" not in out


def test_active_callout_no_url_bets_render_solo_not_grouped():
    """Bets lacking a real URL must NOT collapse together (they'd share the
    empty-string key otherwise) — each gets its own solo callout."""
    a = make_settled_bet(id=1, status="pending", archived=0, external_url="", title="No URL A?")
    b = make_settled_bet(id=2, status="pending", archived=0, external_url="", title="No URL B?")
    out = _active_picks_callouts([a, b], {1: 1, 2: 2})
    assert out.count("> [!tip]") == 2
    assert "🧺" not in out
