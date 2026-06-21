-- EdgeFinder SQLite schema.
-- Designed to support all market categories Kalshi runs:
--   sports, politics, economics, weather, culture, other.

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  category TEXT NOT NULL CHECK(category IN ('sports','politics','economics','weather','culture','other')),
  sport TEXT,
  home TEXT,
  away TEXT,
  title TEXT NOT NULL,
  start_at TIMESTAMP,
  status TEXT NOT NULL DEFAULT 'pending',
  source TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS markets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL REFERENCES events(id),
  market_type TEXT NOT NULL,
  side TEXT NOT NULL,
  line REAL,
  book TEXT NOT NULL,
  price_decimal REAL NOT NULL,
  price_implied_p REAL NOT NULL,
  fetched_at TIMESTAMP NOT NULL,
  UNIQUE(event_id, book, market_type, side, line, fetched_at)
);

CREATE TABLE IF NOT EXISTS bets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  category TEXT NOT NULL,
  event_id TEXT NOT NULL,
  title TEXT,                       -- human-readable Kalshi market question (for display)
  close_time TIMESTAMP,             -- when the Kalshi market closes (used by archive cutoff)
  market_type TEXT NOT NULL,
  side TEXT NOT NULL,
  line REAL,
  stake REAL NOT NULL,
  placed_at TIMESTAMP NOT NULL,
  price_decimal_at_entry REAL NOT NULL,
  price_implied_p_at_entry REAL NOT NULL,
  price_implied_p_at_close REAL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','won','lost','push','void','missed')),
  settled_at TIMESTAMP,
  payout REAL,
  model_p REAL,
  market_p REAL,
  fair_p REAL,
  ev_pct REAL,
  clv_pct REAL,                     -- CAUTION: stored as a FRACTION despite the _pct name (0.3293 = +32.93%). Multiply by 100 exactly once, at display time.
  research_summary TEXT,
  mode TEXT NOT NULL DEFAULT 'paper' CHECK(mode IN ('paper','real','sandbox','missed')),
  book TEXT NOT NULL DEFAULT 'kalshi',
  archived INTEGER NOT NULL DEFAULT 0,    -- 1 = long-dated, hide from active views
  duplicate INTEGER NOT NULL DEFAULT 0,   -- 1 = same-event/side as an earlier bet; exclude from stats
  tier TEXT NOT NULL DEFAULT 'conviction' CHECK(tier IN ('conviction','exploration'))
);

CREATE TABLE IF NOT EXISTS research_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL,
  market_type TEXT NOT NULL,
  side TEXT NOT NULL,
  depth TEXT NOT NULL CHECK(depth IN ('screen','deep')),
  model TEXT NOT NULL,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cost_usd REAL NOT NULL DEFAULT 0,
  summary TEXT,
  full_text TEXT,
  adjustment_pct REAL,
  citations TEXT,
  ran_at TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bets_status ON bets(status);
CREATE INDEX IF NOT EXISTS idx_bets_mode ON bets(mode);
CREATE INDEX IF NOT EXISTS idx_bets_category ON bets(category);
CREATE INDEX IF NOT EXISTS idx_bets_placed_at ON bets(placed_at);
CREATE INDEX IF NOT EXISTS idx_markets_event ON markets(event_id);
CREATE INDEX IF NOT EXISTS idx_research_event ON research_runs(event_id);
