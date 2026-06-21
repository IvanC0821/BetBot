"""Per-candidate research runner.

Calls Claude with web search to produce a structured research artifact
per Kalshi candidate. Handles missing API key gracefully so the rest of
the daily pipeline still runs (with research stubbed as 'pending').
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, UTC
from pathlib import Path

from ..db.store import transaction
from ..scan import Candidate
from ..tracker import DEFAULT_DB
from .prompts import SYSTEM_PROMPT, render_user_prompt


@dataclass
class ResearchResult:
    candidate_event_id: str
    true_probability: float | None
    confidence: str  # "low" | "medium" | "high" | "pending" | "error"
    key_factors_for_yes: list[str] = field(default_factory=list)
    key_factors_for_no: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    reasoning: str = ""
    adjustment_from_market: float = 0.0
    raw_response: str = ""
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None
    ran_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def _clamp_adjustment(adjustment: float) -> float:
    """Enforce the [-5%, +5%] hard bound regardless of what the LLM returned."""
    return max(-0.05, min(0.05, float(adjustment)))


def _extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of the response, even if surrounded by prose."""
    # Try plain parse first
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Find the first {...} balanced block
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(text)):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                snippet = text[start : i + 1]
                try:
                    return json.loads(snippet)
                except json.JSONDecodeError:
                    return None
    return None


def _cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    """Rough cost estimate for tracking the daily $10 research cap.

    Per Anthropic pricing 2026-05 (approximate):
    - Sonnet 4.6: $3 / 1M input, $15 / 1M output
    - Haiku 4.5: $1 / 1M input, $5 / 1M output
    """
    if "haiku" in model.lower():
        return input_tokens * 1e-6 * 1.0 + output_tokens * 1e-6 * 5.0
    # default to Sonnet pricing
    return input_tokens * 1e-6 * 3.0 + output_tokens * 1e-6 * 15.0


def research_candidate(
    cand: Candidate,
    *,
    model: str = "claude-sonnet-4-6",
    enable_web_search: bool = True,
    max_tokens: int = 2048,
) -> ResearchResult:
    """Run research on one candidate.

    If ANTHROPIC_API_KEY is unset, returns a ResearchResult with
    confidence='pending' and zero adjustment — so the pipeline can run
    end-to-end before the user adds their key.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return ResearchResult(
            candidate_event_id=cand.event_id,
            true_probability=cand.yes_mid,
            confidence="pending",
            reasoning="ANTHROPIC_API_KEY not set. Add to .env to enable LLM research.",
            adjustment_from_market=0.0,
        )

    # Lazy import so the pipeline doesn't crash if anthropic isn't installed yet.
    try:
        from anthropic import Anthropic
    except ImportError:
        return ResearchResult(
            candidate_event_id=cand.event_id,
            true_probability=cand.yes_mid,
            confidence="error",
            reasoning="anthropic package not installed.",
            error="ImportError: anthropic",
        )

    client = Anthropic(api_key=api_key)
    close_time_str = (
        cand.close_time.strftime("%Y-%m-%d %H:%M UTC")
        if cand.close_time
        else "unknown"
    )
    user_prompt = render_user_prompt(
        ticker=cand.event_id,
        title=cand.title,
        subtitle="",
        category=cand.category,
        yes_mid=cand.yes_mid,
        yes_bid=cand.yes_bid,
        yes_ask=cand.yes_ask,
        close_time=close_time_str,
    )

    tools: list = []
    if enable_web_search:
        # Anthropic's native web_search tool (server-side).
        tools.append({
            "type": "web_search_20250305",
            "name": "web_search",
            "max_uses": 5,
        })

    kwargs: dict = {
        "model": model,
        "max_tokens": max_tokens,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    if tools:
        kwargs["tools"] = tools

    try:
        msg = client.messages.create(**kwargs)
    except Exception as e:
        return ResearchResult(
            candidate_event_id=cand.event_id,
            true_probability=cand.yes_mid,
            confidence="error",
            reasoning=f"API call failed: {type(e).__name__}: {e}",
            error=str(e),
        )

    # Pull out the final text block (after any tool uses).
    raw_text = ""
    for block in msg.content:
        if getattr(block, "type", None) == "text":
            raw_text += block.text

    parsed = _extract_json(raw_text)
    if parsed is None:
        return ResearchResult(
            candidate_event_id=cand.event_id,
            true_probability=cand.yes_mid,
            confidence="error",
            reasoning="Could not parse JSON from LLM response.",
            raw_response=raw_text,
            error="JSONDecodeError",
            input_tokens=msg.usage.input_tokens,
            output_tokens=msg.usage.output_tokens,
            cost_usd=_cost_usd(model, msg.usage.input_tokens, msg.usage.output_tokens),
        )

    true_p = float(parsed.get("true_probability", cand.yes_mid))
    true_p = max(0.01, min(0.99, true_p))  # clamp
    adjustment = _clamp_adjustment(parsed.get("adjustment_from_market", 0.0))

    return ResearchResult(
        candidate_event_id=cand.event_id,
        true_probability=true_p,
        confidence=str(parsed.get("confidence", "medium")),
        key_factors_for_yes=list(parsed.get("key_factors_for_yes", [])),
        key_factors_for_no=list(parsed.get("key_factors_for_no", [])),
        sources=list(parsed.get("sources", [])),
        reasoning=str(parsed.get("reasoning", "")),
        adjustment_from_market=adjustment,
        raw_response=raw_text,
        input_tokens=msg.usage.input_tokens,
        output_tokens=msg.usage.output_tokens,
        cost_usd=_cost_usd(model, msg.usage.input_tokens, msg.usage.output_tokens),
    )


def persist_research(
    result: ResearchResult,
    *,
    market_type: str = "binary",
    side: str = "yes",
    depth: str = "deep",
    model: str = "claude-sonnet-4-6",
    db_path: Path = DEFAULT_DB,
) -> None:
    """Store the research artifact in `research_runs`."""
    citations = json.dumps(result.sources) if result.sources else ""
    full_text = json.dumps(
        {
            "key_factors_for_yes": result.key_factors_for_yes,
            "key_factors_for_no": result.key_factors_for_no,
            "reasoning": result.reasoning,
            "raw_response": result.raw_response,
            "error": result.error,
        }
    )
    summary = (
        f"[{result.confidence}] adj={result.adjustment_from_market:+.3f} "
        f"true_p={result.true_probability:.3f} | {result.reasoning[:200]}"
    )
    with transaction(db_path) as conn:
        conn.execute(
            """INSERT INTO research_runs
                (event_id, market_type, side, depth, model,
                 input_tokens, output_tokens, cost_usd,
                 summary, full_text, adjustment_pct, citations, ran_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                result.candidate_event_id,
                market_type,
                side,
                depth,
                model,
                result.input_tokens,
                result.output_tokens,
                result.cost_usd,
                summary,
                full_text,
                result.adjustment_from_market * 100.0,
                citations,
                result.ran_at.isoformat(),
            ),
        )
