# EdgeFinder

Daily +EV bet identification with deep LLM research. Targets **Kalshi event contracts** across sports, politics, economics, weather, and culture — every category where Kalshi runs a market.

Vault project notes: `~/Documents/Obsidian Vault/work/active/EdgeFinder/`

## Bankroll discipline (hard caps)

- $50/day total stake max
- $10 flat per bet
- ≤5 bets/day
- $10/day research API cost ceiling
- `KILL=1` env var refuses all placement

These are enforced in code (`placement/safety.py`, Phase 4) and configured via `.env`.

## Architecture

```
Kalshi market scan (all categories)
        │
        ▼
Per-category probability estimator
  • sports → Elo + multi-book consensus from The Odds API
  • politics → polling aggregation + base rates
  • economics → forecast models + FRED data
  • weather → NOAA forecasts
  • culture → LLM-only research
        │
        ▼
Candidate filter (estimated_p - kalshi_price > EDGE_MIN_PCT)
        │
        ▼
Tiered research (Haiku screen 8 → Sonnet deep 5)
        │
        ▼
Bounded probability adjustment [-5%, +5%]
        │
        ▼
Top 5 by EV → paper bet log → CLV tracking
        │  (Phase 4 gate: ≥100 bets, ≥+2% CLV, ≥45% hit)
        ▼
Kalshi limit-order placement (5-min TIF)
```

## Setup

```bash
cd ~/Documents/Code/edgefinder
uv venv
uv pip install -e .[dev]
cp .env.example .env  # fill in keys as phases unlock
pytest -v
```

## Quick start (Phase 0)

```bash
python -m edgefinder.cli seed-fake-bets
python -m edgefinder.cli report --weekly
```

## Phase status

- [x] **Phase 0** — Tracking foundation (SQLite + CLV math + no-vig + reference docs)
- [ ] **Phase 1** — Kalshi scanner + sports probability estimator (Odds API)
- [ ] **Phase 2** — Per-category research engine (Haiku screen → Sonnet deep)
- [ ] **Phase 3** — Paper-trading loop + 100-bet validation gate
- [ ] **Phase 4** — Kalshi live placement (capped, gated on Phase 3 metrics)
- [ ] **Phase 5** — Multi-category optimization + optional dashboard
