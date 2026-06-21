"""Regression tests for the paginated Polymarket scanner (Issue 2026-06-18-06).

The load-bearing test is `test_paginates_past_100_cap`: it buries a bettable market
at offset>=100 behind a full first page and asserts the scanner still surfaces it.
That test FAILS CLOSED if anyone ever reverts the scanner to a single (non-paginated)
query — which is exactly the bug that silently under-sampled Polymarket and missed the
748k-volume USA World Cup moneyline on 2026-06-18.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest

from edgefinder import polymarket_scan as pm


NOW = datetime(2026, 6, 19, 2, 0, 0, tzinfo=timezone.utc)


def _mkt(qid, question, end_days_from_now, volume, *, tags=None, outcomes=None, prices=None, slug=None):
    """Build a minimal Gamma-shaped market dict closing `end_days_from_now` from NOW."""
    end = NOW.replace(microsecond=0)
    end = end.fromtimestamp(end.timestamp() + end_days_from_now * 86400, tz=timezone.utc)
    return {
        "id": qid,
        "slug": slug or f"slug-{qid}",
        "question": question,
        "endDate": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "volumeNum": volume,
        "liquidityNum": volume / 2,
        "outcomes": json.dumps(outcomes or ["Yes", "No"]),
        "outcomePrices": json.dumps(prices or ["0.6", "0.4"]),
        "tags": [{"label": t} for t in (tags or [])],
        "conditionId": f"cond-{qid}",
        "clobTokenIds": "[]",
        "events": [{"slug": f"event-{qid}"}],
    }


def _offset_of(url: str) -> int:
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    return int(q.get("offset", ["0"])[0])


def _paged_http_get(pages):
    """Return an http_get that serves `pages` (list of market-lists) by offset/100.
    Records every URL it was asked for so tests can assert on query params."""
    calls = []

    def _get(url):
        calls.append(url)
        idx = _offset_of(url) // pm.PAGE_SIZE
        return pages[idx] if idx < len(pages) else []

    _get.calls = calls
    return _get


# --------------------------------------------------------------------------- #
# THE GUARD: a buried market at offset 100 must still surface.
# --------------------------------------------------------------------------- #

def test_paginates_past_100_cap():
    # Page 0: a FULL page (100) of low-volume in-window sports filler.
    page0 = [_mkt(i, f"Team{i} vs. Team{i+1}", 1, volume=1) for i in range(pm.PAGE_SIZE)]
    # Page 1 (offset=100): the buried gem — the highest-volume in-window market.
    buried = _mkt(9001, "Will United States win on 2026-06-19?", 1, volume=748000,
                  tags=["sports", "soccer"], slug="fifwc-usa-aus-2026-06-19-usa")
    page1 = [buried]  # short page -> scanner stops after this

    http = _paged_http_get([page0, page1])
    result = pm.scan(NOW, max_days=3, http_get=http)

    titles = [c["title"] for c in result["sports"]["candidates"]]
    # The whole point: a single-query scan only sees page0 and MISSES this.
    assert "Will United States win on 2026-06-19?" in titles
    # And because it's the highest volume, the cap+sort ranks it first.
    assert result["sports"]["candidates"][0]["title"] == "Will United States win on 2026-06-19?"
    # Confirms the scanner actually requested offset=100 (i.e. paged).
    assert any(_offset_of(u) == pm.PAGE_SIZE for u in http.calls)


def test_stops_on_short_page():
    # Page 0 short (50) -> scanner must NOT request page 1.
    page0 = [_mkt(i, f"Team{i} vs. Team{i+1}", 1, volume=1) for i in range(50)]
    http = _paged_http_get([page0, [_mkt(9002, "buried vs. extra", 1, 5)]])
    pm.scan(NOW, max_days=3, http_get=http)
    assert all(_offset_of(u) == 0 for u in http.calls)  # only the first page fetched


def test_stops_on_empty_page():
    page0 = [_mkt(i, f"Team{i} vs. Team{i+1}", 1, volume=1) for i in range(pm.PAGE_SIZE)]
    http = _paged_http_get([page0, []])  # page 1 empty -> stop, no page 2
    pm.scan(NOW, max_days=3, http_get=http)
    offsets = sorted({_offset_of(u) for u in http.calls})
    assert offsets == [0, pm.PAGE_SIZE]


def test_date_window_params_sent():
    http = _paged_http_get([[]])
    pm.fetch_in_window_markets(NOW, max_days=3, http_get=http)
    url = http.calls[0]
    assert "end_date_min=" in url and "end_date_max=" in url
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert q["end_date_min"][0] == "2026-06-19T02:00:00Z"
    assert q["end_date_max"][0] == "2026-06-22T02:00:00Z"
    assert q["active"][0] == "true" and q["closed"][0] == "false"


# --------------------------------------------------------------------------- #
# classification
# --------------------------------------------------------------------------- #

def test_classify_sports_by_keyword():
    assert pm.classify({"question": "United States vs. Australia: O/U 1.5"}) == "sports"


def test_classify_sports_by_tag():
    assert pm.classify({"question": "Who lifts the trophy", "tags": [{"label": "Soccer"}]}) == "sports"


def test_classify_politics_first():
    # politics keyword wins even if a sports-ish token is present
    assert pm.classify({"question": "Will Trump win the election cup race"}) == "politics"


def test_classify_drops_unmatched():
    assert pm.classify({"question": "Will it rain in Miami tomorrow"}) is None
    assert pm.classify({"question": "BTC above 70k by Friday"}) is None


def test_classify_tagless_moneyline_via_slug():
    # THE second-gap regression: the 748k-volume USA World Cup moneyline has NO tags
    # and the bare verb "win" — it must classify as sports via its `fifwc-` slug.
    m = {
        "question": "Will United States win on 2026-06-19?",
        "tags": [],
        "slug": "fifwc-usa-aus-2026-06-19-usa",
        "events": [{"slug": "fifwc-usa-aus-2026-06-19", "tags": []}],
    }
    assert pm.classify(m) == "sports"


def test_classify_moneyline_via_question_pattern():
    # No slug, no tags — the dated "win on <date>" shape alone is a game moneyline.
    assert pm.classify({"question": "Will Brazil win on 2026-06-20?"}) == "sports"


def test_classify_election_winon_stays_politics():
    # politics is checked first, so an election "win on <date>" must NOT fall to sports
    m = {"question": "Will Trump win on 2026-11-03?", "slug": "pres-2026"}
    assert pm.classify(m) == "politics"


def test_classify_via_event_tag_when_market_tags_empty():
    m = {"question": "Who lifts the trophy", "tags": [],
         "events": [{"slug": "fifwc-final", "tags": [{"label": "Soccer"}]}]}
    assert pm.classify(m) == "sports"


def test_unclassifiable_market_dropped_from_buckets():
    weather = _mkt(1, "Will the high temp in Miami exceed 95F", 1, volume=999999)  # huge vol, but weather
    sport = _mkt(2, "USA vs. Australia winner", 1, volume=10, tags=["sports"])
    http = _paged_http_get([[weather, sport]])
    result = pm.scan(NOW, max_days=3, http_get=http)
    assert result["sports"]["total_candidates"] == 1
    assert result["politics"]["total_candidates"] == 0
    # weather never appears despite being the highest-volume market
    all_titles = [c["title"] for v in result.values() if isinstance(v, dict) for c in v["candidates"]]
    assert "Will the high temp in Miami exceed 95F" not in all_titles


# --------------------------------------------------------------------------- #
# window filtering, sort, cap, schema
# --------------------------------------------------------------------------- #

def test_out_of_window_dropped_clientside():
    # Server filter is authoritative, but if it leaks an out-of-window market the
    # client-side re-filter must drop it.
    in_win = _mkt(1, "USA vs. Australia", 1, volume=5, tags=["sports"])
    out_win = _mkt(2, "Brazil vs. Germany", 10, volume=999999, tags=["sports"])  # 10 days out
    http = _paged_http_get([[in_win, out_win]])
    result = pm.scan(NOW, max_days=3, http_get=http)
    titles = [c["title"] for c in result["sports"]["candidates"]]
    assert titles == ["USA vs. Australia"]


def test_volume_sort_and_cap():
    mkts = [_mkt(i, f"Team{i} vs. Team{i+1}", 1, volume=i, tags=["sports"]) for i in range(50)]
    http = _paged_http_get([mkts[:pm.PAGE_SIZE]] if len(mkts) > pm.PAGE_SIZE else [mkts])
    result = pm.scan(NOW, max_days=3, http_get=http, caps={"sports": 40, "politics": 25})
    cands = result["sports"]["candidates"]
    assert len(cands) == 40  # capped
    vols = [c["volume"] for c in cands]
    assert vols == sorted(vols, reverse=True)  # volume-desc
    assert cands[0]["volume"] == 49.0  # highest survives the cap


def test_build_candidate_schema():
    m = _mkt(1, "USA vs. Australia: O/U 1.5", 1, volume=9884, tags=["soccer"],
             outcomes=["Over", "Under"], prices=["0.735", "0.265"], slug="fifwc-usa-aus-total-1pt5")
    c = pm.build_candidate(m)
    assert c["platform"] == "polymarket"
    assert c["event_id"] == "fifwc-usa-aus-total-1pt5"
    assert c["outcomes"] == ["Over", "Under"]
    assert c["yes_ask"] == 0.735
    assert c["volume"] == 9884.0
    # URL uses the EVENT slug (not the market slug)
    assert c["polymarket_url"] == "https://polymarket.com/event/event-1"


def test_empty_pool_returns_empty_buckets():
    http = _paged_http_get([[]])
    result = pm.scan(NOW, max_days=3, http_get=http)
    assert result["sports"]["total_candidates"] == 0
    assert result["politics"]["total_candidates"] == 0
    assert result["_raw_in_window"] == 0


# --------------------------------------------------------------------------- #
# robustness: the offset-too-large 422 ceiling + first-page failure
# --------------------------------------------------------------------------- #

def test_stops_gracefully_on_offset_422():
    # Page 0 full, then Gamma 422s "offset too large" on page 1 — must STOP cleanly
    # with page-0 data, not crash (this was the original CLI crash, 2026-06-18).
    page0 = [_mkt(i, f"T{i} vs. T{i+1}", 1, volume=1) for i in range(pm.PAGE_SIZE)]

    def get(url):
        if _offset_of(url) == 0:
            return page0
        raise urllib.error.HTTPError(url, 422, "offset too large", None, None)

    out = pm.fetch_in_window_markets(NOW, http_get=get)
    assert len(out) == pm.PAGE_SIZE  # page 0 kept; 422 on page 1 ended pagination


def test_first_page_error_retries_then_succeeds():
    state = {"n": 0}
    page0 = [_mkt(1, "USA vs. Australia", 1, volume=5, tags=["sports"])]

    def get(url):
        state["n"] += 1
        if state["n"] == 1:
            raise urllib.error.HTTPError(url, 422, "transient", None, None)
        return page0 if _offset_of(url) == 0 else []

    out = pm.fetch_in_window_markets(NOW, http_get=get)
    assert state["n"] == 2  # retried once on the first-page failure
    assert len(out) == 1


def test_first_page_persistent_error_raises_not_silent_empty():
    # A persistent first-page failure must RAISE, never silently return [] — a silent
    # empty scan would masquerade as a real quiet-night 0-candidate result (M-008).
    def get(url):
        raise urllib.error.HTTPError(url, 500, "down", None, None)

    with pytest.raises(urllib.error.HTTPError):
        pm.fetch_in_window_markets(NOW, http_get=get)
