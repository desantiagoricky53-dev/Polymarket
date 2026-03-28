"""Cross-platform arbitrage detection.

When both Polymarket and Kalshi list the same (or very similar) market,
price gaps can appear. This module fuzzy-matches markets by question
text and flags actionable discrepancies.

This is informational / alerting only. Executing cross-platform arb
requires simultaneous orders on two different settlement systems
(USDC vs USD fiat), which adds significant complexity and risk.
"""

from __future__ import annotations
import logging
from difflib import SequenceMatcher
from exchange_base import MarketInfo

log = logging.getLogger(__name__)


def find_cross_platform_arbs(
    poly_markets: list[MarketInfo],
    kalshi_markets: list[MarketInfo],
    min_gap: float = 0.05,
    min_similarity: float = 0.65,
) -> list[dict]:
    """Find markets that exist on both platforms with a price gap.

    Returns list of dicts with match info and the gap.
    """
    arbs = []
    for pm in poly_markets:
        pq = pm.question.lower().strip()
        for km in kalshi_markets:
            kq = km.question.lower().strip()
            sim = SequenceMatcher(None, pq, kq).ratio()
            if sim < min_similarity:
                continue

            gap = abs(pm.yes_price - km.yes_price)
            if gap < min_gap:
                continue

            # Determine direction
            if pm.yes_price < km.yes_price:
                buy_on, sell_on = "polymarket", "kalshi"
                buy_price, sell_price = pm.yes_price, km.yes_price
            else:
                buy_on, sell_on = "kalshi", "polymarket"
                buy_price, sell_price = km.yes_price, pm.yes_price

            arbs.append({
                "poly_question": pm.question,
                "kalshi_question": km.question,
                "similarity": round(sim, 3),
                "poly_yes": pm.yes_price,
                "kalshi_yes": km.yes_price,
                "gap": round(gap, 4),
                "buy_on": buy_on,
                "sell_on": sell_on,
                "buy_price": buy_price,
                "sell_price": sell_price,
            })

    arbs.sort(key=lambda x: x["gap"], reverse=True)
    if arbs:
        log.info("Found %d cross-platform arb opportunities (gap >= %.0f%%)",
                 len(arbs), min_gap * 100)
    return arbs
