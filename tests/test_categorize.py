"""Tests for the Kalshi category classifier."""

from __future__ import annotations

import pytest

from edgefinder.categorize import categorize


class TestSports:
    @pytest.mark.parametrize(
        "ticker",
        [
            "KXNBA-26MAY12LALBOS",
            "KXNFL-26WK01-DAL",
            "KXMLB-26MAY13-NYY",
            "KXNHL-26-FLA",
            "KXWNBA-26MAY12ATL",
            "KXUFC-310-SMITH",
            "KXMVESPORTSMULTIGAME-S2026",
            "KXSOCCER-EPL-26",
        ],
    )
    def test_ticker_prefix(self, ticker):
        assert categorize(ticker) == "sports"

    def test_title_fallback(self):
        assert categorize("UNKNOWN1234", title="Lakers vs Celtics moneyline") == "sports"


class TestPolitics:
    def test_president(self):
        assert categorize("KXPRES-26") == "politics"

    def test_governor(self):
        assert categorize("KXGOV-TX-26") == "politics"

    def test_title_fallback(self):
        assert categorize("ZZZ", title="Texas governor election 2026") == "politics"


class TestEconomics:
    def test_fed(self):
        assert categorize("KXFED-RATECUT-26Q2") == "economics"

    def test_cpi(self):
        assert categorize("KXCPI-26MAY") == "economics"

    def test_index(self):
        assert categorize("KXINX-SPX-26MAY") == "economics"

    def test_btc(self):
        assert categorize("KXBTC-100K-26") == "economics"

    def test_title_fallback(self):
        assert categorize("ZZZ", title="S&P 500 above 5800 end of May") == "economics"


class TestWeather:
    def test_temperature(self):
        assert categorize("KXTEMP-NYC-26MAY15") == "weather"

    def test_hurricane(self):
        assert categorize("KXHURRICANE-26ATL") == "weather"

    def test_title_fallback(self):
        assert categorize("ZZZ", title="NYC max temperature on May 15") == "weather"


class TestCulture:
    def test_oscars(self):
        assert categorize("KXOSCARS-2027-BESTPIC") == "culture"

    def test_rocket(self):
        assert categorize("KXROCKET-SPACEX-50LAUNCHES") == "culture"

    def test_title_fallback(self):
        assert categorize("ZZZ", title="SpaceX 50+ rocket launches in Q2 2026") == "culture"


class TestOther:
    def test_unknown_returns_other(self):
        assert categorize("MYSTERY-123", title="something inscrutable") == "other"

    def test_none_inputs(self):
        assert categorize(None) == "other"
        assert categorize("") == "other"


class TestLongestPrefixWins:
    """KXMLB markets should land in sports, not 'KX' which doesn't exist anyway,
    but more importantly, KXMVESPORTS (long) should win over any shorter prefix
    if the table ever has overlap.
    """

    def test_kxmlb_is_sports(self):
        assert categorize("KXMLBKS-26MAY121840") == "sports"

    def test_kxmvesports_is_sports(self):
        assert categorize("KXMVESPORTSMULTIGAMEEXTENDED-S2026") == "sports"
