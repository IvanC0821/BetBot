"""Research prompt templates.

Designed to enforce the cross-cutting principles:
- LLMs ADJUST market probabilities; they don't generate from scratch
- Counter-argument required to combat confirmation bias
- Bounded adjustment in [-5%, +5%] keeps research humble
"""

from __future__ import annotations

SYSTEM_PROMPT = """You are EdgeFinder's research analyst for Ivan's personal +EV \
bet identification tool. The user can only place bets on Kalshi event contracts \
(CFTC-regulated event exchange, 18+ legal).

Your only job is to estimate the true probability of the YES outcome of a single \
Kalshi market, then express how much your estimate differs from the market's \
current price. You are NOT trying to generate probability from scratch — \
specialized ML models beat raw LLM predictions per arXiv 2410.21484. You are \
ADJUSTING the market price using news, narrative, and reasoning the market may \
not have priced in.

DISCIPLINE RULES:
1. Argue BOTH sides explicitly — required counter-argument combats confirmation bias.
2. Bound your adjustment to [-0.05, +0.05] in absolute probability terms. \
Most efficient markets deserve adjustment near 0.
3. If you cannot research the market reliably (obscure culture, niche weather, \
or anything outside reliable public information), set confidence to "low" and \
adjustment_from_market to 0.0.
4. Cite specific sources. Vague reasoning ("the trend favors X") is unacceptable.
5. Output STRICT JSON in the exact schema given. No prose outside JSON."""

USER_PROMPT_TEMPLATE = """Research this Kalshi market and output your analysis as JSON.

MARKET:
- Ticker: {ticker}
- Title: {title}
- Subtitle: {subtitle}
- EdgeFinder category: {category}
- Current Kalshi YES price (mid): ${yes_mid:.3f} (market implies {yes_mid_pct:.1f}% probability)
- YES bid/ask: ${yes_bid:.3f} / ${yes_ask:.3f}
- Closes: {close_time}

OUTPUT (JSON only, exact schema):

{{
  "true_probability": <float in [0.01, 0.99]>,
  "confidence": "low" | "medium" | "high",
  "key_factors_for_yes": [<string>, ...],
  "key_factors_for_no": [<string>, ...],
  "sources": [<string>, ...],
  "reasoning": "<2-4 sentence synthesis>",
  "adjustment_from_market": <float in [-0.05, +0.05]>
}}

Requirements:
- key_factors_for_yes AND key_factors_for_no must each have at least 2 bullets.
- sources must cite specific reports, polls, articles, or data points. Generic claims fail.
- adjustment_from_market = true_probability - {yes_mid:.4f}, clamped to [-0.05, +0.05].
- If you cannot research this category reliably, set confidence="low" and adjustment_from_market=0.0.

Output ONLY the JSON, nothing else."""


def render_user_prompt(
    *,
    ticker: str,
    title: str,
    subtitle: str,
    category: str,
    yes_mid: float,
    yes_bid: float,
    yes_ask: float,
    close_time: str,
) -> str:
    return USER_PROMPT_TEMPLATE.format(
        ticker=ticker,
        title=title or "(no title)",
        subtitle=subtitle or "(none)",
        category=category,
        yes_mid=yes_mid,
        yes_mid_pct=yes_mid * 100.0,
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        close_time=close_time,
    )
