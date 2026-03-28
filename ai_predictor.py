"""AI probability estimator using Claude.

Limitations (read these):
- Claude has a training cutoff. No live news, no real-time data.
- For most markets, Claude's edge over the crowd is marginal at best.
- Value: low-liquidity markets where the question is complex enough
  that casual participants haven't priced it correctly.
"""

from __future__ import annotations
import json, logging, re
from typing import Optional
import anthropic
import config

log = logging.getLogger(__name__)
_client: Optional[anthropic.Anthropic] = None

SYSTEM = """You are a calibrated probability estimator for prediction markets.
Given a market question, estimate P(YES resolves true).
Output ONLY a JSON object: {"probability": float 0.0-1.0, "reasoning": "2-3 sentences"}
Be well-calibrated. Consider base rates and reference classes.
If you lack information, return 0.50 with reasoning explaining why.
Do NOT anchor on any market price provided."""


def estimate_probability(
    question: str,
    description: str = "",
    current_yes_price: float | None = None,
) -> tuple[float, str]:
    global _client
    if _client is None:
        if not config.ANTHROPIC_API_KEY:
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)

    msg = f"Market question: {question}"
    if description:
        msg += f"\n\nContext: {description[:1500]}"
    if current_yes_price is not None:
        msg += f"\n\nCurrent YES price: {current_yes_price:.2f} (do NOT anchor)"

    try:
        resp = _client.messages.create(
            model="claude-sonnet-4-20250514", max_tokens=300,
            system=SYSTEM,
            messages=[{"role": "user", "content": msg}],
        )
        text = resp.content[0].text.strip()
    except Exception as exc:
        log.error("Anthropic API failed: %s", exc)
        return 0.5, f"API error: {exc}"

    try:
        cleaned = re.sub(r"^```(?:json)?\s*", "", text)
        cleaned = re.sub(r"\s*```$", "", cleaned)
        data = json.loads(cleaned)
        prob = max(0.01, min(0.99, float(data["probability"])))
        return prob, str(data.get("reasoning", ""))
    except (json.JSONDecodeError, KeyError, ValueError):
        match = re.search(r"0\.\d+", text)
        if match:
            return float(match.group()), "Parsed from unstructured response"
        return 0.5, f"Parse error from: {text[:100]}"
