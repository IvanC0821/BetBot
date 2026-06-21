"""Kalshi market category classifier.

Categorizes a Kalshi market into one of six buckets matching our SQLite
`category` enum: sports, politics, economics, weather, culture, other.

Uses ticker-prefix heuristics (Kalshi prefixes are stable per market series)
with title-keyword fallback. Updated as we observe new ticker patterns.
"""

from __future__ import annotations

# Ticker prefix → category. Prefixes observed in Kalshi 2026 trading.
TICKER_PREFIXES: dict[str, str] = {
    # Sports
    "KXNFL": "sports",
    "KXNBA": "sports",
    "KXMLB": "sports",
    "KXNHL": "sports",
    "KXWNBA": "sports",
    "KXCFB": "sports",
    "KXCBB": "sports",
    "KXUFC": "sports",
    "KXSOCCER": "sports",
    "KXEPL": "sports",
    "KXMLS": "sports",
    "KXGOLF": "sports",
    "KXTENNIS": "sports",
    "KXOLYM": "sports",
    "KXMVESPORTS": "sports",
    # Politics & policy
    "KXPRES": "politics",
    "KXSENATE": "politics",
    "KXHOUSE": "politics",
    "KXGOV": "politics",
    "KXMAYOR": "politics",
    "KXELECTION": "politics",
    "KXSCOTUS": "politics",
    "KXPOLITICS": "politics",
    "KXIMPEACH": "politics",
    # Economics
    "FED": "economics",
    "CPI": "economics",
    "CPIY": "economics",
    "GDP": "economics",
    "JOBS": "economics",
    "JOLTS": "economics",
    "INX": "economics",  # market indexes
    "KXFED": "economics",
    "KXCPI": "economics",
    "KXGDP": "economics",
    "KXINX": "economics",
    "KXRATE": "economics",
    "KXUSDIDX": "economics",
    "KXBTC": "economics",
    "KXETH": "economics",
    # Weather / climate
    "KXTEMP": "weather",
    "KXHURRICANE": "weather",
    "KXRAIN": "weather",
    "KXSNOW": "weather",
    "KXTMAX": "weather",
    "KXTMIN": "weather",
    "KXEARTHQUAKE": "weather",
    "KXWILDFIRE": "weather",
    # Culture
    "KXOSCARS": "culture",
    "KXEMMYS": "culture",
    "KXGRAMMYS": "culture",
    "KXMUSIC": "culture",
    "KXMOVIES": "culture",
    "KXTV": "culture",
    "KXBOX": "culture",  # box office
    "KXSPACEX": "culture",
    "KXROCKET": "culture",
    "KXLAUNCH": "culture",
}

# Title-keyword fallback when ticker prefix doesn't match.
TITLE_KEYWORDS: dict[str, str] = {
    # Sports
    "nfl": "sports", "nba": "sports", "mlb": "sports", "nhl": "sports",
    "wnba": "sports", "ufc": "sports", "boxing": "sports", "tennis": "sports",
    "golf": "sports", "premier league": "sports", "epl": "sports",
    "soccer": "sports", "olympics": "sports", "world cup": "sports",
    "ncaa": "sports", "march madness": "sports",
    "moneyline": "sports", "spread": "sports", "over/under": "sports",
    "vs ": "sports",  # "X vs Y" — common sports headline pattern
    # Politics
    "election": "politics", "president": "politics", "senate": "politics",
    "governor": "politics", "supreme court": "politics", "scotus": "politics",
    "congress": "politics", "vote": "politics", "primary": "politics",
    # Economics
    "fed ": "economics", "rate cut": "economics", "rate hike": "economics",
    "cpi": "economics", "inflation": "economics", "gdp": "economics",
    "unemployment": "economics", "jobs report": "economics",
    "bitcoin": "economics", "ethereum": "economics", "btc": "economics",
    "s&p": "economics", "nasdaq": "economics", "dow": "economics",
    # Weather
    "temperature": "weather", "hurricane": "weather", "snow": "weather",
    "rainfall": "weather", "wildfire": "weather", "earthquake": "weather",
    "tornado": "weather", "blizzard": "weather", "high temp": "weather",
    "low temp": "weather",
    # Culture
    "oscar": "culture", "emmy": "culture", "grammy": "culture",
    "box office": "culture", "movie": "culture", "tv show": "culture",
    "album": "culture", "song": "culture", "spacex": "culture",
    "rocket launch": "culture",
}


# Kalshi's native event categories (from the /events endpoint) → our 6 buckets.
KALSHI_CATEGORY_MAP: dict[str, str] = {
    "Sports": "sports",
    "Elections": "politics",
    "Politics": "politics",
    "Economics": "economics",
    "Financials": "economics",
    "Crypto": "economics",
    "Climate and Weather": "weather",
    "Weather": "weather",
    "Climate": "weather",
    "Science and Technology": "culture",
    "Entertainment": "culture",
    "Awards": "culture",
    "Movies": "culture",
    "Music": "culture",
    "Television": "culture",
    "Pop Culture": "culture",
    "World": "other",
    "Health": "other",
    "Other": "other",
}


def categorize_kalshi_native(kalshi_category: str | None) -> str | None:
    """Map Kalshi's native event category string to our 6-bucket scheme.
    Returns None if the input doesn't match any known category."""
    if not kalshi_category:
        return None
    return KALSHI_CATEGORY_MAP.get(kalshi_category.strip())


def categorize(ticker: str | None, title: str | None = None, subtitle: str | None = None) -> str:
    """Return one of: sports, politics, economics, weather, culture, other.

    Strategy:
    1. Ticker prefix match against TICKER_PREFIXES (longest-match wins).
    2. Title/subtitle keyword fallback.
    3. Default to 'other'.
    """
    ticker = (ticker or "").upper()

    # Try longest prefix match first (so KXMVESPORTS beats KX, KXMLB beats KX)
    best_match: tuple[int, str] | None = None
    for prefix, category in TICKER_PREFIXES.items():
        if ticker.startswith(prefix):
            if best_match is None or len(prefix) > best_match[0]:
                best_match = (len(prefix), category)
    if best_match:
        return best_match[1]

    # Title-keyword fallback
    haystack = " ".join(filter(None, [title, subtitle])).lower()
    if haystack:
        for keyword, category in TITLE_KEYWORDS.items():
            if keyword in haystack:
                return category

    return "other"
